"""PROBE_REPORT_2.md writer (24h drawdown follow-up)."""
from __future__ import annotations

import time
from typing import Any

from .drawdown import AGE_BUCKETS, EVENT_GAP_H, VOL_BUCKETS

THIN_POOLS = 20      # fewer distinct pools than this: the cell estimate is unreliable
THIN_EVENTS = 10     # fewer distinct >=80% events than this: the premium estimate is unreliable


def _pct(x: float | None, d: int = 2) -> str:
    return "n/a" if x is None else f"{100 * x:.{d}f}%"


def _ci(c: dict, key: str) -> str:
    if c.get(key) is None:
        return "n/a"
    lo, hi = c[key + "_ci"]
    mark = "†" if c.get(key + "_ci_kind") == "rule_of_three" else ""
    return f"{_pct(c[key])} [{_pct(lo)}–{_pct(hi)}]{mark}"


def _prem(c: dict) -> str:
    return "n/a" if c.get("p80") is None else f"${100 * c['p80']:.2f}"


def _thin(c: dict) -> str:
    if not c.get("n_t"):
        return "empty"
    flags = []
    if c["pools"] < THIN_POOLS:
        flags.append(f"<{THIN_POOLS} pools")
    if c.get("p80_episodes", 0) < THIN_EVENTS:
        flags.append(f"<{THIN_EVENTS} events")
    return ", ".join(flags) or "ok"


def _date(ts: float | None) -> str:
    return "n/a" if ts is None else time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ts))


def _row(label_a: str, label_b: str, c: dict) -> str:
    return (f"| {label_a} | {label_b} | {c['n_t']:,} | {c['pools']} | {_ci(c, 'p50')} | {_ci(c, 'p80')} "
            f"| {c.get('p80_episodes', 0)} | {c.get('p80_pools_hit', 0)} | {_thin(c)} |")


def _cell_table(agg: dict, title: str) -> list[str]:
    out = [f"### {title}", "",
           "| Age at t | Volume at t | Start points | Pools | P(drop ≥ 50%) [95% CI] | P(drop ≥ 80%) [95% CI] "
           "| ≥80% events | Pools with a ≥80% event | Reliability |",
           "|---|---|---:|---:|---|---|---:|---:|---|"]
    for an, _, _ in AGE_BUCKETS:
        for vn, _, _ in VOL_BUCKETS:
            out.append(_row(an, vn, agg["cells"][f"{an}|{vn}"]))
    for an, _, _ in AGE_BUCKETS:
        out.append(_row(f"**{an}**", "all", agg["by_age"][an]))
    for vn, _, _ in VOL_BUCKETS:
        out.append(_row("all", f"**{vn}**", agg["by_vol"][vn]))
    out.append(_row("**all**", "**all**", agg["overall"]))
    return out + [""]


def _premium_grid(full: dict, last30: dict) -> list[str]:
    out = ["| Age at t \\ Volume at t | " + " | ".join(vn for vn, _, _ in VOL_BUCKETS) + " | All volumes |",
           "|---|" + "---|" * (len(VOL_BUCKETS) + 1)]

    def half(c: dict) -> str:
        return _prem(c) + ("" if _thin(c) == "ok" else " ⚠")

    def cell(c_full: dict, c_30: dict) -> str:
        return f"{half(c_full)} / {half(c_30)}"

    for an, _, _ in AGE_BUCKETS:
        row = [cell(full["cells"][f"{an}|{vn}"], last30["cells"][f"{an}|{vn}"]) for vn, _, _ in VOL_BUCKETS]
        row.append(cell(full["by_age"][an], last30["by_age"][an]))
        out.append(f"| {an} | " + " | ".join(row) + " |")
    row = [cell(full["by_vol"][vn], last30["by_vol"][vn]) for vn, _, _ in VOL_BUCKETS]
    row.append(cell(full["overall"], last30["overall"]))
    out.append("| All ages | " + " | ".join(row) + " |")
    return out


def _ratio(r: dict | None) -> str:
    if r and (r.get("early_hits") == 0 or r.get("recent_hits") == 0):
        return "n/a (0 hits in one period)"
    if not r or r.get("ratio") is None:
        return "n/a"
    ci = r.get("ratio_ci")
    return f"{r['ratio']:.2f}" + (f" [{ci[0]:.2f}–{ci[1]:.2f}]" if ci else "")


