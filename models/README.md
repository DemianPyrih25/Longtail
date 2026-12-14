# Bundled model artifacts

These files let a fresh clone price quotes without rebuilding the research cohort (about 30k CoinGecko calls).
They hold only parameters and aggregate statistics that we derived: per-cell event counts, pool-day exposure,
posterior means and upper bounds, premium constants, calibration scores. They contain no raw CoinGecko
responses, prices, pool addresses or token mints.

| File | Written by | Used by |
|---|---|---|
| `model.json` | `scripts/fit_model.py` (copied from `data/model.json`) | quotes (`LIFELINE_MODEL_PATH=models/model.json` in `.env.example`) |
| `model_train.json` | `scripts/fit_model.py` (copied from `data/model_train.json`) | out-of-sample check in `scripts/calibrate.py` |
| `calibration.json` | `scripts/calibrate.py` (copied from `data/calibration.json`) | reference numbers behind `docs/PROOF.md` |

Snapshot: model version 1.1.0, fitted 2026-12-14 (the same artifact as `docs/PROOF.md`).

To refresh after a new fit (needs `data/lifeline.db`, built by `scripts/build_cohort.py`):

```bash
uv run python scripts/fit_model.py && uv run python scripts/calibrate.py
cp data/model.json data/model_train.json data/calibration.json models/
```

Data by CoinGecko API.
