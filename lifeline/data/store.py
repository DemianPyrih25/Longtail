"""SQLite store for the research cohort (data/lifeline.db).

Tables (all times unix seconds UTC):
  pools         one row per cohort pool (megafilter snapshot + classification + fetch status)
  ohlcv_daily   daily candles per pool (pool, ts, o, h, l, c, v)
  ohlcv_hourly  hourly candles per pool, only over the span where the pool can qualify
  events        distinct >= 80% clean-close crash events (one row per event)
  exposure      qualifying exposure per (pool, UTC day): hours / 24 = pool-days, cell, book point
  slices        megafilter creation-time slices already collected (resumability)
  meta          key/value (data end, collection times, counts)
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[2]
DB_PATH = ROOT / "data" / "lifeline.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS pools (
  address TEXT PRIMARY KEY,
  name TEXT, created_ts REAL, created_at TEXT, dex TEXT,
  base_token TEXT, quote_token TEXT, reserve_usd REAL, volume_24h_usd REAL,
  slice_lo_ts INTEGER, collected_at INTEGER,
  price_side TEXT, target_mint TEXT, priced_symbol TEXT, token_class TEXT,
  daily_status TEXT, daily_n INTEGER,
  span_lo INTEGER, span_hi INTEGER,
  hourly_status TEXT, hourly_calls INTEGER, hourly_complete INTEGER,
  covered_from INTEGER, covered_to INTEGER,
  dup_of TEXT
);
CREATE TABLE IF NOT EXISTS ohlcv_daily (
  pool TEXT, ts INTEGER, o REAL, h REAL, l REAL, c REAL, v REAL, PRIMARY KEY (pool, ts)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ohlcv_hourly (
  pool TEXT, ts INTEGER, o REAL, h REAL, l REAL, c REAL, v REAL, PRIMARY KEY (pool, ts)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS events (
  pool TEXT, seq INTEGER, t_first INTEGER, t_last_hit INTEGER, day INTEGER,
  drop_max REAL, age_d REAL, vol_med REAL, age_b INTEGER, vol_b INTEGER, hits INTEGER,
  PRIMARY KEY (pool, seq)
);
CREATE TABLE IF NOT EXISTS exposure (
  pool TEXT, day INTEGER, hours INTEGER, first_t INTEGER, age_d REAL, vol_med REAL,
  age_b INTEGER, vol_b INTEGER, events INTEGER, book_drop REAL, book_hit INTEGER,
  PRIMARY KEY (pool, day)
);
CREATE TABLE IF NOT EXISTS slices (
  k INTEGER PRIMARY KEY, lo_h INTEGER, hi_h INTEGER, at INTEGER, pages_ok INTEGER, rows INTEGER, stop TEXT
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def connect(path: Path | str = DB_PATH) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=60)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.executescript(SCHEMA)
    return con


def set_meta(con: sqlite3.Connection, key: str, value: Any) -> None:
    con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, json.dumps(value)))


def get_meta(con: sqlite3.Connection, key: str, default: Any = None) -> Any:
    row = con.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def put_candles(con: sqlite3.Connection, table: str, pool: str, candles: Iterable[list[float]]) -> int:
    assert table in ("ohlcv_daily", "ohlcv_hourly")
    rows = [(pool, int(c[0]), c[1], c[2], c[3], c[4], c[5]) for c in candles]
    con.executemany(f"INSERT OR REPLACE INTO {table}(pool, ts, o, h, l, c, v) VALUES (?,?,?,?,?,?,?)", rows)
    return len(rows)


def get_candles(con: sqlite3.Connection, table: str, pool: str) -> list[list[float]]:
    assert table in ("ohlcv_daily", "ohlcv_hourly")
    return [list(r) for r in con.execute(
        f"SELECT ts, o, h, l, c, v FROM {table} WHERE pool = ? ORDER BY ts", (pool,))]
