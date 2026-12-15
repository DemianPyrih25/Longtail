"""P2: the "Insure this bag" Blink, a Solana Action (actions spec 2.4, @solana/actions-spec 2.4.x).

Routes (all JSON, all with the Actions CORS headers, all answer OPTIONS):
  GET  /actions.json                          rules: /insure/** -> /api/actions/insure/**, /api/actions/** -> itself
  GET  /api/actions/insure?mint=<mint>        ActionGetResponse: a live preview price for the default cover, presets and
                                              a custom cover input (min/max from the model and the vault caps), or a
                                              disabled card naming the refusal code
  POST /api/actions/insure?mint=..&cover=..   body {account}: a fresh signed quote flagged BLINK_ORIGIN for that wallet
                                              and the unsigned buy transaction (ed25519 verify + buy_policy[_bonded]),
                                              fee payer = account. Errors: 4xx ActionError {message}
  POST /api/actions/insure/confirm?quote=..   chained callback {account, signature}: records the purchase, returns a
                                              `completed` action with the policy page URL
  GET  /insure/<mint>, /insure?mint=          people who open a share link land on /protect for that mint

The quote is made by Service.create_quote, the same path as the /protect page and POST /v1/quotes, so it is signed,
recorded on the public book and built into the same transaction. The only difference is flag bit1 BLINK_ORIGIN
(docs/CONTRACTS.md section 3.1), set here by wrapping the pricer; buy_policy accepts REPLAY | BLINK_ORIGIN and
buy_policy_bonded BLINK_ORIGIN | BONDED, so no program change is involved.

Honesty: every card states the cluster and test USDC; market-derived numbers carry "Data by CoinGecko API"; nothing
here signs or sends a transaction. LIFELINE_PUBLIC_URL sets the absolute base for the icon and the policy links
(default: the request's own base URL); the Blink is not registered anywhere and no public URL is claimed.

Abuse limits: in-memory token buckets (resolver_api.RateLimiter, client = resolver_api.client_key, so behind a tunnel
set LIFELINE_TRUST_PROXY=1). Per client: card reads and confirms, POSTs (each one prices and signs a quote), and card
unfurls that miss the preview cache (each one prices); plus one server-wide bucket for every pricing run. Over a limit
the answer is 429 ActionError {message} with Retry-After.
"""
from __future__ import annotations

import dataclasses
import os
import re
import time
import uuid
from decimal import Decimal, InvalidOperation
from typing import Any, Callable
from urllib.parse import quote as urlquote

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from .. import codes as C
from ..codec.messages import FLAG_BLINK_ORIGIN, QUOTE_TTL_S, WINDOW_SECS
from ..codec.pda import to_pubkey
from ..model import premium as P
from .service import ApiFailure

ACTION_VERSION = "2.4"
PREVIEW_BUYER = "11111111111111111111111111111111"     # read-only preview buyer, as /protect uses (system program)
ATTRIBUTION = "Data by CoinGecko API"
SOLANA_DEVNET = "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1"      # CAIP-2: first 32 chars of the genesis hash
ICON_PATH = "/static/img/cover-og.png"                          # our own 1200x630 PNG (spec: SVG, PNG or WebP)
DEFAULT_COVER_USDC = 50                                         # the cover the GET card prices (as /protect does)
PRESETS_USDC = (25, 50, 100, 250)                               # design P·10 chips; <= 250 also fits the demo cap
PREVIEW_TTL_S = 60                                              # one preview quote per mint per minute on the book
PRICE_TRIGGER_PCT = 20                                          # model/pricing.py PRICE_TRIGGER_BPS 2000
RESERVE_DROP_PCT = 90                                           # model/pricing.py LIQ_TRIGGER_BPS 1000 (10% left)
CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET,POST,PUT,OPTIONS",
    "Access-Control-Allow-Headers": ("Content-Type, Authorization, Content-Encoding, Accept-Encoding, "
                                     "X-Accept-Action-Version, X-Accept-Blockchain-Ids, X-Action-Version, "
                                     "X-Blockchain-Ids"),
    "Access-Control-Expose-Headers": "X-Action-Version, X-Blockchain-Ids",
}
# Program errors a buy can hit on the caps (docs/CONTRACTS.md section 3, Anchor order from 6000).
CAP_ERRORS = {"per_policy": "6008 CapPolicyMax", "per_token": "6009 CapToken", "daily": "6010 CapDaily",
              "utilization": "6011 CapUtilization"}
