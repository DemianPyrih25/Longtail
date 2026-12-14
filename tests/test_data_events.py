"""Event counting and pool-day exposure (lifeline/data/events.py)."""
import sqlite3

import numpy as np

from lifeline.data import events as E
from lifeline.data.cohort import classify, is_long_tail, slice_hours
from probe.pools import Pool

H, D = 3600, 86400
T0 = 1_790_000_000 // D * D


def series(n, hits=(), drop_hit=0.9, age0=10.0, vol=5e3):
    t = T0 + np.arange(n) * H
    drop = np.zeros(n)
    for i in hits:
        drop[i] = drop_hit
    return t, age0 + np.arange(n) / 24, np.full(n, vol), drop


def test_overlapping_hits_are_one_event():
    t, a, v, d = series(72, hits=range(10, 30))        # 20 consecutive hits = one crash
    ev, ex = E.events_and_exposure(t, a, v, d)
    assert len(ev) == 1
    assert ev[0]["hits"] == 20 and ev[0]["t_first"] == T0 + 10 * H


def test_hits_24h_apart_are_two_events_and_23h_apart_one():
    t, a, v, d = series(96, hits=(5, 29))               # exactly 24 h apart
    assert len(E.events_and_exposure(t, a, v, d)[0]) == 2
    t, a, v, d = series(96, hits=(5, 28))               # 23 h apart
    assert len(E.events_and_exposure(t, a, v, d)[0]) == 1


def test_chained_hits_merge():
    t, a, v, d = series(96, hits=(0, 20, 40, 60))       # each < 24 h after the previous
    assert len(E.events_and_exposure(t, a, v, d)[0]) == 1


def test_threshold_is_80_percent():
    t, a, v, d = series(48, hits=(3,), drop_hit=0.79)
    assert E.events_and_exposure(t, a, v, d)[0] == []
    t, a, v, d = series(48, hits=(3,), drop_hit=0.80)
    assert len(E.events_and_exposure(t, a, v, d)[0]) == 1


def test_exposure_in_pool_days_by_utc_day():
    t, a, v, d = series(60, hits=(30,))
    ev, ex = E.events_and_exposure(t, a, v, d)
    assert [e["hours"] for e in ex] == [24, 24, 12]
    assert sum(e["hours"] for e in ex) / 24 == 2.5
    assert [e["events"] for e in ex] == [0, 1, 0]       # event dated in the day of its first hit
    assert ex[1]["book_hit"] == 0                       # first hour of day 2 is not a hit
    assert ev[0]["day"] == ex[1]["day"]


def test_gaps_in_qualifying_time_are_not_exposure():
    t, a, v, d = series(48)
    keep = np.r_[0:10, 30:48]                            # 20 non-qualifying hours removed
    ev, ex = E.events_and_exposure(t[keep], a[keep], v[keep], d[keep])
    assert sum(e["hours"] for e in ex) == 28


def test_cells_from_first_qualifying_hour():
    t, a, v, d = series(48, age0=13.5, vol=2e4)
    ev, ex = E.events_and_exposure(t, a, v, d)
    assert ex[0]["age_b"] == 0 and ex[0]["vol_b"] == 1
    assert ex[1]["age_b"] == 1                           # day 2 starts at age 14.5 d


def test_buckets():
    assert E.age_bucket(7.0) == 0 and E.age_bucket(13.99) == 0 and E.age_bucket(14) == 1
    assert E.age_bucket(30) == 2 and E.age_bucket(90) == 3 and E.age_bucket(6.9) == -1
    assert E.vol_bucket(999) == -1 and E.vol_bucket(1e3) == 0 and E.vol_bucket(1e4) == 1 and E.vol_bucket(1e5) == 2


def test_long_tail_classification():
    sol = "So11111111111111111111111111111111111111112"
    p = Pool("A", "FOO / SOL", "", 0.0, None, None, "MINTFOO", sol, "pumpswap", None, "t")
    c = classify(p)
    assert c["target_mint"] == "MINTFOO" and c["token_class"] == "longtail"
    usdc = Pool("B", "USDC / SOL", "", 0.0, None, None, "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", sol, "x", None, "t")
    assert classify(usdc)["token_class"] == "major"
    assert not is_long_tail("J1toso1uCk3RLmjorhTtrVwY9HJ7X8V9yYac6Y7kGCPn", "JitoSOL")
    assert not is_long_tail("X", "NVDAx") and not is_long_tail("X", "USDT")
    assert is_long_tail("X", "BONKCAT")


def test_slice_sequence_is_spread_and_in_range():
    hs = [slice_hours(k) for k in range(200)]
    assert min(hs) >= 8 * 24 and max(hs) < 240 * 24
    assert len(set(hs)) == 200
    # low discrepancy: every 10% of the range gets roughly 10% of the slices
    counts = np.histogram(hs, bins=10, range=(8 * 24, 240 * 24))[0]
    assert counts.min() >= 15


def test_build_events_on_sqlite(tmp_path):
    from lifeline.data import store
    con = store.connect(tmp_path / "t.db")
    created = T0
    con.execute("INSERT INTO pools(address, name, created_ts, created_at, dex, base_token, quote_token, price_side,"
                " target_mint, priced_symbol, token_class, hourly_status, covered_from, covered_to, span_lo, span_hi)"
                " VALUES ('P','FOO / SOL',?,'','d','FOO','So11111111111111111111111111111111111111112','base','FOO',"
                "'FOO','longtail','ok',?,?,0,0)", (created, created - H, created + 30 * D))
    # flat price with one crash at day 20 (price to 10% for good), volume 100/h
    rows = []
    for k in range(30 * 24):
        px = 1.0 if k < 20 * 24 else 0.1
        rows.append([created + k * H, px, px, px, px, 100.0])
    store.put_candles(con, "ohlcv_hourly", "P", rows)
    s = E.build_events(con, data_end=created + 30 * D)
    assert s["events"] == 1 and s["pools_qualifying"] == 1
    hours = con.execute("SELECT SUM(hours) FROM exposure").fetchone()[0]
    # qualifying from age 7 d (lookback complete) to data end - 24 h
    assert hours == (30 - 7 - 1) * 24 + 1
