"""SQLite tables of the backend service (data/lifeline.db; the research cohort tables share the file).

All times unix seconds UTC. USDC amounts raw u64 (6 decimals). Hazards stored as decimal strings.
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable

from ..codec.keys import ROOT

DB_PATH = ROOT / "data" / "lifeline.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS quotes (
  quote_id TEXT PRIMARY KEY,           -- UUIDv7 string
  created_at INTEGER NOT NULL,
  mint TEXT NOT NULL, buyer TEXT NOT NULL, tier TEXT, symbol TEXT,
  cover_usdc INTEGER, premium_usdc INTEGER,
  hazard TEXT, hazard_upper TEXT,      -- predicted P(event in 24h), decimal strings
  model_version TEXT, flags INTEGER DEFAULT 0,
  house INTEGER DEFAULT 0,             -- 1 = HOUSE shadow quote (no purchase)
  stub INTEGER DEFAULT 0,              -- 1 = temporary stub pricer, not the fitted model
  status TEXT NOT NULL,                -- quoted | refused | bought | lapsed
  refusal_code INTEGER, refusal_text TEXT,
  issued_at INTEGER, expires_at INTEGER,
  terms_json TEXT,                     -- private until the policy settles (contains the salt)
  terms_commit TEXT, message_hex TEXT, signature_hex TEXT,
  breakdown_json TEXT
);
CREATE INDEX IF NOT EXISTS quotes_created ON quotes(created_at);
CREATE TABLE IF NOT EXISTS policies (
  quote_id TEXT PRIMARY KEY,
  policy_pda TEXT, buyer TEXT, mint TEXT, vault TEXT, tier TEXT,
  cover_usdc INTEGER, premium_usdc INTEGER,
  start_ts INTEGER, end_ts INTEGER,
  house INTEGER DEFAULT 0,             -- 1 = shadow policy behind a HOUSE quote (settled offchain only)
  buy_tx TEXT, confirmed_at INTEGER,
  status TEXT NOT NULL,                -- active | payout | no_event | refused | claimed | expired
  verdict TEXT, verdict_code INTEGER, rule_version TEXT, decided_at INTEGER, evidence_commit TEXT,
  settle_tx TEXT, delay_count INTEGER DEFAULT 0, next_attempt_at INTEGER DEFAULT 0, last_error TEXT
);
CREATE INDEX IF NOT EXISTS policies_status ON policies(status);
CREATE TABLE IF NOT EXISTS verdicts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  quote_id TEXT NOT NULL, attempt INTEGER NOT NULL,
  verdict TEXT NOT NULL, code INTEGER, rule_version TEXT, decided_at INTEGER,
  evidence_commit TEXT, evidence_json TEXT, message_hex TEXT, signature_hex TEXT,
  tx_sig TEXT, posted INTEGER DEFAULT 0, created_at INTEGER,
  samples_json TEXT                    -- reserve samples the resolver saw (for `lifeline verify`)
);
CREATE TABLE IF NOT EXISTS book_records (
  id TEXT PRIMARY KEY,                 -- q:<quote_id> | p:<quote_id> | v:<quote_id>
  kind INTEGER NOT NULL,               -- 1 quote, 2 policy, 3 verdict
  created_at INTEGER NOT NULL,
  record_json TEXT NOT NULL,           -- canonical JSON (exact leaf preimage after the 0x00 prefix)
  leaf_hex TEXT NOT NULL,
  commit_seq INTEGER, leaf_index INTEGER
);
CREATE INDEX IF NOT EXISTS book_records_uncommitted ON book_records(kind, commit_seq);
CREATE TABLE IF NOT EXISTS book_commits (
  seq INTEGER PRIMARY KEY,
  kind INTEGER NOT NULL, root_hex TEXT NOT NULL, count INTEGER NOT NULL,
  from_ts INTEGER NOT NULL, to_ts INTEGER NOT NULL, created_at INTEGER NOT NULL,
  status TEXT NOT NULL,                -- pending | onchain
  tx_sig TEXT, book_pda TEXT, attempts INTEGER DEFAULT 0, last_error TEXT,
  outcome_deadline INTEGER,            -- earliest end of a 24h window any record in this commit covers
  anchored_at INTEGER                  -- BookCommit.committed_at (onchain clock) once anchored
);
CREATE TABLE IF NOT EXISTS faucet_grants (
  wallet TEXT NOT NULL, ts INTEGER NOT NULL, amount INTEGER, tx_sig TEXT
);
CREATE TABLE IF NOT EXISTS service_meta (key TEXT PRIMARY KEY, value TEXT);
"""

