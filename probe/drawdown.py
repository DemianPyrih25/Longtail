"""Follow-up probe: 24h drawdown frequency for active, mature Solana pools.

Population (per hourly start point t):
  - pool age at t >= 7 days
  - median of the three trailing 24h volumes [t-72h,t-48h], [t-48h,t-24h], [t-24h,t] >= $1k
Outcome for t:
  drop(t) = 1 - min(hourly close in (t, t+24h]) / close at t
  (close at t = close of the hourly candle ending at t; the window holds the 24 hourly
  closes ending at t+1h .. t+24h). Hours without a candle had no trade, so the price is
  carried forward and the volume is 0.

Data: hourly OHLCV (/ohlcv/hour, aggregate=1, limit=1000) fetched only over the time span where
a pool can qualify. The span is found from the cached daily candles; see `qualifying_span`.
"""
from __future__ import annotations

import math
import re
from typing import Any

import numpy as np

from .client import ApiError, CoinGeckoClient
from .history import LIMIT, ohlcv_path
from .pools import Pool
from .shape import clean_candles, data_attributes

HOUR = 3600
DAY = 86400
MIN_AGE_H = 7 * 24
VOL_MIN = 1_000.0
WINDOW_H = 24
EVENT_GAP_H = 24          # hits in the same pool less than this far apart are one event

AGE_BUCKETS = [("7-14d", 7, 14), ("14-30d", 14, 30), ("30-90d", 30, 90), ("90d+", 90, math.inf)]
VOL_BUCKETS = [("$1k-10k", 1e3, 1e4), ("$10k-100k", 1e4, 1e5), ("$100k+", 1e5, math.inf)]
THRESHOLDS = (0.5, 0.8)
DROP_KEYS = ("drop", "drop_low", "drop_robust")

# Symbol-level classification (pool names are "BASE / QUOTE"). Heuristic, used for the price side
# of bridged majors and for the "long-tail only" sensitivity.
MAJOR_SYMBOLS = {
    "SOL", "WSOL", "USDC", "USDT", "USD1", "USDV", "JUPUSD", "PYUSD", "USDS", "USDG", "CNGN",
    "USDT-TRC20", "USDT-ERC20", "TRON-USDT", "ETH-USDT", "ETH", "WETH", "BTC", "WBTC", "CBBTC",
    "ZEC", "XMR", "WXMR", "XRP", "WXRP", "LTC", "CBLTC", "AVAX", "SUI", "NEAR", "WNEAR", "HSOL",
    "JITOSOL", "MSOL", "BSOL", "JLP", "LINK", "ALGO", "ICP", "HBAR", "RUNE", "BNB", "DOGE", "TRX",
}
STOCK_SYMBOLS = {"BABA", "BLK", "MU", "RLSB", "MSTR", "NFLX", "RBLX", "TSLA", "NKE", "TTWO", "AMC",
                 "NVDA", "AMD", "QQQ", "SPY", "GLD", "SLV"}
_TOKENIZED_STOCK = re.compile(r"^[A-Z]{1,5}x$")      # xStocks style: NVDAx, SKHYx, KOx, GMEx


def pair_symbols(pool: Pool) -> tuple[str, str]:
    parts = [s.strip() for s in (pool.name or "").split("/")]
    return (parts[0], parts[1]) if len(parts) == 2 else ((pool.name or "").strip(), "")


def symbol_class(sym: str) -> str:
    """'major' (stablecoin / wrapped or bridged major), 'stock' (tokenized equity) or 'longtail'."""
    if sym.upper() in MAJOR_SYMBOLS:
        return "major"
    if sym.upper() in STOCK_SYMBOLS or _TOKENIZED_STOCK.match(sym):
        return "stock"
    return "longtail"


def price_side(pool: Pool) -> str:
    """Side whose USD price we track: the long-tail token.

    Extends Pool.ohlcv_token_side (wSOL/USDC/USDT by mint) with bridged majors by symbol, e.g.
    AVAX / AVAXCHAN -> quote.
    """
    side = pool.ohlcv_token_side
    if side == "base":
        b, q = pair_symbols(pool)
        if symbol_class(b) in ("major", "stock") and symbol_class(q) == "longtail":
            return "quote"
    return side


def priced_symbol(pool: Pool, side: str) -> str:
    b, q = pair_symbols(pool)
    return q if side == "quote" else b