def _stability_line(pc: dict, months: dict) -> str:
    o, s = pc.get("overall"), pc.get("age_standardised")
    if not o or o.get("ratio") is None:
        return "Stability check not possible (no start points in one of the periods)."
    ci = o.get("ratio_ci")
    if ci and ci[0] > 1:
        verdict = "the last 30 days are significantly higher"
    elif ci and ci[1] < 1:
        verdict = "the last 30 days are significantly lower"
    else:
        verdict = "no significant change, but the CI is wide, so the data cannot rule out a 2x shift" \
            if ci and (ci[1] >= 2 or ci[0] <= 0.5) else "no significant change"
    m = [c["p80"] for c in months.values() if c.get("p80") is not None and c["n_t"] >= 1000]
    spread = f" Monthly P(drop ≥ 80%) ranges {_pct(min(m))}–{_pct(max(m))} (months with ≥ 1,000 start points)." if m else ""
    std = f" Age-standardised ratio {_ratio(s)}." if s else ""
    return (f"Stability: P(drop ≥ 80%) in the last 30 days {_pct(o['recent'])} vs {_pct(o['early'])} before "
            f"(disjoint periods): ratio {_ratio(o)}; {verdict}.{std}{spread}")


def _compare_table(pc: dict) -> list[str]:
    out = ["| Group | Before last 30d: P(≥80%) (start points) | Last 30d: P(≥80%) (start points) | Ratio last30 / before [95% CI] |",
           "|---|---|---|---|"]
    for name in ["overall", *[an for an, _, _ in AGE_BUCKETS], "age_standardised"]:
        r = pc.get(name)
        if not r:
            continue
        en = f" ({r['early_n']:,})" if r.get("early_n") is not None else ""
        rn = f" ({r['recent_n']:,})" if r.get("recent_n") is not None else ""
        out.append(f"| {name.replace('_', '-')} | {_pct(r['early'])}{en} | {_pct(r['recent'])}{rn} | {_ratio(r)} |")
    return out


def _short_compare(a: dict, b: dict, label_b: str) -> list[str]:
    out = [f"| Bucket | P(drop ≥ 80%) primary | P(drop ≥ 80%) {label_b} | Premium per $100: primary → {label_b} |",
           "|---|---|---|---|"]
    for an, _, _ in AGE_BUCKETS:
        x, y = a["by_age"][an], b["by_age"][an]
        out.append(f"| age {an} | {_pct(x.get('p80'))} | {_pct(y.get('p80'))} | {_prem(x)} → {_prem(y)} |")
    for vn, _, _ in VOL_BUCKETS:
        x, y = a["by_vol"][vn], b["by_vol"][vn]
        out.append(f"| volume {vn} | {_pct(x.get('p80'))} | {_pct(y.get('p80'))} | {_prem(x)} → {_prem(y)} |")
    for an, _, _ in AGE_BUCKETS:
        for vn, _, _ in VOL_BUCKETS:
            x, y = a["cells"][f"{an}|{vn}"], b["cells"][f"{an}|{vn}"]
            if x.get("p80") != y.get("p80"):
                out.append(f"| {an} × {vn} | {_pct(x.get('p80'))} | {_pct(y.get('p80'))} | {_prem(x)} → {_prem(y)} |")
    x, y = a["overall"], b["overall"]
    out.append(f"| **all** | {_pct(x.get('p80'))} | {_pct(y.get('p80'))} | {_prem(x)} → {_prem(y)} |")
    return out


def _rest_rate(all_c: dict, part_c: dict) -> float | None:
    n = all_c["n_t"] - part_c["n_t"]
    return (all_c["p80_hits"] - part_c["p80_hits"]) / n if n > 0 else None


