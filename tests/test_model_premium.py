"""Premium formula and model refusal thresholds (lifeline/model/premium.py)."""
import pytest

from lifeline.model import premium as P

U = P.USDC


def test_formula_worked_example():
    # h = 1%, upper = 2%: risk 1.5%, capital 0.25%, net 1.75%, gross 1.75%/0.9 = 1.9444% -> 1.95 USDC on 100
    p = P.compute(100 * U, 0.01, 0.02, 1.0)
    assert p.risk_rate == pytest.approx(0.015)
    assert p.capital_rate == pytest.approx(0.0025)
    assert p.premium_raw == 1_950_000
    assert p.fee_raw == 195_000 and p.vault_raw == 1_755_000
    assert p.refuse_code is None and not p.floor_binds


def test_signal_multiplier_scales_and_must_be_at_least_one():
    a = P.compute(1000 * U, 0.005, 0.008, 1.0)
    b = P.compute(1000 * U, 0.005, 0.008, 1.5)
    assert b.premium_raw > a.premium_raw
    with pytest.raises(ValueError):
        P.compute(1000 * U, 0.005, 0.008, 0.9)


def test_min_premium_floor_and_cent_rounding():
    p = P.compute(25 * U, 0.001, 0.002, 1.0)
    assert p.premium_raw == P.MIN_PREMIUM_RAW and p.floor_binds
    q = P.compute(333 * U, 0.0071, 0.011, 1.0)
    assert q.premium_raw % P.PREMIUM_TICK_RAW == 0
    exact = 333 * U * (0.0071 * 1.5 + 0.25 * (0.011 - 0.0071)) / 0.9
    assert exact <= q.premium_raw < exact + P.PREMIUM_TICK_RAW


def test_refuse_uncertain_and_too_expensive():
    assert P.compute(100 * U, 0.02, 0.051, 1.0).refuse_code == 2001
    assert P.compute(100 * U, 0.02, 0.04, 1.0).refuse_code is None      # (3% + 0.5%) / 0.9 = 3.89%
    assert P.compute(100 * U, 0.025, 0.04, 1.0).refuse_code == 2002     # (3.75% + 0.375%) / 0.9 = 4.58%
    assert P.compute(100 * U, 0.02, 0.04, 1.2).refuse_code == 2002
    assert P.compute(100 * U, 0.01, 0.02, 1.0).refuse_code is None


def test_monotone_in_hazard_cover_and_signals():
    base = P.compute(500 * U, 0.004, 0.009, 1.0).premium_raw
    assert P.compute(500 * U, 0.005, 0.009, 1.0).premium_raw >= base
    assert P.compute(600 * U, 0.004, 0.009, 1.0).premium_raw >= base
    assert P.compute(500 * U, 0.004, 0.009, 1.01).premium_raw >= base


def test_bad_inputs():
    with pytest.raises(ValueError):
        P.compute(0, 0.01, 0.02)
    with pytest.raises(ValueError):
        P.compute(100 * U, 0.03, 0.02)
