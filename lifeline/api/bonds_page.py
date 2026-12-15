"""P1 creator bonds: the /bonds page and its JSON helpers (docs/CONTRACTS.md section 8).

- GET  /bonds                         page: what a bond does, post / withdraw with the wallet, every bond onchain
- GET  /web/api/bonds                 every Bond account of the program with its "Bonded X%" badge
- GET  /web/api/bonds/badges          badges for a set of mints and the recorded bond share of a set of policies
- GET  /web/api/bonds/{mint}          one token's bond (+ the first-loss split for `cover`), creator proof
- POST /web/api/bonds/tx              unsigned post_bond / withdraw_bond transaction for the wallet to sign;
                                      the page relays the signed transaction through POST /web/api/send-tx

Every number is read from the program's own accounts (Bond, BondCover, Vault). The creator proof reads the
token's MAINNET mint and Metaplex metadata accounts at display time; nothing from CoinGecko is used here.

Registered from app.py with `register_bonds(app, svc)` (after register_pages, which mounts /static).
"""
from __future__ import annotations

import time
from typing import Any, Callable

from fastapi import APIRouter, FastAPI, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from .. import bonds as B
from .service import ApiFailure

CACHE_TTL_S = 20          # bond / badge reads
SUPPORT_TTL_S = 60        # "does the deployed program have the bond instructions" probe
PROOF_TTL_S = 600         # mainnet creator proof
MAX_BADGE_KEYS = 200


class BondTxIn(BaseModel):
    action: str           # "post" | "withdraw"
    owner: str
    mint: str
    amount_usdc: int      # raw units, 6 decimals


class _Cache:
    def __init__(self) -> None:
        self._d: dict[Any, tuple[float, Any]] = {}

    def get(self, key: Any, ttl: float, fn: Callable[[], Any]) -> Any:
        hit = self._d.get(key)
        now = time.monotonic()
        if hit and now - hit[0] < ttl:
            return hit[1]
        val = fn()
        self._d[key] = (now, val)
        if len(self._d) > 2000:
            self._d.clear()
        return val

    def clear(self) -> None:
        self._d.clear()


def _pubkey(s: str) -> str:
    from ..codec.pda import to_pubkey
    try:
        return str(to_pubkey(str(s).strip()))
    except Exception:  # noqa: BLE001
        raise ApiFailure(400, "not a base58 public key") from None


def _core_cap(chain: Any) -> int:
    """per_token_cap_usdc of the Core vault (tier 0): the badge denominator (CONTRACTS section 8)."""
    for v in chain.vaults():
        if int(v["tier"]) == 0:
            return int(v["per_token_cap_usdc"])
    return 0


