"""24h drawdown start points, buckets, screening and hourly span paging (synthetic data)."""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from probe import drawdown as dd  # noqa: E402
from probe.client import ApiError  # noqa: E402
from probe.pools import Pool  # noqa: E402

H, D = 3600, 86400
T0 = 1_700_000_000 // D * D          # creation at a UTC midnight


def pool(created=T0):
    return Pool(address="P", name="X / SOL", created_at="", created_ts=float(created), reserve_usd=None,
                volume_24h_usd=None, base_token="X", quote_token="So11111111111111111111111111111111111111112",
                dex="d", dead_now=None, source="t")


def candles(n_hours, price=lambda k: 1.0, vol=lambda k: 100.0, start=T0, skip=()):
    return [[start + k * H, price(k), price(k), price(k), price(k), vol(k)]
            for k in range(n_hours) if k not in skip]


def run(cs, n_hours, created=T0, covered_from=None):
    end = T0 + n_hours * H
    return dd.start_points(pool(created), cs, covered_from if covered_from is not None else created - H, end, end)


def test_flat_price_never_drops_and_age_starts_at_7d():
    sp = run(candles(20 * 24), 20 * 24)
    assert sp is not None
    assert np.all(sp["drop"] == 0)
    assert sp["age_d"].min() == 7.0                    # first t is exactly age 7d
    # last t must leave a full 24h window before the data end
    assert sp["t"].max() == T0 + 20 * D - 24 * H
    assert len(sp["t"]) == (20 - 7 - 1) * 24 + 1


def test_crash_hits_exactly_the_24_preceding_start_points():
    crash = 10 * 24 + 5                                  # hour index whose close is the crash
    price = lambda k: 1.0 if k < crash else 0.1          # noqa: E731
    sp = run(candles(20 * 24, price=price), 20 * 24)
    hit = sp["drop"] >= 0.8
    # t = end of hour i; window = closes of hours i+1..i+24 -> hit iff crash-24 <= i <= crash-1
    t_hit = sp["t"][hit]
    assert len(t_hit) == 24
    assert t_hit.min() == T0 + (crash - 24 + 1) * H and t_hit.max() == T0 + crash * H
    assert np.isclose(sp["drop"][hit], 0.9).all()
    pid = np.zeros(len(sp["t"]), dtype=int)
    assert dd.episodes(pid, sp["t"], hit) == 1
    # after the crash the price stays at 0.1 -> no further drops from the new level
    assert not hit[sp["t"] > T0 + crash * H].any()


def test_volume_filter_uses_median_of_three_24h_blocks():
    # 30/h = $720/day: never qualifies
    assert run(candles(20 * 24, vol=lambda k: 30.0), 20 * 24) is None
    # one huge hour then silence: only one 24h block is ever non-zero -> median 0
    vol = lambda k: 1e6 if k == 8 * 24 else 0.0   # noqa: E731
    assert run(candles(20 * 24, vol=vol), 20 * 24) is None
    # two active days give a median >= $1k only while both are in the 72h lookback
    vol2 = lambda k: 2_000.0 / 24 if 8 * 24 <= k < 10 * 24 else 0.0   # noqa: E731
    sp = run(candles(20 * 24, vol=vol2), 20 * 24)
    assert sp is not None and np.all(sp["vol_med"] >= 1000)
    # active hours 192..239; 2 of 3 blocks >= $1k (>= 12h of the active period each) <=> t in [9.5d, 11.5d]
    assert sp["t"].min() == T0 + 9 * D + 12 * H and sp["t"].max() == T0 + 11 * D + 12 * H


def test_gaps_are_forward_filled_not_crashes():
    skip = set(range(9 * 24, 9 * 24 + 10))
    sp = run(candles(20 * 24, skip=skip), 20 * 24)
    assert np.all(sp["drop"] == 0)


def test_buckets_and_aggregate():
    vals = np.array([7.0, 13.9, 14.0, 89.9, 90.0, 500.0])
    assert list(dd.bucket_index(vals, dd.AGE_BUCKETS)) == [0, 0, 1, 2, 3, 3]
    assert list(dd.bucket_index(np.array([999, 1000, 9999, 10000, 1e5, 1e9]), dd.VOL_BUCKETS)) == [-1, 0, 0, 1, 2, 2]
    crash = 10 * 24 + 5
    sp = run(candles(20 * 24, price=lambda k: 1.0 if k < crash else 0.1, vol=lambda k: 1000.0), 20 * 24)
    rows = dd.concat([(0, sp), (1, run(candles(20 * 24, vol=lambda k: 1000.0), 20 * 24))])
    agg = dd.aggregate(rows, np.random.default_rng(0), n_boot=200)
    o = agg["overall"]
    assert o["pools"] == 2 and o["p80_hits"] == 24 and o["p80_episodes"] == 1
    assert np.isclose(o["p80"], 24 / o["n_t"])
    assert o["p80_still_down_at_24h"] == 1.0
    assert agg["by_vol"]["$10k-100k"]["n_t"] == o["n_t"]          # 24k/day


