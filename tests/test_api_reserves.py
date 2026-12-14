"""The shared reserve_samples table works for the backend sampler, lifeline.rpc.reserves.ReserveSampler
(positional inserts) and lifeline.resolver.collect.sampler_reserves (reads quote_reserve_raw)."""
from pathlib import Path

import pytest

from lifeline.api.db import DB


def test_shared_reserve_table(tmp_path: Path):
    db_path = tmp_path / "lifeline.db"
    db = DB(db_path)
    db.execute("INSERT INTO reserve_samples (pool, ts, token_mint, quote_mint, quote_raw, token_raw) "
               "VALUES ('P1', 100, 'M', 'Q', 5000, 7)")
    rs = pytest.importorskip("lifeline.rpc.reserves")

    class R:
        ok = True
        pool = "P1"

        def other_side(self, mint):
            return "Q", 4000

        def side_amount(self, mint):
            return 9
    rs.ReserveSampler(db_path).record("M", {"P1": R()}, ts=200)
    rows = db.all("SELECT pool, ts, quote_raw, quote_reserve_raw FROM reserve_samples ORDER BY ts")
    assert rows == [{"pool": "P1", "ts": 100, "quote_raw": 5000, "quote_reserve_raw": 5000},
                    {"pool": "P1", "ts": 200, "quote_raw": 4000, "quote_reserve_raw": 4000}]
    collect = pytest.importorskip("lifeline.resolver.collect")
    from lifeline.resolver.types import PolicyView
    pv = PolicyView.from_dict({"policy": "X", "buyer": "B", "mint": "M", "start_ts": 150, "end_ts": 1000,
                               "terms": {"mint": "M", "buyer": "B", "ref_boundary": 0, "ref_price": "1",
                                         "pools": [{"pool": "P1", "weight_ppm": 1000000}]}})
    got = collect.sampler_reserves(pv, 500, db_path=db_path)
    assert [(s.ts, s.quote_reserve_raw) for s in got] == [(100, 5000), (200, 4000)]


def test_migrates_empty_legacy_layout(tmp_path: Path):
    import sqlite3
    p = tmp_path / "x.db"
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE reserve_samples (mint TEXT, pool TEXT, ts INTEGER, quote_reserve_raw TEXT, "
              "reserve_usd TEXT, source TEXT)")
    c.commit()
    c.close()
    db = DB(p)
    cols = [r["name"] for r in db.all("PRAGMA table_xinfo(reserve_samples)")]
    assert "quote_raw" in cols and "quote_reserve_raw" in cols