CAP_WORDS = {"model": "the model's per-policy maximum", "per_policy": "the vault's per-policy cap",
             "per_token": "the vault's open-cover cap for this token", "daily": "the vault's daily sales cap",
             "utilization": "the vault's free capital"}


class ActionFailure(Exception):
    def __init__(self, status: int, message: str, headers: dict | None = None):
        super().__init__(message)
        self.status, self.message, self.headers = status, message, headers or {}


def blink_limiter_from_env() -> Any:
    """Buckets (tokens per second, burst). Env overrides: LIFELINE_BLINK_{READ,POST,PRICE}_PER_MIN, ..._BURST and
    LIFELINE_BLINK_PRICE_ALL_PER_HOUR."""
    from .resolver_api import RateLimiter

    def env(name: str, default: float) -> float:
        try:
            return float(os.environ.get(name, "") or default)
        except ValueError:
            return default
    per_min = {"blink_read": (60, 30), "blink_post": (12, 6), "blink_price": (10, 10)}
    buckets = {b: (env(f"LIFELINE_{b.upper()}_PER_MIN", r) / 60.0, env(f"LIFELINE_{b.upper()}_BURST", n))
               for b, (r, n) in per_min.items()}
    buckets["blink_price_all"] = (env("LIFELINE_BLINK_PRICE_ALL_PER_HOUR", 240) / 3600.0, 30.0)
    return RateLimiter(buckets)


# ------------------------------------------------------------------------------------------------ helpers
def blockchain_id(chain: Any) -> str:
    """CAIP-2 id of the program cluster. The in-memory fake chain stands in for devnet."""
    name = getattr(chain, "cluster", "devnet")
    if name in ("devnet", "fake"):
        return SOLANA_DEVNET
    from .. import cluster
    return "solana:" + cluster.genesis_b58()[:32]


def action_headers(chain: Any) -> dict[str, str]:
    return {**CORS, "X-Action-Version": ACTION_VERSION, "X-Blockchain-Ids": blockchain_id(chain)}


def public_base(request: Request) -> str:
    """Absolute base for icon and links: LIFELINE_PUBLIC_URL (e.g. the tunnel the user sets up), else this request's."""
    env = os.environ.get("LIFELINE_PUBLIC_URL", "").strip().rstrip("/")
    return env or str(request.base_url).rstrip("/")


def cluster_label(chain: Any) -> str:
    name = getattr(chain, "cluster", "devnet")
    return "offline fake chain" if name == "fake" else name


def usdc(raw: int | None) -> str:
    return "—" if raw is None else f"{int(raw) / 1e6:,.2f}"


def pct(x: Any, dp: int = 3) -> str:
    try:
        return f"{float(x) * 100:.{dp}f}%"
    except (TypeError, ValueError):
        return "—"


def short(s: str, n: int = 6) -> str:
    return s if len(s) <= 2 * n + 1 else f"{s[:n]}…{s[-4:]}"


def _pubkey(value: Any, what: str) -> str:
    s = str(value or "").strip()
    if not s or not re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", s):
        raise ActionFailure(400, f"{what} must be a base58 Solana public key")
    try:
        to_pubkey(s)
    except Exception:  # noqa: BLE001
        raise ActionFailure(400, f"{what} must be a base58 Solana public key") from None
    return s


def _cover_raw(value: Any) -> int:
    try:
        d = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise ActionFailure(400, "cover must be a number of test USDC, e.g. 50") from None
    if not d.is_finite() or d <= 0:
        raise ActionFailure(400, "cover must be a positive number of test USDC")
    raw = d * 1_000_000
    if raw != raw.to_integral_value():
        raise ActionFailure(400, "cover has at most 6 decimals (USDC units)")
    return int(raw)


