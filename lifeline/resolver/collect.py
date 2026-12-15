"""collect_bundle: fetch every input of resolve() for one policy (CoinGecko + Solana RPC + reserve samples).

Requests are anchored on the policy, never on the wall clock (OHLCV `before_timestamp` = the data horizon at
as_of, trades ranges = the crash windows, funding scans = `before` the seller's last crash-window sell), so the
settler and a later `lifeline verify` issue the same requests and get the same rows.

CoinGecko endpoints (Analyst plan):
  GET /onchain/networks/solana/pools/{pool}/ohlcv/hour   aggregate=1, limit, currency=usd, token, before_timestamp
  GET /onchain/networks/solana/pools/{pool}/trades/range  from, to (ISO minute), per_page=300, include_anomalous,
                                                          token, cursor (meta.next_cursor)
"""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from . import rules as R
from .checks import funding_version, ranked_sellers
from .numeric import D, ppm
from .series import build_series, data_horizon
from .triggers import effective_threshold, liquidity_facts, price_episodes
from .types import (Candle, EvidenceBundle, PolicyView, ReserveSample, SourceStatus, Trade, TradeWindow,
                    TransferEdge, WalletScan)

ROOT = Path(__file__).resolve().parents[2]
DB_PATH = ROOT / "data" / "lifeline.db"
NET = "solana"
TRADE_PAGE_CAP = 40                  # 40 x 300 = 12k trades per pool and window; beyond that: incomplete


def _err(e: Exception) -> str:
    status = getattr(e, "status", None)
    return (f"HTTP {status}" if status is not None else type(e).__name__)[:80]


