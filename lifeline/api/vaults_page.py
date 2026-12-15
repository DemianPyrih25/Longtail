"""P1 underwriter vault UI: GET /vaults and its JSON helpers under /web/api/vaults/.

Every number comes from the program cluster (Vault, Config, Position, TokenExposure and Policy accounts, the Clock
sysvar) or from our own book DB (which quotes we signed, their symbols and model hazards). Nothing here is
estimated: caps, share math and withdraw limits are re-implemented with the exact integer arithmetic of
`programs/lifeline/src` (math.rs, instructions/vault.rs, instructions/policy.rs), and tests/test_vaults_page.py
checks the constants against the Rust source.

Deposit and withdraw work like the buy on /protect: the backend builds the real unsigned instruction
(lifeline.chain.ix.deposit / withdraw, docs/CONTRACTS.md section 4), simulates it against the cluster so a program
error is shown before the wallet signs, the wallet signs in the page, and POST /web/api/send-tx relays it.

Register from app.py:  from .vaults_page import build_router as build_vaults_router
                        app.include_router(build_vaults_router(svc))
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import struct
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import base58
from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from .service import ApiFailure

HERE = Path(__file__).parent
ROOT = HERE.parent.parent

# ---- program constants (programs/lifeline/src/constants.rs; tests assert they match the Rust source)
WITHDRAW_COOLDOWN_SECS = 86_400
VIRTUAL_SHARES = 1_000_000
VIRTUAL_ASSETS = 1
BPS_DENOM = 10_000
SECS_PER_DAY = 86_400
FLAG_REPLAY = 1
TIERS = {"core": 0, "frontier": 1}
TIER_NAMES = {0: "core", 1: "frontier"}
CLOCK_SYSVAR = "SysvarC1ock11111111111111111111111111111111"
POLICY_STATUS = {0: "ACTIVE", 1: "PAYOUT", 2: "NO_EVENT", 3: "REFUSE", 4: "CLAIMED", 5: "EXPIRED"}
MAX_POLICY_SCAN = 500          # newest signed non-house quotes whose Policy PDA is read onchain
STATE_TTL_S = 10               # page state cache (one RPC round per tier per 10 s)

# ---------------------------------------------------------------------------------------------- program errors
_FALLBACK_ERRORS = [  # programs/lifeline/src/error.rs order (used only if the tracked IDL cannot be read)
    "Paused", "Unauthorized", "BadEd25519Ix", "SignerMismatch", "MessageMismatch", "QuoteExpired", "QuoteTtlTooLong",
    "BadWindow", "CapPolicyMax", "CapToken", "CapDaily", "CapUtilization", "InsufficientFreeCapital",
    "PolicyNotActive", "BadVerdict", "BadCode", "TooEarly", "NotPayout", "MathOverflow", "ZeroAmount", "WrongMint",
    "WrongVault", "BadParam", "InsufficientShares", "WrongTreasury"]

# What an underwriter should do about the errors deposit / withdraw can raise (plain words, no numbers).
ERROR_HINTS = {
    6000: "The program is paused by the admin. Deposits are blocked while paused; withdrawals still work.",
    6001: "The token account or position does not belong to the connected wallet.",
    6012: "Only free capital (total assets minus capital locked under open policies) can leave the vault. "
          "Withdraw less, or wait until open policies are settled.",
    6016: "Any deposit starts a 24-hour cooldown for the whole position. Withdraw after it ends.",
    6018: "The amount is too large for the vault's integer math.",
    6019: "The amount is zero after rounding: enter a larger amount.",
    6020: "The USDC account is not the configured test-USDC mint.",
    6021: "The vault's token account does not match this vault.",
    6023: "The position holds fewer shares than this withdrawal burns.",
}


def _load_errors() -> dict[int, dict]:
    out = {6000 + i: {"code": 6000 + i, "name": n, "msg": n} for i, n in enumerate(_FALLBACK_ERRORS)}
    try:
        idl = json.loads((ROOT / "programs" / "lifeline" / "idl" / "lifeline.json").read_text(encoding="utf-8"))
        for e in idl.get("errors") or []:
            out[int(e["code"])] = {"code": int(e["code"]), "name": e["name"], "msg": e.get("msg") or e["name"]}
    except (OSError, ValueError, KeyError):
        pass
    for c, h in ERROR_HINTS.items():
        if c in out:
            out[c]["hint"] = h
    return out


PROGRAM_ERRORS = _load_errors()

_CUSTOM_RE = re.compile(r'"Custom"\s*:\s*(\d+)')
_HEX_RE = re.compile(r"custom program error: 0x([0-9a-fA-F]+)")


def parse_program_error(x: Any) -> int | None:
    """Anchor error code from a simulation/transaction error (dict or text), or None."""
    s = x if isinstance(x, str) else json.dumps(x, default=str)
    m = _CUSTOM_RE.search(s)
    if m:
        return int(m.group(1))
    m = _HEX_RE.search(s)
    return int(m.group(1), 16) if m else None


def program_error(code: int) -> dict:
    return PROGRAM_ERRORS.get(code) or {"code": code, "name": f"error {code}", "msg": f"Program error {code}"}


def fail_program(code: int, status: int = 409, detail: str | None = None) -> ApiFailure:
    e = program_error(code)
    msg = f"{e['code']} {e['name']}: {detail or e['msg']}"
    return ApiFailure(status, msg, program_error=e)


# ---------------------------------------------------------------------------------------------- exact math
def shares_for_deposit(amount: int, total_assets: int, total_shares: int) -> int:
    """math.rs: shares = amount * (total_shares + 1e6) / (total_assets + 1), rounded down."""
    return amount * (total_shares + VIRTUAL_SHARES) // (total_assets + VIRTUAL_ASSETS)


def assets_for_shares(shares: int, total_assets: int, total_shares: int) -> int:
    """math.rs: amount = shares * (total_assets + 1) / (total_shares + 1e6), rounded down."""
    return shares * (total_assets + VIRTUAL_ASSETS) // (total_shares + VIRTUAL_SHARES)


def bps_of(amount: int, bps: int) -> int:
    return amount * bps // BPS_DENOM


def share_price_micro(total_assets: int, total_shares: int) -> int:
    """USDC per 10^12 shares, times 10^6 (the first deposit mints 10^12 shares per USDC, so it starts at 1.000000)."""
    return (total_assets + VIRTUAL_ASSETS) * 10**12 // (total_shares + VIRTUAL_SHARES)


def max_withdrawable_shares(pos_shares: int, total_assets: int, total_shares: int, locked: int) -> int:
    """Largest share count the program accepts now: shares <= position and assets_for_shares(shares) <= free."""
    free = max(0, total_assets - locked)
    if assets_for_shares(pos_shares, total_assets, total_shares) <= free:
        return pos_shares
    num, den = total_shares + VIRTUAL_SHARES, total_assets + VIRTUAL_ASSETS
    # largest s with floor(s * den / num) <= free  <=>  s < (free + 1) * num / den
    s = min(pos_shares, -(-(free + 1) * num // den) - 1)
    while s > 0 and assets_for_shares(s, total_assets, total_shares) > free:
        s -= 1
    return s


def shares_for_amount(amount: int, pos_shares: int, total_assets: int, total_shares: int, locked: int) -> int:
    """Shares to burn to receive `amount`: the smallest count that pays at least `amount`, unless that would breach
    the position or free capital, in which case the largest count that pays at most `amount`."""
    num, den = total_shares + VIRTUAL_SHARES, total_assets + VIRTUAL_ASSETS
    up = -(-amount * num // den)
    free = max(0, total_assets - locked)
    if up <= pos_shares and assets_for_shares(up, total_assets, total_shares) <= free:
        return up
    return min(pos_shares, amount * num // den)


def caps(v: dict, now: int, exposures: list[dict], open_policies: list[dict]) -> dict:
    """The four buy_policy caps (instructions/policy.rs), measured exactly as the program does."""
    ta = int(v["total_assets"])
    day = now // SECS_PER_DAY
    sold = int(v["day_sold"]) if int(v["day_index"]) == day else 0
    daily_cap = bps_of(ta, int(v["daily_cap_bps_of_assets"]))
    util_cap = bps_of(ta, int(v["max_utilization_bps"]))
    locked = int(v["locked"])
    top_pol = max(open_policies, key=lambda p: int(p["cover"]), default=None)
    top_exp = max(exposures, key=lambda e: int(e["open_cover"]), default=None)

    def row(key, title, rule, used, cap, detail, perr, qcode, mint=None):
        return {"key": key, "title": title, "rule": rule, "used": used, "cap": cap, "detail": detail, "mint": mint,
                "pct": (used / cap * 100) if cap else (100.0 if used else 0.0),
                "program_error": perr, "program_error_name": program_error(perr)["name"], "quote_code": qcode}

    rows = [
        row("policy", "Per policy", "cover ≤ per_policy_max_usdc", int(top_pol["cover"]) if top_pol else 0,
            int(v["per_policy_max_usdc"]), "largest open policy" if top_pol else "no open policy", 6008, 4002),
        row("token", "Per token", "open cover on one mint ≤ per_token_cap_usdc",
            int(top_exp["open_cover"]) if top_exp else 0, int(v["per_token_cap_usdc"]),
            "largest open cover on one mint" if top_exp and int(top_exp["open_cover"]) else "no open cover",
            6009, 4006, top_exp["token_mint"] if top_exp and int(top_exp["open_cover"]) else None),
        row("day", "Per day", f"cover sold today ≤ {int(v['daily_cap_bps_of_assets']) / 100:g}% of total assets", sold,
            daily_cap, f"UTC day {day}" + ("" if sold else " · nothing sold yet"), 6010, 4008),
        row("utilization", "Utilization", f"locked ≤ {int(v['max_utilization_bps']) / 100:g}% of total assets", locked,
            util_cap, "capital locked by open cover", 6011, 4009),
    ]
    largest = max(0, min(int(v["per_policy_max_usdc"]), int(v["per_token_cap_usdc"]), daily_cap - sold,
                         util_cap - locked))
    return {"rows": rows, "day": day, "sold_today": sold, "daily_cap": daily_cap, "util_cap": util_cap,
            "room_to_lock": max(0, util_cap - locked), "largest_new_policy": largest}


def policy_pnl(policies: list[dict], fee_bps: int, bond_paid: dict[str, int] | None = None) -> dict:
    """Vault P&L from its onchain Policy accounts: net premiums kept, covers paid (PAYOUT/CLAIMED) and premiums refunded
    by `expire` after a settler failure (Expired with a zero evidence_commit). LIVE and REPLAY are kept apart.
    `bond_paid` ({policy pubkey: amount}) is what P1 creator bonds paid into the vault on those PAYOUTs (BondCover
    accounts with status Paid); it reduces the vault's loss on that policy."""
    z = "0" * 64
    bond_paid = bond_paid or {}
    out = {k: {"premiums_net": 0, "premiums_open_net": 0, "payouts": 0, "refunds": 0, "fees": 0, "policies": 0,
               "open": 0, "payout_count": 0, "refund_count": 0, "bond_recovered": 0} for k in ("live", "replay")}
    for p in policies:
        b = out["replay" if int(p["flags"]) & FLAG_REPLAY else "live"]
        net = int(p.get("premium_net") or 0)
        b["policies"] += 1
        b["fees"] += int(p["premium"]) - net
        st = int(p["status"])
        if st == 5 and (p.get("evidence_commit") or z) == z:
            b["refunds"] += net
            b["refund_count"] += 1
            continue
        b["premiums_net"] += net
        if st == 0:
            b["open"] += 1
            b["premiums_open_net"] += net
        if st in (1, 4):
            b["payouts"] += int(p["cover"])
            b["payout_count"] += 1
            b["bond_recovered"] += int(bond_paid.get(str(p.get("pubkey")), 0))
    for b in out.values():
        b["net"] = b["premiums_net"] - b["payouts"] + b["bond_recovered"]
    out["total"] = {"net": out["live"]["net"] + out["replay"]["net"],
                    "premiums_net": out["live"]["premiums_net"] + out["replay"]["premiums_net"],
                    "payouts": out["live"]["payouts"] + out["replay"]["payouts"],
                    "bond_recovered": out["live"]["bond_recovered"] + out["replay"]["bond_recovered"]}
    out["fee_bps"] = fee_bps
    return out