class _BlinkOrigin:
    """A view of the Service whose pricer marks every priced quote BLINK_ORIGIN (flags bit1). Everything else, the
    signing, the bond flag, the book record and the transaction, is Service.create_quote unchanged."""

    def __init__(self, svc: Any):
        self._svc = svc

    def __getattr__(self, name: str) -> Any:
        return getattr(self._svc, name)

    def price(self, *a: Any, **kw: Any) -> Any:
        p = self._svc.price(*a, **kw)
        if getattr(p, "ok", False):
            p = dataclasses.replace(p, flags=int(p.flags or 0) | FLAG_BLINK_ORIGIN)
        return p


def blink_quote(svc: Any, mint: str, buyer: str, cover_raw: int, *, now: int) -> dict:
    """Service.create_quote with the BLINK_ORIGIN flag (no other difference from POST /v1/quotes)."""
    return type(svc).create_quote(_BlinkOrigin(svc), mint, buyer, cover_raw, now=now)


def _bps_of(amount: int, bps: int) -> int:
    return int(amount) * int(bps) // 10_000


def cover_limits(svc: Any, tier: str | None, mint: str, now: int) -> dict:
    """Cover range a buyer of `mint` can get now, in raw USDC: min from the model, max = the smallest of the model
    maximum and the program's caps on the tier's vault (programs/lifeline buy_policy: per policy, per token open cover,
    daily sales, utilization). The program checks the same caps at purchase; this only keeps the input honest."""
    out = {"min": P.MIN_COVER_RAW, "max": P.MAX_COVER_RAW, "bound": "model", "vault_read": False}
    tnum = {"core": 0, "frontier": 1}.get(tier or "core", 0)
    try:
        v = next((x for x in svc.chain.vaults() if int(x["tier"]) == tnum), None)
    except Exception:  # noqa: BLE001
        v = None
    if not v:
        return out
    out["vault_read"] = True
    ta = int(v.get("total_assets") or 0)
    day_sold = int(v.get("day_sold") or 0) if int(v.get("day_index") or -1) == now // 86_400 else 0
    room = {"per_policy": int(v.get("per_policy_max_usdc") or 0),
            "daily": _bps_of(ta, v.get("daily_cap_bps_of_assets") or 0) - day_sold,
            "utilization": _bps_of(ta, v.get("max_utilization_bps") or 0) - int(v.get("locked") or 0)}
    fetch = getattr(svc.chain, "fetch", None)
    if callable(fetch) and v.get("per_token_cap_usdc") is not None:
        try:
            from ..codec.pda import exposure_pda
            exp = fetch("TokenExposure", exposure_pda(v["pubkey"], mint, svc.chain.pid)[0])
            room["per_token"] = int(v["per_token_cap_usdc"]) - int((exp or {}).get("open_cover") or 0)
        except Exception:  # noqa: BLE001
            pass
    elif v.get("per_token_cap_usdc") is not None:
        room["per_token"] = int(v["per_token_cap_usdc"])
    for k, r in room.items():
        if r < out["max"]:
            out["max"], out["bound"] = max(0, r), k
    out["max"] = out["max"] // 1_000_000 * 1_000_000          # whole test USDC for the input
    return out


def _cap_text(lim: dict) -> str:
    code = CAP_ERRORS.get(lim["bound"])
    return CAP_WORDS[lim["bound"]] + (f" (program error {code})" if code else "")


def _refusal_text(q: dict) -> tuple[str, str]:
    r = q.get("refusal") or {}
    code = r.get("code")
    name = r.get("name") or (C.BY_NUM[code].name if code in C.BY_NUM else "")
    head = f"{code} {name}".strip()
    text = r.get("text") or (C.BY_NUM[code].text if code in C.BY_NUM else "")
    if text.startswith(head + ":"):              # codes.describe() form "1001 Q_TOO_YOUNG: ..."
        text = text[len(head) + 1:].strip()
    return head, text or "no reason given"