# ---------------------------------------------------------------------------------------------
# Screening + fetching
# ---------------------------------------------------------------------------------------------
def qualifying_span(pool: Pool, daily: list[list[float]], now_ts: float) -> tuple[int, int] | None:
    """Conservative [lo, hi] time span of hourly data needed for this pool, or None if it never qualifies.

    Median of 3 trailing 24h volumes >= $1k needs at least two 24h blocks >= $1k. A 24h block
    overlaps at most two UTC days, so some UTC day overlapping the block had >= $500. Any t that
    qualifies therefore lies within [D_first_start, D_last_end + 48h], where D are UTC days with
    daily volume >= $500 (and any block lies after creation + 4d, since age at t >= 7d).
    The span returned adds a 24h margin on both sides and the 72h lookback plus 24h look-ahead.
    """
    days = sorted(c for c in daily if c[5] >= VOL_MIN / 2 and c[0] + DAY >= pool.created_ts + 4 * DAY)  # API is newest-first
    if not days:
        return None
    t_min = max(pool.created_ts + MIN_AGE_H * HOUR, days[0][0])
    t_max = days[-1][0] + DAY + 48 * HOUR
    lo = int(t_min - 72 * HOUR - DAY)
    hi = int(min(now_ts, t_max + WINDOW_H * HOUR + DAY))
    if hi - lo < (72 + WINDOW_H) * HOUR:
        return None
    return lo, hi


def fetch_hourly_span(client: CoinGeckoClient, pool: Pool, lo: int, hi: int, max_calls: int = 12,
                      side: str | None = None) -> dict[str, Any]:
    """Hourly candles covering [lo, hi], paging back by time from `hi`.

    `covered_from` is the earliest time from which the returned candles are known to be complete:
    the oldest candle of a non-empty page (complete under either reading of `limit`), or the start
    of the 1000-hour window of an empty page.
    """
    by_ts: dict[int, list[float]] = {}
    before = int(hi)
    calls = 0
    covered_from = int(hi)
    error = None
    while calls < max_calls and covered_from > lo:
        params = {"aggregate": 1, "limit": LIMIT, "currency": "usd", "token": side or pool.ohlcv_token_side,
                  "before_timestamp": before}
        calls += 1
        try:
            resp = client.get(ohlcv_path(pool.address, "hour"), params)
        except ApiError as e:
            error = f"HTTP {e.status}: {e.body[:160]}"
            break
        rows = [r for r in clean_candles(data_attributes(resp).get("ohlcv_list")) if r[0] <= before]
        if rows:
            for r in rows:
                by_ts[int(r[0])] = r
            oldest = min(int(r[0]) for r in rows)
            covered_from = min(covered_from, oldest)
            nxt = oldest - 1
        else:
            covered_from = min(covered_from, before - (LIMIT - 1) * HOUR)
            nxt = before - LIMIT * HOUR
        if oldest_reaches_creation(by_ts, pool):
            covered_from = min(covered_from, int(pool.created_ts) - HOUR)
            break
        if nxt >= before:
            break
        before = nxt
    return {"candles": [by_ts[t] for t in sorted(by_ts)], "calls": calls, "error": error,
            "covered_from": covered_from, "covered_to": int(hi), "complete": covered_from <= lo}


def oldest_reaches_creation(by_ts: dict[int, list[float]], pool: Pool) -> bool:
    return bool(by_ts) and min(by_ts) <= pool.created_ts


# ---------------------------------------------------------------------------------------------
# Per-pool start points
# ---------------------------------------------------------------------------------------------
def _ffill(x: np.ndarray) -> np.ndarray:
    n = len(x)
    idx = np.where(~np.isnan(x), np.arange(n), -1)
    np.maximum.accumulate(idx, out=idx)
    return np.where(idx >= 0, x[np.maximum(idx, 0)], np.nan)


def remove_single_print_reversals(close: np.ndarray, real: np.ndarray, frac: float = 0.5) -> np.ndarray:
    """Copy of `close` where an isolated bad print is replaced by the previous real close.

    A real candle k is a single-print reversal when its close is below `frac` x the previous real close
    AND the next real close is back at >= `frac` x that previous close. Only real (traded) hours are
    inspected; empty hours are forward-filled afterwards.
    """
    out = close.copy()
    ks = np.flatnonzero(real)
    for j in range(1, len(ks) - 1):
        prev, cur, nxt = out[ks[j - 1]], close[ks[j]], close[ks[j + 1]]
        if prev > 0 and cur < frac * prev and nxt >= frac * prev:
            out[ks[j]] = prev
    return out


