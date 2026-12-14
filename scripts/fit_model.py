"""Fit the hazard model from data/lifeline.db.

Writes:
  data/model.json        production model: all long-tail pool-days up to the data end (used by quotes)
  data/model_train.json  out-of-sample model: only pool-days whose windows ended before 2026-11-15 00:00 UTC

Usage: uv run python scripts/fit_model.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lifeline.data import store  # noqa: E402
from lifeline.model import hazard, premium  # noqa: E402
from lifeline.model.dataset import SPLIT_TS, cell_counts, load_units, train_mask  # noqa: E402


def fit_units(u, **kw) -> hazard.HazardModel:
    k, n, pools = cell_counts(u)
    m = hazard.fit(k, n, pools, **kw)
    m.totals |= {"pools": int(len(set(u.pool.tolist()))), "units": int(len(u))}
    m.constants = dict(premium.CONSTANTS) | {"UPPER_QUANTILE": hazard.UPPER_Q, "EVENT_THRESHOLD": 0.8,
                                             "EVENT_GAP_H": 24, "MIN_AGE_D": 7, "MIN_ACTIVITY_USD": 1000}
    return m


def main() -> None:
    con = store.connect(sys.argv[1] if len(sys.argv) > 1 else store.DB_PATH)
    u = load_units(con)
    data_end = store.get_meta(con, "data_end_ts")
    first = int(u.day.min()) * 86400 if len(u) else None
    full = fit_units(u, fit_start_ts=first, fit_end_ts=int(data_end), model_version=hazard.MODEL_VERSION)
    full.save(ROOT / "data" / "model.json")
    tr = u.subset(train_mask(u))
    train = fit_units(tr, fit_start_ts=first, fit_end_ts=SPLIT_TS, model_version=hazard.MODEL_VERSION)
    train.save(ROOT / "data" / "model_train.json")
    for name, m in (("full", full), ("train", train)):
        print(f"== {name}: events {m.totals['events']}, pool-days {m.totals['pool_days']:.0f}, g={m.global_rate:.4%},"
              f" s0={m.s0:.0f}{' (bound)' if m.s0_at_bound else ''}, s1={m.s1:.0f}{' (bound)' if m.s1_at_bound else ''}")
        for c in m.cells:
            print(f"   {c.label:22s} k={c.events:3d} n={c.pool_days:8.0f} raw={(c.raw_rate or 0):.3%}"
                  f" prior(other cells)={c.prior_mean:.3%} mean={c.mean:.3%} up95={c.upper:.3%} own_w={c.shrink_weight:.2f}")
        if m.age_only:
            print("   s1 at its upper bound: no between-cell spread, cells price at their age posterior (age-only)")
    print(json.dumps({"saved": ["data/model.json", "data/model_train.json"]}))


if __name__ == "__main__":
    main()