def _bond_paid(chain: Any, paid_policies: list[dict]) -> dict[str, int]:
    """{policy: amount} that P1 creator bonds paid into the vault (BondCover status 1). Empty when the chain has no
    bond reader or no bonded policy was paid; a read failure also gives {} (the P&L then shows the full cover lost)."""
    read = getattr(chain, "bond_covers_many", None)
    keys = [str(p["pubkey"]) for p in paid_policies if p.get("pubkey")]
    if read is None or not keys:
        return {}
    try:
        return {k: int(bc["amount"]) for k, bc in (read(keys) or {}).items() if int(bc.get("status", -1)) == 1}
    except Exception:  # noqa: BLE001
        return {}


# ---------------------------------------------------------------------------------------------- chain reads
def _disc(kind: str, name: str) -> bytes:
    return hashlib.sha256(f"{kind}:{name}".encode()).digest()[:8]


class Reader:
    """Account reads through the chain client's JSON-RPC (`chain.rpc.call`), decoded with lifeline.chain.accounts."""

    def __init__(self, chain: Any):
        self.chain = chain
        self.rpc = chain.rpc
        self.pid = chain.pid

    def _acc(self, pk: Any) -> bytes | None:
        res = self.rpc.call("getAccountInfo", [str(pk), {"encoding": "base64", "commitment": "confirmed"}])
        v = (res or {}).get("value")
        return base64.b64decode(v["data"][0]) if v else None

    def _multi(self, pks: list[str]) -> list[bytes | None]:
        out: list[bytes | None] = []
        for i in range(0, len(pks), 100):
            res = self.rpc.call("getMultipleAccounts", [pks[i:i + 100], {"encoding": "base64",
                                                                         "commitment": "confirmed"}])
            out += [base64.b64decode(v["data"][0]) if v else None for v in (res or {}).get("value") or []]
        return out

    def decode(self, name: str, data: bytes | None) -> dict | None:
        from ..chain import accounts as A
        if not data:
            return None
        try:
            return A.decode(name, data)
        except ValueError:
            return None

    def now(self) -> int:
        """Clock sysvar unix_timestamp: the time the program compares against (it can lag the wall clock)."""
        data = self._acc(CLOCK_SYSVAR)
        if not data or len(data) < 40:
            raise RuntimeError("Clock sysvar not readable")
        return struct.unpack_from("<q", data, 32)[0]

    def config(self) -> dict | None:
        from ..codec.pda import config_pda
        return self.decode("Config", self._acc(config_pda(self.pid)[0]))

    def vault(self, tier: int) -> dict | None:
        from ..codec.pda import vault_pda
        key = vault_pda(tier, self.pid)[0]
        v = self.decode("Vault", self._acc(key))
        if v:
            v.update(pubkey=str(key), name=TIER_NAMES.get(tier, str(tier)))
        return v

    def exposures(self, vault_key: str, mints: list[str]) -> list[dict]:
        """TokenExposure accounts of a vault: getProgramAccounts (all of them); falls back to the PDAs of the mints
        our book knows when the RPC refuses getProgramAccounts."""
        out: list[dict] = []
        try:
            res = self.rpc.call("getProgramAccounts", [str(self.pid), {
                "encoding": "base64", "commitment": "confirmed",
                "filters": [{"memcmp": {"offset": 0, "bytes": base58.b58encode(_disc("account", "TokenExposure")).decode()}},
                            {"memcmp": {"offset": 16, "bytes": vault_key}}]}])
            for a in res or []:
                e = self.decode("TokenExposure", base64.b64decode(a["account"]["data"][0]))
                if e and e["vault"] == vault_key:
                    e["pubkey"] = a["pubkey"]
                    out.append(e)
            return out
        except Exception:  # noqa: BLE001
            from ..codec.pda import exposure_pda
            keys = [str(exposure_pda(vault_key, m, self.pid)[0]) for m in mints]
            for k, d in zip(keys, self._multi(keys)):
                e = self.decode("TokenExposure", d)
                if e and e["vault"] == vault_key:
                    e["pubkey"] = k
                    out.append(e)
            return out

    def policies(self, quote_ids: list[str]) -> list[dict]:
        from ..codec.pda import policy_pda
        keys = [str(policy_pda(uuid.UUID(q).bytes, self.pid)[0]) for q in quote_ids]
        out = []
        for q, k, d in zip(quote_ids, keys, self._multi(keys)):
            p = self.decode("Policy", d)
            if p:
                p.update(pubkey=k, quote_uuid=q)
                out.append(p)
        return out

    def position(self, vault_key: str, owner: str) -> tuple[str, dict | None]:
        from ..codec.pda import position_pda
        key = str(position_pda(vault_key, owner, self.pid)[0])
        return key, self.decode("Position", self._acc(key))

    def usdc_balance(self, owner: str) -> int | None:
        from ..codec.pda import ata
        usdc = getattr(self.chain, "usdc_mint", None)
        if usdc is None:
            return None
        acc = ata(owner, usdc)
        data = self._acc(acc)
        if not data or len(data) < 72:
            return 0
        return struct.unpack_from("<Q", data, 64)[0]

    def sol_balance(self, owner: str) -> int:
        return int(self.rpc.call("getBalance", [owner, {"commitment": "confirmed"}])["value"])

    def position_history(self, position_key: str, owner: str, limit: int = 60) -> dict:
        """Deposited / Withdrawn events of one position, parsed from the program's logs ("Program data:")."""
        sigs = self.rpc.call("getSignaturesForAddress", [position_key, {"limit": limit, "commitment": "confirmed"}]) or []
        dep, wd = _disc("event", "Deposited"), _disc("event", "Withdrawn")
        h = {"deposited": 0, "withdrawn": 0, "shares_in": 0, "shares_out": 0, "txs": [], "truncated": len(sigs) >= limit}
        for s in sigs:
            if s.get("err"):
                continue
            tx = self.rpc.call("getTransaction", [s["signature"], {"encoding": "json", "commitment": "confirmed",
                                                                   "maxSupportedTransactionVersion": 0}])
            if not tx:
                h["truncated"] = True
                continue
            for line in (tx.get("meta") or {}).get("logMessages") or []:
                if not line.startswith("Program data: "):
                    continue
                try:
                    raw = base64.b64decode(line[len("Program data: "):])
                except ValueError:
                    continue
                if raw[:8] not in (dep, wd) or len(raw) < 88:
                    continue
                ev_owner = base58.b58encode(raw[40:72]).decode()
                amount, shares = struct.unpack_from("<QQ", raw, 72)
                if ev_owner != owner:
                    continue
                kind = "deposit" if raw[:8] == dep else "withdraw"
                if kind == "deposit":
                    h["deposited"] += amount
                    h["shares_in"] += shares
                else:
                    h["withdrawn"] += amount
                    h["shares_out"] += shares
                h["txs"].append({"kind": kind, "signature": s["signature"], "amount": amount, "shares": shares,
                                 "block_time": s.get("blockTime") or tx.get("blockTime")})
        return h

    def blockhash(self):
        from solders.hash import Hash
        res = self.rpc.call("getLatestBlockhash", [{"commitment": "confirmed"}])
        return Hash.from_string(res["value"]["blockhash"])

    def simulate(self, tx_b64: str) -> dict:
        res = self.rpc.call("simulateTransaction", [tx_b64, {"encoding": "base64", "sigVerify": False,
                                                             "replaceRecentBlockhash": True,
                                                             "commitment": "confirmed"}], retries=1)
        return (res or {}).get("value") or {}


