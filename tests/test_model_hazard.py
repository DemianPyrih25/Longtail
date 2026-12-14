"""Beta-binomial empirical Bayes fit (lifeline/model/hazard.py)."""
import math

import numpy as np
from scipy import stats

from lifeline.model import hazard as Hz


def test_log_bb_matches_scipy_for_integer_n():
    for k, n, a, b in [(0, 10, 1.0, 50.0), (3, 40, 2.5, 100.0), (7, 7, 0.5, 0.5)]:
        assert math.isclose(float(Hz.log_bb(k, n, a, b)), stats.betabinom.logpmf(k, n, a, b), rel_tol=1e-9)


def test_log_bb_sums_to_one():
    n, a, b = 30, 1.5, 20.0
    tot = sum(math.exp(float(Hz.log_bb(k, n, a, b))) for k in range(n + 1))
    assert math.isclose(tot, 1.0, rel_tol=1e-9)


def test_concentration_recovers_heterogeneity():
    rng = np.random.default_rng(0)
    s_true, m = 400.0, 0.01
    h = rng.beta(m * s_true, (1 - m) * s_true, size=400)
    n = np.full(400, 2000.0)
    k = rng.binomial(2000, h)
    s, at_bound = Hz.fit_concentration(k, n, np.full(400, m))
    assert not at_bound
    assert 200 < s < 800


def test_homogeneous_data_pools_completely():
    k = np.array([10, 10, 10, 10.0])
    n = np.array([1000, 1000, 1000, 1000.0])
    s, at_bound = Hz.fit_concentration(k, n, np.full(4, 0.01))
    assert s > 1e4


def fit_demo():
    k = np.array([[4, 6, 4], [3, 6, 1], [2, 1, 1], [1, 1, 0]], dtype=float)
    n = np.array([[300, 200, 100], [430, 270, 190], [730, 400, 390], [35, 100, 90]], dtype=float)
    return Hz.fit(k, n), k, n


def test_fit_shrinks_cells_toward_age_mean_and_bounds_order():
    m, k, n = fit_demo()
    for c in m.cells:
        assert 0 < c.mean < c.upper < 1
        lo, hi = sorted([c.raw_rate, c.prior_mean])
        assert lo - 1e-12 <= c.mean <= hi + 1e-12          # posterior mean between raw rate and prior mean
        assert 0 <= c.shrink_weight <= 1
    # zero-event cell is not priced at zero and its upper bound is positive
    z = m.cell(3, 2)
    assert z.events == 0 and z.mean > 0 and z.upper > z.mean


def test_age_marginal_between_global_and_raw():
    m, k, n = fit_demo()
    g = m.global_rate
    for a in m.age:
        lo, hi = sorted([g, a["raw_rate"]])
        assert lo - 1e-12 <= a["mean"] <= hi + 1e-12


def test_more_exposure_tightens_upper_bound():
    k = np.full((4, 3), 2.0)
    n = np.full((4, 3), 200.0)
    m1 = Hz.fit(k, n)
    m2 = Hz.fit(k * 10, n * 10)
    assert m2.cell(0, 0).upper - m2.cell(0, 0).mean < m1.cell(0, 0).upper - m1.cell(0, 0).mean


def test_save_load_roundtrip(tmp_path):
    m, _, _ = fit_demo()
    p = tmp_path / "m.json"
    m.save(p)
    m2 = Hz.HazardModel.load(p)
    assert m2.model_version == Hz.MODEL_VERSION
    assert m2.cell(1, 1).upper == m.cell(1, 1).upper


def test_counts_from_rows_skips_bad_buckets():
    k, n = Hz.counts_from_rows([(0, 0, 1.5, 1), (0, 0, 0.5, 0), (-1, 0, 9, 9), (3, 2, 2.0, 1)])
    assert k[0, 0] == 1 and n[0, 0] == 2.0 and k[3, 2] == 1 and k.sum() == 2


# --- leave-cell-out cell prior (each cell's own data is used exactly once) ---