def _title(symbol: str | None, mint: str, chain: Any) -> str:
    return f"Insure this bag — {symbol or short(mint)} ({cluster_label(chain)} · test USDC)"


# ------------------------------------------------------------------------------------------------ responses
def get_response(svc: Any, mint: str, base: str, *, now: int, preview: dict) -> dict:
    chain = svc.chain
    icon = base + ICON_PATH
    net = cluster_label(chain)
    if not preview.get("ok"):
        code, text = _refusal_text(preview)
        return {
            "type": "action", "icon": icon, "title": _title(None, mint, chain), "label": "Not coverable",
            "description": (f"Lifeline will not quote {short(mint)} right now: {text} (refusal {code}). A refusal is "
                            f"never a price: there is no premium and no transaction. Solana {net}, test USDC only, "
                            f"no real money. {ATTRIBUTION}."),
            "disabled": True,
            "error": {"message": f"Not quoted: refusal {code}. {text}"},
            "data_attribution": ATTRIBUTION,
            "lifeline": {"cluster": chain.cluster, "mint": mint, "quote_id": preview.get("quote_id"),
                         "refusal": preview.get("refusal")},
        }
    q = preview["quote"]
    lim = cover_limits(svc, q.get("tier"), mint, now)
    lo, hi = lim["min"] // 1_000_000, lim["max"] // 1_000_000
    stub = bool(preview.get("stub"))
    rate = q["premium_usdc"] / q["cover_usdc"] if q.get("cover_usdc") else None
    price_line = (f"Now {usdc(q['cover_usdc'])} test USDC of cover costs {usdc(q['premium_usdc'])} test USDC "
                  f"({rate:.2%} of cover)" if rate is not None else "")
    desc = (f"Pays the full cover in test USDC if, within 24 h of purchase, the clean hourly close falls to "
            f"{PRICE_TRIGGER_PCT}% of the reference price or lower, or the main pool's reserve drops "
            f"{RESERVE_DROP_PCT}% or more. Not paid when Fair Settle refuses the crash as manipulated (REFUSE "
            f"201-205), including when one seller makes more than 50% of the crash selling. {price_line}; P(event, 24 h) {pct(q.get('hazard'))}, model "
            f"{q.get('model_version')}{' (STUB PRICE, not the fitted model)' if stub else ''}. Each button asks for "
            f"a fresh ed25519-signed quote, valid {QUOTE_TTL_S} s. Settled by Fair Settle; anyone can re-run "
            f"`lifeline verify`. Solana {net}, test USDC only, no real money. {ATTRIBUTION}.")
    href = f"/api/actions/insure?mint={urlquote(mint)}"
    resp: dict[str, Any] = {
        "type": "action", "icon": icon, "title": _title(q.get("symbol"), mint, chain), "description": desc,
        "label": "Insure", "data_attribution": ATTRIBUTION,
        "lifeline": {"cluster": chain.cluster, "mint": mint, "symbol": q.get("symbol"), "tier": q.get("tier"),
                     "preview_quote_id": preview.get("quote_id"), "preview_cover_usdc": q.get("cover_usdc"),
                     "preview_premium_usdc": q.get("premium_usdc"), "hazard": q.get("hazard"),
                     "model_version": q.get("model_version"), "stub": stub, "window_secs": WINDOW_SECS,
                     "quote_ttl_s": QUOTE_TTL_S, "cover_min_usdc": lo, "cover_max_usdc": hi,
                     "cover_max_bound": lim["bound"]},
    }
    if hi < lo:
        resp.update(disabled=True, label="Vault full",
                    error={"message": f"No cover available right now: {_cap_text(lim)} leaves less than "
                                      f"{lo} test USDC."})
        return resp
    actions = [{"type": "transaction", "label": f"Cover {c} USDC", "href": f"{href}&cover={c}"}
               for c in PRESETS_USDC if lo <= c <= hi]
    actions.append({"type": "transaction", "label": "Insure", "href": href + "&cover={cover}",
                    "parameters": [{"type": "number", "name": "cover", "required": True, "min": lo, "max": hi,
                                    "label": f"Cover in test USDC ({lo}–{hi:,})"}]})
    resp["links"] = {"actions": actions}
    return resp