# ---------------------------------------------------------------------------------------------- state
def _book_quotes(db: Any) -> list[dict]:
    """Signed non-house quotes (the only ones a wallet can buy), newest first."""
    try:
        return db.all("""SELECT quote_id, mint, symbol, flags, tier, hazard, created_at FROM quotes
                         WHERE house=0 AND signature_hex IS NOT NULL ORDER BY created_at DESC LIMIT ?""",
                      [MAX_POLICY_SCAN])
    except Exception:  # noqa: BLE001
        return []


def _calibration() -> dict | None:
    for p in (ROOT / "data" / "calibration.json", ROOT / "models" / "calibration.json"):
        try:
            cal = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        try:
            from .pages import poisson_interval
            lo, hi = poisson_interval(float(cal["pred_events"]))
            book = cal.get("book") or {}
            p5, _p50, p95 = (book.get("loss_ratio_p5_p50_p95") or [None, None, None])[:3]
            return {"pred_events": float(cal["pred_events"]), "events": int(cal["events"]), "lo": lo, "hi": hi,
                    "loss_ratio": book.get("loss_ratio"), "p5": p5, "p95": p95, "source": p.relative_to(ROOT).as_posix()}
        except (KeyError, TypeError, ValueError):
            continue
    return None


def _model_version() -> str | None:
    for p in (ROOT / "data" / "model.json", ROOT / "models" / "model.json"):
        try:
            return str(json.loads(p.read_text(encoding="utf-8")).get("model_version") or "") or None
        except (OSError, ValueError):
            continue
    return None