def iso_minute(ts: int, up: bool = False) -> str:
    t = (-(-ts // 60) * 60) if up else (ts // 60 * 60)
    return datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M")


def parse_ts(s: Any) -> int:
    if isinstance(s, (int, float)):
        return int(s)
    return int(datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp())


# ----------------------------------------------------------------------------------------------- OHLCV
def fetch_hourly(cg: Any, pool: str, side: str, lo: int, hi: int) -> list[Candle]:
    """Hourly candles opening in [lo - 1h, hi], paging back from `hi` (<= 1000 per call)."""
    out: dict[int, Candle] = {}
    before = hi
    for _ in range(4):
        n = min(1000, max(2, (before - lo) // R.HOUR + 2))
        resp = cg.get(f"/onchain/networks/{NET}/pools/{pool}/ohlcv/hour",
                      {"aggregate": 1, "limit": n, "currency": "usd", "token": side, "before_timestamp": before})
        rows = (((resp or {}).get("data") or {}).get("attributes") or {}).get("ohlcv_list") or []
        cs = [c for c in (Candle.from_row(r) for r in rows) if c is not None]
        for c in cs:
            if lo - R.HOUR <= c.open_ts <= hi:
                out[c.open_ts] = c
        if not cs or n < 1000:
            break
        oldest = min(c.open_ts for c in cs)
        if oldest <= lo:
            break
        before = oldest - 1
    return [out[k] for k in sorted(out)]


# ----------------------------------------------------------------------------------------------- trades
def parse_trade(row: dict, pool: str, mint: str) -> Trade | None:
    a = row.get("attributes") if isinstance(row.get("attributes"), dict) else {}
    try:
        ft, tt = a.get("from_token_address"), a.get("to_token_address")
        if ft == mint:
            side, qty, price = "sell", D(a.get("from_token_amount")), D(a.get("price_from_in_usd"))
        elif tt == mint:
            side, qty, price = "buy", D(a.get("to_token_amount")), D(a.get("price_to_in_usd"))
        else:
            return None
        return Trade(id=str(row.get("id") or a.get("tx_hash")), tx_hash=str(a.get("tx_hash")),
                     block_ts=parse_ts(a.get("block_timestamp")), pool=pool,
                     wallet=str(a.get("tx_from_address") or ""), side=side, token_qty=qty, price_usd=price,
                     volume_usd=D(a.get("volume_in_usd") or 0), is_anomalous=bool(a.get("is_anomalous")),
                     block_number=int(a.get("block_number") or 0))
    except (TypeError, ValueError, ArithmeticError):
        return None


def fetch_trades(cg: Any, pool: str, side: str, mint: str, t_from: int, t_to: int,
                 page_cap: int = TRADE_PAGE_CAP) -> tuple[list[Trade], TradeWindow]:
    path = f"/onchain/networks/{NET}/pools/{pool}/trades/range"
    got: dict[str, Trade] = {}
    cursor, pages = None, 0
    while pages < page_cap:
        params = {"from": iso_minute(t_from), "to": iso_minute(t_to, up=True), "per_page": 300,
                  "include_anomalous": "true", "token": side, "cursor": cursor}
        resp = cg.get(path, params)
        pages += 1
        for row in (resp or {}).get("data") or []:
            if isinstance(row, dict):
                t = parse_trade(row, pool, mint)
                if t is not None and t_from <= t.block_ts <= t_to:
                    got[t.id] = t
        cursor = ((resp or {}).get("meta") or {}).get("next_cursor")
        if not cursor:
            break
    trades = sorted(got.values(), key=lambda t: t.sort_key())
    return trades, TradeWindow(pool=pool, from_ts=t_from, to_ts=t_to, complete=not cursor, pages=pages)


def _merge(windows: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for a, b in sorted(windows):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


# ----------------------------------------------------------------------------------------------- reserves
def sampler_reserves(policy: PolicyView, as_of: int, db_path: Path = DB_PATH) -> list[ReserveSample]:
    """Reserve samples of the policy's pools from the backend sampler table (SQLite), if it exists."""
    if not db_path.exists():
        return []
    pools = [p.pool for p in policy.terms.pools]
    lo, hi = policy.start_ts - R.RESERVE_BASELINE_S, min(policy.end_ts, as_of)
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
        q = ("SELECT pool, ts, quote_reserve_raw FROM reserve_samples WHERE pool IN (%s) AND ts >= ? AND ts <= ? "
             "AND quote_reserve_raw IS NOT NULL ORDER BY ts, pool" % ",".join("?" * len(pools)))
        rows = con.execute(q, [*pools, lo, hi]).fetchall()
        con.close()
    except sqlite3.Error:
        return []
    out = []
    for pool, ts, raw in rows:
        try:
            out.append(ReserveSample(pool=pool, ts=int(ts), quote_reserve_raw=int(D(raw)), slot=0))
        except (TypeError, ValueError, ArithmeticError):
            continue
    return out


# ----------------------------------------------------------------------------------------------- main
def collect_bundle(policy: PolicyView, cg: Any, rpc: Any, *, as_of: int | None = None, attempt: int = 1,
                   reserve_samples: list[ReserveSample] | None = None, reserve_source: str | None = None,
                   now: int | None = None, scan_funding: bool = True,
                   funding_scanner: Callable[..., tuple[list[TransferEdge], WalletScan]] | None = None,
                   **_ignored: Any) -> EvidenceBundle:
    """Collect the inputs for `policy` as of `as_of` (default: now). Never raises on data errors: failures are
    recorded in `sources`, and resolve() turns them into DELAY codes."""
    as_of = int(as_of if as_of is not None else (now if now is not None else time.time()))
    policy = policy.resolver_view()
    terms = policy.terms
    bundle = EvidenceBundle(policy=policy, as_of=as_of, attempt=attempt)
    horizon = data_horizon(as_of, policy.end_ts)
    lo = terms.ref_boundary - R.PRE_REF_S

    # 1. hourly OHLCV of every pinned pool
    for tp in terms.pools:
        try:
            bundle.hourly[tp.pool] = fetch_hourly(cg, tp.pool, tp.token_side, lo, horizon)
            bundle.sources.append(SourceStatus("ohlcv_hour", tp.pool, True))
        except Exception as e:  # noqa: BLE001 - recorded, decided by resolve()
            bundle.sources.append(SourceStatus("ohlcv_hour", tp.pool, False, _err(e)))

    # 2. reserve samples (backend sampler / published samples)
    if reserve_samples is None:
        reserve_samples = sampler_reserves(policy, as_of)
        reserve_source = reserve_source or ("sampler" if reserve_samples else "none")
    bundle.reserve_samples = sorted((s for s in reserve_samples if s.ts <= as_of), key=lambda s: (s.ts, s.pool, s.slot))
    bundle.reserve_source = reserve_source or ("api" if bundle.reserve_samples else "none")

    # 3. episodes on the price/reserve data -> trades windows
    series = build_series(bundle)
    p_eps, _ = price_episodes(series, policy.start_ts, policy.end_ts, effective_threshold(terms))
    liq = liquidity_facts(bundle, terms.liq_drain_ppm)
    eps = (p_eps + liq.episodes)[:R.MAX_TRIGGER_EPISODES * 2]
    windows = _merge((e.cw[0], min(e.cw[1] + R.ACTIVITY_PAD_S, as_of - 60)) for e in eps)
    for tp in terms.pools:
        for a, b in windows:
            if b <= a:
                continue
            try:
                tr, w = fetch_trades(cg, tp.pool, tp.token_side, terms.mint, a, b)
                bundle.trades += tr
                bundle.trade_windows.append(w)
                bundle.sources.append(SourceStatus("trades", f"{tp.pool}@{a}", True))
            except Exception as e:  # noqa: BLE001
                bundle.trade_windows.append(TradeWindow(tp.pool, a, b, complete=False, error=_err(e)))
                bundle.sources.append(SourceStatus("trades", f"{tp.pool}@{a}", False, _err(e)))
    uniq = {t.id: t for t in bundle.trades}
    bundle.trades = sorted(uniq.values(), key=lambda t: t.sort_key())

    # 4. one-hop funding scans of the top sellers in each crash window
    if scan_funding and eps and rpc is not None:
        add_funding(bundle, rpc, eps, funding_scanner)
    return bundle


def funding_targets(bundle: EvidenceBundle, eps: list) -> dict[str, str]:
    """Seller -> anchor signature (its last sell in the CW): the top 5 sellers with >= 1% of CW quantity each."""
    targets: dict[str, str] = {}
    for e in eps:
        sells = [t for t in bundle.trades if e.cw[0] <= t.block_ts <= e.cw[1] and t.side == "sell"]
        total = sum((t.token_qty for t in sells), D(0))
        for w, q in ranked_sellers(sells)[:R.FUND_SCAN_MAX_SELLERS]:
            if w == bundle.policy.buyer or not w or (ppm(q, total) or 0) < R.FUND_SCAN_MIN_SHARE_PPM:
                continue
            last = max((t for t in sells if t.wallet == w), key=lambda t: t.sort_key())
            targets.setdefault(w, last.tx_hash)
    return targets


def add_funding(bundle: EvidenceBundle, rpc: Any, eps: list | None = None,
                funding_scanner: Callable[..., tuple[list[TransferEdge], WalletScan]] | None = None) -> None:
    """Run the bounded one-hop funding scans for the bundle's crash-window sellers (in place). The scan version
    follows the policy's TermsDoc (checks.funding_version): v1 by default, v2 when `"funding_scan": 2`."""
    from ..rpc.funding import scan_funding as _scan
    from ..rpc.funding import FundingScan, scan_funding_v2
    v2 = funding_version(bundle.policy) >= 2
    if eps is None:
        series = build_series(bundle)
        p_eps, _ = price_episodes(series, bundle.policy.start_ts, bundle.policy.end_ts,
                                  effective_threshold(bundle.policy.terms))
        eps = p_eps + liquidity_facts(bundle, bundle.policy.terms.liq_drain_ppm).episodes
    if v2:
        # v2 (TermsDoc "funding_scan": 2): recent slice + first transactions + transfers to the buyer
        scanner = funding_scanner or scan_funding_v2
        done = {s.wallet for s in bundle.scans if s.complete and isinstance(s, FundingScan)}
    else:
        scanner = funding_scanner or _scan
        done = {s.wallet for s in bundle.scans if s.complete}
    for w, anchor in sorted(funding_targets(bundle, eps).items()):
        if w in done:
            continue
        if v2:
            edges, scan = scanner(rpc, w, before_sig=anchor, limit=R.FUND_SCAN_TXS,
                                  counterparties=(bundle.policy.buyer,))
        else:
            edges, scan = scanner(rpc, w, before_sig=anchor, limit=R.FUND_SCAN_TXS)
        bundle.transfers += edges
        bundle.scans = [s for s in bundle.scans if s.wallet != w] + [scan]
        if not scan.complete:
            bundle.sources.append(SourceStatus("rpc_funding", w, False, scan.error))
    bundle.transfers.sort(key=lambda e: (e.block_ts, e.tx_sig, e.src, e.dst, e.asset, e.amount_raw))


def bundle_digest(bundle: EvidenceBundle) -> str:
    """sha256 of the bundle JSON (private debugging aid; never published, it hashes CoinGecko rows)."""
    import hashlib
    return hashlib.sha256(json.dumps(bundle.to_dict(), sort_keys=True).encode()).hexdigest()