def _faucet_check(svc: Any, account: str, premium: int, base: str) -> None:
    """Point a wallet without test USDC or SOL to the faucets before it signs a transaction that would fail.
    Skipped when the chain has no RPC (the fake chain) or the read fails; the program checks again anyway."""
    rpc, usdc_mint = getattr(svc.chain, "rpc", None), getattr(svc.chain, "usdc_mint", None)
    if rpc is None or usdc_mint is None:
        return
    from ..codec.pda import ata
    try:
        sol = int(rpc.balance(account))
    except Exception:  # noqa: BLE001
        return
    try:
        res = rpc.call("getTokenAccountBalance", [str(ata(account, usdc_mint)), {"commitment": "confirmed"}])
        bal = int(((res or {}).get("value") or {}).get("amount") or 0)
    except Exception as e:  # noqa: BLE001
        if "could not find account" not in str(e) and "Invalid param" not in str(e):
            return
        bal = 0
    net = cluster_label(svc.chain)
    if bal < premium:
        raise ActionFailure(422, f"This wallet holds {usdc(bal)} test USDC on {net}; the premium is {usdc(premium)}. "
                                 f"Get 1,000 free test USDC at {base}/protect (faucet button) and try again.")
    if sol == 0:
        raise ActionFailure(422, f"This wallet has no {net} SOL for the network fee. Get some at "
                                 f"https://faucet.solana.com and try again.")


def post_response(svc: Any, mint: str, account: str, cover_raw: int, base: str, *, now: int) -> dict:
    if cover_raw < P.MIN_COVER_RAW:
        raise ActionFailure(422, f"Cover must be at least {usdc(P.MIN_COVER_RAW)} test USDC.")
    if cover_raw > P.MAX_COVER_RAW:
        raise ActionFailure(422, f"Cover above {usdc(P.MAX_COVER_RAW)} test USDC is over the model's per-policy "
                                 f"maximum.")
    q = blink_quote(svc, mint, account, cover_raw, now=now)
    if not q.get("ok"):
        code, text = _refusal_text(q)
        raise ActionFailure(422, f"Not quoted: refusal {code}. {text}")
    quote = q["quote"]
    lim = cover_limits(svc, quote.get("tier"), mint, now)
    if lim["vault_read"] and cover_raw > lim["max"]:
        raise ActionFailure(422, f"Cover of {usdc(cover_raw)} test USDC is above {_cap_text(lim)}: at most "
                                 f"{usdc(lim['max'])} right now.")
    if not q.get("transaction"):
        raise ActionFailure(503, f"The quote is signed but the transaction could not be built: "
                                 f"{q.get('transaction_error') or 'unknown error'}")
    _faucet_check(svc, account, int(quote["premium_usdc"]), base)
    hours = int(quote.get("window_secs") or WINDOW_SECS) // 3600
    stub = " · STUB PRICE, not the fitted model" if q.get("stub") else ""
    bonded = " · creator bond pays first" if (quote.get("bond") or {}).get("for_cover", {}).get("from_bond") else ""
    msg = (f"{usdc(quote['cover_usdc'])} test USDC cover on {quote.get('symbol') or short(mint)} for {hours}h at "
           f"{usdc(quote['premium_usdc'])} test USDC premium · {cluster_label(svc.chain)} · live quote, not a REPLAY · "
           f"quote valid {QUOTE_TTL_S} s{bonded}{stub} · {ATTRIBUTION}")
    return {"type": "transaction", "transaction": q["transaction"], "message": msg,
            "links": {"next": {"type": "post", "href": f"/api/actions/insure/confirm?quote={q['quote_id']}"}},
            "data_attribution": ATTRIBUTION,
            "lifeline": {"quote_id": q["quote_id"], "policy_pda": q.get("policy_pda"), "flags": quote.get("flags"),
                         "cover_usdc": quote["cover_usdc"], "premium_usdc": quote["premium_usdc"],
                         "expires_at": quote.get("expires_at"), "policy_url": f"{base}/policy/{q.get('policy_pda')}"}}