def _growth_line(sc: dict, fe: dict) -> str:
    n = sc.get("cohort_total") or 0
    if not n:
        return "- Growing the primary sample: n/a."
    q = fe["cohort_pools_with_start_points"] / n
    h = fe.get("cohort_hourly_calls", 0) / n
    return (f"- Growing the primary sample: {100 * q:.0f}% of cohort pools ever qualify. Each extra 1,000 cohort pools "
            f"costs about 50 megafilter calls + 1,000 daily calls + {1000 * h:.0f} hourly calls and adds about "
            f"{1000 * q:.0f} qualifying pools.")


def write_report(res: dict[str, Any], path: str) -> None:
    coh, coh30 = res["cohort"], res["cohort_last30"]
    rob, lt = res["cohort_robust"], res["cohort_longtail"]
    sc, fe = res["screen"], res["fetch"]
    o, o30 = coh["overall"], coh30["overall"]
    comp = res["cohort_composition"]
    L: list[str] = []
    L += ["# PROBE_REPORT_2 — 24h drawdown rates for active Solana pools aged ≥ 7 days", "",
          f"Follow-up to PROBE_REPORT.md. Data as of {_date(res['now_ts'])}. "
          f"Start points t from {_date(res['t_range']['first'])} to {_date(res['t_range']['last'])}.", ""]
    if res.get("warnings"):
        L += ["**Warnings:**", ""] + [f"- {w}" for w in res["warnings"]] + [""]

    L += ["## Answer", "",
          f"- Primary sample (outcome-independent cohort): **{o['pools']} pools, {o['n_t']:,} hourly start points, "
          f"{o['p80_episodes']} distinct ≥ 80% events in {o['p80_pools_hit']} pools**. The data is thin: most "
          "age × volume cells rest on fewer than 10 events.",
          f"- P(drop ≥ 50% within 24h) = **{_ci(o, 'p50')}**; P(drop ≥ 80% within 24h) = **{_ci(o, 'p80')}** "
          f"→ fair premium **{_prem(o)} per $100 of 24h cover** (all ages and volumes, last 30 days: {_prem(o30)}).",
          f"- Clean-close variant (isolated one-candle bad prints that revert on the next trade are removed): "
          f"{_pct(rob['overall']['p80'])} → {_prem(rob['overall'])} per $100. Long-tail tokens only (stablecoins, "
          f"bridged majors and tokenized stocks removed): {_pct(lt['overall']['p80'])} → {_prem(lt['overall'])} per $100.",
          f"- Premium by age (all volumes): " + ", ".join(
              f"{an} {_prem(coh['by_age'][an])}" + ("" if _thin(coh["by_age"][an]) == "ok" else " ⚠")
              for an, _, _ in AGE_BUCKETS) + ". Young pools (7–30 days) carry most of the risk.",
          f"- {_stability_line(res['cohort_period_compare'], res['cohort_by_month'])}",
          f"- Of the start points followed by a ≥ 80% drop, {_pct(o.get('p80_still_down_at_24h'), 0)} still had an "
          "hourly close ≥ 80% below the start price at t+24h.",
          f"- ⚠ marks an estimate with fewer than {THIN_POOLS} pools or fewer than {THIN_EVENTS} distinct ≥ 80% events: "
          "do not price from it. † marks a cell with 0 hits; its upper bound is a rule-of-three bound (3 events of up "
          "to 24 start points each), not a bootstrap.", ""]

    L += ["## Fair premium per $100 cover", "",
          "Fair premium = P(drop ≥ 80%) × $100: the expected payout of a cover bought at a random qualifying hour t "
          "that pays $100 if the hourly close falls ≥ 80% below the close at t within the next 24h. No loading, no "
          "expenses, no adverse selection. Each cell: **all history / last 30 days**; each half is flagged on its "
          "own. Primary sample (cohort).", ""]
    L += _premium_grid(coh, coh30) + [""]

    L += ["## Rates by bucket (primary sample: cohort)", "",
          "95% CIs are pool-cluster bootstrap intervals (resampling pools, not start points): the start points "
          "before a crash all overlap the same event, so they are not independent. With only a few pools hit, the "
          "bootstrap interval is too narrow; trust the event count more. \"≥80% events\" counts distinct crashes: "
          f"hits in the same pool less than {EVENT_GAP_H}h apart are one event, counted on the pool's full series "
          "before bucketing (an event whose start points span two buckets counts in both).", ""]
    L += _cell_table(coh, "All history")
    L += _cell_table(coh30, "Last 30 days only (t ≥ now − 30d)")

    L += ["## Stability over time", "",
          "### Last 30 days vs before (disjoint periods, cohort)", "",
          "The ratio CI comes from a joint pool-cluster bootstrap. The age-standardised row reweights both periods "
          "to the all-history age mix, because recent months hold more young start points.", ""]
    L += _compare_table(res["cohort_period_compare"]) + [""]
    L += ["### By calendar month of t (cohort)", "",
          "| Month (UTC) | Start points | Pools | P(drop ≥ 50%) | P(drop ≥ 80%) [95% CI] | ≥80% events |",
          "|---|---:|---:|---|---|---:|"]
    for m, c in res["cohort_by_month"].items():
        L.append(f"| {m} | {c['n_t']:,} | {c['pools']} | {_pct(c.get('p50'))} | {_ci(c, 'p80')} | {c.get('p80_episodes', 0)} |")
    L += ["", "Every pool in the sample was created 14–180 days before the data date, so early months hold only "
          "start points from the oldest pools, and the age mix shifts over the months.", ""]

    L += ["## Sensitivity", "",
          "### Clean close: isolated bad prints removed (cohort, all history)", "",
          "A hourly close is treated as a bad print when it is below 50% of the previous traded close and the next "
          "traded close is back above 50% of it. It is replaced by the previous close (and carried through empty "
          "hours). This removes one-trade glitches, e.g. a dust trade at a stale price, that the literal "
          "close-based definition counts as crashes.", ""]
    L += _short_compare(coh, rob, "clean close") + [""]
    L += [f"Clean close, last 30 days: P(drop ≥ 80%) {_pct(res['cohort_robust_last30']['overall']['p80'])} → "
          f"{_prem(res['cohort_robust_last30']['overall'])} per $100.", ""]
    L += ["### Long-tail tokens only (cohort, all history)", "",
          f"The population definition admits any active pool. The cohort's qualifying pools include "
          f"{comp['major']['pools']} pools pricing a stablecoin or bridged major ({comp['major']['n_t']:,} start points: "
          f"{', '.join(comp['major']['symbols'])}) and {comp['stock']['pools']} pools pricing a tokenized stock "
          f"({comp['stock']['n_t']:,} start points: {', '.join(comp['stock']['symbols'])}). Their P(drop ≥ 80%) is "
          f"{_pct(_rest_rate(coh['overall'], lt['overall']))}, so they pull the rates down in every volume bucket. "
          "Classification is by symbol (heuristic).", ""]
    L += _short_compare(coh, lt, "long-tail only") + [""]
    L += ["### Hourly low instead of hourly close (cohort, all history)", "",
          "Uses the lowest traded price within each hour (wicks included). A cover that triggers on any trade "
          "print would pay at roughly this rate.", ""]
    L += _short_compare(coh, res["cohort_low"], "hourly low") + [""]
    L += ["### All fetched pools (outcome-selected, context only)", "",
          "Adds pools from the first run's megafilter queries that targeted dead pools (and a few default-sort "
          "pools). These pools were picked partly *because* they are dead now, so this table over-weights pools "
          "that later crashed. Not for pricing.", ""]
    L += _cell_table(res["all"], "All pools, all history")
    b = res["all_last30"]["overall"]
    L += [f"All pools, last 30 days: P(drop ≥ 50%) {_ci(b, 'p50')}, P(drop ≥ 80%) {_ci(b, 'p80')} "
          f"({b['n_t']:,} start points, {b['pools']} pools).", ""]

    sides = res.get("side_changed") or []
    L += ["## Method", "",
          "- **Population, per start point t:** pool age at t ≥ 7 days AND the median of the three trailing 24h "
          "volumes ([t−72h, t−48h], [t−48h, t−24h], [t−24h, t]) ≥ $1k. Every hour t that qualifies is a start point.",
          "- **Outcome:** drop = 1 − (min hourly close in (t, t+24h]) / (close at t). The close at t is the close of "
          "the hourly candle ending at t; the window is the 24 hourly closes ending at t+1h … t+24h. Only start "
          "points whose full 24h window is in the past are used.",
          "- **Buckets:** age = t − pool creation time. Volume at t = the same 3-day median daily (24h) volume "
          "used in the population filter, so every start point falls in exactly one bucket. Liquidity (reserve) is "
          "not available historically from CoinGecko (megafilter gives only the current reserve), so volume is used.",
          "- **Gaps:** hours with no candle had no trades. The price is carried forward and the volume is 0.",
          "- **Price side:** the long-tail token of the pair: token=quote when the base is SOL/USDC/USDT (by mint) "
          "or, by symbol, a bridged major or tokenized stock paired with a long-tail token"
          + (f" ({len(sides)} pools switched by symbol: {', '.join(s['name'] for s in sides[:12])})" if sides else "")
          + ". Pools where both sides are majors price the base token.",
          "- **Primary sample:** the outcome-independent cohort from the first run (narrow creation-time slices, "
          "sorted by creation time; not selected on whether the pool is alive or dead now). Context table: all "
          "pools with cached daily history.",
          "- **Last 30 days:** start points with t ≥ data date − 30 days (their windows end by the data date).", ""]

    L += ["## Data and calls", "",
          f"- Pools from the first run: {sc['pools_total']:,} (cohort {sc['cohort_total']:,}). Pools with cached "
          f"daily history: {sc['pools_total'] - sc['no_cached_daily']:,} (cohort missing: "
          f"{sc['no_cached_daily_cohort']}). {sc['no_cached_daily']:,} non-cohort pools were never fetched daily in "
          "the first run (its --max-daily cap) and are not used: they are outside the primary sample.",
          f"- Screen on cached daily candles: {sc['candidates']:,} pools could ever qualify (cohort "
          f"{sc['candidates_cohort']:,}). A pool can qualify only if some UTC day after age 3 days had ≥ $500 of "
          "volume (a 24h block ≥ $1k overlaps at most two UTC days). Hourly data was fetched only around those days.",
          f"- Hourly fetch: {fe['pools_attempted']:,}/{fe['pools_planned']:,} pools, {fe['calls']:,} requests in this "
          f"run (live {res['stats']['live_calls_total']:,}, cache hits {res['stats']['cache_hits_total']:,}), "
          f"{fe['errors']} errors, {fe['incomplete_span']} pools whose span hit the per-pool call cap.",
          f"- Pools with ≥ 1 qualifying start point: {fe['pools_with_start_points']:,} "
          f"(cohort {fe['cohort_pools_with_start_points']:,}).",
          _growth_line(sc, fe),
          f"- Live API calls for this follow-up over all its runs: {res.get('live_calls_all_runs', 0):,} "
          f"({res.get('runs', 1)} runs; responses are cached, so re-runs cost only what is new).",
          f"- Elapsed (this run): {res['elapsed_s']:.0f}s.", ""]

    L += ["## Caveats", "",
          "- **Thin data.** The premiums rest on a few dozen crashes. Age × volume cells mostly have fewer than 10 "
          "events, so only the age and volume marginals and the overall rate are usable, and even those have wide CIs.",
          "- **Overlapping windows.** P is the share of qualifying hours from which a ≥ 80% drop follows, i.e. the "
          "payout probability of a 24h cover bought at a random qualifying hour. One crash makes up to 24 "
          "consecutive start points hit; use the event and pool counts and the CIs, not the start-point count.",
          "- **Close-based trigger.** A crash inside an hour that recovers by the hour's close is not counted (see "
          "the hourly-low sensitivity). One-trade bad prints are counted (see the clean-close sensitivity). A "
          "liquidity pull (rug by LP removal) does not move the AMM price by itself; it shows up only when later "
          "trades push the price down, so some rugs are missed.",
          "- **Survivorship.** Only pools that the megafilter still lists (created 14–180 days ago) are in the "
          "sample. Pools that the API dropped from its index are missing.",
          "- **Adverse selection.** Fair premium assumes buyers are not better informed than a random hour. Real "
          "buyers will buy cover when they fear a crash, so the realised loss rate will be higher.",
          "- **Sample window.** The sample covers pools created up to 180 days before the data date, so 90d+ start "
          "points come only from the oldest pools and recent months dominate.", ""]

    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(L))
