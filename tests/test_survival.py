"""Offline tests for the death label and conditional rates (no API key needed)."""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from probe.survival import DAY, build_daily_series, conditional_rates  # noqa: E402

T0 = 1_750_000_000 // DAY * DAY  # some UTC midnight
CREATED = T0 + 3 * 3600


def candles(closes_vols, start=T0):
    return [[start + i * DAY, c, c, c, c, v] for i, (c, v) in enumerate(closes_vols) if c is not None]


def test_alive_pool_never_dies():
    rows = [(1.0, 50_000)] * 40
    s = build_daily_series(candles(rows), CREATED, T0 + 40 * DAY)
    assert s.death_day is None and s.last_day == 39


def test_death_confirmed_on_third_qualifying_day():
    rows = [(1.0, 50_000)] * 5 + [(0.05, 10)] * 10
    s = build_daily_series(candles(rows), CREATED, T0 + 16 * DAY)
    assert s.onset_day == 5 and s.death_day == 7


def test_gap_days_are_filled_as_zero_volume_and_flat_price():
    # pool trades for 5 days, crashes on day 5, then no candles at all (rug + abandoned)
    rows = [(1.0, 50_000)] * 5 + [(0.01, 500)]
    s = build_daily_series(candles(rows), CREATED, T0 + 30 * DAY)
    assert s.last_day == 29 and s.filled[10] and s.volume[10] == 0
    assert s.death_day == 7  # days 5,6,7 qualify


def test_price_drop_without_low_volume_is_not_death():
    rows = [(1.0, 50_000)] * 5 + [(0.05, 5_000)] * 10
    s = build_daily_series(candles(rows), CREATED, T0 + 16 * DAY)
    assert s.death_day is None


def test_low_volume_without_price_drop_is_not_death():
    rows = [(1.0, 50_000)] * 5 + [(0.5, 10)] * 10
    s = build_daily_series(candles(rows), CREATED, T0 + 16 * DAY)
    assert s.death_day is None


def test_hourly_candles_aggregate_to_daily():
    hourly = [[T0 + h * 3600, 1, 1, 1, 1.0, 100.0] for h in range(48)]
    s = build_daily_series(hourly, CREATED, T0 + 3 * DAY)
    assert s.volume[0] == 2400 and s.volume[1] == 2400


def test_conditional_rates_censoring_and_at_risk():
    dies_day7 = build_daily_series(candles([(1.0, 5e4)] * 5 + [(0.01, 0)] * 30), CREATED, T0 + 35 * DAY)
    alive = build_daily_series(candles([(1.0, 5e4)] * 35), CREATED, T0 + 35 * DAY)
    young = build_daily_series(candles([(1.0, 5e4)] * 5), CREATED, T0 + 5 * DAY)  # last_day=4
    out = conditional_rates([(dies_day7, 1.0), (alive, 1.0), (young, 1.0)], event="confirm")
    c = out["overall"]
    # age 3, 7d horizon: dies_day7 (death day 7 <= 10) + alive observed; young censored (3+7 > 4)
    assert c[3][7].n == 2 and c[3][7].events == 1
    assert out["censored"][3][7] == 1
    # age 7: dies_day7 is dead at end of day 7 -> not at risk
    assert c[7][1].n == 1 and c[7][1].events == 0
    assert out["dead_before"][7] == 1
    # age 6, 24h horizon: death at day 7 counts
    out6 = conditional_rates([(dies_day7, 1.0)], ages=(6,), horizons=(1,), event="confirm")
    assert out6["overall"][6][1].events == 1


def test_weights_change_rate():
    dead = build_daily_series(candles([(1.0, 5e4)] * 2 + [(0.01, 0)] * 30), CREATED, T0 + 32 * DAY)
    alive = build_daily_series(candles([(1.0, 5e4)] * 32), CREATED, T0 + 32 * DAY)
    out = conditional_rates([(dead, 3.0), (alive, 1.0)], ages=(1,), horizons=(7,))
    assert math.isclose(out["overall"][1][7].rate, 0.75)


def test_onset_event_dates_death_at_first_qualifying_day():
    # crash on day 5 -> onset 5, confirmed day 7
    s = build_daily_series(candles([(1.0, 5e4)] * 5 + [(0.01, 0)] * 30), CREATED, T0 + 35 * DAY)
    out = conditional_rates([(s, 1.0)], ages=(4,), horizons=(1,))
    assert out["overall"][4][1].events == 1          # onset day 5 <= 4+1
    out_c = conditional_rates([(s, 1.0)], ages=(4,), horizons=(1,), event="confirm")
    assert out_c["overall"][4][1].events == 0        # confirmation only on day 7


def test_onset_needs_two_extra_observed_days():
    s = build_daily_series(candles([(1.0, 5e4)] * 10), CREATED, T0 + 10 * DAY)   # last_day = 9
    out = conditional_rates([(s, 1.0)], ages=(1,), horizons=(7,))
    assert out["overall"][1][7].n == 0 and out["censored"][1][7] == 1        # 1+7+2 > 9
    out_c = conditional_rates([(s, 1.0)], ages=(1,), horizons=(7,), event="confirm")
    assert out_c["overall"][1][7].n == 1


def test_one_candle_rug_with_early_hourly_peak_is_death():
    # day-0 daily close is already post-rug (0.01); hourly closes show the 1.0 pump
    daily = [[T0, 1.0, 1.2, 0.01, 0.01, 50_000]]
    hourly = [[T0 + 3 * 3600, 1, 1, 1, 1.0, 40_000], [T0 + 5 * 3600, 0.01, 0.01, 0.01, 0.01, 10_000]]
    s_no = build_daily_series(daily, CREATED, T0 + 10 * DAY)
    s_yes = build_daily_series(daily, CREATED, T0 + 10 * DAY, early_hourly=hourly)
    assert s_no.death_day is None                    # invisible with daily closes only
    assert s_yes.onset_day == 1 and s_yes.death_day == 3
    assert s_no.day0_wick_ratio and s_no.day0_wick_ratio > 100


def test_abandon_label_ignores_price_but_needs_prior_activity():
    flat = build_daily_series(candles([(1.0, 5e4)] * 5 + [(1.0, 10)] * 10), CREATED, T0 + 15 * DAY)
    assert flat.onset_day is None and flat.abandon_onset_day == 5
    born_dead = build_daily_series(candles([(1.0, 10)] * 15), CREATED, T0 + 15 * DAY)
    assert born_dead.abandon_onset_day is None