def confirm_response(svc: Any, quote_id: str, account: str, signature: str | None, base: str, *, now: int) -> dict:
    try:
        uuid.UUID(quote_id)
    except (ValueError, TypeError):
        raise ActionFailure(400, "quote must be a quote id") from None
    row = svc.db.one("SELECT quote_id, buyer, mint, symbol, cover_usdc, premium_usdc, flags FROM quotes "
                     "WHERE quote_id=?", [quote_id])
    if not row or not (int(row.get("flags") or 0) & FLAG_BLINK_ORIGIN):
        raise ActionFailure(404, "unknown Blink quote")
    if row["buyer"] != account:
        raise ActionFailure(400, "account is not the buyer of this quote")
    from ..codec.pda import policy_pda
    pda = str(policy_pda(uuid.UUID(quote_id).bytes, svc.pid)[0])
    url = f"{base}/policy/{pda}"
    icon = base + ICON_PATH
    sym = row.get("symbol") or short(row["mint"])
    net = cluster_label(svc.chain)
    try:
        if not signature:
            raise ApiFailure(400, "no signature")
        svc.confirm_policy(quote_id, signature, now=now)
    except ApiFailure as e:
        return {"type": "completed", "icon": icon, "title": f"Sent — {sym} ({net} · test USDC)", "label": "Sent",
                "description": (f"The purchase could not be checked yet ({e.message}). If the transaction landed, the "
                                f"policy appears at {url} within a few minutes: the settler looks up every Policy "
                                f"account after its quote expires.")}
    return {"type": "completed", "icon": icon, "title": f"Covered — {sym} ({net} · test USDC)", "label": "Covered",
            "description": (f"{usdc(row['cover_usdc'])} test USDC of cover for 24 h, premium "
                            f"{usdc(row['premium_usdc'])}. Track the policy, its verdict and the verify command at "
                            f"{url}")}


