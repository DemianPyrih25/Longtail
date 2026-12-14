"""quote(mint, buyer, cover_usdc, *, now) -> Quote | Refusal   (docs/CONTRACTS.md section 7).

Pipeline (each step can refuse with a CONTRACTS section 5 code):
  1. cover caps           4011 below MIN_COVER, 4002 above the per-policy max
  2. token info           1003 not long-tail (mint allowlist + symbol heuristic), 1004 mint/freeze authority
  3. pool set             1008 no pool with >= $1k reserve; top <= 3 pools by reserve, weights in ppm
  4. hourly OHLCV         age = now - earliest pool creation (1001 < 7 d); activity = median of the three
                          trailing 24 h volume blocks summed over the pool set (1002 < $1k);
                          reference price = liquidity-weighted clean close of the last closed hour
  5. hazard model         cell (age x activity) posterior mean and 95% upper bound (data/model.json)
  6. live signals         concentration, creator selling, holder selling, anomalous share, reserve drain
                          (3001 / 3003 / 3005 / 3006 hard thresholds, multipliers >= 1 otherwise)
  7. premium              lifeline/model/premium.py (2001 upper bound too high, 2002 premium rate too high)
  8. holdings cap         4001 when the buyer's mainnet holdings are worth less than the cover
                          (holdings_mode="demo" allows a demo cover up to DEMO_COVER_MAX for wallets with none)
  9. vault caps (optional vault_state) 4006 / 4008 / 4009 pre-checks of the onchain caps

The quote carries a TermsDoc (reference price, pool set with weights and reserves at purchase, trigger
terms, model version, 32-byte salt) and its terms_commit, plus template-based plain-English factors.
No number in a quote comes from an LLM.
"""
from __future__ import annotations

import os
import secrets
import statistics
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

from .. import codes as C
from ..codec.canonical import dec, terms_commit as make_terms_commit
from ..data.cohort import is_long_tail
from ..data.events import AGE_LABELS, VOL_LABELS, age_bucket, vol_bucket
from ..signals import live as S
from . import premium as P
from .hazard import HazardModel

ROOT = Path(__file__).resolve().parents[2]
MODEL_PATH = ROOT / "data" / "model.json"
QUOTE_TTL_S = 90
WINDOW_SECS = 86_400
MIN_POOL_RESERVE_USD = 1_000.0
MAX_POOLS = 3
MIN_AGE_D = 7.0
MIN_ACTIVITY_USD = 1_000.0
DEMO_COVER_MAX_RAW = 250 * P.USDC
PRICE_TRIGGER_BPS = 2_000          # pays if LW clean close <= 20% of the reference
LIQ_TRIGGER_BPS = 1_000            # pays if quote reserves <= 10% of the reserves at purchase
CACHE_TTL_S = 60
HOUR = 3600
QUOTE_MINTS = {"So11111111111111111111111111111111111111112", "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
               "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"}   # SOL, USDC, USDT


# ---------------------------------------------------------------------------------------------
# result types
# ---------------------------------------------------------------------------------------------
@dataclass
class Factor:
    key: str
    label: str
    value: str
    effect: str            # e.g. "x1.25", "+0.42%", "base"
    text: str


@dataclass
class Refusal:
    code: int
    name: str
    text: str
    facts: dict[str, Any] = field(default_factory=dict)
    token_mint: str | None = None
    buyer: str | None = None
    cover_usdc: int | None = None
    at: int | None = None
    ok: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Quote:
    quote_id: bytes                    # 16 bytes, UUIDv7
    buyer: str
    token_mint: str
    tier: str                          # "core" (vault tier 0)
    cover_usdc: int                    # raw, 6 decimals
    premium_usdc: int                  # raw, includes the protocol fee
    fee_usdc: int
    issued_at: int
    expires_at: int
    terms: dict[str, Any]              # TermsDoc (canonical-JSON-safe: ints and strings only)
    terms_commit: bytes                # 32 bytes
    model_version: str
    hazard_mean: float
    hazard_upper: float
    signal_multiplier: float
    cell: str
    factors: list[Factor]
    signals: list[dict[str, Any]]
    explanation: str
    window_secs: int = WINDOW_SECS
    flags: int = 0
    ok: bool = True

    @property
    def quote_id_hex(self) -> str:
        return self.quote_id.hex()

    @property
    def vault(self):
        """Vault PDA of the tier (needs the program id); raises AttributeError when it is unknown."""
        try:
            from ..codec.pda import TIERS, vault_pda
            return vault_pda(TIERS[self.tier])[0]
        except Exception as e:  # program not deployed yet
            raise AttributeError(f"vault unknown: {e}") from None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["quote_id"] = self.quote_id.hex()
        d["terms_commit"] = self.terms_commit.hex()
        return d


