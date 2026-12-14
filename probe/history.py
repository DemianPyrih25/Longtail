"""Q2 — OHLCV history coverage for alive vs dead pools.

Endpoint (docs.coingecko.com/reference/pool-ohlcv-contract-address):
  GET /onchain/networks/solana/pools/{addr}/ohlcv/{day|hour}
  params: aggregate=1, limit<=1000, before_timestamp (inclusive candle), currency=usd, token=base|quote,
          include_empty_intervals (default false -> gaps skipped).
  Max 6-month range per call; page back with before_timestamp = oldest_ts - 1.
We request include_empty_intervals=false so the candle count measures *real* trading coverage;
gaps are filled later in survival.build_daily_series.
"""
from __future__ import annotations

from typing import Any

from .client import ApiError, CoinGeckoClient
from .pools import Pool
from .shape import clean_candles, data_attributes

INTERVAL = {"day": 86400, "hour": 3600}
LIMIT = 1000


def ohlcv_path(addr: str, timeframe: str) -> str:
    return f"/onchain/networks/solana/pools/{addr}/ohlcv/{timeframe}"


def fetch_ohlcv(client: CoinGeckoClient, pool: Pool, timeframe: str, max_calls: int = 8,
                now_ts: float | None = None) -> dict[str, Any]:
    """Fetch candles from creation to now, paging back by time.

    The docs don't say whether `limit` counts intervals before or after empty ones are
    skipped, so a short or empty page is NOT treated as "no older data". We stop only when
    the creation candle is reached (its start is floored to <= created_ts), when the next
    `before` would precede creation, or at max_calls.
    """
    step = INTERVAL[timeframe]
    by_ts: dict[int, list[float]] = {}
    before: int | None = None
    calls = 0
    error = None
    now_i = int(now_ts) if now_ts is not None else None
    while calls < max_calls:
        params = {"aggregate": 1, "limit": LIMIT, "currency": "usd", "token": pool.ohlcv_token_side,
                  "before_timestamp": before}
        calls += 1
        try:
            resp = client.get(ohlcv_path(pool.address, timeframe), params)
        except ApiError as e:
            error = f"HTTP {e.status}: {e.body[:160]}"
            break
        rows = clean_candles(data_attributes(resp).get("ohlcv_list"))
        if rows:
            for r in rows:
                by_ts[int(r[0])] = r
            oldest = min(int(r[0]) for r in rows)
            if oldest <= pool.created_ts:
                break                                   # creation candle reached
            nxt = oldest - 1
        else:
            # Empty window (e.g. a long dead stretch): step back one full window by time.
            ref = before if before is not None else (now_i if now_i is not None else int(pool.created_ts + 10**9))
            nxt = ref - LIMIT * step
        if nxt < pool.created_ts - step:
            break                                       # next window would start before creation
        if before is not None and nxt >= before:
            break                                       # no progress
        before = nxt
    candles = [by_ts[t] for t in sorted(by_ts)]
    return {"candles": candles, "calls": calls, "error": error}


def fetch_early_hourly(client: CoinGeckoClient, pool: Pool, hours: int = 48) -> dict[str, Any]:
    """One call: hourly candles for the first `hours` after creation (for the running peak)."""
    params = {"aggregate": 1, "limit": hours + 1, "currency": "usd", "token": pool.ohlcv_token_side,
              "before_timestamp": int(pool.created_ts + hours * 3600)}
    try:
        resp = client.get(ohlcv_path(pool.address, "hour"), params)
    except ApiError as e:
        return {"candles": [], "calls": 1, "error": f"HTTP {e.status}: {e.body[:160]}"}
    rows = clean_candles(data_attributes(resp).get("ohlcv_list"))
    return {"candles": sorted(rows), "calls": 1, "error": None}


def coverage(pool: Pool, candles: list[list[float]], timeframe: str, now_ts: float) -> dict[str, Any]:
    step = INTERVAL[timeframe]
    if not candles:
        return {"empty": True, "n": 0}
    first, last = candles[0][0], candles[-1][0]
    span_intervals = max(1, int((now_ts - pool.created_ts) // step))
    start_gap_h = (first - pool.created_ts) / 3600
    tol_h = 24 if timeframe == "hour" else 48   # creation-day candle is floored to midnight
    return {
        "empty": False,
        "n": len(candles),
        "start_gap_h": round(start_gap_h, 1),
        "covers_creation": start_gap_h <= tol_h,
        "last_candle_age_d": round((now_ts - last) / 86400, 1),
        "active_interval_frac": round(len(candles) / span_intervals, 3),
        "volume_usd_total": round(sum(c[5] for c in candles), 2),
        "max_close": max(c[4] for c in candles),
        "last_close": candles[-1][4],
    }


def usable_daily(cov: dict[str, Any]) -> bool:
    """Usable for survival analysis: non-empty and starts near creation.

    No minimum number of trading days: pools that trade for one day and then stop are the
    fastest deaths, and dropping them would bias death rates down (gap days are filled).
    """
    return (not cov.get("empty")) and cov.get("covers_creation", False)


def summarize_coverage(rows: list[dict[str, Any]], timeframe: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for grp in ("alive", "dead"):
        g = [r for r in rows if r["group"] == grp]
        covs = [r[timeframe] for r in g]
        n = len(covs)
        non_empty = [c for c in covs if not c.get("empty")]
        out[grp] = {
            "pools": n,
            "non_empty_pct": round(100 * len(non_empty) / n, 1) if n else None,
            "covers_creation_pct": round(100 * sum(1 for c in non_empty if c.get("covers_creation")) / n, 1) if n else None,
            "errors": sum(1 for r in g if r.get(f"{timeframe}_error")),
            "median_candles": _median([c["n"] for c in non_empty]),
            "median_start_gap_h": _median([c["start_gap_h"] for c in non_empty]),
            "median_last_candle_age_d": _median([c["last_candle_age_d"] for c in non_empty]),
            "median_active_frac": _median([c["active_interval_frac"] for c in non_empty]),
        }
    return out


def _median(xs: list[float]) -> float | None:
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    m = len(xs) // 2
    return xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2
