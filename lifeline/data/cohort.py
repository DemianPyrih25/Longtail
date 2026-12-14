"""Outcome-independent research cohort: megafilter creation-time slices -> daily -> hourly -> SQLite.

Sampling (extends probe/pools.py): one-hour creation-time slices `pool_created_hour_min = h,
pool_created_hour_max = h + 1`, sort `pool_created_at_desc`, up to `PAGES_PER_SLICE` pages of 20.
The slice positions follow a golden-ratio (low-discrepancy) sequence over the age range, so any
prefix of the sequence covers creation times evenly and the build can stop at any pool count.
Neither the slice choice nor the ordering looks at the pool's current state, so the sample is not
selected on the outcome (alive or dead now).

Screening and hourly fetching reuse probe/drawdown.py (`qualifying_span`, `fetch_hourly_span`):
daily OHLCV for every pool (1 call), hourly only for the span where a pool can qualify.

All network access goes through the CoinGecko client's disk cache, and every stage records its
status in the `pools` table, so the build resumes where it stopped.
"""
from __future__ import annotations

import math
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from probe import drawdown as dd
from probe import history
from probe.pools import MAJOR_MINTS, Pool, parse_pool
from probe.shape import clean_candles, data_attributes

from . import store

MEGAFILTER = "/onchain/pools/megafilter"
PAGE_SIZE = 20
PAGES_PER_SLICE = 5
AGE_MIN_H = 8 * 24          # a pool must be >= 7 d old at a start point whose 24 h window is complete
AGE_MAX_H = 240 * 24
GOLDEN = (math.sqrt(5) - 1) / 2

# Fixed data end for the whole study (= the probe's data date, 2026-12-13 04:16 UTC). All hourly spans
# end here, so probe-cached responses are reused and every window used ends before this time.
DATA_END_TS = 1797135367.4422898

# Mints that are never long-tail (stablecoins, SOL and liquid-staked SOL, bridged majors, bluechips).
NOT_LONG_TAIL_MINTS = set(MAJOR_MINTS) | {
    "J1toso1uCk3RLmjorhTtrVwY9HJ7X8V9yYac6Y7kGCPn",   # JitoSOL
    "mSoLzYCxHdYgdzU16g5QSh3i5K3z3KZK7ytfqcJm7So",    # mSOL
    "bSo13r4TkiE4KumL71LsHTPpL2euBYLFx6h9HP3piy1",    # bSOL
    "jupSoLaHXQiZZTSfEWMTRRgpnyFm8f6sZdosWBjx93v",    # JupSOL
    "USD1ttGY1N17NEEHLmELoaybftRBUSErhqYiQzvEmuB",    # USD1
    "2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo",   # PYUSD
    "USDSwr9ApdHk5bvJKMjzff41FfuX8bSxdKcR81vTwcA",    # USDS
    "2u1tszSeqZ3qBWF3uNGPFc8TzMk2tdiwknnRMWGWjGWH",   # USDG
    "7vfCXTUXx5WJV5JADk17DUJ4ksgau7utNKj4b963voxs",   # ETH (Wormhole)
    "3NZ9JMVBmGAqocybic2c7LQCJScmgsAZ6vQqTDzcqmJh",   # WBTC (Wormhole)
    "cbbtcf3aa214zXHbiAZQwf4122FBYbraNdFqgw4iMij",    # cbBTC
    "27G8MtK7VtTcCHkpASjSDdkWWYfoqT6ggEuKidVJidD4",   # JLP
    "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN",    # JUP
}


# ---------------------------------------------------------------------------------------------
# classification
# ---------------------------------------------------------------------------------------------
def classify(p: Pool) -> dict[str, str | None]:
    """Price side, target (long-tail candidate) mint, its symbol and class: longtail | major | stock."""
    side = dd.price_side(p)
    mint = p.quote_token if side == "quote" else p.base_token
    sym = dd.priced_symbol(p, side)
    cls = "major" if mint in NOT_LONG_TAIL_MINTS else dd.symbol_class(sym)
    return {"price_side": side, "target_mint": mint, "priced_symbol": sym, "token_class": cls}


def is_long_tail(mint: str | None, symbol: str | None) -> bool:
    if mint and mint in NOT_LONG_TAIL_MINTS:
        return False
    return dd.symbol_class(symbol or "") == "longtail"


def slice_hours(k: int, lo_h: int = AGE_MIN_H, hi_h: int = AGE_MAX_H) -> int:
    """Age (hours) of the k-th creation slice: golden-ratio sequence over [lo_h, hi_h)."""
    return lo_h + int(((k + 0.5) * GOLDEN % 1.0) * (hi_h - lo_h))


def row_to_pool(r: sqlite3.Row | dict) -> Pool:
    return Pool(address=r["address"], name=r["name"] or "", created_at=r["created_at"] or "",
                created_ts=float(r["created_ts"]), reserve_usd=r["reserve_usd"], volume_24h_usd=r["volume_24h_usd"],
                base_token=r["base_token"], quote_token=r["quote_token"], dex=r["dex"], dead_now=None,
                source="cohort")