def test_cell_prior_excludes_own_data():
    m, k, n = fit_demo()
    for c in m.cells:
        a, v = c.age_b, c.vol_b
        others = [vv for vv in range(k.shape[1]) if vv != v]
        k_o, n_o = k[a, others].sum(), n[a, others].sum()
        expect = (m.global_rate * m.s0 + k_o) / (m.s0 + n_o)
        assert math.isclose(c.prior_mean, expect, rel_tol=1e-9)
        assert c.prior_conc <= m.s0 + n_o + 1e-9           # never stronger than the rest of the age group


def test_no_double_count_when_s1_at_bound_cells_equal_age_posterior():
    # homogeneous within each age group -> no between-cell spread -> s1 at the upper bound
    k = np.array([[20, 20, 20], [6, 6, 6], [2, 2, 2], [1, 1, 1]], dtype=float)
    n = np.full((4, 3), 1000.0)
    m = Hz.fit(k, n)
    assert m.s1_at_bound and m.age_only
    for c in m.cells:
        age = m.age[c.age_b]
        assert math.isclose(c.mean, age["mean"], rel_tol=1e-9)
        assert math.isclose(c.upper, age["upper"], rel_tol=1e-9)
        # prior strength is the rest of the age group, not the whole age group (old double count)
        assert math.isclose(c.prior_conc, m.s0 + 2000.0, rel_tol=1e-9)


def test_compound_concentration_limits_and_bound():
    for s1, t in [(100.0, 50.0), (1e3, 1e3), (10.0, 1e5), (1e5, 10.0)]:
        sc = float(Hz.compound_concentration(s1, t))
        assert sc <= min(s1, t) + 1e-9
    assert math.isclose(float(Hz.compound_concentration(1e12, 300.0)), 300.0, rel_tol=1e-6)
    assert math.isclose(float(Hz.compound_concentration(300.0, 1e12)), 300.0, rel_tol=1e-6)


def test_compound_concentration_matches_mixture_variance():
    rng = np.random.default_rng(1)
    mu, t, s1 = 0.02, 400.0, 250.0
    mm = rng.beta(mu * t, (1 - mu) * t, size=400_000)
    h = rng.beta(mm * s1, (1 - mm) * s1)
    sc = float(Hz.compound_concentration(s1, t))
    assert math.isclose(h.var(), mu * (1 - mu) / (sc + 1), rel_tol=0.02)


def test_between_cell_spread_is_detected():
    rng = np.random.default_rng(7)
    A, V, s_true = 4, 40, 300.0
    m_age = np.array([0.02, 0.01, 0.005, 0.003])
    h = rng.beta(m_age[:, None] * s_true, (1 - m_age[:, None]) * s_true, size=(A, V))
    n = np.full((A, V), 3000.0)
    k = rng.binomial(3000, h).astype(float)
    m = Hz.fit(k, n)
    assert not m.s1_at_bound and not m.age_only
    assert 100 < m.s1 < 1000
    s_joint, _ = Hz.fit_joint_s1(k, n, m.global_rate, m.s0)
    assert 100 < s_joint < 1000


def test_upper_bound_not_narrower_than_age_bound_without_spread():
    # old fit: cell prior conc s0+n_a plus the cell's own n again -> cell bounds narrower than its age bound
    k = np.array([[15, 15, 18], [11, 7, 2], [5, 6, 0], [3, 0, 0]], dtype=float)
    n = np.array([[1415, 1084, 744], [2069, 1366, 876], [2994, 2288, 1488], [1204, 1232, 606]], dtype=float)
    m = Hz.fit(k, n)
    for c in m.cells:
        age = m.age[c.age_b]
        assert c.upper - c.mean >= 0.9 * (age["upper"] - age["mean"])


def test_loo_and_joint_loglik_prefer_truth_direction():
    m, k, n = fit_demo()
    assert Hz.loo_loglik(k, n, m.global_rate, m.s0, m.s1) >= Hz.loo_loglik(k, n, m.global_rate, m.s0, None) - 1e-9
    assert np.isfinite(Hz.joint_loglik(k, n, m.global_rate, m.s0, None))
    assert np.isfinite(Hz.joint_loglik(k, n, m.global_rate, m.s0, m.s1))