def build_router(svc: Callable[[], Any]) -> APIRouter:
    router = APIRouter()
    cache = _Cache()

    def chain() -> Any:
        c = svc().chain
        if getattr(c, "bond", None) is None:
            raise ApiFailure(501, f"cluster {getattr(c, 'cluster', '?')}: bonds are not readable")
        return c

    def cap() -> int:
        return cache.get("cap", CACHE_TTL_S, lambda: _core_cap(chain()))

    def proof(mint: str, owner: str) -> dict:
        rpc = svc().mainnet_rpc()
        return cache.get(("proof", mint, owner), PROOF_TTL_S, lambda: B.creator_proof(mint, owner, rpc))

    def view(b: dict, cover: int | None = None, with_proof: bool = False) -> dict:
        out = B.bond_summary(b, cap(), cover)
        out["pubkey_url"] = chain().explorer_address(b["pubkey"]) if b.get("pubkey") else None
        if with_proof:
            out["creator"] = proof(b["token_mint"], b["owner"])
        return out

    def supported() -> bool | None:
        """Whether the deployed program has the bond instructions (False until the devnet upgrade lands)."""
        return cache.get("supported", SUPPORT_TTL_S, lambda: B.program_supports_bonds(svc().chain))

    def read_error(e: Exception) -> ApiFailure:
        return ApiFailure(502, f"cluster read failed: {str(e)[:200]}")

    # ------------------------------------------------------------------ page
    @router.get("/bonds", response_class=HTMLResponse)
    def bonds_page(request: Request, mint: str | None = None):
        from .pages import TEMPLATES, _base_ctx
        s = svc()
        ctx = _base_ctx(s, "bonds")
        ctx.update(prefill_mint=mint or "", min_post_usdc=B.BOND_MIN_POST_USDC / 1e6,
                   cooldown_h=B.BOND_WITHDRAW_COOLDOWN_SECS // 3600, bonds_supported=supported())
        return TEMPLATES.TemplateResponse(request, "bonds.html", ctx)

    # ------------------------------------------------------------------ JSON
    @router.get("/web/api/bonds")
    def list_bonds(fresh: bool = False):
        c = chain()
        if fresh:
            cache.clear()
        try:
            rows = cache.get("all", CACHE_TTL_S, c.all_bonds)
            out = [view(b, with_proof=True) for b in rows]
        except ApiFailure:
            raise
        except Exception as e:  # noqa: BLE001
            raise read_error(e) from None
        out.sort(key=lambda r: (-r["amount"], r["token_mint"]))
        return {"cluster": c.cluster, "supported": supported(), "per_token_cap": cap(), "count": len(out), "bonds": out,
                "source": "program accounts (Bond, Vault)"}

    @router.get("/web/api/bonds/badges")
    def badges(mints: str = Query(""), policies: str = Query("")):
        c = chain()
        ms = [m for m in dict.fromkeys(x.strip() for x in mints.split(",")) if m][:MAX_BADGE_KEYS]
        ps = [p for p in dict.fromkeys(x.strip() for x in policies.split(",")) if p][:MAX_BADGE_KEYS]
        ms = [_pubkey(m) for m in ms]
        ps = [_pubkey(p) for p in ps]
        try:
            bonds = cache.get(("bm", tuple(ms)), CACHE_TTL_S, lambda: c.bonds_many(ms)) if ms else {}
            covers = cache.get(("bc", tuple(ps)), CACHE_TTL_S, lambda: c.bond_covers_many(ps)) if ps else {}
            k = cap() if bonds else 0
        except ApiFailure:
            raise
        except Exception as e:  # noqa: BLE001
            raise read_error(e) from None
        return {"mints": {m: {k2: v for k2, v in B.bond_summary(b, k).items()
                              if k2 in ("bonded_bps", "label", "free", "amount", "reserved", "paid_total", "owner")}
                          for m, b in bonds.items()},
                "policies": {p: B.cover_view(bc) for p, bc in covers.items()}}

    @router.get("/web/api/bonds/{mint}")
    def one_bond(mint: str, cover: int | None = Query(None, ge=1, le=10**15)):
        mint = _pubkey(mint)
        c = chain()
        try:
            b = c.bond(mint)
            out = view(b, cover, with_proof=True) if b else {"exists": False, "bonded_bps": 0, "label": None,
                                                              "token_mint": mint, "per_token_cap": cap()}
        except ApiFailure:
            raise
        except Exception as e:  # noqa: BLE001
            raise read_error(e) from None
        out["cluster"] = c.cluster
        out["supported"] = supported()
        out["min_post_usdc"] = B.BOND_MIN_POST_USDC
        out["cooldown_secs"] = B.BOND_WITHDRAW_COOLDOWN_SECS
        out["now"] = int(time.time())
        return out

    @router.post("/web/api/bonds/tx")
    def bond_tx(body: BondTxIn):
        c = chain()
        owner, mint = _pubkey(body.owner), _pubkey(body.mint)
        amount = int(body.amount_usdc)
        sup = supported()
        if sup is not True:
            raise ApiFailure(409, f"the Lifeline program deployed on {c.cluster} does not have the bond instructions yet "
                                  "(program upgrade pending)" if sup is False else
                                  f"could not check whether the program on {c.cluster} has the bond instructions")
        if amount <= 0 or amount > 10**15:
            raise ApiFailure(400, "amount_usdc must be a positive raw USDC amount (6 decimals)")
        try:
            if body.action == "post":
                if amount < B.BOND_MIN_POST_USDC:
                    raise ApiFailure(400, f"a bond post is at least {B.BOND_MIN_POST_USDC / 1e6:.0f} test USDC")
                b = c.bond(mint)
                if b and b["owner"] != owner and (b["amount"] or b["reserved"]):
                    raise ApiFailure(409, f"this token's bond is held by {b['owner']}; only that wallet can add to it")
                tx = c.post_bond_tx(owner, mint, amount)
            elif body.action == "withdraw":
                b = c.bond(mint)
                if not b:
                    raise ApiFailure(404, "this token has no bond")
                if b["owner"] != owner:
                    raise ApiFailure(403, "only the bond owner can withdraw")
                if amount > b["amount"] - b["reserved"]:
                    raise ApiFailure(409, "amount exceeds the bond capital not reserved by open policies")
                if time.time() < b["last_post_ts"] + B.BOND_WITHDRAW_COOLDOWN_SECS:
                    raise ApiFailure(409, "the withdrawal cooldown after the latest post has not passed")
                tx = c.withdraw_bond_tx(owner, mint, amount)
            else:
                raise ApiFailure(400, "action must be 'post' or 'withdraw'")
        except ApiFailure:
            raise
        except Exception as e:  # noqa: BLE001
            raise ApiFailure(502, f"could not build the transaction: {str(e)[:200]}") from None
        cache.clear()
        return {"transaction": tx, "action": body.action, "owner": owner, "mint": mint, "amount_usdc": amount}

    return router


def register_bonds(app: FastAPI, svc: Callable[[], Any]) -> None:
    app.include_router(build_router(svc))