def _vault_summary(v: dict) -> dict:
    ta, ts, locked = int(v["total_assets"]), int(v["total_shares"]), int(v["locked"])
    return {"tier": int(v["tier"]), "name": v["name"], "pubkey": v["pubkey"], "usdc_vault": v["usdc_vault"],
            "total_assets": ta, "total_shares": ts, "locked": locked, "free": max(0, ta - locked),
            "pending_payouts": int(v["pending_payouts"]), "share_price_micro": share_price_micro(ta, ts),
            "utilization_pct": (locked / ta * 100) if ta else 0.0,
            "max_utilization_bps": int(v["max_utilization_bps"]), "per_token_cap_usdc": int(v["per_token_cap_usdc"]),
            "per_policy_max_usdc": int(v["per_policy_max_usdc"]),
            "daily_cap_bps_of_assets": int(v["daily_cap_bps_of_assets"]), "day_index": int(v["day_index"]),
            "day_sold": int(v["day_sold"])}


def vault_state(s: Any, tier: int) -> dict:
    """Everything the page shows about one vault (plus the other tiers' summary cards)."""
    chain = s.chain
    base = {"available": False, "cluster": getattr(chain, "cluster", "?"), "tier": tier,
            "tier_name": TIER_NAMES.get(tier, str(tier)), "read_at": int(time.time()),
            "usdc_mint": str(getattr(chain, "usdc_mint", None) or "") or None, "calibration": _calibration(),
            "model_version": _model_version(), "cooldown_secs": WITHDRAW_COOLDOWN_SECS, "actions": False}
    if getattr(chain, "rpc", None) is None:
        try:
            vs = chain.vaults()
        except Exception:  # noqa: BLE001
            vs = []
        base["error"] = (f"cluster {base['cluster']}: no RPC to read the program accounts from, so the vault page "
                         "cannot show live state or build deposit and withdraw transactions here")
        base["vaults"] = [{"name": TIER_NAMES.get(int(v.get("tier", 0)), "?"), "tier": int(v.get("tier", 0)),
                           "total_assets": int(v.get("total_assets", 0))} for v in vs]
        return base
    r = Reader(chain)
    try:
        now = r.now()
        cfg = r.config()
        vaults = [v for v in (r.vault(t) for t in sorted(TIER_NAMES)) if v]
    except Exception as e:  # noqa: BLE001
        base["error"] = f"{base['cluster']} RPC failed: {str(e)[:200]}"
        return base
    if not vaults:
        base["error"] = f"no Lifeline vault account found on {base['cluster']} (program not deployed or not set up)"
        return base
    sel = next((v for v in vaults if int(v["tier"]) == tier), None)
    if sel is None:
        base["error"] = f"the {base['tier_name']} vault does not exist on {base['cluster']}"
        base["vaults"] = [_vault_summary(v) for v in vaults]
        return base
    quotes = _book_quotes(s.db)
    qmeta = {q["quote_id"]: q for q in quotes}
    try:
        pols = [p for p in r.policies([q["quote_id"] for q in quotes]) if p["vault"] == sel["pubkey"]]
    except Exception as e:  # noqa: BLE001
        base["error"] = f"{base['cluster']} RPC failed reading policies: {str(e)[:200]}"
        return base
    mints = sorted({p["token_mint"] for p in pols})
    try:
        exps = r.exposures(sel["pubkey"], mints)
    except Exception:  # noqa: BLE001
        exps = []
    open_pols = [p for p in pols if int(p["status"]) == 0]
    cp = caps(sel, now, exps, open_pols)

    # exposure per token: onchain open cover + what the policies on that mint did
    last_hazard: dict[str, dict] = {}
    for q in quotes:   # newest first
        if q["mint"] not in last_hazard and q.get("hazard"):
            last_hazard[q["mint"]] = {"hazard": q["hazard"], "at": q["created_at"], "symbol": q.get("symbol")}
    rows: dict[str, dict] = {}
    for e in exps:
        rows[e["token_mint"]] = {"mint": e["token_mint"], "open_cover": int(e["open_cover"]), "exposure": e["pubkey"]}
    for p in pols:
        rw = rows.setdefault(p["token_mint"], {"mint": p["token_mint"], "open_cover": 0, "exposure": None})
        st = POLICY_STATUS.get(int(p["status"]), str(p["status"]))
        if st == "EXPIRED" and (p.get("evidence_commit") or "0" * 64) != "0" * 64:
            st = {0: "NO_EVENT"}.get(int(p["verdict_code"]), "REFUSE") + " → EXPIRED"
        rw.setdefault("statuses", {})
        rw["statuses"][st] = rw["statuses"].get(st, 0) + 1
        kinds = rw.setdefault("kinds", set())
        kinds.add("REPLAY" if int(p["flags"]) & FLAG_REPLAY else "LIVE")
        rw["open"] = rw.get("open", 0) + (1 if int(p["status"]) == 0 else 0)
        sym = (qmeta.get(p["quote_uuid"]) or {}).get("symbol")
        if sym:
            rw["symbol"] = sym
    exposure = []
    for rw in rows.values():
        kinds = sorted(rw.pop("kinds", set()))
        lh = last_hazard.get(rw["mint"]) or {}
        exposure.append({**rw, "kinds": kinds, "open": rw.get("open", 0), "statuses": rw.get("statuses", {}),
                         "symbol": rw.get("symbol") or lh.get("symbol"), "last_hazard": lh.get("hazard"),
                         "pct_of_token_cap": (rw["open_cover"] / int(sel["per_token_cap_usdc"]) * 100)
                         if int(sel["per_token_cap_usdc"]) else 0.0})
    exposure.sort(key=lambda x: (-x["open_cover"], -x["open"], x["mint"]))

    fee_bps = int((cfg or {}).get("protocol_fee_bps") or 0)
    bond_paid = _bond_paid(s.chain, [p for p in pols if int(p["status"]) in (1, 4)])
    base.update(
        available=True, now=now, now_source="Clock sysvar", wall_now=int(time.time()), actions=True,
        config={"paused": bool((cfg or {}).get("paused")), "protocol_fee_bps": fee_bps,
                "expire_grace_secs": int((cfg or {}).get("expire_grace_secs") or 0)} if cfg else None,
        vaults=[_vault_summary(v) for v in vaults], vault=_vault_summary(sel), caps=cp, exposure=exposure,
        pnl=policy_pnl(pols, fee_bps, bond_paid), policies_read=len(pols), quotes_scanned=len(quotes),
        open_policies=len(open_pols),
        program_id=str(s.pid), errors={str(k): v for k, v in PROGRAM_ERRORS.items()},
    )
    return base


