"""Out-of-sample calibration metrics for the hazard model (pure functions over pool-day units)."""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from . import premium as P
from .dataset import Units
from .hazard import HazardModel


def unit_hazard(model: HazardModel, u: Units, which: str = "mean") -> np.ndarray:
    """Per-unit daily hazard of the unit's cell."""
    table = np.zeros((4, 3))
    for c in model.cells:
        table[c.age_b, c.vol_b] = getattr(c, which)
    return table[u.age_b, u.vol_b]


def unit_prob(h: np.ndarray, hours: np.ndarray) -> np.ndarray:
    """P(>= 1 event in a unit with `hours` of exposure) = 1 - (1 - h)^(hours / 24)."""
    return 1.0 - np.power(1.0 - np.clip(h, 0, 1 - 1e-12), hours / 24.0)


def brier(p: np.ndarray, y: np.ndarray) -> float:
    return float(np.mean((p - y) ** 2)) if len(p) else float("nan")


def log_lik(p: np.ndarray, y: np.ndarray) -> float:
    p = np.clip(p, 1e-12, 1 - 1e-12)
    return float(np.sum(y * np.log(p) + (1 - y) * np.log(1 - p)))


def wilson(k: float, n: float, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        return 0.0, 1.0
    ph = k / n
    den = 1 + z * z / n
    c = (ph + z * z / (2 * n)) / den
    h = z * math.sqrt(ph * (1 - ph) / n + z * z / (4 * n * n)) / den
    return max(0.0, c - h), min(1.0, c + h)


def poisson_interval(mu: float, q: float = 0.95) -> tuple[int, int]:
    """Central interval of a Poisson(mu) count (for predicted vs realized events)."""
    from scipy import stats
    a = (1 - q) / 2
    return int(stats.poisson.ppf(a, mu)), int(stats.poisson.ppf(1 - a, mu))


def reliability(p: np.ndarray, y: np.ndarray, n_bins: int = 5) -> list[dict[str, Any]]:
    """Bins of units by predicted probability (quantile bins over distinct values) with Wilson CIs."""
    if not len(p):
        return []
    order = np.argsort(p, kind="stable")
    bins = np.array_split(order, min(n_bins, len(order)))
    out = []
    for b in bins:
        if not len(b):
            continue
        k, n = float(y[b].sum()), float(len(b))
        lo, hi = wilson(k, n)
        out.append({"pred_mean": float(p[b].mean()), "pred_min": float(p[b].min()), "pred_max": float(p[b].max()),
                    "units": int(n), "events": int(k), "obs": k / n, "obs_lo": lo, "obs_hi": hi})
    return out


def per_cell(model: HazardModel, u: Units) -> list[dict[str, Any]]:
    h = unit_hazard(model, u)
    pred_ev = h * u.pool_days
    rows = []
    for c in model.cells:
        m = (u.age_b == c.age_b) & (u.vol_b == c.vol_b)
        mu = float(pred_ev[m].sum())
        lo, hi = poisson_interval(mu) if mu > 0 else (0, 0)
        rows.append({"cell": c.label, "pool_days": float(u.pool_days[m].sum()), "pools": int(len(np.unique(u.pool[m]))),
                     "pred_events": mu, "pred_lo": lo, "pred_hi": hi, "events": int(u.events[m].sum()),
                     "inside": lo <= int(u.events[m].sum()) <= hi})
    return rows


def book(model: HazardModel, u: Units, cover_raw: int = 100 * P.USDC, rng: np.random.Generator | None = None,
         n_boot: int = 2000, constant_rate: float | None = None) -> dict[str, Any]:
    """Loss ratio of a book that buys one cover at every unit's book point at model prices.

    With `constant_rate`, every unit is priced at that hazard (mean = upper, i.e. no capital charge) —
    the naive global-rate baseline. Units the model refuses (2001 / 2002) are not sold.
    """
    mean = unit_hazard(model, u, "mean")
    upper = unit_hazard(model, u, "upper")
    prem = np.zeros(len(u))
    fee = np.zeros(len(u))
    sold = np.zeros(len(u), dtype=bool)
    cache: dict[tuple[float, float], P.Premium] = {}
    for i in range(len(u)):
        key = (constant_rate, constant_rate) if constant_rate is not None else (float(mean[i]), float(upper[i]))
        pr = cache.get(key)
        if pr is None:
            pr = cache[key] = P.compute(cover_raw, key[0], key[1], 1.0)
        if pr.refuse_code:
            continue
        sold[i] = True
        prem[i], fee[i] = pr.premium_raw, pr.fee_raw
    pay = np.where(sold & (u.book_hit > 0), cover_raw, 0)
    tot_p, tot_pay, tot_fee = prem.sum(), pay.sum(), fee.sum()
    out: dict[str, Any] = {
        "policies": int(sold.sum()), "refused": int((~sold).sum()), "payouts": int((pay > 0).sum()),
        "premium_usdc": tot_p / P.USDC, "payout_usdc": tot_pay / P.USDC, "fee_usdc": tot_fee / P.USDC,
        "loss_ratio": float(tot_pay / tot_p) if tot_p else None,
        "loss_ratio_vault": float(tot_pay / (tot_p - tot_fee)) if tot_p > tot_fee else None,
        "underwriter_pnl_usdc": (tot_p - tot_fee - tot_pay) / P.USDC,
    }
    if rng is not None and len(u):
        pools = np.unique(u.pool)
        idx = np.searchsorted(pools, u.pool)
        pp = np.bincount(idx, weights=prem, minlength=len(pools))
        py = np.bincount(idx, weights=pay, minlength=len(pools))
        draws = rng.integers(0, len(pools), size=(n_boot, len(pools)))
        bp, by = pp[draws].sum(axis=1), py[draws].sum(axis=1)
        lr = np.where(bp > 0, by / np.maximum(bp, 1), np.nan)
        lr = lr[np.isfinite(lr)]
        out["loss_ratio_p5_p50_p95"] = [float(np.quantile(lr, q)) for q in (0.05, 0.5, 0.95)]
        out["p_loss_ratio_gt_1"] = float((lr > 1.0).mean())
        out["boot_loss_ratios"] = lr
    return out


def evaluate(model: HazardModel, test: Units, base_rate: float, rng: np.random.Generator) -> dict[str, Any]:
    y = (test.events > 0).astype(float)
    p = unit_prob(unit_hazard(model, test), test.hours)
    p0 = unit_prob(np.full(len(test), base_rate), test.hours)
    bs, bs0 = brier(p, y), brier(p0, y)
    ll, ll0 = log_lik(p, y), log_lik(p0, y)
    return {
        "units": int(len(test)), "pool_days": float(test.pool_days.sum()), "pools": int(len(np.unique(test.pool))),
        "events": int(test.events.sum()), "units_with_event": int(y.sum()),
        "pred_events": float((unit_hazard(model, test) * test.pool_days).sum()),
        "pred_events_baseline": float(base_rate * test.pool_days.sum()),
        "brier": bs, "brier_baseline": bs0, "brier_skill": 1 - bs / bs0 if bs0 > 0 else None,
        "loglik": ll, "loglik_baseline": ll0, "loglik_gain": ll - ll0,
        "reliability": reliability(p, y), "cells": per_cell(model, test),
        "book": book(model, test, rng=rng), "book_baseline": book(model, test, rng=rng, constant_rate=base_rate),
    }
