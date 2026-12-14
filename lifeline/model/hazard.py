"""Hierarchical Beta-binomial empirical Bayes hazard model over age x activity cells.

Data per cell c = (age bucket a, activity bucket v): k_c distinct crash events in n_c pool-days of
qualifying exposure (lifeline/data/events.py). Model:

    k_c ~ Binomial(n_c, h_c)                     (n_c may be fractional: Gamma-function binomial)
    h_c ~ Beta(m_a * s1, (1 - m_a) * s1)          cell varies around its age rate m_a (between-cell spread s1)
    m_a ~ Beta(g * s0, (1 - g) * s0)              age rate varies around the global rate g

Level 1 (standard EB): g = K / N; s0 maximizes the Beta-binomial marginal likelihood of the age counts;
age posterior Beta(g s0 + k_a, (1 - g) s0 + n_a - k_a).

Level 2 (leave-cell-out, so a cell's own data is used exactly once): the prior for cell c is built from
the other cells of its age only,

    m_a^(-c) ~ Beta(mu_c t_c, (1 - mu_c) t_c),  mu_c = (g s0 + k_a - k_c) / (s0 + n_a - n_c),  t_c = s0 + n_a - n_c

and the uncertainty of m_a^(-c) is carried into the cell by moment matching the compound prior of h_c
(mean mu_c, variance of Beta(m s1) mixed over m) to one Beta with concentration s_c:

    1 / (s_c + 1) = t_c / ((t_c + 1)(s1 + 1)) + 1 / (t_c + 1)        (s_c <= min(s1, t_c))

s1 maximizes the summed leave-cell-out Beta-binomial predictive likelihood of the cell counts,
sum_c log BB(k_c | n_c, mu_c s_c, (1 - mu_c) s_c). Cell posterior: Beta(mu_c s_c + k_c,
(1 - mu_c) s_c + n_c - k_c); we report its mean and its 95% quantile (one-sided 95% upper bound).

If s1 is at its upper bound (no evidence of between-cell spread inside an age group), s_c = t_c and every
cell posterior equals its age posterior exactly: the data then supports age-only pricing, and the
activity split carries no information. `HazardModel.age_only` reports this.

Concentrations are searched on a log grid in [S_MIN, S_MAX] pool-days and refined with a bounded scalar
optimizer; a fit at a bound is reported as such.
"""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Sequence

import numpy as np
from scipy import optimize, special, stats

from ..data.events import AGE_LABELS, VOL_LABELS

S_MIN = 5.0
S_MAX = 1e6
UPPER_Q = 0.95
MODEL_VERSION = "1.1.0"   # 1.1.0: leave-cell-out cell prior (1.0.0 counted cell data twice)