# ---------------------------------------------------------------------------------------------
# stage 1: pools
# ---------------------------------------------------------------------------------------------
def fetch_slice(client, k: int, now_ts: float) -> tuple[int, int, list[Pool], dict[str, Any]]:
    lo = slice_hours(k)
    pools: list[Pool] = []
    info: dict[str, Any] = {"pages_ok": 0, "stop": None}
    for page in range(1, PAGES_PER_SLICE + 1):
        q = {"networks": "solana", "pool_created_hour_min": lo, "pool_created_hour_max": lo + 1,
             "sort": "pool_created_at_desc", "page": page}
        try:
            resp = client.get(MEGAFILTER, q)
        except Exception as e:  # ApiError: record and stop this slice
            info["stop"] = f"error {getattr(e, 'status', '?')} at page {page}"
            break
        rows = resp.get("data") if isinstance(resp.get("data"), list) else []
        info["pages_ok"] = page
        for it in rows:
            p = parse_pool(it, f"slice{k}")
            if p is None:
                continue
            age_h = (now_ts - p.created_ts) / 3600
            if lo - 3 <= age_h <= lo + 4:
                pools.append(p)
        if len(rows) < PAGE_SIZE:
            info["stop"] = f"end page {page}"
            break
    else:
        info["stop"] = "page cap"
    return k, lo, pools, info


def collect_pools(con: sqlite3.Connection, client, target: int, workers: int = 4,
                  log: Callable[[str], None] = print) -> int:
    """Add creation slices (in sequence order) until the cohort holds >= target pools."""
    n = con.execute("SELECT COUNT(*) FROM pools").fetchone()[0]
    k = (con.execute("SELECT MAX(k) FROM slices").fetchone()[0] or -1) + 1
    while n < target:
        batch = list(range(k, k + workers * 4))
        k += len(batch)
        now_ts = time.time()
        with ThreadPoolExecutor(workers) as ex:
            results = list(ex.map(lambda kk: fetch_slice(client, kk, now_ts), batch))
        for kk, lo, pools, info in results:
            for p in pools:
                c = classify(p)
                con.execute(
                    "INSERT OR IGNORE INTO pools(address, name, created_ts, created_at, dex, base_token, quote_token,"
                    " reserve_usd, volume_24h_usd, slice_lo_ts, collected_at, price_side, target_mint, priced_symbol,"
                    " token_class) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (p.address, p.name, p.created_ts, p.created_at, p.dex, p.base_token, p.quote_token,
                     p.reserve_usd, p.volume_24h_usd, int(now_ts - (lo + 1) * 3600), int(now_ts),
                     c["price_side"], c["target_mint"], c["priced_symbol"], c["token_class"]))
            con.execute("INSERT OR REPLACE INTO slices(k, lo_h, hi_h, at, pages_ok, rows, stop) VALUES (?,?,?,?,?,?,?)",
                        (kk, lo, lo + 1, int(now_ts), info["pages_ok"], len(pools), info["stop"]))
        con.commit()
        n = con.execute("SELECT COUNT(*) FROM pools").fetchone()[0]
        log(f"  slices {k}, pools {n}, live calls {client.stats()['live_calls_total']}")
    return n


# ---------------------------------------------------------------------------------------------
# stage 2: daily OHLCV (one call per pool, same params as the probe so its cache is reused)
# ---------------------------------------------------------------------------------------------
def daily_params(p: Pool) -> dict[str, Any]:
    return {"aggregate": 1, "limit": history.LIMIT, "currency": "usd", "token": p.ohlcv_token_side}


def fetch_daily_one(client, p: Pool) -> tuple[str, str, list[list[float]]]:
    try:
        resp = client.get(history.ohlcv_path(p.address, "day"), daily_params(p))
    except Exception as e:
        return p.address, f"error {getattr(e, 'status', '?')}", []
    rows = clean_candles(data_attributes(resp).get("ohlcv_list"))
    return p.address, "ok" if rows else "empty", sorted(rows)


def fetch_daily(con: sqlite3.Connection, client, workers: int = 6, chunk: int = 300,
                log: Callable[[str], None] = print, fatal: tuple[type, ...] = ()) -> int:
    con.row_factory = sqlite3.Row
    todo = [row_to_pool(r) for r in con.execute(
        "SELECT * FROM pools WHERE daily_status IS NULL OR daily_status LIKE 'error%' ORDER BY address")]
    con.row_factory = None
    done = 0
    for i in range(0, len(todo), chunk):
        part = todo[i:i + chunk]
        with ThreadPoolExecutor(workers) as ex:
            results = list(ex.map(lambda p: fetch_daily_one(client, p), part))
        for addr, status, rows in results:
            store.put_candles(con, "ohlcv_daily", addr, rows)
            con.execute("UPDATE pools SET daily_status = ?, daily_n = ? WHERE address = ?", (status, len(rows), addr))
        con.commit()
        done += len(part)
        log(f"  daily {done}/{len(todo)}, live calls {client.stats()['live_calls_total']}")
    return done


