"""Distinct crash events and qualifying exposure in pool-days.

Definitions (docs/PROOF.md):
- A start point is an hour t at which the pool qualifies: age >= 7 d, median of the three trailing 24 h
  volumes >= $1k, a full 24 h window after t before the data end (probe/drawdown.start_points).
- Clean close (CONTRACTS section 6): an hourly close < 50% of the previous traded close that is back
  >= 50% at the next traded close is a bad print and is replaced by the previous close.
- A start point is a hit when the minimum clean close in (t, t + 24 h] is <= 20% of the clean close at t
  (drop >= 80%).
- An EVENT is a run of hits in one pool where consecutive hits are < 24 h apart; it is dated by its
  first hit. Events, not hits, are counted: one crash makes up to 24 overlapping start points hit.
- EXPOSURE is measured in pool-days: qualifying start hours / 24. It is grouped by (pool, UTC day of t);
  the pool-day's cell (age bucket x activity bucket) is the cell of its first qualifying hour, and an
  event belongs to the pool-day of its first hit.
- BOOK POINT of a pool-day: its first qualifying hour. A cover bought there pays if that start point is
  a hit. Used for the simulated loss ratio (one cover per qualifying pool-day).
"""
from __future__ import annotations

import sqlite3
from typing import Any, Callable

import numpy as np

from probe import drawdown as dd

from . import store
from .cohort import row_to_pool

HOUR = 3600
DAY = 86400
THRESHOLD = 0.80
EVENT_GAP_H = 24

AGE_EDGES = [7.0, 14.0, 30.0, 90.0, float("inf")]
AGE_LABELS = ["7-14d", "14-30d", "30-90d", "90d+"]
VOL_EDGES = [1e3, 1e4, 1e5, float("inf")]
VOL_LABELS = ["$1k-10k", "$10k-100k", "$100k+"]


def age_bucket(age_d: float) -> int:
    for j in range(len(AGE_LABELS)):
        if AGE_EDGES[j] <= age_d < AGE_EDGES[j + 1]:
            return j
    return -1


def vol_bucket(vol: float) -> int:
    for j in range(len(VOL_LABELS)):
        if VOL_EDGES[j] <= vol < VOL_EDGES[j + 1]:
            return j
    return -1