def log_bb(k: np.ndarray, n: np.ndarray, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """log Beta-binomial pmf for real-valued n >= k >= 0."""
    k, n, a, b = (np.asarray(x, dtype=float) for x in (k, n, a, b))
    return (special.gammaln(n + 1) - special.gammaln(k + 1) - special.gammaln(n - k + 1)
            + special.betaln(k + a, n - k + b) - special.betaln(a, b))


def _minimize_log_s(nll, s_min: float, s_max: float) -> tuple[float, bool]:
    """Minimize nll(log s) on a log grid in [s_min, s_max], then refine; returns (s, at_bound)."""
    grid = np.linspace(math.log(s_min), math.log(s_max), 61)
    vals = np.array([nll(x) for x in grid])
    j = int(np.argmin(vals))
    lo, hi = grid[max(0, j - 1)], grid[min(len(grid) - 1, j + 1)]
    if lo < hi:
        res = optimize.minimize_scalar(nll, bounds=(lo, hi), method="bounded", options={"xatol": 1e-4})
        x = float(res.x) if res.fun <= vals[j] else float(grid[j])
    else:
        x = float(grid[j])
    return math.exp(x), (j == 0 or j == len(grid) - 1)


def fit_concentration(k: np.ndarray, n: np.ndarray, mean: np.ndarray,
                      s_min: float = S_MIN, s_max: float = S_MAX) -> tuple[float, bool]:
    """MLE of the Beta concentration s (prior mean(s) given per group) from Beta-binomial counts.

    Returns (s, at_bound). With no evidence of heterogeneity the likelihood increases toward s_max
    (complete pooling), which is reported as at_bound=True.
    """
    k, n, mean = (np.asarray(x, dtype=float) for x in (k, n, mean))
    mean = np.clip(mean, 1e-9, 1 - 1e-9)
    ok = n > 0
    if not ok.any():
        return s_max, True

    def nll(log_s: float) -> float:
        s = math.exp(log_s)
        return -float(np.sum(log_bb(k[ok], n[ok], mean[ok] * s, (1 - mean[ok]) * s)))

    return _minimize_log_s(nll, s_min, s_max)


def compound_concentration(s1: float | np.ndarray, t: float | np.ndarray) -> np.ndarray:
    """Concentration of the Beta matching mean and variance of h ~ Beta(m s1), m ~ Beta(mu t).

    Var(h) = mu(1-mu) [t / ((t+1)(s1+1)) + 1/(t+1)]; solving mu(1-mu)/(s_c+1) = Var(h) for s_c.
    Limits: s1 -> inf gives t, t -> inf gives s1; always s_c <= min(s1, t).
    """
    s1 = np.asarray(s1, dtype=float)
    t = np.asarray(t, dtype=float)
    return 1.0 / (t / ((t + 1.0) * (s1 + 1.0)) + 1.0 / (t + 1.0)) - 1.0


def leave_cell_out_prior(k: np.ndarray, n: np.ndarray, g: float, s0: float) -> tuple[np.ndarray, np.ndarray]:
    """(mu_c, t_c) arrays of shape k.shape: the age prior for each cell built without that cell's data."""
    ka = k.sum(axis=1, keepdims=True)
    na = n.sum(axis=1, keepdims=True)
    t = s0 + na - n
    mu = (g * s0 + ka - k) / t
    return np.clip(mu, 1e-12, 1 - 1e-12), t


def fit_cell_concentration(k: np.ndarray, n: np.ndarray, mu: np.ndarray, t: np.ndarray,
                           s_min: float = S_MIN, s_max: float = S_MAX) -> tuple[float, bool]:
    """s1 maximizing sum_c log BB(k_c | n_c, mu_c s_c, (1-mu_c) s_c) with s_c = compound(s1, t_c)."""
    k, n, mu, t = (np.asarray(x, dtype=float).ravel() for x in (k, n, mu, t))
    ok = n > 0
    if not ok.any():
        return s_max, True

    def nll(log_s: float) -> float:
        sc = compound_concentration(math.exp(log_s), t[ok])
        return -float(np.sum(log_bb(k[ok], n[ok], mu[ok] * sc, (1 - mu[ok]) * sc)))

    return _minimize_log_s(nll, s_min, s_max)


def loo_loglik(k: np.ndarray, n: np.ndarray, g: float, s0: float, s1: float | None) -> float:
    """Summed leave-cell-out predictive log-likelihood; s1=None is age-only pricing (s_c = t_c)."""
    k, n = np.asarray(k, dtype=float), np.asarray(n, dtype=float)
    mu, t = leave_cell_out_prior(k, n, g, s0)
    sc = t if s1 is None else compound_concentration(s1, t)
    ok = n > 0
    return float(np.sum(log_bb(k[ok], n[ok], mu[ok] * sc[ok], (1 - mu[ok]) * sc[ok])))


def joint_loglik(k: np.ndarray, n: np.ndarray, g: float, s0: float, s1: float | None, nodes: int = 2000) -> float:
    """Exact two-level marginal log-likelihood of the cell counts, integrating each age rate
    m_a ~ Beta(g s0, (1-g) s0) numerically (midpoint rule in quantile space). s1=None: no between-cell
    spread (h_c = m_a). Used as an independent cross-check of the leave-cell-out fit of s1."""
    k, n = np.asarray(k, dtype=float), np.asarray(n, dtype=float)
    q = (np.arange(nodes) + 0.5) / nodes
    ms = np.clip(stats.beta.ppf(q, g * s0, (1 - g) * s0), 1e-12, 1 - 1e-12)
    tot = 0.0
    for a in range(k.shape[0]):
        ll = np.zeros(nodes)
        for v in range(k.shape[1]):
            kc, nc = k[a, v], n[a, v]
            if nc <= 0:
                continue
            if s1 is None:
                ll += (special.gammaln(nc + 1) - special.gammaln(kc + 1) - special.gammaln(nc - kc + 1)
                       + kc * np.log(ms) + (nc - kc) * np.log1p(-ms))
            else:
                ll += log_bb(kc, nc, ms * s1, (1 - ms) * s1)
        mx = float(ll.max())
        tot += mx + math.log(float(np.mean(np.exp(ll - mx))))
    return tot


def fit_joint_s1(k: np.ndarray, n: np.ndarray, g: float, s0: float,
                 s_min: float = S_MIN, s_max: float = S_MAX) -> tuple[float, bool]:
    """s1 maximizing joint_loglik (cross-check only; the production fit uses the leave-cell-out s1)."""
    return _minimize_log_s(lambda x: -joint_loglik(k, n, g, s0, math.exp(x), nodes=600), s_min, s_max)


@dataclass
class Cell:
    age_b: int
    vol_b: int
    label: str
    events: int
    pool_days: float
    pools: int
    raw_rate: float | None
    prior_mean: float             # mu_c: age rate from the OTHER cells of the age group (leave-cell-out)
    prior_conc: float             # s_c: compound prior concentration (between-cell spread + age uncertainty)
    mean: float
    upper: float
    shrink_weight: float          # weight of the cell's own data in the posterior mean: n / (n + s_c)


@dataclass
class HazardModel:
    model_version: str
    fit_start_ts: int | None
    fit_end_ts: int | None
    global_rate: float
    s0: float
    s0_at_bound: bool
    s1: float
    s1_at_bound: bool
    age: list[dict[str, Any]]
    cells: list[Cell]
    totals: dict[str, Any] = field(default_factory=dict)
    constants: dict[str, Any] = field(default_factory=dict)
    # "leave_cell_out" (current). Older artifacts without this key used the age posterior (which includes
    # the cell's own data) as the cell prior mean; refit them with scripts/fit_model.py.
    cell_prior: str = "leave_cell_out"

    @property
    def age_only(self) -> bool:
        """True when the fit found no between-cell spread inside age groups (s1 at its upper bound): every
        cell then prices at its age posterior and the activity split carries no information."""
        return bool(self.s1_at_bound) and self.s1 > math.sqrt(S_MIN * S_MAX)

    def cell(self, age_b: int, vol_b: int) -> Cell:
        for c in self.cells:
            if c.age_b == age_b and c.vol_b == vol_b:
                return c
        raise KeyError((age_b, vol_b))

    def to_json(self) -> dict[str, Any]:
        d = asdict(self)
        return d

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "HazardModel":
        d = dict(d)
        d["cells"] = [Cell(**c) for c in d["cells"]]
        return cls(**d)

    def save(self, path: Path | str) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(self.to_json(), indent=1), encoding="utf-8")

    @classmethod
    def load(cls, path: Path | str) -> "HazardModel":
        return cls.from_json(json.loads(Path(path).read_text(encoding="utf-8")))


