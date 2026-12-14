"""Calibration metrics and the train/test split (lifeline/model/calibration.py, dataset.py)."""
import numpy as np
import pytest

from lifeline.model import calibration as cal
from lifeline.model import hazard as Hz
from lifeline.model import premium as P
from lifeline.model.dataset import DAY, SPLIT_TS, Units, cell_counts, train_mask
from lifeline.model.dataset import test_mask as oos_mask


def units(n=200, rate=0.01, seed=0, day0=SPLIT_TS // DAY):
    rng = np.random.default_rng(seed)
    ev = (rng.random(n) < rate).astype(int)
    return Units(pool=np.arange(n) % 20, day=day0 + np.arange(n) // 20, hours=np.full(n, 24.0),
                 age_b=np.arange(n) % 4, vol_b=np.arange(n) % 3, events=ev, book_hit=ev, pool_names=[])


def flat_model(h, up=None):
    m = Hz.fit(np.full((4, 3), 1.0), np.full((4, 3), 100.0))
    for c in m.cells:
        c.mean, c.upper = h, up if up is not None else h
    return m


def test_split_has_a_purge_gap_and_no_overlap():
    days = np.arange(SPLIT_TS // DAY - 5, SPLIT_TS // DAY + 5)
    u = Units(np.zeros(len(days), int), days, np.full(len(days), 24.0), np.zeros(len(days), int),
              np.zeros(len(days), int), np.zeros(len(days), int), np.zeros(len(days), int), [])
    tr, te = train_mask(u), oos_mask(u)
    assert not (tr & te).any()
    assert (days[tr] * DAY + 2 * DAY <= SPLIT_TS).all()       # every train window ended before the split
    assert (days[te] * DAY >= SPLIT_TS).all()
    assert (~tr & ~te).sum() == 1                             # the purge day (2026-11-14)


def test_unit_prob_scales_with_hours():
    p = cal.unit_prob(np.array([0.01, 0.01]), np.array([24.0, 12.0]))
    assert p[0] == pytest.approx(0.01) and p[1] == pytest.approx(1 - 0.99 ** 0.5)


def test_brier_and_loglik_prefer_the_truth():
    u = units(4000, 0.02, seed=1)
    y = (u.events > 0).astype(float)
    good = cal.unit_prob(np.full(len(u), 0.02), u.hours)
    bad = cal.unit_prob(np.full(len(u), 0.10), u.hours)
    assert cal.brier(good, y) < cal.brier(bad, y)
    assert cal.log_lik(good, y) > cal.log_lik(bad, y)


def test_wilson_and_poisson_intervals():
    lo, hi = cal.wilson(0, 100)
    assert lo == 0 and 0.03 < hi < 0.04
    lo, hi = cal.poisson_interval(10)
    assert lo <= 10 <= hi and lo >= 3 and hi <= 17


def test_reliability_bins_cover_all_units():
    u = units(500, 0.02)
    p = np.linspace(0.001, 0.05, 500)
    rel = cal.reliability(p, (u.events > 0).astype(float), n_bins=5)
    assert sum(r["units"] for r in rel) == 500 and len(rel) == 5
    assert all(r["obs_lo"] <= r["obs"] <= r["obs_hi"] for r in rel)


def test_book_loss_ratio_arithmetic():
    u = units(100, 0.0)
    u.book_hit[:2] = 1
    m = flat_model(0.01, 0.02)
    b = cal.book(m, u)
    pr = P.compute(100 * P.USDC, 0.01, 0.02, 1.0)
    assert b["policies"] == 100 and b["payouts"] == 2
    assert b["premium_usdc"] == pytest.approx(100 * pr.premium_raw / P.USDC)
    assert b["loss_ratio"] == pytest.approx(200 / (100 * pr.premium_raw / P.USDC))
    refused = cal.book(flat_model(0.02, 0.06), u)
    assert refused["policies"] == 0 and refused["refused"] == 100


def test_per_cell_and_evaluate_run():
    u = units(600, 0.01, seed=3)
    m = flat_model(0.01, 0.015)
    rows = cal.per_cell(m, u)
    assert sum(r["events"] for r in rows) == int(u.events.sum())
    assert sum(r["pred_events"] for r in rows) == pytest.approx(0.01 * 600)
    ev = cal.evaluate(m, u, 0.01, np.random.default_rng(0))
    assert ev["brier"] == pytest.approx(ev["brier_baseline"])       # same constant rate
    k, n, pools = cell_counts(u)
    assert n.sum() == pytest.approx(600) and k.sum() == u.events.sum()