# reserve_samples is SHARED: lifeline.rpc.reserves.ReserveSampler writes it positionally
# (pool, ts, token_mint, quote_mint, quote_raw, token_raw) and lifeline.resolver.collect reads
# `quote_reserve_raw`. The VIRTUAL generated column serves both without touching either module
# (generated columns are skipped by positional INSERT ... VALUES).
RESERVE_SCHEMA = """
CREATE TABLE IF NOT EXISTS reserve_samples (
  pool TEXT, ts INTEGER, token_mint TEXT, quote_mint TEXT, quote_raw INTEGER, token_raw INTEGER,
  quote_reserve_raw INTEGER GENERATED ALWAYS AS (quote_raw) VIRTUAL,
  PRIMARY KEY (pool, ts)
);
"""


def ensure_reserve_table(conn: sqlite3.Connection) -> None:
    cols = [r[1] for r in conn.execute("PRAGMA table_xinfo(reserve_samples)").fetchall()]
    if cols and "quote_raw" not in cols:
        # an early backend-only layout; drop it only if empty
        if conn.execute("SELECT COUNT(*) FROM reserve_samples").fetchone()[0] == 0:
            conn.execute("DROP TABLE reserve_samples")
            cols = []
        else:
            raise RuntimeError("reserve_samples has an unexpected non-empty layout")
    if not cols:
        conn.executescript(RESERVE_SCHEMA)
    elif "quote_reserve_raw" not in cols:
        conn.execute("ALTER TABLE reserve_samples ADD COLUMN quote_reserve_raw INTEGER "
                     "GENERATED ALWAYS AS (quote_raw) VIRTUAL")


class DB:
    def __init__(self, path: str | Path = DB_PATH):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            if self.path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=30000")
            self._conn.executescript(SCHEMA)
            ensure_reserve_table(self._conn)
            vcols = [r[1] for r in self._conn.execute("PRAGMA table_info(verdicts)").fetchall()]
            if "samples_json" not in vcols:
                self._conn.execute("ALTER TABLE verdicts ADD COLUMN samples_json TEXT")
            ccols = [r[1] for r in self._conn.execute("PRAGMA table_info(book_commits)").fetchall()]
            for col in ("outcome_deadline", "anchored_at"):
                if col not in ccols:
                    self._conn.execute(f"ALTER TABLE book_commits ADD COLUMN {col} INTEGER")
            self._conn.commit()

    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, tuple(params))
            self._conn.commit()
            return cur

    def all(self, sql: str, params: Iterable[Any] = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, tuple(params)).fetchall()]

    def one(self, sql: str, params: Iterable[Any] = ()) -> dict | None:
        with self._lock:
            r = self._conn.execute(sql, tuple(params)).fetchone()
            return dict(r) if r else None

    def insert(self, table: str, row: dict, or_ignore: bool = False) -> None:
        cols = ",".join(row)
        qs = ",".join("?" * len(row))
        verb = "INSERT OR IGNORE" if or_ignore else "INSERT"
        self.execute(f"{verb} INTO {table} ({cols}) VALUES ({qs})", row.values())

    def update(self, table: str, key: str, key_val: Any, fields: dict) -> None:
        sets = ",".join(f"{k}=?" for k in fields)
        self.execute(f"UPDATE {table} SET {sets} WHERE {key}=?", [*fields.values(), key_val])

    def transaction(self):
        """`with db.transaction() as c:` — atomic multi-statement write."""
        db = self

        class _Tx:
            def __enter__(self):
                db._lock.acquire()
                db._conn.execute("BEGIN IMMEDIATE")
                return db._conn

            def __exit__(self, et, ev, tb):
                try:
                    if et is None:
                        db._conn.commit()
                    else:
                        db._conn.rollback()
                finally:
                    db._lock.release()
                return False
        return _Tx()

    def meta_get(self, key: str, default: str | None = None) -> str | None:
        r = self.one("SELECT value FROM service_meta WHERE key=?", [key])
        return r["value"] if r else default

    def meta_set(self, key: str, value: str) -> None:
        self.execute("INSERT OR REPLACE INTO service_meta (key, value) VALUES (?, ?)", [key, value])