def _lab(labels: Sequence[str], i: int, kind: str) -> str:
    return labels[i] if i < len(labels) else f"{kind} {i}"


def fit(k: np.ndarray, n: np.ndarray, pools: np.ndarray | None = None, *, fit_start_ts: int | None = None,
        fit_end_ts: int | None = None, model_version: str = MODEL_VERSION, upper_q: float = UPPER_Q,
        age_only: bool = False) -> HazardModel:
    """Fit from (n_age x n_vol) arrays of event counts k and pool-days n.

    age_only=True forces s1 = S_MAX (no between-cell spread): every cell gets its age posterior. Used to
    compare against the age x activity fit; production uses the fitted s1."""
    k = np.asarray(k, dtype=float)
    n = np.asarray(n, dtype=float)
    A, V = k.shape
    if pools is None:
        pools = np.zeros_like(k)
    K, N = float(k.sum()), float(n.sum())
    if N <= 0:
        raise ValueError("no exposure")
    # global rate with a half-event floor so a zero-event fit is not priced at 0
    g = max(K, 0.5) / N
    ka, na = k.sum(axis=1), n.sum(axis=1)
    s0, s0b = fit_concentration(ka, na, np.full(A, g))
    m = (g * s0 + ka) / (s0 + na)
    mu, t = leave_cell_out_prior(k, n, g, s0)
    s1, s1b = (S_MAX, True) if age_only else fit_cell_concentration(k, n, mu, t)
    age_rows = []
    for a in range(A):
        pa, pb = g * s0 + ka[a], (1 - g) * s0 + na[a] - ka[a]
        age_rows.append({"age_b": a, "label": _lab(AGE_LABELS, a, "age"), "events": int(ka[a]), "pool_days": float(na[a]),
                         "raw_rate": float(ka[a] / na[a]) if na[a] else None, "mean": float(m[a]),
                         "upper": float(stats.beta.ppf(upper_q, pa, pb))})
    # at the bound the compound prior is exactly the leave-cell-out age posterior (s_c = t_c)
    s1_upper = s1b and s1 > math.sqrt(S_MIN * S_MAX)
    sc_all = t if s1_upper else compound_concentration(s1, t)
    cells: list[Cell] = []
    for a in range(A):
        for v in range(V):
            kc, nc = k[a, v], n[a, v]
            mc, sc = float(mu[a, v]), float(sc_all[a, v])
            pa, pb = mc * sc + kc, (1 - mc) * sc + nc - kc
            cells.append(Cell(
                age_b=a, vol_b=v, label=f"{_lab(AGE_LABELS, a, 'age')} | {_lab(VOL_LABELS, v, 'vol')}", events=int(kc), pool_days=float(nc),
                pools=int(pools[a, v]), raw_rate=float(kc / nc) if nc else None,
                prior_mean=mc, prior_conc=sc, mean=float(pa / (pa + pb)),
                upper=float(stats.beta.ppf(upper_q, pa, pb)), shrink_weight=float(nc / (nc + sc))))
    return HazardModel(
        model_version=model_version, fit_start_ts=fit_start_ts, fit_end_ts=fit_end_ts, global_rate=float(g),
        s0=float(s0), s0_at_bound=s0b, s1=float(s1), s1_at_bound=s1b, age=age_rows, cells=cells,
        totals={"events": int(K), "pool_days": N, "upper_quantile": upper_q},
    )


def counts_from_rows(rows: Sequence[tuple[int, int, float, int]], n_age: int = len(AGE_LABELS),
                     n_vol: int = len(VOL_LABELS)) -> tuple[np.ndarray, np.ndarray]:
    """rows of (age_b, vol_b, pool_days, events) -> (k, n) arrays; rows with a -1 bucket are skipped."""
    k = np.zeros((n_age, n_vol))
    n = np.zeros((n_age, n_vol))
    for a, v, pd, ev in rows:
        if a < 0 or v < 0:
            continue
        k[a, v] += ev
        n[a, v] += pd
    return k, n