def refuse(code: int, facts: dict[str, Any] | None = None, text: str | None = None, **kw: Any) -> Refusal:
    c = C.code(code)
    return Refusal(code=c.num, name=c.name, text=text or c.text, facts=facts or {}, **kw)


# ---------------------------------------------------------------------------------------------
# dependencies (lazy singletons, overridable in tests)
# ---------------------------------------------------------------------------------------------
class _TTLCache:
    def __init__(self, ttl: float):
        self.ttl = ttl
        self._d: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> Any:
        with self._lock:
            v = self._d.get(key)
            if v and time.time() - v[0] < self.ttl:
                return v[1]
            return None

    def put(self, key: str, value: Any) -> None:
        with self._lock:
            self._d[key] = (time.time(), value)


@dataclass
class Deps:
    cg: Any = None           # CoinGeckoClient-like: .get(path, params, cache=False)
    rpc: Any = None          # SolanaRpc-like: .call(method, params), .get_multiple_accounts(keys)
    sampler: Any = None      # ReserveSampler-like
    model: HazardModel | None = None


_DEPS = Deps()
_CACHE = _TTLCache(CACHE_TTL_S)


def set_deps(**kw: Any) -> None:
    for k, v in kw.items():
        setattr(_DEPS, k, v)


def get_model() -> HazardModel:
    if _DEPS.model is None:
        _DEPS.model = HazardModel.load(os.environ.get("LIFELINE_MODEL_PATH") or MODEL_PATH)
    return _DEPS.model


def _cg():
    if _DEPS.cg is None:
        from ..cg.client import CoinGeckoClient
        c = CoinGeckoClient(use_cache=False, write_cache=False)
        c.set_rate_limit(int(os.environ.get("LIFELINE_CG_RATE", "120")), safety=1.0)
        _DEPS.cg = c
    return _DEPS.cg


def _rpc():
    if _DEPS.rpc is None:
        try:
            from ..rpc.client import RpcClient      # shared mainnet client (throttled), if present
            _DEPS.rpc = RpcClient(cluster="mainnet")
        except Exception:
            from ..rpc.reserves import SolanaRpc
            _DEPS.rpc = SolanaRpc()
    return _DEPS.rpc


def _sampler():
    if _DEPS.sampler is None:
        from ..rpc.reserves import ReserveSampler
        _DEPS.sampler = ReserveSampler()
    return _DEPS.sampler


def cg_get(path: str, params: dict[str, Any] | None = None) -> dict:
    key = path + "?" + repr(sorted((params or {}).items()))
    hit = _CACHE.get(key)
    if hit is not None:
        return hit
    resp = _cg().get(path, params or {}, cache=False)
    _CACHE.put(key, resp)
    return resp


# ---------------------------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------------------------
def _f(x: Any) -> float | None:
    try:
        return float(x) if x is not None else None
    except (TypeError, ValueError):
        return None


def _ts(s: Any) -> float | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _rel(item: dict, key: str) -> str | None:
    d = ((item.get("relationships") or {}).get(key) or {}).get("data") or {}
    rid = d.get("id") if isinstance(d, dict) else None
    return rid.split("_", 1)[1] if rid and "_" in rid else rid


def pool_set_from(resp: dict, mint: str) -> list[dict[str, Any]]:
    """Token pools with >= $1k reserve, largest first, at most MAX_POOLS, with ppm weights by reserve."""
    out = []
    for it in resp.get("data") or []:
        a = it.get("attributes") or {}
        res = _f(a.get("reserve_in_usd")) or 0.0
        base, quote = _rel(it, "base_token"), _rel(it, "quote_token")
        if mint not in (base, quote):
            continue
        if (quote if base == mint else base) not in QUOTE_MINTS:
            continue                                     # priced against another long-tail token: not a main pool
        out.append({"pool": a.get("address"), "dex": _rel(it, "dex"), "side": "base" if base == mint else "quote",
                    "other_mint": quote if base == mint else base, "reserve_usd": res,
                    "created_ts": _ts(a.get("pool_created_at")),
                    "price_usd": _f(a.get("base_token_price_usd") if base == mint else a.get("quote_token_price_usd"))})
    created = [p["created_ts"] for p in out if p["created_ts"]]
    first_created = min(created) if created else None
    main = sorted((p for p in out if p["reserve_usd"] >= MIN_POOL_RESERVE_USD), key=lambda p: -p["reserve_usd"])
    main = reweight(main[:MAX_POOLS])
    for p in main:
        p["first_created_ts"] = first_created
    return main