def position_state(s: Any, tier: int, owner: str, *, history: bool = True) -> dict:
    r = Reader(s.chain)
    v = r.vault(tier)
    if not v:
        raise ApiFailure(404, f"the {TIER_NAMES.get(tier, tier)} vault does not exist on {s.chain.cluster}")
    now = r.now()
    key, pos = r.position(v["pubkey"], owner)
    ta, ts, locked = int(v["total_assets"]), int(v["total_shares"]), int(v["locked"])
    out: dict[str, Any] = {"owner": owner, "tier": tier, "vault": v["pubkey"], "position": key, "exists": bool(pos),
                           "now": now, "usdc_raw": r.usdc_balance(owner), "sol_lamports": r.sol_balance(owner),
                           "free": max(0, ta - locked), "share_price_micro": share_price_micro(ta, ts)}
    if not pos or int(pos["shares"]) == 0:
        out.update(shares=int(pos["shares"]) if pos else 0, value=0, withdrawable_amount=0, withdrawable_shares=0,
                   last_deposit_ts=int(pos["last_deposit_ts"]) if pos else None, unlock_at=None, cooldown_left=0,
                   blocked_by=None)
    else:
        shares = int(pos["shares"])
        value = assets_for_shares(shares, ta, ts)
        unlock = int(pos["last_deposit_ts"]) + WITHDRAW_COOLDOWN_SECS
        wshares = max_withdrawable_shares(shares, ta, ts, locked)
        blocked = None
        if now < unlock:
            blocked = "cooldown"
        elif wshares < shares:
            blocked = "locked_capital" if wshares == 0 else "partly_locked"
        out.update(shares=shares, value=value, last_deposit_ts=int(pos["last_deposit_ts"]), unlock_at=unlock,
                   cooldown_left=max(0, unlock - now),
                   withdrawable_shares=wshares if now >= unlock else 0,
                   withdrawable_amount=assets_for_shares(wshares, ta, ts) if now >= unlock else 0,
                   free_withdrawable_after_cooldown=assets_for_shares(wshares, ta, ts), blocked_by=blocked,
                   share_of_vault_pct=(shares / ts * 100) if ts else 0.0)
    if history and pos:
        try:
            h = r.position_history(key, owner)
            net_shares = h["shares_in"] - h["shares_out"]
            h["complete"] = (not h["truncated"]) and net_shares == int(pos["shares"])
            if h["complete"]:
                h["pnl"] = out["value"] + h["withdrawn"] - h["deposited"]
            out["history"] = h
        except Exception as e:  # noqa: BLE001
            out["history"] = {"error": f"history unavailable: {str(e)[:160]}", "complete": False}
    return out