def start_points(pool: Pool, candles: list[list[float]], covered_from: int, covered_to: int,
                 now_ts: float) -> dict[str, np.ndarray] | None:
    """All qualifying hourly start points t of one pool, with their outcomes.

    Grid hour k opens at g0 + k*3600. Hours before the first candle have no price (nan) and
    volume 0. Hours before creation, or before `covered_from` when creation is not covered,
    are never used as lookback: we require the 72h lookback to lie inside the covered span.
    """
    if not candles:
        return None
    end_open = min(int(covered_to), int(now_ts)) // HOUR * HOUR - HOUR   # last complete candle
    start_open = int(math.ceil(covered_from / HOUR)) * HOUR
    created_floor = int(pool.created_ts) // HOUR * HOUR
    pad_zero_before = covered_from <= pool.created_ts            # creation covered: earlier vol is 0
    g0 = min(start_open, created_floor) if pad_zero_before else start_open
    n = (end_open - g0) // HOUR + 1
    if n < 72 + WINDOW_H + 1:
        return None
    close_raw = np.full(n, np.nan)
    low_raw = np.full(n, np.nan)
    vol = np.zeros(n)
    for c in candles:
        k = (int(c[0]) - g0) // HOUR
        if 0 <= k < n and (int(c[0]) - g0) % HOUR == 0:
            close_raw[k], low_raw[k], vol[k] = c[4], min(c[3], c[4]), max(c[5], 0.0)
    real = ~np.isnan(close_raw)
    # forward-fill close (no trade -> price unchanged); a filled hour's low is its close
    close = _ffill(close_raw)
    low = np.where(real, low_raw, close)
    robust = _ffill(np.where(real, remove_single_print_reversals(close_raw, real), np.nan))

    # i = index of the candle ending at t, so t = g0 + (i+1)*HOUR
    i = np.arange(71, n - WINDOW_H)
    t = g0 + (i + 1) * HOUR
    csum = np.concatenate([[0.0], np.cumsum(vol)])
    b1 = csum[i + 1] - csum[i - 23]
    b2 = csum[i - 23] - csum[i - 47]
    b3 = csum[i - 47] - csum[i - 71]
    med = np.median(np.stack([b1, b2, b3]), axis=0)
    age_d = (t - pool.created_ts) / DAY
    p0 = close[i]
    ok = (age_d >= MIN_AGE_H / 24) & (med >= VOL_MIN) & np.isfinite(p0) & (p0 > 0)
    if not ok.any():
        return None
    i, t, med, age_d, p0 = i[ok], t[ok], med[ok], age_d[ok], p0[ok]
    sw = np.lib.stride_tricks.sliding_window_view
    drop = 1 - np.min(sw(close, WINDOW_H)[i + 1], axis=1) / p0          # closes of hours i+1..i+24
    drop_low = 1 - np.min(sw(low, WINDOW_H)[i + 1], axis=1) / p0
    p0r = robust[i]
    with np.errstate(divide="ignore", invalid="ignore"):
        drop_robust = np.where(p0r > 0, 1 - np.min(sw(robust, WINDOW_H)[i + 1], axis=1) / p0r, 0.0)
    end_ratio = close[i + WINDOW_H] / p0
    return {"t": t.astype(np.int64), "age_d": age_d, "vol_med": med, "drop": drop,
            "drop_low": drop_low, "drop_robust": drop_robust, "end_ratio": end_ratio}


def bucket_index(values: np.ndarray, buckets: list[tuple[str, float, float]]) -> np.ndarray:
    out = np.full(len(values), -1)
    for j, (_, lo, hi) in enumerate(buckets):
        out[(values >= lo) & (values < hi)] = j
    return out