def reweight(pools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Liquidity weights in ppm by reserve USD, summing exactly to 1,000,000 (remainder to the largest)."""
    tot = sum(p["reserve_usd"] for p in pools)
    for p in pools:
        p["weight_ppm"] = int(round(1_000_000 * p["reserve_usd"] / tot)) if tot > 0 else 0
    if pools:
        pools[0]["weight_ppm"] += 1_000_000 - sum(p["weight_ppm"] for p in pools)
    return pools


def hourly_series(resp: dict, last_open: int, hours: int = 96) -> tuple[np.ndarray, np.ndarray]:
    """(clean close, volume) on the grid of hours opening at last_open - (hours-1)*3600 .. last_open."""
    from probe.drawdown import _ffill, remove_single_print_reversals
    from probe.shape import clean_candles, data_attributes
    rows = clean_candles(data_attributes(resp).get("ohlcv_list"))
    g0 = last_open - (hours - 1) * HOUR
    close = np.full(hours, np.nan)
    vol = np.zeros(hours)
    for r in rows:
        k = (int(r[0]) - g0) // HOUR
        if 0 <= k < hours and (int(r[0]) - g0) % HOUR == 0:
            close[k], vol[k] = r[4], max(r[5], 0.0)
    real = ~np.isnan(close)
    clean = _ffill(np.where(real, remove_single_print_reversals(close, real), np.nan))
    return clean, vol


def activity_usd(vol: np.ndarray) -> float:
    """Median of the three trailing 24 h volume blocks (vol ends with the last closed hour)."""
    v = np.asarray(vol)[-72:]
    if len(v) < 72:
        v = np.concatenate([np.zeros(72 - len(v)), v])
    return float(statistics.median([v[48:].sum(), v[24:48].sum(), v[:24].sum()]))


def model_cell(model: HazardModel, age_d: float, act: float) -> Any:
    return model.cell(age_bucket(age_d), vol_bucket(act))


def _holdings(buyer: str, mint: str) -> int | None:
    """Raw token balance of `buyer` on mainnet (Token + Token-2022), or None when unreadable."""
    try:
        res = _rpc().call("getTokenAccountsByOwner", [buyer, {"mint": mint}, {"encoding": "jsonParsed"}])
        tot = 0
        for acc in (res or {}).get("value") or []:
            info = (((acc.get("account") or {}).get("data") or {}).get("parsed") or {}).get("info") or {}
            tot += int((info.get("tokenAmount") or {}).get("amount") or 0)
        return tot
    except Exception:
        return None


# ---------------------------------------------------------------------------------------------
# main entry
# ---------------------------------------------------------------------------------------------
def quote(mint: str, buyer: str, cover_usdc: int, *, now: int, holdings_mode: str = "demo",
          vault_state: dict[str, int] | None = None, tier: str = "core", with_signals: bool = True
          ) -> Quote | Refusal:
    """Price a 24 h cover of `cover_usdc` raw USDC on token `mint` for wallet `buyer` at unix time `now`."""
    now = int(now)
    ctx = {"token_mint": mint, "buyer": buyer, "cover_usdc": int(cover_usdc), "at": now}

    def R(code: int, facts: dict[str, Any] | None = None, text: str | None = None) -> Refusal:
        return refuse(code, facts, text, **ctx)

    cover = int(cover_usdc)
    if cover < P.MIN_COVER_RAW:
        return R(4011, {"min_cover_usdc": P.MIN_COVER_RAW // P.USDC})
    if cover > P.MAX_COVER_RAW:
        return R(4002, {"max_cover_usdc": P.MAX_COVER_RAW // P.USDC})
    model = get_model()

    # --- 2. token info
    try:
        info = (cg_get(f"/onchain/networks/solana/tokens/{mint}/info").get("data") or {}).get("attributes") or {}
    except Exception as e:
        return R(5002, {"source": "token_info", "error": type(e).__name__})
    symbol = info.get("symbol") or ""
    if not is_long_tail(mint, symbol):
        return R(1003, {"symbol": symbol})
    if str(info.get("mint_authority", "")).lower() == "yes" or str(info.get("freeze_authority", "")).lower() == "yes":
        return R(1004, {"mint_authority": info.get("mint_authority"), "freeze_authority": info.get("freeze_authority")})

    # --- 3. pool set
    try:
        pools = pool_set_from(cg_get(f"/onchain/networks/solana/tokens/{mint}/pools", {"page": 1}), mint)
    except Exception as e:
        return R(5002, {"source": "token_pools", "error": type(e).__name__})
    if not pools:
        return R(1008, {"min_reserve_usd": MIN_POOL_RESERVE_USD})
    first_created = pools[0]["first_created_ts"]
    age_d = (now - first_created) / 86400 if first_created else 0.0
    if age_d < MIN_AGE_D:
        return R(1001, {"age_days": round(age_d, 2)})

    # --- 4. hourly OHLCV: activity + reference price
    last_open = now // HOUR * HOUR - HOUR            # the last CLOSED hour opened here
    vol_tot = np.zeros(96)
    ref_num = ref_den = 0.0
    for p in pools:
        try:
            resp = cg_get(f"/onchain/networks/solana/pools/{p['pool']}/ohlcv/hour",
                          {"aggregate": 1, "limit": 96, "currency": "usd", "token": p["side"],
                           "before_timestamp": last_open + HOUR - 1})
        except Exception:
            p["ref_close"] = None
            continue
        clean, vol = hourly_series(resp, last_open)
        vol_tot += vol
        px = clean[-1] if len(clean) and np.isfinite(clean[-1]) else None
        p["ref_close"] = float(px) if px else None
        if px and p["weight_ppm"] > 0:
            ref_num += p["weight_ppm"] * px
            ref_den += p["weight_ppm"]
    if ref_den <= 0:
        return R(5002, {"source": "pool_ohlcv"})
    p_ref = ref_num / ref_den
    pools = reweight([p for p in pools if p.get("ref_close")])
    act = activity_usd(vol_tot)
    if act < MIN_ACTIVITY_USD:
        return R(1002, {"activity_usd": round(act, 2)})

    # --- 5. hazard
    cell = model_cell(model, age_d, act)

    # --- 6. signals (RPC reserves first: they also go into the terms)
    sigs: list[S.Signal] = []
    reserves_terms: dict[str, dict[str, Any]] = {}
    try:
        from ..rpc.reserves import drain, read_reserves
        rs = read_reserves(_rpc(), [p["pool"] for p in pools], token_mint=mint)
        cur, base = {}, {}
        sampler = _sampler()
        for p in pools:
            r = rs.get(p["pool"])
            if r is None or not r.ok:
                continue
            qm, qa = r.other_side(mint)
            qv = r.vault1 if qm == r.mint1 else r.vault0
            reserves_terms[p["pool"]] = {"quote_mint": qm, "quote_reserve_raw": int(qa or 0), "quote_vault": qv,
                                         "token_reserve_raw": int(r.side_amount(mint) or 0), "kind": r.kind}
            cur[p["pool"]] = int(qa or 0)
            pk = sampler.peak(p["pool"], now - 86_400, now - 60)
            if pk:
                base[p["pool"]] = max(pk, int(qa or 0))
        sampler.record(mint, rs, now)
        d = drain(cur, base, {p["pool"]: p["weight_ppm"] for p in pools})
        sigs.append(S.reserve_drain_signal(d, {"pools_read": len(cur), "pools_with_baseline": len(base)}))
        creators = {info.get("developer_address")} | {r.coin_creator for r in rs.values() if r.coin_creator} \
            | {r.creator for r in rs.values() if r.kind == "pumpfun-curve" and r.creator}
    except Exception as e:
        sigs.append(S.Signal("reserve_drain", None, 1.0, None, False,
                             f"Pool reserves unreadable right now ({type(e).__name__}); no adjustment.", {}))
        creators = {info.get("developer_address")}
    creators.discard(None)
    if buyer in creators:
        return R(1101, {"reason": "buyer is the token creator"})
    if with_signals:
        try:
            holders = S.holder_rows(cg_get(f"/onchain/networks/solana/tokens/{mint}/top_holders", {"holders": 40}))
        except Exception:
            holders = []
        pool_addrs = {p["pool"] for p in pools}
        try:
            trades = S.trade_rows(cg_get(f"/onchain/networks/solana/pools/{pools[0]['pool']}/trades",
                                         {"include_anomalous": "true"}))
        except Exception:
            trades = []
        res_usd = sum(p["reserve_usd"] for p in pools)
        sigs += [S.concentration(holders, pool_addrs | creators),
                 S.creator_selling(trades, mint, creators, holders, res_usd, now),
                 S.holder_selling(trades, mint, holders, pool_addrs | creators, now),
                 S.anomalous_share(trades, now)]
    m_sig, sig_refuse = S.stack(sigs)
    if sig_refuse:
        bad = next((s for s in sigs if s.refuse_code == sig_refuse), None)
        return R(sig_refuse, {"signals": [s.to_dict() for s in sigs]}, bad.text if bad else None)

    # --- 7. premium
    prem = P.compute(cover, cell.mean, cell.upper, m_sig)
    if prem.refuse_code == 2001:
        return R(2001, {"hazard_upper": round(cell.upper, 6), "max": P.UNC_MAX, "cell": cell.label},
                 f"Our estimate's 95% upper bound is {cell.upper:.2%} per day, above the {P.UNC_MAX:.0%} we can "
                 f"price responsibly.")
    if prem.refuse_code == 2002:
        return R(2002, {"rate": round(prem.gross_rate, 6), "max_rate": P.MAX_RATE},
                 f"Cover would cost {prem.gross_rate:.2%} of the amount, above our {P.MAX_RATE:.0%} limit.")

    # --- 8. holdings cap
    holdings_note = None
    if holdings_mode != "off":
        bal = _holdings(buyer, mint)
        dec_ = int(info.get("decimals") or 0)
        if bal is not None:
            value_raw = int(bal / 10 ** dec_ * p_ref * P.USDC) if dec_ >= 0 else 0
            if value_raw < cover:
                if holdings_mode == "demo" and bal == 0 and cover <= DEMO_COVER_MAX_RAW:
                    holdings_note = (f"Demo cover: this wallet holds none of the token on mainnet; covers up to "
                                     f"{DEMO_COVER_MAX_RAW // P.USDC} USDC are allowed on devnet.")
                else:
                    return R(4001, {"holdings_value_usdc": round(value_raw / P.USDC, 2)},
                             f"Cover exceeds the value of your holdings (${value_raw / P.USDC:,.2f}).")

    # --- 9. vault caps (optional pre-check; the program enforces them onchain)
    if vault_state:
        v = vault_state
        if v.get("per_token_cap") is not None and v.get("token_open_cover", 0) + cover > v["per_token_cap"]:
            return R(4006, {"per_token_cap_usdc": v["per_token_cap"] / P.USDC})
        if v.get("daily_cap") is not None and v.get("day_sold", 0) + cover > v["daily_cap"]:
            return R(4008, {"daily_cap_usdc": v["daily_cap"] / P.USDC})
        if v.get("max_locked") is not None and v.get("locked", 0) + cover > v["max_locked"]:
            return R(4009, {"max_locked_usdc": v["max_locked"] / P.USDC})

    # --- quote + terms
    from ..codec.messages import uuid7
    qid = uuid7(now * 1000).bytes
    salt = secrets.token_bytes(32)
    issued, expires = now, now + QUOTE_TTL_S
    pool_terms = []
    for i, p in enumerate(pools):
        rt = reserves_terms.get(p["pool"], {})
        pool_terms.append({"pool": p["pool"], "dex": p["dex"] or "", "side": p["side"], "token_side": p["side"],
                           "is_main": i == 0, "weight_ppm": p["weight_ppm"], "quote_vault": rt.get("quote_vault") or "",
                           "reserve_usd": dec(round(p["reserve_usd"], 2)),
                           "ref_close_usd": dec(p["ref_close"]) if p.get("ref_close") else "0",
                           "quote_mint": rt.get("quote_mint") or p["other_mint"] or "",
                           "quote_reserve_raw": rt.get("quote_reserve_raw"),      # None: unobservable by RPC
                           "token_reserve_raw": rt.get("token_reserve_raw")})
    terms = {
        "doc": "LIFELINE_TERMS_V1", "quote_id": qid.hex(), "token_mint": mint, "buyer": buyer,
        "cover_usdc": cover, "premium_usdc": prem.premium_raw, "window_secs": WINDOW_SECS,
        "issued_at": issued, "expires_at": expires, "model_version": model.model_version,
        "ref_price_usd": dec(p_ref), "ref_boundary": last_open + HOUR,
        "reference": {"price_usd": dec(p_ref), "hour_open_ts": last_open, "method": "lw_clean_hourly_close"},
        "pool_set": pool_terms, "creators": sorted(creators),
        "triggers": {"price_ratio_ppm": PRICE_TRIGGER_BPS * 100, "liq_drain_ppm": 1_000_000 - LIQ_TRIGGER_BPS * 100,
                     "liquidity_confirm_samples": 2, "liquidity_confirm_gap_s": 300},
        "hazard": {"cell": cell.label, "mean_ppm": int(round(cell.mean * 1e6)), "upper_ppm": int(round(cell.upper * 1e6))},
        "signal_multiplier_bps": int(round(m_sig * 10_000)),
        "salt": salt.hex(),
    }
    factors = explain(cell, age_d, act, prem, sigs, holdings_note)
    expl = " ".join(f.text for f in factors)
    return Quote(quote_id=qid, buyer=buyer, token_mint=mint, tier=tier, cover_usdc=cover,
                 premium_usdc=prem.premium_raw, fee_usdc=prem.fee_raw, issued_at=issued, expires_at=expires,
                 terms=terms, terms_commit=make_terms_commit(terms), model_version=model.model_version,
                 hazard_mean=cell.mean, hazard_upper=cell.upper, signal_multiplier=m_sig, cell=cell.label,
                 factors=factors, signals=[s.to_dict() for s in sigs], explanation=expl)


def explain(cell: Any, age_d: float, act: float, prem: P.Premium, sigs: list[S.Signal],
            holdings_note: str | None = None) -> list[Factor]:
    """Template-based plain-English factors (numbers come from the model, never from an LLM)."""
    a_lab, v_lab = cell.label.split(" | ")
    out = [
        Factor("base", "Base risk", f"{cell.mean:.2%} per day", "base",
               f"Tokens aged {a_lab} trading {v_lab} a day crashed 80% or more within 24 hours in "
               f"{cell.events} of {cell.pool_days:,.0f} pool-days of our history; the model's estimate for this "
               f"group is {cell.mean:.2%} per day (95% upper bound {cell.upper:.2%}). This token is "
               f"{age_d:.0f} days old with ${act:,.0f} median daily volume."),
        Factor("adverse", "Adverse-selection load", f"+{P.ADVERSE_LOAD:.0%}", f"+{prem.hazard_mean * P.ADVERSE_LOAD:.2%}",
               f"We add {P.ADVERSE_LOAD:.0%} to the base risk because buyers choose when to buy cover."),
        Factor("capital", "Uncertainty charge", f"{P.CAPITAL_CHARGE_K:.0%} of the bound gap", f"+{prem.capital_rate:.2%}",
               f"We charge {P.CAPITAL_CHARGE_K:.0%} of the gap between the upper bound and the estimate "
               f"for the capital that backs this uncertainty."),
    ]
    for s in sigs:
        if s.multiplier > 1.0 or s.computed:
            out.append(Factor(f"signal.{s.key}", s.key.replace("_", " ").capitalize(),
                              "n/a" if s.value is None else f"{s.value:.1%}", f"x{s.multiplier:.2f}", s.text))
    out.append(Factor("fee", "Protocol fee", f"{P.PROTOCOL_FEE_BPS / 100:.0f}%",
                      f"{prem.fee_raw / P.USDC:.2f} USDC",
                      f"The premium includes the {P.PROTOCOL_FEE_BPS / 100:.0f}% protocol fee."))
    if prem.floor_binds:
        out.append(Factor("floor", "Minimum premium", f"{P.MIN_PREMIUM_RAW / P.USDC:.2f} USDC", "floor",
                          f"The minimum premium of {P.MIN_PREMIUM_RAW / P.USDC:.2f} USDC applies."))
    if holdings_note:
        out.append(Factor("holdings", "Holdings", "demo", "none", holdings_note))
    return out