# ---------------------------------------------------------------------------------------------
# stage 3: screen + hourly OHLCV over the qualifying span
# ---------------------------------------------------------------------------------------------
def screen(con: sqlite3.Connection, data_end: float = DATA_END_TS) -> int:
    con.row_factory = sqlite3.Row
    rows = list(con.execute("SELECT * FROM pools WHERE daily_status = 'ok' AND span_lo IS NULL"
                            " AND (hourly_status IS NULL)"))
    con.row_factory = None
    n = 0
    for r in rows:
        p = row_to_pool(r)
        daily = store.get_candles(con, "ohlcv_daily", p.address)
        span = dd.qualifying_span(p, daily, data_end)
        if span:
            con.execute("UPDATE pools SET span_lo = ?, span_hi = ? WHERE address = ?", (span[0], span[1], p.address))
            n += 1
        else:
            con.execute("UPDATE pools SET hourly_status = 'never_qualifies' WHERE address = ?", (p.address,))
    con.commit()
    return n


def fetch_hourly(con: sqlite3.Connection, client, workers: int = 6, chunk: int = 120,
                 log: Callable[[str], None] = print) -> int:
    con.row_factory = sqlite3.Row
    todo = list(con.execute("SELECT * FROM pools WHERE span_lo IS NOT NULL AND"
                            " (hourly_status IS NULL OR hourly_status LIKE 'error%') ORDER BY address"))
    con.row_factory = None
    done = 0

    def one(r):
        p = row_to_pool(r)
        f = dd.fetch_hourly_span(client, p, int(r["span_lo"]), int(r["span_hi"]), side=r["price_side"])
        return p.address, f

    for i in range(0, len(todo), chunk):
        part = todo[i:i + chunk]
        with ThreadPoolExecutor(workers) as ex:
            results = list(ex.map(one, part))
        for addr, f in results:
            store.put_candles(con, "ohlcv_hourly", addr, f["candles"])
            status = ("error " + f["error"][:60]) if f["error"] and not f["candles"] else "ok"
            con.execute("UPDATE pools SET hourly_status = ?, hourly_calls = ?, hourly_complete = ?,"
                        " covered_from = ?, covered_to = ? WHERE address = ?",
                        (status, f["calls"], int(bool(f["complete"])), f["covered_from"], f["covered_to"], addr))
        con.commit()
        done += len(part)
        log(f"  hourly {done}/{len(todo)}, live calls {client.stats()['live_calls_total']}")
    return done


# ---------------------------------------------------------------------------------------------
# dedupe: one pool per token (sampling unit = token)
# ---------------------------------------------------------------------------------------------
def mark_duplicates(con: sqlite3.Connection) -> int:
    """For tokens with several cohort pools, keep the one with the most hourly candles (ties: earliest)."""
    con.execute("UPDATE pools SET dup_of = NULL")
    rows = con.execute(
        "SELECT p.target_mint, p.address, p.created_ts, (SELECT COUNT(*) FROM ohlcv_hourly h WHERE h.pool = p.address)"
        " FROM pools p WHERE p.target_mint IN (SELECT target_mint FROM pools GROUP BY target_mint HAVING COUNT(*) > 1)"
    ).fetchall()
    by: dict[str, list] = {}
    for mint, addr, cts, nh in rows:
        by.setdefault(mint, []).append((-nh, cts, addr))
    n = 0
    for mint, lst in by.items():
        lst.sort()
        keep = lst[0][2]
        for _, _, addr in lst[1:]:
            con.execute("UPDATE pools SET dup_of = ? WHERE address = ?", (keep, addr))
            n += 1
    con.commit()
    return n


# ---------------------------------------------------------------------------------------------
# the probe's cohort (data/q1_pools.json): also an outcome-independent creation-time sample
# ---------------------------------------------------------------------------------------------
def import_probe_cohort(con: sqlite3.Connection, path) -> int:
    """Add the probe's cohort pools (6 h creation slices, ages 14-180 d on 2026-12-13). Their daily and
    hourly responses are already in the disk cache, so this costs no API calls."""
    import json
    from pathlib import Path
    p = Path(path)
    if not p.exists():
        return 0
    q = json.loads(p.read_text(encoding="utf-8"))
    coh = set(q.get("cohort_addresses") or [])
    n = 0
    for d in q.get("pools") or []:
        if d["address"] not in coh:
            continue
        pool = Pool(**d)
        c = classify(pool)
        cur = con.execute(
            "INSERT OR IGNORE INTO pools(address, name, created_ts, created_at, dex, base_token, quote_token,"
            " reserve_usd, volume_24h_usd, slice_lo_ts, collected_at, price_side, target_mint, priced_symbol,"
            " token_class) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pool.address, pool.name, pool.created_ts, pool.created_at, pool.dex, pool.base_token, pool.quote_token,
             pool.reserve_usd, pool.volume_24h_usd, -1, int(DATA_END_TS), c["price_side"], c["target_mint"],
             c["priced_symbol"], c["token_class"]))
        n += cur.rowcount
    con.commit()
    return n