# ---------------------------------------------------------------------------------------------- transactions
def _owner_pubkey(owner: str) -> str:
    from ..codec.pda import to_pubkey
    try:
        return str(to_pubkey(owner))
    except Exception:  # noqa: BLE001
        raise ApiFailure(400, "not a base58 public key") from None


def _simulate_or_fail(r: Reader, tx_b64: str, cluster_name: str) -> dict:
    sim = r.simulate(tx_b64)
    err = sim.get("err")
    if not err:
        return {"ok": True, "units": sim.get("unitsConsumed")}
    logs = sim.get("logs") or []
    code = parse_program_error(err) or parse_program_error("\n".join(logs))
    if code is not None and code >= 6000:
        raise ApiFailure(409, f"{program_error(code)['code']} {program_error(code)['name']}: "
                              f"{program_error(code)['msg']} (simulated before signing)",
                         program_error=program_error(code), logs=logs[-12:])
    text = json.dumps(err)
    if "AccountNotFound" in text or "InsufficientFundsForFee" in text:
        raise ApiFailure(409, f"this wallet has no SOL on {cluster_name} to pay the network fee "
                              "(faucet.solana.com, choose the cluster)", simulation_error=err)
    if "InsufficientFundsForRent" in text or "insufficient lamports" in "\n".join(logs):
        raise ApiFailure(409, f"this wallet needs a little more SOL on {cluster_name}: the first deposit creates its "
                              "Position account, which holds rent", simulation_error=err)
    if code is not None:   # SPL Token errors are small custom codes, e.g. 1 = insufficient funds
        spl = {1: "insufficient test-USDC balance", 3: "token account mint mismatch", 4: "token account owner mismatch"}
        raise ApiFailure(409, f"token program error {code}: {spl.get(code, 'see logs')} (simulated before signing)",
                         simulation_error=err, logs=logs[-12:])
    raise ApiFailure(409, f"the transaction fails in simulation: {text[:200]}", simulation_error=err, logs=logs[-12:])