def test_lookback_must_be_inside_covered_span():
    # creation not covered: hourly data known complete only from day 9 -> first t is day 12
    cs = candles(20 * 24, start=T0)
    sp = run([c for c in cs if c[0] >= T0 + 9 * D], 20 * 24, covered_from=T0 + 9 * D)
    assert sp["t"].min() >= T0 + 12 * D


def test_qualifying_span_screen():
    p = pool()
    daily_dead = [[T0 + d * D, 1, 1, 1, 1, 100.0] for d in range(30)]
    assert dd.qualifying_span(p, daily_dead, T0 + 60 * D) is None
    daily = [[T0 + d * D, 1, 1, 1, 1, 5000.0 if 10 <= d <= 15 else 0.0] for d in range(30)]
    lo, hi = dd.qualifying_span(p, daily, T0 + 60 * D)
    assert lo <= T0 + 10 * D - 72 * H and hi >= T0 + 16 * D + 48 * H + 24 * H
    # the API returns candles newest-first: same span
    assert dd.qualifying_span(p, daily[::-1], T0 + 60 * D) == (lo, hi)


class SpanClient:
    """Window semantics: before_timestamp=B returns non-empty candles in (B - 1000h, B]."""

    def __init__(self, cs):
        self.cs = cs
        self.calls = 0

    def get(self, path, params):
        self.calls += 1
        b = params["before_timestamp"]
        rows = [c for c in self.cs if b - 1000 * H < c[0] <= b]
        return {"data": {"attributes": {"ohlcv_list": sorted(rows, reverse=True)}}}


def test_fetch_hourly_span_pages_to_lo():
    cs = candles(100 * 24, skip=set(range(30 * 24, 70 * 24)))     # a 40-day silent stretch
    c = SpanClient(cs)
    lo, hi = T0 + 5 * D, T0 + 99 * D
    f = dd.fetch_hourly_span(c, pool(), lo, hi)
    assert f["complete"] and f["error"] is None
    want = [x for x in cs if lo <= x[0] <= hi]
    got = [x for x in f["candles"] if lo <= x[0] <= hi]
    assert got == want


def test_fetch_hourly_span_error():
    class Bad:
        def get(self, path, params):
            raise ApiError(404, path, "nope")
    f = dd.fetch_hourly_span(Bad(), pool(), T0, T0 + 10 * D)
    assert f["error"] and not f["complete"] and f["candles"] == []


def test_events_merge_hits_less_than_24h_apart():
    pid = np.zeros(6, dtype=int)
    t = np.array([0, 1, 2, 10, 40, 41]) * H          # gap 2->10h stays one event; 10->40h (30h) splits
    hit = np.ones(6, dtype=bool)
    ev = dd.event_ids(pid, t, hit)
    assert list(ev) == [0, 0, 0, 0, 1, 1]
    assert dd.episodes(np.array([0, 0, 1]), np.array([0, H, 0]), np.ones(3, dtype=bool)) == 2


def test_single_print_reversal_is_removed_in_clean_close_only():
    glitch = 10 * 24
    price = lambda k: 0.01 if k == glitch else 1.0                       # noqa: E731
    sp = run(candles(20 * 24, price=price, vol=lambda k: 1000.0), 20 * 24)
    assert (sp["drop"] >= 0.8).sum() == 24                                # literal definition counts it
    assert np.all(sp["drop_robust"] == 0)                                 # clean close does not
    # a real crash that stays down is kept by the clean close
    sp2 = run(candles(20 * 24, price=lambda k: 1.0 if k < glitch else 0.01, vol=lambda k: 1000.0), 20 * 24)
    assert (sp2["drop_robust"] >= 0.8).sum() == 24


def test_price_side_for_bridged_majors():
    def mk(name, base="B", quote="Q"):
        p = pool()
        p.name, p.base_token, p.quote_token = name, base, quote
        return p
    assert dd.price_side(mk("AVAX / AVAXCHAN")) == "quote"
    assert dd.price_side(mk("wXMR / MONEKO")) == "quote"
    assert dd.price_side(mk("PEPE / AVAX")) == "base"
    assert dd.price_side(mk("ETH / USDC")) == "base"                      # both majors: unchanged
    assert dd.symbol_class("NVDAx") == "stock" and dd.symbol_class("USDT-TRC20") == "major"
    assert dd.symbol_class("BONK") == "longtail"


def test_zero_hit_cells_get_rule_of_three_bound_and_period_compare_runs():
    sp = run(candles(40 * 24, vol=lambda k: 1000.0), 40 * 24)
    rows = dd.concat([(0, sp), (1, run(candles(40 * 24, vol=lambda k: 1000.0), 40 * 24))])
    agg = dd.aggregate(rows, np.random.default_rng(0), n_boot=200)
    o = agg["overall"]
    assert o["p80"] == 0 and o["p80_ci_kind"] == "rule_of_three" and 0 < o["p80_ci"][1] <= 1
    pc = dd.period_compare(rows, rows["t"] >= rows["t"].max() - 10 * D, np.random.default_rng(0), n_boot=200)
    assert pc["overall"]["early_n"] + pc["overall"]["recent_n"] == o["n_t"]