def events_and_exposure(t: np.ndarray, age_d: np.ndarray, vol_med: np.ndarray, drop: np.ndarray,
                        threshold: float = THRESHOLD, gap_h: int = EVENT_GAP_H
                        ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Distinct events and per-UTC-day exposure for ONE pool's qualifying start points (sorted by t)."""
    t = np.asarray(t, dtype=np.int64)
    order = np.argsort(t, kind="stable")
    t, age_d, vol_med, drop = t[order], np.asarray(age_d)[order], np.asarray(vol_med)[order], np.asarray(drop)[order]
    hit = drop >= threshold
    # --- exposure by UTC day
    day = t // DAY
    exposure: dict[int, dict[str, Any]] = {}
    for i in range(len(t)):
        d = int(day[i])
        e = exposure.get(d)
        if e is None:
            exposure[d] = e = {"day": d, "hours": 0, "first_t": int(t[i]), "age_d": float(age_d[i]),
                               "vol_med": float(vol_med[i]), "age_b": age_bucket(float(age_d[i])),
                               "vol_b": vol_bucket(float(vol_med[i])), "events": 0,
                               "book_drop": float(drop[i]), "book_hit": int(bool(hit[i]))}
        e["hours"] += 1
    # --- events: chain hits < gap apart
    events: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for i in np.flatnonzero(hit):
        ti = int(t[i])
        if cur is not None and ti - cur["t_last_hit"] < gap_h * HOUR:
            cur["t_last_hit"] = ti
            cur["hits"] += 1
            cur["drop_max"] = max(cur["drop_max"], float(drop[i]))
            continue
        d = int(day[i])
        cur = {"seq": len(events), "t_first": ti, "t_last_hit": ti, "day": d, "drop_max": float(drop[i]),
               "age_d": float(age_d[i]), "vol_med": float(vol_med[i]), "hits": 1,
               "age_b": exposure[d]["age_b"], "vol_b": exposure[d]["vol_b"]}
        events.append(cur)
        exposure[d]["events"] += 1
    return events, [exposure[d] for d in sorted(exposure)]


def build_events(con: sqlite3.Connection, data_end: float, threshold: float = THRESHOLD,
                 log: Callable[[str], None] = print) -> dict[str, Any]:
    con.execute("DELETE FROM events")
    con.execute("DELETE FROM exposure")
    con.row_factory = sqlite3.Row
    rows = list(con.execute("SELECT * FROM pools WHERE hourly_status = 'ok' AND dup_of IS NULL ORDER BY address"))
    con.row_factory = None
    n_q = n_ev = 0
    pool_days = 0.0
    for k, r in enumerate(rows):
        p = row_to_pool(r)
        candles = store.get_candles(con, "ohlcv_hourly", p.address)
        sp = dd.start_points(p, candles, int(r["covered_from"]), int(r["covered_to"]), data_end)
        if sp is None:
            continue
        evs, exp = events_and_exposure(sp["t"], sp["age_d"], sp["vol_med"], sp["drop_robust"], threshold)
        n_q += 1
        n_ev += len(evs)
        pool_days += sum(e["hours"] for e in exp) / 24
        con.executemany(
            "INSERT INTO events(pool, seq, t_first, t_last_hit, day, drop_max, age_d, vol_med, age_b, vol_b, hits)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [(p.address, e["seq"], e["t_first"], e["t_last_hit"], e["day"], e["drop_max"], e["age_d"], e["vol_med"],
              e["age_b"], e["vol_b"], e["hits"]) for e in evs])
        con.executemany(
            "INSERT INTO exposure(pool, day, hours, first_t, age_d, vol_med, age_b, vol_b, events, book_drop, book_hit)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [(p.address, e["day"], e["hours"], e["first_t"], e["age_d"], e["vol_med"], e["age_b"], e["vol_b"],
              e["events"], e["book_drop"], e["book_hit"]) for e in exp])
        if (k + 1) % 200 == 0:
            log(f"  events {k + 1}/{len(rows)}")
    con.commit()
    return summarize(con) | {"pools_with_hourly": len(rows), "threshold": threshold}


def summarize(con: sqlite3.Connection) -> dict[str, Any]:
    q = lambda sql: con.execute(sql).fetchone()  # noqa: E731
    lt = "JOIN pools p ON p.address = x.pool WHERE p.token_class = 'longtail'"
    return {
        "pools": q("SELECT COUNT(*) FROM pools")[0],
        "pools_daily_ok": q("SELECT COUNT(*) FROM pools WHERE daily_status = 'ok'")[0],
        "pools_daily_empty": q("SELECT COUNT(*) FROM pools WHERE daily_status = 'empty'")[0],
        "pools_daily_error": q("SELECT COUNT(*) FROM pools WHERE daily_status LIKE 'error%'")[0],
        "pools_can_qualify": q("SELECT COUNT(*) FROM pools WHERE span_lo IS NOT NULL")[0],
        "pools_hourly_ok": q("SELECT COUNT(*) FROM pools WHERE hourly_status = 'ok'")[0],
        "pools_hourly_incomplete": q("SELECT COUNT(*) FROM pools WHERE hourly_status = 'ok' AND hourly_complete = 0")[0],
        "duplicate_token_pools": q("SELECT COUNT(*) FROM pools WHERE dup_of IS NOT NULL")[0],
        "pools_qualifying": q("SELECT COUNT(DISTINCT pool) FROM exposure")[0],
        "pool_days": round(q("SELECT COALESCE(SUM(hours), 0) FROM exposure")[0] / 24, 1),
        "pool_day_units": q("SELECT COUNT(*) FROM exposure")[0],
        "events": q("SELECT COUNT(*) FROM events")[0],
        "pools_with_event": q("SELECT COUNT(DISTINCT pool) FROM events")[0],
        "longtail_pools_qualifying": q(f"SELECT COUNT(DISTINCT x.pool) FROM exposure x {lt}")[0],
        "longtail_pool_days": round((q(f"SELECT COALESCE(SUM(x.hours), 0) FROM exposure x {lt}")[0]) / 24, 1),
        "longtail_events": q(f"SELECT COUNT(*) FROM events x {lt}")[0],
    }