def build_deposit(s: Any, tier: int, owner: str, amount: int) -> dict:
    from ..chain import ix as IX
    from ..chain.client import unsigned_tx_b64
    from ..codec.pda import position_pda
    r = Reader(s.chain)
    if amount <= 0:
        raise fail_program(6019, 400)
    cfg = r.config()
    if cfg and cfg.get("paused"):
        raise fail_program(6000)
    v = r.vault(tier)
    if not v:
        raise ApiFailure(404, f"the {TIER_NAMES.get(tier, tier)} vault does not exist on {s.chain.cluster}")
    ta, ts = int(v["total_assets"]), int(v["total_shares"])
    shares = shares_for_deposit(amount, ta, ts)
    if shares <= 0:
        raise fail_program(6019, 400)
    bal = r.usdc_balance(owner) or 0
    if bal < amount:
        raise ApiFailure(409, f"this wallet holds {bal / 1e6:,.2f} test USDC on {s.chain.cluster}; the deposit needs "
                              f"{amount / 1e6:,.2f}. The faucet on /protect mints 1,000 per wallet per 24 h.",
                         balance=bal)
    usdc = s.chain.usdc_mint
    ixs = [IX.deposit(owner, usdc, tier, amount, s.pid)]
    tx = unsigned_tx_b64(ixs, owner, r.blockhash())
    sim = _simulate_or_fail(r, tx, s.chain.cluster)
    now = r.now()
    return {"transaction": tx, "kind": "deposit", "tier": tier, "vault": v["pubkey"], "owner": owner, "amount": amount,
            "shares": shares, "share_price_micro": share_price_micro(ta, ts),
            "position": str(position_pda(v["pubkey"], owner, s.pid)[0]),
            "unlock_at_if_now": now + WITHDRAW_COOLDOWN_SECS, "simulation": sim,
            "note": "shares are computed from the vault state at build time; the program recomputes them at execution"}


def build_withdraw(s: Any, tier: int, owner: str, *, amount: int | None = None, shares: int | None = None,
                   max_: bool = False) -> dict:
    from ..chain import ix as IX
    from ..chain import spl
    from ..chain.client import unsigned_tx_b64
    r = Reader(s.chain)
    v = r.vault(tier)
    if not v:
        raise ApiFailure(404, f"the {TIER_NAMES.get(tier, tier)} vault does not exist on {s.chain.cluster}")
    key, pos = r.position(v["pubkey"], owner)
    if not pos or int(pos["shares"]) == 0:
        raise ApiFailure(404, f"this wallet has no shares in the {v['name']} vault on {s.chain.cluster}")
    ta, ts, locked = int(v["total_assets"]), int(v["total_shares"]), int(v["locked"])
    pos_shares = int(pos["shares"])
    now = r.now()
    unlock = int(pos["last_deposit_ts"]) + WITHDRAW_COOLDOWN_SECS
    if now < unlock:
        left = unlock - now
        raise ApiFailure(409, f"6016 TooEarly: the 24 h cooldown after this position's last deposit ends at "
                              f"{time.strftime('%d %b %H:%M UTC', time.gmtime(unlock))} (program clock), in "
                              f"{left // 3600} h {left % 3600 // 60} min",
                         program_error=program_error(6016), unlock_at=unlock, now=now)
    if max_:
        burn = max_withdrawable_shares(pos_shares, ta, ts, locked)
        if burn == 0:
            raise fail_program(6012, detail="all of the vault's assets are locked under open policies right now")
    elif shares is not None:
        burn = int(shares)
    elif amount is not None:
        if amount <= 0:
            raise fail_program(6019, 400)
        burn = shares_for_amount(amount, pos_shares, ta, ts, locked)
    else:
        raise ApiFailure(400, "give amount_usdc, shares or max")
    if burn <= 0:
        raise fail_program(6019, 400)
    if burn > pos_shares:
        raise fail_program(6023)
    out_amount = assets_for_shares(burn, ta, ts)
    if out_amount <= 0:
        raise fail_program(6019, 400)
    free = max(0, ta - locked)
    if out_amount > free:
        raise fail_program(6012, detail=f"this withdrawal pays {out_amount / 1e6:,.2f} but only {free / 1e6:,.2f} "
                                        f"is free (total assets {ta / 1e6:,.2f} minus locked {locked / 1e6:,.2f})")
    usdc = s.chain.usdc_mint
    ixs = [spl.create_ata_idempotent(owner, owner, usdc), IX.withdraw(owner, usdc, tier, burn, s.pid)]
    tx = unsigned_tx_b64(ixs, owner, r.blockhash())
    sim = _simulate_or_fail(r, tx, s.chain.cluster)
    return {"transaction": tx, "kind": "withdraw", "tier": tier, "vault": v["pubkey"], "owner": owner, "position": key,
            "shares": burn, "amount": out_amount, "position_shares": pos_shares,
            "share_price_micro": share_price_micro(ta, ts), "simulation": sim,
            "note": "the amount is computed from the vault state at build time; the program recomputes it at execution"}


