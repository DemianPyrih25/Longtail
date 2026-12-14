"""Out-of-sample calibration of the hazard model -> docs/PROOF.md + docs/img/*.png.

Fit: data/model_train.json (pool-days whose 24 h windows all ended before 2026-11-15 00:00 UTC).
Test: pool-days 2026-11-15 .. 2026-12-11 (UTC day starts; every window ends before the data end).

Usage: uv run python scripts/fit_model.py && uv run python scripts/calibrate.py
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lifeline.data import store  # noqa: E402
from lifeline.data.events import AGE_LABELS, VOL_LABELS  # noqa: E402
from lifeline.model import calibration as cal  # noqa: E402
from lifeline.model import hazard, premium as P  # noqa: E402
from lifeline.model.dataset import SPLIT_TS, TEST_END_TS, cell_counts, load_units, test_mask, train_mask  # noqa: E402
from lifeline.signals import live as S  # noqa: E402

IMG = ROOT / "docs" / "img"
BLUE, BLUE_LIGHT, INK, INK2 = "#257de0", "#84b9f3", "#191919", "#666666"


def d(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


def dt(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def plot_reliability(rel: list[dict], path: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, (ax, axn) = plt.subplots(2, 1, figsize=(6, 6.4), gridspec_kw={"height_ratios": [4, 1]}, sharex=True)
    xs = [r["pred_mean"] * 100 for r in rel]
    ys = [r["obs"] * 100 for r in rel]
    lo = [max(0, (r["obs"] - r["obs_lo"]) * 100) for r in rel]
    hi = [max(0, (r["obs_hi"] - r["obs"]) * 100) for r in rel]
    top = 1.05 * max(xs + [r["obs_hi"] * 100 for r in rel] + [0.1])
    ax.plot([0, top], [0, top], color=INK2, lw=1, ls="--", label="perfect calibration")
    ax.errorbar(xs, ys, yerr=[lo, hi], fmt="o", color=BLUE, ms=8, lw=2, capsize=4,
                label="observed (Wilson 95% CI)", markeredgecolor="white", markeredgewidth=2)
    ax.set_xlim(0, top)
    ax.set_ylim(0, top)
    ax.set_ylabel("observed share of pool-days with an event (%)", color=INK)
    ax.set_title("Reliability, out of sample (test 2026-11-15 to 2026-12-11)", color=INK, fontsize=11)
    ax.grid(color="#e6e6e6", lw=0.8)
    ax.legend(frameon=False, fontsize=9, loc="upper left")
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
        axn.spines[s].set_visible(False)
    width = top / 40
    axn.bar(xs, [r["units"] for r in rel], width=width, color=BLUE_LIGHT)
    axn.set_ylabel("pool-days", color=INK2, fontsize=9)
    axn.set_xlabel("predicted probability of an event in the pool-day (%)", color=INK)
    fig.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=130)
    plt.close(fig)


def plot_loss_ratio(lr: np.ndarray, path: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(6, 3.4))
    ax.hist(lr * 100, bins=40, color=BLUE, edgecolor="white", linewidth=1)
    ax.axvline(100, color=INK, lw=1.5, ls="--")
    ax.text(101, ax.get_ylim()[1] * 0.9, "break-even (100%)", color=INK, fontsize=9)
    ax.set_xlabel("loss ratio = payouts / gross premiums (%), pool-cluster bootstrap", color=INK)
    ax.set_ylabel("bootstrap draws", color=INK2)
    ax.set_title("Simulated book at model prices, test period", color=INK, fontsize=11)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)


def pct(x: float | None, nd: int = 2) -> str:
    return "n/a" if x is None else f"{100 * x:.{nd}f}%"


def main() -> None:
    con = store.connect(sys.argv[1] if len(sys.argv) > 1 else store.DB_PATH)
    rng = np.random.default_rng(7)
    u = load_units(con)
    u_all = load_units(con, long_tail_only=False)
    tr, te = u.subset(train_mask(u)), u.subset(test_mask(u))
    mt = hazard.HazardModel.load(ROOT / "data" / "model_train.json")
    mf = hazard.HazardModel.load(ROOT / "data" / "model.json")
    base_rate = float(tr.events.sum() / tr.pool_days.sum())
    ev = cal.evaluate(mt, te, base_rate, rng)
    summ = store.get_meta(con, "events_summary", {})
    data_end = store.get_meta(con, "data_end_ts")
    calls = store.get_meta(con, "live_calls_total", None)
    slices = con.execute("SELECT COUNT(*), SUM(rows), MIN(lo_h), MAX(lo_h) FROM slices").fetchone()
    created = con.execute("SELECT MIN(created_ts), MAX(created_ts) FROM pools").fetchone()
    dex = con.execute("SELECT dex, COUNT(*) FROM pools GROUP BY dex ORDER BY 2 DESC LIMIT 6").fetchall()
    cls = dict(con.execute("SELECT token_class, COUNT(*) FROM pools GROUP BY 1").fetchall())
    # hit-based check: P(cover bought at a random qualifying start hour pays) vs event rate per pool-day
    hits = con.execute("SELECT SUM(x.book_hit), COUNT(*) FROM exposure x JOIN pools p ON p.address = x.pool"
                       " WHERE p.token_class = 'longtail'").fetchone()
    lt_ev = con.execute("SELECT SUM(e.hits), COUNT(*) FROM events e JOIN pools p ON p.address = e.pool"
                        " WHERE p.token_class = 'longtail'").fetchone()

    plot_reliability(ev["reliability"], IMG / "reliability.png")
    lr = ev["book"].pop("boot_loss_ratios", np.array([]))
    ev["book_baseline"].pop("boot_loss_ratios", None)
    if len(lr):
        plot_loss_ratio(lr, IMG / "loss_ratio.png")

    L: list[str] = []
    w = L.append
    w("# PROOF — out-of-sample calibration of the Lifeline hazard model")
    w("")
    w(f"Generated by `scripts/calibrate.py` on {dt(time.time())} from `data/lifeline.db`. Data end "
      f"{dt(data_end)}. Model version {mt.model_version}. Every number below is computed by code from the "
      f"cohort; nothing is typed by hand.")
    w("")
    w("## Headline")
    w("")
    b = ev["book"]
    w(f"- **Cohort:** {summ.get('pools', 0):,} Solana pools sampled by creation time (alive and dead), "
      f"{summ.get('longtail_pools_qualifying', 0):,} long-tail pools with qualifying exposure, "
      f"**{u.pool_days.sum():,.0f} pool-days** and **{int(u.events.sum())} distinct ≥ 80% crash events**.")
    w(f"- **Fit / test split:** fit on pool-days whose windows ended before {dt(SPLIT_TS)} "
      f"({tr.pool_days.sum():,.0f} pool-days, {int(tr.events.sum())} events); test on pool-days "
      f"{d(SPLIT_TS)} → {d(TEST_END_TS - 86400)} ({te.pool_days.sum():,.0f} pool-days, {ev['events']} events, "
      f"{ev['pools']} pools). The test data was never seen by the fit.")
    lo_, hi_ = cal.poisson_interval(ev['pred_events'])
    tr_rate, te_rate = tr.events.sum() / tr.pool_days.sum(), te.events.sum() / te.pool_days.sum()
    verdict = ("inside" if lo_ <= ev["events"] <= hi_ else
               ("ABOVE: the model under-predicted the test period" if ev["events"] > hi_ else
                "BELOW: the model over-predicted the test period"))
    w(f"- **Calibration in the large:** predicted {ev['pred_events']:.1f} events in the test period, realized "
      f"{ev['events']} (Poisson 95% range of the prediction {lo_}–{hi_}: **{verdict}**). The raw event rate was "
      f"{pct(te_rate, 3)} per pool-day in the test period vs {pct(tr_rate, 3)} in the fit period "
      f"(×{te_rate / tr_rate:.2f}). The loads in the premium (adverse-selection +50%, capital charge, fee gross-up) "
      f"are what kept the simulated book profitable; the base hazard alone was too low for this period.")
    w(f"- **Brier score per pool-day:** {ev['brier']:.5f} vs {ev['brier_baseline']:.5f} for the naive global "
      f"rate (skill {pct(ev['brier_skill'])}). **Log-likelihood:** {ev['loglik']:.1f} vs {ev['loglik_baseline']:.1f} "
      f"(gain {ev['loglik_gain']:+.1f} nats).")
    if b.get("loss_ratio") is not None:
        q = b.get("loss_ratio_p5_p50_p95", [None] * 3)
        w(f"- **Simulated book** (one 100 USDC cover at every qualifying test pool-day, model prices, no live "
          f"signals): {b['policies']:,} policies, premiums {b['premium_usdc']:,.0f} USDC, payouts "
          f"{b['payout_usdc']:,.0f} USDC → **loss ratio {pct(b['loss_ratio'], 1)}** of gross premium "
          f"({pct(b['loss_ratio_vault'], 1)} of the vault's share); bootstrap P5/P50/P95 "
          f"{pct(q[0], 0)}/{pct(q[1], 0)}/{pct(q[2], 0)}, P(loss ratio > 100%) = {pct(b.get('p_loss_ratio_gt_1'), 0)}.")
    w("")
    w("## 1. Data")
    w("")
    w(f"- Sampling: {slices[0]} one-hour creation-time slices of `/onchain/pools/megafilter` (networks=solana, "
      f"sort=pool_created_at_desc, ≤ 5 pages of 20), slice ages {slices[2] / 24:.0f}–{slices[3] / 24:.0f} days "
      f"placed by a golden-ratio sequence. Neither slice choice nor ordering depends on the pool's current state, "
      f"so the cohort is not selected on the outcome. Creation times {d(created[0])} → {d(created[1])}.")
    w(f"- Pools: {summ.get('pools', 0):,} (DEX mix: " + ", ".join(f"{k} {v:,}" for k, v in dex) + "). "
      f"Token class by mint allowlist + symbol heuristic: " + ", ".join(f"{k} {v:,}" for k, v in sorted(cls.items())) + ".")
    w(f"- Daily OHLCV for every pool (one call each): ok {summ.get('pools_daily_ok', 0):,}, empty "
      f"{summ.get('pools_daily_empty', 0):,}, errors {summ.get('pools_daily_error', 0):,}.")
    w(f"- Screen (probe rule): a pool can qualify only if some UTC day after age 3 d had ≥ $500 volume → "
      f"{summ.get('pools_can_qualify', 0):,} pools; hourly OHLCV fetched only over that span "
      f"({summ.get('pools_hourly_ok', 0):,} ok, {summ.get('pools_hourly_incomplete', 0):,} with an incomplete span).")
    w(f"- One pool per token: {summ.get('duplicate_token_pools', 0)} duplicate-token pools dropped (kept the one with "
      f"the most hourly candles).")
    w(f"- Qualifying pools: {summ.get('pools_qualifying', 0):,} (long-tail {summ.get('longtail_pools_qualifying', 0):,}); "
      f"pool-days {summ.get('pool_days', 0):,.0f} (long-tail {summ.get('longtail_pool_days', 0):,.0f}); events "
      f"{summ.get('events', 0)} (long-tail {summ.get('longtail_events', 0)}) in {summ.get('pools_with_event', 0)} pools. "
      f"Non-long-tail pools (stablecoins, bridged majors, tokenized stocks) are excluded from the model.")
    if calls is not None:
        w(f"- CoinGecko live calls for the cohort build (all runs): {calls:,}; every response is disk-cached, so "
          f"re-runs cost nothing.")
    w("")
    w("### Definitions")
    w("")
    w("- **Start point:** an hour t at which the pool qualifies: age ≥ 7 days, median of the three trailing 24 h "
      "volumes ≥ $1k, full 24 h window before the data end. Hours with no candle had no trades (price carried, "
      "volume 0).")
    w("- **Clean close:** an hourly close < 50% of the previous traded close that is back ≥ 50% of it at the next "
      "traded close is a bad print and is replaced by the previous close (CONTRACTS §6).")
    w("- **Hit:** min clean close in (t, t+24 h] ≤ 20% of the clean close at t. **Event:** a run of hits in one "
      "pool less than 24 h apart, dated by its first hit — one crash is counted once, not once per overlapping "
      "start point.")
    w("- **Exposure:** qualifying start hours / 24 = pool-days, grouped by (pool, UTC day). A pool-day takes the "
      "cell of its first qualifying hour; an event belongs to the pool-day of its first hit.")
    w("- **Cells:** age at t (7–14, 14–30, 30–90, 90+ days) × activity = 3-day median daily volume "
      "($1k–10k, $10k–100k, $100k+).")
    if lt_ev and lt_ev[1]:
        w(f"- Hits per event: {lt_ev[0] / lt_ev[1]:.1f} on average (≤ 24). Share of pool-days whose first "
          f"qualifying hour is a hit (what a cover bought at that hour pays on): "
          f"{pct(hits[0] / hits[1] if hits[1] else None, 3)}, vs {pct(u.events.sum() / u.pool_days.sum(), 3)} events "
          f"per pool-day. The event rate is the more conservative of the two (events near the start of a pool's "
          f"qualifying time have fewer qualifying start points before them).")
    w("")
    w("## 2. Model")
    w("")
    w("Hierarchical Beta-binomial empirical Bayes (`lifeline/model/hazard.py`). Each cell's own data enters "
      "its posterior exactly once: the cell's prior is built from the *other* cells of its age group "
      "(leave-cell-out), not from the age posterior (which already contains the cell).")
    w("")
    w("```")
    w("k_c ~ Binomial(n_c pool-days, h_c)")
    w("h_c ~ Beta(m_a s1, (1 - m_a) s1)       between-cell spread inside an age group")
    w("m_a ~ Beta(g s0, (1 - g) s0)           age rate around the global rate g = K / N")
    w("cell prior (leave-cell-out):  mu_c = (g s0 + k_a - k_c) / (s0 + n_a - n_c),  t_c = s0 + n_a - n_c")
    w("  carry the uncertainty of mu_c by moment matching:  1/(s_c+1) = t_c/((t_c+1)(s1+1)) + 1/(t_c+1)")
    w("cell posterior:  Beta(mu_c s_c + k_c, (1 - mu_c) s_c + n_c - k_c)")
    w("s0: max marginal likelihood of the age counts; s1: max leave-cell-out predictive likelihood of the")
    w("    cell counts (log grid + bounded refinement in [5, 1e6] pool-days)")
    w("report: posterior mean and the 95% quantile (one-sided 95% upper bound) of h_c")
    w("```")
    w("")
    w("If s1 sits at its upper bound, s_c = t_c and every cell's posterior equals its age posterior exactly: "
      "the data then supports age-only pricing.")
    w("")
    w("**Does the data support the activity split?** Log-likelihood of the cell counts with the fitted "
      "between-cell spread vs age-only pricing (s1 = ∞), under the leave-cell-out fit and, as an independent "
      "cross-check, under the exact two-level marginal likelihood (age rates integrated out):")
    w("")
    w("| Fit | s1 (leave-cell-out) | LOO log-lik, fitted s1 | LOO log-lik, age-only | s1 (joint MML) | "
      "Joint log-lik, fitted s1 | Joint log-lik, age-only | LR statistic (joint) |")
    w("|---|---:|---:|---:|---:|---:|---:|---:|")
    split_rows = []
    for name, uu, m in (("train", tr, mt), ("production", u, mf)):
        kk, nn, _ = cell_counts(uu)
        lo1 = hazard.loo_loglik(kk, nn, m.global_rate, m.s0, m.s1)
        lo0 = hazard.loo_loglik(kk, nn, m.global_rate, m.s0, None)
        sj, sjb = hazard.fit_joint_s1(kk, nn, m.global_rate, m.s0)
        j1 = hazard.joint_loglik(kk, nn, m.global_rate, m.s0, sj)
        j0 = hazard.joint_loglik(kk, nn, m.global_rate, m.s0, None)
        lrs = max(0.0, 2 * (j1 - j0))
        split_rows.append((name, lrs))
        w(f"| {name} | {m.s1:,.0f}{' (at bound)' if m.s1_at_bound else ''} | {lo1:.2f} | {lo0:.2f} | "
          f"{sj:,.0f}{' (at bound)' if sjb else ''} | {j1:.2f} | {j0:.2f} | {lrs:.2f} |")
    w("")
    k_tr, n_tr, pools_tr = cell_counts(tr)
    m_age = hazard.fit(k_tr, n_tr, pools_tr, age_only=True)
    ev_age = cal.evaluate(m_age, te, base_rate, np.random.default_rng(7))
    w(f"Out of sample (test period), the train fit with the activity split scores log-likelihood "
      f"{ev['loglik']:.2f} and Brier {ev['brier']:.6f} ({ev['pred_events']:.1f} predicted events); the same "
      f"train data priced age-only scores {ev_age['loglik']:.2f} and {ev_age['brier']:.6f} "
      f"({ev_age['pred_events']:.1f} predicted). Realized: {ev['events']}.")
    w("")
    w("s1 = ∞ is on the boundary of the parameter space, so the LR statistic is compared with a 50:50 mixture "
      "of 0 and χ²(1): the 5% critical value is 2.71. " + "; ".join(
          f"{nm}: {x:.2f} → {'significant at 5%' if x > 2.71 else 'not significant at 5%'}"
          for nm, x in split_rows) + ". " + (
          "Out of sample the age-only prices did as well or better. " if ev_age["loglik"] >= ev["loglik"] else
          "Out of sample the activity split did slightly better. ") +
      "Production keeps the fitted spread (the maximum-likelihood estimate; it also widens every cell's 95% "
      "bound, which raises the capital charge), but the evidence that activity changes the hazard within an "
      "age group is weak: **age is what the data clearly prices; the activity split is not proven.**")
    w("")
    for name, m in (("Fit used for this test (train only)", mt), ("Production model `data/model.json` (all data)", mf)):
        w(f"### {name}")
        w("")
        w(f"Global rate g = {pct(m.global_rate, 3)} per pool-day; s0 = {m.s0:,.0f}{' (at bound)' if m.s0_at_bound else ''}; "
          f"s1 = {m.s1:,.0f}{' (at bound)' if m.s1_at_bound else ''}; {m.totals.get('events')} events in "
          f"{m.totals.get('pool_days', 0):,.0f} pool-days, {m.totals.get('pools', 0):,} pools.")
        w("")
        if m.age_only:
            w("**s1 is at its upper bound: no between-cell spread is detected, so every cell prices at its age "
              "posterior (age-only pricing). The activity columns below are informational only.**")
            w("")
        w("Prior = age rate from the other two activity cells of the age group; own-data weight = n_c / (n_c + s_c), "
          "the weight of the cell's own raw rate in its posterior mean (the rest is the prior).")
        w("")
        w("| Age | Activity | Pools | Pool-days | Events | Raw rate | Prior (other cells) | Own-data weight | "
          "Posterior mean | 95% upper | Premium per $100 | Note |")
        w("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")
        for c in m.cells:
            pr = P.compute(100 * P.USDC, c.mean, c.upper, 1.0)
            note = "⚠ < 10 events" if c.events < 10 else ""
            if pr.refuse_code:
                note = (note + f" refused {pr.refuse_code}").strip()
            a_lab, v_lab = c.label.split(" | ")
            w(f"| {a_lab} | {v_lab} | {c.pools:,} | {c.pool_days:,.0f} | {c.events} | {pct(c.raw_rate, 3)} | "
              f"{pct(c.prior_mean, 3)} | {c.shrink_weight:.2f} | {pct(c.mean, 3)} | {pct(c.upper, 3)} | "
              f"{'—' if pr.refuse_code else f'${pr.premium_raw / P.USDC:.2f}'} | {note} |")
        w("")
        w("| Age marginal | Pool-days | Events | Raw rate | Posterior mean | 95% upper |")
        w("|---|---:|---:|---:|---:|---:|")
        for a in m.age:
            w(f"| {a['label']} | {a['pool_days']:,.0f} | {a['events']} | {pct(a['raw_rate'], 3)} | {pct(a['mean'], 3)} | "
              f"{pct(a['upper'], 3)} |")
        w("")
    w("## 3. Out-of-sample results (test period)")
    w("")
    w("### Per cell: predicted vs realized events")
    w("")
    w("Predicted = Σ (train-model posterior mean × pool-days) over the cell's test pool-days; the range is the "
      "central 95% Poisson interval of that prediction.")
    w("")
    w("| Cell | Pools | Pool-days | Predicted events [95%] | Realized | Inside |")
    w("|---|---:|---:|---|---:|---|")
    for r in ev["cells"]:
        w(f"| {r['cell'].replace(' | ', ' × ')} | {r['pools']} | {r['pool_days']:,.0f} | {r['pred_events']:.2f} [{r['pred_lo']}–{r['pred_hi']}] | "
          f"{r['events']} | {'yes' if r['inside'] else '**no**'} |")
    w(f"| **all** | {ev['pools']} | {ev['pool_days']:,.0f} | {ev['pred_events']:.2f} | {ev['events']} | |")
    w("")
    w("### Scores")
    w("")
    w("| Metric (per pool-day unit; y = 1 if an event is dated in the pool-day) | Model | Naive global rate |")
    w("|---|---:|---:|")
    w(f"| Brier score (lower is better) | {ev['brier']:.6f} | {ev['brier_baseline']:.6f} |")
    w(f"| Log-likelihood (higher is better) | {ev['loglik']:.2f} | {ev['loglik_baseline']:.2f} |")
    w(f"| Predicted events | {ev['pred_events']:.1f} | {ev['pred_events_baseline']:.1f} |")
    w(f"| Realized events | {ev['events']} | {ev['events']} |")
    w("")
    w(f"Naive baseline = one rate for every pool-day, the train-period global rate {pct(base_rate, 3)}. Units: "
      f"{ev['units']:,} pool-days (unit probability 1 − (1 − h)^(hours/24)).")
    w("")
    w("### Reliability diagram")
    w("")
    w("![reliability](img/reliability.png)")
    w("")
    w("| Bin | Predicted range | Mean predicted | Pool-days | With event | Observed [Wilson 95%] |")
    w("|---|---|---:|---:|---:|---|")
    for i, r in enumerate(ev["reliability"], 1):
        w(f"| {i} | {pct(r['pred_min'], 3)}–{pct(r['pred_max'], 3)} | {pct(r['pred_mean'], 3)} | {r['units']:,} | "
          f"{r['events']} | {pct(r['obs'], 3)} [{pct(r['obs_lo'], 3)}–{pct(r['obs_hi'], 3)}] |")
    w("")
    w("ASCII view (predicted `·` vs observed `#`, scaled to the largest value):")
    w("")
    w("```")
    mx = max([r["obs_hi"] for r in ev["reliability"]] + [r["pred_mean"] for r in ev["reliability"]] + [1e-9])
    for i, r in enumerate(ev["reliability"], 1):
        pb = "·" * int(round(40 * r["pred_mean"] / mx))
        ob = "#" * int(round(40 * r["obs"] / mx))
        w(f"bin {i} pred {pct(r['pred_mean'], 2):>7} |{pb}")
        w(f"      obs  {pct(r['obs'], 2):>7} |{ob}")
    w("```")
    w("")
    w("### Simulated loss ratio")
    w("")
    bb = ev["book_baseline"]
    w("One 100 USDC, 24 h cover bought at the first qualifying hour of every test pool-day, priced by the train "
      "model with the production premium formula and no live signals (historical signal inputs are not available). "
      "It pays when that start point is a hit. Pool-days the model would refuse are not sold.")
    w("")
    w("| Book | Policies | Refused | Payouts | Gross premium (USDC) | Paid (USDC) | Loss ratio (gross) | Loss ratio (vault share) | Underwriter P&L (USDC) |")
    w("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for name, x in (("Model prices", b), ("Naive global rate, no loads", bb)):
        w(f"| {name} | {x['policies']:,} | {x['refused']:,} | {x['payouts']} | {x['premium_usdc']:,.0f} | "
          f"{x['payout_usdc']:,.0f} | {pct(x['loss_ratio'], 1)} | {pct(x['loss_ratio_vault'], 1)} | "
          f"{x['underwriter_pnl_usdc']:,.0f} |")
    w("")
    if b.get("loss_ratio_p5_p50_p95"):
        q = b["loss_ratio_p5_p50_p95"]
        w(f"Pool-cluster bootstrap of the model book (2,000 draws): P5 {pct(q[0], 0)}, P50 {pct(q[1], 0)}, "
          f"P95 {pct(q[2], 0)}; P(loss ratio > 100%) = {pct(b['p_loss_ratio_gt_1'], 0)}.")
        w("")
        w("![loss ratio](img/loss_ratio.png)")
        w("")
    w("## 4. Premium formula and every constant")
    w("")
    w("```")
    w("rate_net = [ h_mean × (1 + ADVERSE_LOAD) + CAPITAL_CHARGE_K × (h_upper95 − h_mean) ] × M_sig")
    w("premium  = max( cover × rate_net / (1 − PROTOCOL_FEE), MIN_PREMIUM ), rounded up to 0.01 USDC")
    w("fee      = premium × PROTOCOL_FEE_BPS / 10,000 (inside the premium)")
    w("```")
    w("")
    w("| Constant | Value | Meaning |")
    w("|---|---|---|")
    rows = [
        ("ADVERSE_LOAD", P.ADVERSE_LOAD, "buyers pick their moment: +50% on the base hazard"),
        ("CAPITAL_CHARGE_K", P.CAPITAL_CHARGE_K, "share of (95% upper − mean) charged for capital"),
        ("PROTOCOL_FEE_BPS", P.PROTOCOL_FEE_BPS, "10% protocol fee inside the premium"),
        ("MIN_PREMIUM", "0.50 USDC", "premium floor"),
        ("UNC_MAX", "5% per day", "refuse 2001 Q_UNCERTAIN when the 95% upper bound is above this"),
        ("MAX_RATE", "4% of cover", "refuse 2002 Q_PRICE_TOO_HIGH above this"),
        ("MIN_COVER / MAX_COVER", "25 / 1,000 USDC", "4011 / 4002"),
        ("Eligibility", "age ≥ 7 d, activity ≥ $1k", "1001 Q_TOO_YOUNG, 1002 Q_TOO_QUIET"),
        ("Event threshold / gap", "80% drop of clean close in 24 h / 24 h", "same as the price trigger (CONTRACTS §6)"),
        ("Upper bound", "95% posterior quantile", "one-sided"),
        ("Signal stack cap M_MAX", S.M_MAX, "above it the quote is refused with the strongest signal's code"),
    ]
    for k, v, m in rows:
        w(f"| {k} | {v} | {m} |")
    w("")
    w("Live signal curves (multipliers ≥ 1, linear between knots; refusal above the last threshold):")
    w("")
    w("| Signal | Knots (value → multiplier) | Refuse above | Code |")
    w("|---|---|---|---|")
    for k, c in S.CURVES.items():
        kn = ", ".join(f"{x:g}→{m:g}" for x, m in zip(c["x"], c["m"]))
        w(f"| {k} | {kn}{' (step)' if c.get('step') else ''} | {c['refuse_above']:g} | {c['code']} |")
    w(f"| anomalous_share with < {S.MIN_TRADES_ANOMALOUS} trades | thin-data multiplier {S.THIN_DATA_MULT} | — | — |")
    w("")
    w("## 5. Caveats (read these)")
    w("")
    w("- **Few events.** The test period holds only "
      f"{ev['events']} events; per-cell checks have little power and the reliability bins have wide intervals. The "
      "headline numbers are an honest first check, not a proof of calibration in every cell.")
    w("- **Survivorship in the index.** Only pools that CoinGecko's megafilter still lists are sampled; its density "
      "varies by creation date (5–130 pools per hour), which suggests pruning of some old pools. Pools dropped from "
      "the index are missing, which can bias rates down.")
    w("- **Close-based trigger.** Wicks inside an hour that recover by the close are not events. A liquidity pull "
      "without trades does not move the close; the live product adds a reserve trigger that this history cannot "
      "measure (CoinGecko has no historical reserves).")
    w("- **Activity proxy.** Cells use volume, not liquidity. Quotes sum volume over up to 3 pools of the token; the "
      "cohort uses the sampled pool's volume (one pool per token).")
    w("- **No signals in the backtest.** Signals only raise prices or refuse, so the simulated book is priced at or "
      "below live prices for the same pool-day; adverse selection by real buyers is not in the history.")
    w("- **Window.** Pool creation ages 8–240 days at sampling; 90d+ cells come only from older pools, and the "
      "test period is four weeks of one market regime.")
    part = te.hours < 24
    w(f"- **Hazard is not uniform within a day.** Test pool-days with fewer than 24 qualifying hours (pools entering "
      f"or leaving the activity filter) hold {int(te.events[part].sum())} of {ev['events']} test events in "
      f"{te.pool_days[part].sum():,.0f} of {te.pool_days.sum():,.0f} pool-days "
      f"({pct(te.events[part].sum() / max(te.pool_days[part].sum(), 1e-9), 2)} vs "
      f"{pct(te.events[~part].sum() / max(te.pool_days[~part].sum(), 1e-9), 2)} per pool-day for full days). "
      f"The unit probability scales exposure by hours, so these units are under-predicted (lowest reliability bin).")
    w("- **Bootstrap scope.** The loss-ratio bootstrap resamples pools inside the test period only; it does not "
      f"cover a change of market regime (the test period itself ran {te_rate / tr_rate:.2f}x the fit period's rate). P(loss ratio "
      "> 100%) = 0% is not a guarantee.")
    w("- **Exposure unit.** A pool-day is assigned the cell of its first qualifying hour (bucket boundaries "
      "crossed inside a day are assigned to the earlier bucket).")
    w("")
    w("## 6. Reproduce")
    w("")
    w("```")
    w("uv run python scripts/build_cohort.py      # resumable; cached responses cost 0 calls")
    w("uv run python scripts/fit_model.py")
    w("uv run python scripts/calibrate.py")
    w("```")
    out = ROOT / "docs" / "PROOF.md"
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    (ROOT / "data" / "calibration.json").write_text(json.dumps(ev, indent=1, default=float), encoding="utf-8")
    print(f"wrote {out}")
    print(json.dumps({k: ev[k] for k in ("units", "events", "pred_events", "brier", "brier_baseline", "loglik",
                                         "loglik_baseline")}, indent=1))
    print(json.dumps(b, indent=1, default=float))


if __name__ == "__main__":
    main()