# ------------------------------------------------------------------------------------------------ router
def build_router(svc: Callable[[], Any], *, limiter: Any = None) -> APIRouter:
    router = APIRouter()
    previews: dict[str, tuple[float, dict]] = {}
    lim: dict[str, Any] = {}

    def get_limiter() -> Any:
        # read on first use, not at import: the app builds its routers before the lifespan loads .env
        if "l" not in lim:
            lim["l"] = limiter or blink_limiter_from_env()
        return lim["l"]

    def limit(request: Request, *buckets: str) -> None:
        from .resolver_api import client_key
        who = client_key(request)
        lm = get_limiter()
        for b in buckets:
            if b not in lm.buckets:
                continue
            wait = lm.take(b, "*" if b.endswith("_all") else who)
            if wait:
                secs = max(1, int(wait + 0.999))
                what = ("Lifeline is pricing too many tokens right now" if b.endswith("_all")
                        else "Too many requests from this address")
                raise ActionFailure(429, f"{what}; try again in {secs} s.", {"Retry-After": str(secs)})

    def out(body: Any, status: int = 200, headers: dict | None = None) -> JSONResponse:
        return JSONResponse(body, status_code=status, headers={**action_headers(svc().chain), **(headers or {})})

    def fail(e: Exception) -> JSONResponse:
        if isinstance(e, ActionFailure):
            return out({"message": e.message}, e.status, e.headers)
        if isinstance(e, ApiFailure):
            return out({"message": e.message}, e.status if 400 <= e.status < 600 else 500)
        return out({"message": f"Lifeline could not answer: {type(e).__name__}"}, 500)

    def preview(mint: str, now: int) -> dict:
        hit = previews.get(mint)
        if hit and time.time() - hit[0] < PREVIEW_TTL_S:
            return hit[1]
        q = blink_quote(svc(), mint, PREVIEW_BUYER, DEFAULT_COVER_USDC * 1_000_000, now=now)
        if len(previews) > 512:
            previews.clear()
        previews[mint] = (time.time(), q)
        return q

    async def body_json(request: Request) -> dict:
        try:
            b = await request.json()
        except Exception:  # noqa: BLE001
            raise ActionFailure(400, "body must be JSON: {\"account\": \"<base58 public key>\"}") from None
        if not isinstance(b, dict):
            raise ActionFailure(400, "body must be a JSON object")
        return b

    @router.get("/actions.json")
    def actions_json():
        return out({"rules": [{"pathPattern": "/insure/**", "apiPath": "/api/actions/insure/**"},
                              {"pathPattern": "/insure", "apiPath": "/api/actions/insure"},
                              {"pathPattern": "/api/actions/**", "apiPath": "/api/actions/**"}]})

    @router.options("/actions.json")
    @router.options("/api/actions/{rest:path}")
    def options(rest: str = ""):
        return Response(status_code=204, headers=action_headers(svc().chain))

    async def do_get(request: Request, mint: str | None):
        try:
            limit(request, "blink_read")
            m = _pubkey(mint, "mint")
            now = int(time.time())
            hit = previews.get(m)
            if not (hit and time.time() - hit[0] < PREVIEW_TTL_S):
                limit(request, "blink_price", "blink_price_all")      # a cache miss prices the token
            pv = await run_in_threadpool(preview, m, now)
            return out(await run_in_threadpool(get_response, svc(), m, public_base(request), now=now, preview=pv))
        except Exception as e:  # noqa: BLE001
            return fail(e)

    async def do_post(request: Request, mint: str | None, cover: str | None):
        try:
            limit(request, "blink_post")
            m = _pubkey(mint, "mint")
            body = await body_json(request)
            account = _pubkey(body.get("account"), "account")
            data = body.get("data") if isinstance(body.get("data"), dict) else {}
            c = cover if cover not in (None, "", "{cover}") else data.get("cover")
            if c in (None, ""):
                raise ActionFailure(400, "cover is required (test USDC), e.g. ?cover=50")
            raw = _cover_raw(c)
            limit(request, "blink_price_all")                       # every POST prices and signs a fresh quote
            return out(await run_in_threadpool(post_response, svc(), m, account, raw, public_base(request),
                                               now=int(time.time())))
        except Exception as e:  # noqa: BLE001
            return fail(e)

    @router.post("/api/actions/insure/confirm")
    async def confirm(request: Request, quote: str | None = None):
        try:
            limit(request, "blink_read")
            body = await body_json(request)
            account = _pubkey(body.get("account"), "account")
            sig = body.get("signature")
            return out(await run_in_threadpool(confirm_response, svc(), str(quote or ""), account,
                                               str(sig) if sig else None, public_base(request), now=int(time.time())))
        except Exception as e:  # noqa: BLE001
            return fail(e)

    @router.get("/api/actions/insure")
    async def get_insure(request: Request, mint: str | None = None):
        return await do_get(request, mint)

    @router.get("/api/actions/insure/{mint}")
    async def get_insure_path(request: Request, mint: str):
        return await do_get(request, mint)

    @router.post("/api/actions/insure")
    async def post_insure(request: Request, mint: str | None = None, cover: str | None = None):
        return await do_post(request, mint, cover)

    @router.post("/api/actions/insure/{mint}")
    async def post_insure_path(request: Request, mint: str, cover: str | None = None):
        return await do_post(request, mint, cover)

    # A person who opens a share link gets the Protect page for that token (Blink clients read actions.json instead).
    @router.get("/insure")
    def insure_page(mint: str | None = None):
        return RedirectResponse("/protect" + (f"?mint={urlquote(mint)}" if mint else ""), status_code=307)

    @router.get("/insure/{mint}")
    def insure_page_path(mint: str):
        return RedirectResponse(f"/protect?mint={urlquote(mint)}", status_code=307)

    return router