# ---------------------------------------------------------------------------------------------- router
class DepositIn(BaseModel):
    owner: str
    tier: str = "core"
    amount_usdc: int = Field(description="raw test-USDC units (6 decimals)")


class WithdrawIn(BaseModel):
    owner: str
    tier: str = "core"
    amount_usdc: int | None = Field(default=None, description="raw units to receive (shares rounded to match)")
    shares: int | None = None
    max: bool = False


def _tier(t: str | int | None) -> int:
    if t is None or t == "":
        return 0
    if isinstance(t, int) or str(t).isdigit():
        if int(t) in TIER_NAMES:
            return int(t)
    elif str(t).lower() in TIERS:
        return TIERS[str(t).lower()]
    raise ApiFailure(400, "tier must be core or frontier")


def _json_fail(e: ApiFailure) -> JSONResponse:
    return JSONResponse({"error": e.message, **e.extra}, status_code=e.status)


def _usdc(raw: Any, dp: int = 2) -> str:
    return "—" if raw is None else f"{int(raw) / 1e6:,.{dp}f}"


def _usdc_signed(raw: Any, dp: int = 2) -> str:
    if raw is None:
        return "—"
    v = int(raw)
    return ("+" if v > 0 else "−" if v < 0 else "") + f"{abs(v) / 1e6:,.{dp}f}"


def _sharep(micro: Any) -> str:
    return "—" if micro is None else f"{int(micro) / 1e6:.6f}"


def register_filters(env: Any) -> None:
    env.filters.update(usdc=_usdc, usdc_signed=_usdc_signed, sharep=_sharep)


def build_router(svc: Callable[[], Any]) -> APIRouter:
    from .pages import TEMPLATES
    register_filters(TEMPLATES.env)
    router = APIRouter()
    cache: dict[int, tuple[float, dict]] = {}

    def state(tier: int, fresh: bool = False) -> dict:
        hit = cache.get(tier)
        if hit and not fresh and time.time() - hit[0] < STATE_TTL_S:
            return hit[1]
        st = vault_state(svc(), tier)
        cache[tier] = (time.time(), st)
        return st

    def need_rpc(s: Any) -> None:
        if getattr(s.chain, "rpc", None) is None:
            raise ApiFailure(501, f"cluster {getattr(s.chain, 'cluster', '?')}: no RPC, so no vault transactions here")

    @router.get("/vaults", response_class=HTMLResponse)
    def vaults_page(request: Request, tier: str = "core", fresh: int = 0):
        from .pages import TEMPLATES, _base_ctx
        s = svc()
        try:
            t = _tier(tier)
        except ApiFailure:
            t = 0
        ctx = _base_ctx(s, "vaults")
        ctx.update(st=state(t, bool(fresh)), tier=t, tier_name=TIER_NAMES[t])
        return TEMPLATES.TemplateResponse(request, "vaults.html", ctx)

    @router.get("/web/api/vaults/state")
    def vaults_state_json(tier: str = "core", fresh: int = 0):
        try:
            return state(_tier(tier), bool(fresh))
        except ApiFailure as e:
            return _json_fail(e)

    @router.get("/web/api/vaults/position")
    def vaults_position(owner: str = Query(...), tier: str = "core", history: int = 1):
        s = svc()
        try:
            need_rpc(s)
            return position_state(s, _tier(tier), _owner_pubkey(owner), history=bool(history))
        except ApiFailure as e:
            return _json_fail(e)
        except Exception as e:  # noqa: BLE001
            return _json_fail(ApiFailure(502, f"{s.chain.cluster} RPC failed: {str(e)[:200]}"))

    @router.post("/web/api/vaults/deposit-tx")
    def vaults_deposit_tx(body: DepositIn):
        s = svc()
        try:
            need_rpc(s)
            return build_deposit(s, _tier(body.tier), _owner_pubkey(body.owner), int(body.amount_usdc))
        except ApiFailure as e:
            return _json_fail(e)
        except Exception as e:  # noqa: BLE001
            return _json_fail(ApiFailure(502, f"{s.chain.cluster} RPC failed: {str(e)[:200]}"))

    @router.post("/web/api/vaults/withdraw-tx")
    def vaults_withdraw_tx(body: WithdrawIn):
        s = svc()
        try:
            need_rpc(s)
            return build_withdraw(s, _tier(body.tier), _owner_pubkey(body.owner), amount=body.amount_usdc,
                                  shares=body.shares, max_=body.max)
        except ApiFailure as e:
            return _json_fail(e)
        except Exception as e:  # noqa: BLE001
            return _json_fail(ApiFailure(502, f"{s.chain.cluster} RPC failed: {str(e)[:200]}"))

    return router