# ---------------------------------------------------------------------------------------------
# Events + aggregation
# ---------------------------------------------------------------------------------------------
def event_ids(pool_ids: np.ndarray, t: np.ndarray, hit: np.ndarray, gap_h: int = EVENT_GAP_H) -> np.ndarray:
    """Event id per start point (-1 where no hit).

    Computed on a pool's full series before bucketing: hits in the same pool less than `gap_h`
    apart belong to one event (their 24h windows overlap the same crash).
    """
    out = np.full(len(t), -1, dtype=np.int64)
    if not hit.any():
        return out
    idx = np.flatnonzero(hit)
    order = idx[np.lexsort((t[idx], pool_ids[idx]))]
    p, tt = pool_ids[order], t[order]
    new = np.ones(len(order), dtype=bool)
    new[1:] = (p[1:] != p[:-1]) | (tt[1:] - tt[:-1] >= gap_h * HOUR)
    out[order] = np.cumsum(new) - 1
    return out


def episodes(pool_ids: np.ndarray, t: np.ndarray, hit: np.ndarray) -> int:
    ev = event_ids(pool_ids, t, hit)
    return int(len(np.unique(ev[ev >= 0])))


def add_event_ids(rows: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    for key in DROP_KEYS:
        for th in THRESHOLDS:
            rows[f"ev_{key}_{int(th * 100)}"] = event_ids(rows["pool"], rows["t"], rows[key] >= th)
    return rows


def zero_hit_upper(n_t: int) -> float:
    """~95% upper bound on a rate with 0 hits: rule of three on events, each up to 24 start points."""
    return min(1.0, 3 * WINDOW_H / n_t) if n_t else 1.0


def cell_stats(rows: dict[str, np.ndarray], mask: np.ndarray, rng: np.random.Generator, drop_key: str = "drop",
               n_boot: int = 2000) -> dict[str, Any]:
    pool_ids, drop = rows["pool"][mask], rows[drop_key][mask]
    n = len(drop)
    out: dict[str, Any] = {"n_t": int(n), "pools": int(len(np.unique(pool_ids))) if n else 0}
    if n == 0:
        for th in THRESHOLDS:
            key = f"p{int(th * 100)}"
            out.update({key: None, key + "_hits": 0, key + "_episodes": 0, key + "_pools_hit": 0})
        out["p80_still_down_at_24h"] = None
        return out
    uniq, inv = np.unique(pool_ids, return_inverse=True)
    n_i = np.bincount(inv).astype(float)
    m = len(uniq)
    draw = rng.integers(0, m, size=(n_boot, m))
    for th in THRESHOLDS:
        key = f"p{int(th * 100)}"
        hit = drop >= th
        k_i = np.bincount(inv, weights=hit.astype(float))
        ev = rows[f"ev_{drop_key}_{int(th * 100)}"][mask]
        out[key] = float(hit.mean())
        out[key + "_hits"] = int(hit.sum())
        out[key + "_episodes"] = int(len(np.unique(ev[ev >= 0])))
        out[key + "_pools_hit"] = int((k_i > 0).sum())
        if hit.any():
            # pool-cluster bootstrap: start points within a pool overlap and are strongly dependent
            rates = k_i[draw].sum(axis=1) / n_i[draw].sum(axis=1)
            out[key + "_ci"] = [float(np.quantile(rates, 0.025)), float(np.quantile(rates, 0.975))]
            out[key + "_ci_kind"] = "bootstrap"
        else:
            out[key + "_ci"] = [0.0, zero_hit_upper(n)]
            out[key + "_ci_kind"] = "rule_of_three"
    hit80 = drop >= 0.8
    end = rows["end_ratio"][mask]
    out["p80_still_down_at_24h"] = float((end[hit80] <= 0.2).mean()) if hit80.any() else None
    return out


def bucket_masks(rows: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    a = bucket_index(rows["age_d"], AGE_BUCKETS)
    v = bucket_index(rows["vol_med"], VOL_BUCKETS)
    out = {"overall": np.ones(len(a), dtype=bool)}
    for ai, (an, _, _) in enumerate(AGE_BUCKETS):
        out[f"age:{an}"] = a == ai
        for vi, (vn, _, _) in enumerate(VOL_BUCKETS):
            out[f"cell:{an}|{vn}"] = (a == ai) & (v == vi)
    for vi, (vn, _, _) in enumerate(VOL_BUCKETS):
        out[f"vol:{vn}"] = v == vi
    return out


def aggregate(rows: dict[str, np.ndarray], rng: np.random.Generator, drop_key: str = "drop",
              n_boot: int = 2000) -> dict[str, Any]:
    out: dict[str, Any] = {"overall": None, "by_age": {}, "by_vol": {}, "cells": {}}
    for name, mask in bucket_masks(rows).items():
        s = cell_stats(rows, mask, rng, drop_key, n_boot)
        kind, _, label = name.partition(":")
        if kind == "overall":
            out["overall"] = s
        else:
            out[{"age": "by_age", "vol": "by_vol", "cell": "cells"}[kind]][label] = s
    return out


def period_compare(rows: dict[str, np.ndarray], recent: np.ndarray, rng: np.random.Generator,
                   th: float = 0.8, n_boot: int = 2000) -> dict[str, Any]:
    """Recent (last 30d) vs earlier start points, disjoint, with a joint pool-cluster bootstrap of the ratio.

    Rows: overall, each age bucket, and an age-standardised rate (weights = all-history age mix).
    """
    if not len(rows["t"]):
        return {}
    hit = rows["drop"] >= th
    a = bucket_index(rows["age_d"], AGE_BUCKETS)
    uniq, inv = np.unique(rows["pool"], return_inverse=True)
    m = len(uniq)
    draw = rng.integers(0, m, size=(n_boot, m))
    groups = {"overall": np.ones(len(a), dtype=bool)} | {an: a == ai for ai, (an, _, _) in enumerate(AGE_BUCKETS)}
    weights = np.array([(a == ai).mean() for ai in range(len(AGE_BUCKETS))])

    def counts(mask):
        n_i = np.bincount(inv[mask], minlength=m).astype(float)
        k_i = np.bincount(inv[mask], weights=hit[mask].astype(float), minlength=m)
        return n_i, k_i

    def rate_and_boot(mask):
        n_i, k_i = counts(mask)
        n, k = n_i.sum(), k_i.sum()
        bn, bk = n_i[draw].sum(axis=1), k_i[draw].sum(axis=1)
        with np.errstate(divide="ignore", invalid="ignore"):
            return (k / n if n else np.nan), np.where(bn > 0, bk / bn, np.nan), int(n), int(k)

    out: dict[str, Any] = {}
    se, seb, sr, srb, std_ok = 0.0, np.zeros(n_boot), 0.0, np.zeros(n_boot), True
    for gi, (name, g) in enumerate(groups.items()):
        e, eb, en, ek = rate_and_boot(g & ~recent)
        r, rb, rn, rk = rate_and_boot(g & recent)
        out[name] = _ratio_row(e, eb, en, ek, r, rb, rn, rk)
        if name != "overall":
            w = weights[gi - 1]
            if w > 0:
                if not (en and rn):
                    std_ok = False               # an age bucket is empty in one period
                else:
                    se, seb, sr, srb = se + w * e, seb + w * eb, sr + w * r, srb + w * rb
    if std_ok:
        out["age_standardised"] = _ratio_row(se, seb, None, None, sr, srb, None, None)
    return out


def _ratio_row(e, eb, en, ek, r, rb, rn, rk) -> dict[str, Any]:
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio_b = rb / eb
    ratio_b = ratio_b[np.isfinite(ratio_b)]
    row = {"early": None if not np.isfinite(e) else float(e), "recent": None if not np.isfinite(r) else float(r),
           "early_n": en, "early_hits": ek, "recent_n": rn, "recent_hits": rk,
           "ratio": float(r / e) if (np.isfinite(e) and np.isfinite(r) and e > 0) else None,
           "ratio_ci": [float(np.quantile(ratio_b, 0.025)), float(np.quantile(ratio_b, 0.975))]
           if len(ratio_b) > 100 else None}
    return row


def concat(per_pool: list[tuple[int, dict[str, np.ndarray]]]) -> dict[str, np.ndarray]:
    keys = ["t", "age_d", "vol_med", *DROP_KEYS, "end_ratio"]
    if not per_pool:
        out = {k: np.array([]) for k in keys}
        out["t"] = np.array([], dtype=np.int64)
        out["pool"] = np.array([], dtype=int)
        return add_event_ids(out)
    out = {k: np.concatenate([d[k] for _, d in per_pool]) for k in keys}
    out["pool"] = np.concatenate([np.full(len(d["t"]), pid) for pid, d in per_pool])
    return add_event_ids(out)


def subset(rows: dict[str, np.ndarray], mask: np.ndarray) -> dict[str, np.ndarray]:
    """Rows restricted to mask. Event ids are kept from the full series (computed before subsetting)."""
    return {k: v[mask] for k, v in rows.items()}
