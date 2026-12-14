"""Render PROBE_REPORT.md from the results dict produced by run_probe.py."""
from __future__ import annotations

import math
from datetime import datetime, timezone
from pathlib import Path

from .survival import HORIZONS, SURVIVAL_AGES, VOLUME_BUCKETS

KILL_DEAD_MIN = 500
KILL_RATE_7D = 0.40
MIN_N = 30            # minimum at-risk pools for a cell to be used in a decision
FULL_DATASET_SIZES = (1_000, 5_000, 20_000)


def pct(x: float | None, d: int = 1) -> str:
    return "n/a" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{100 * x:.{d}f}%"


def cell_str(c: dict) -> str:
    if not c or c["n"] == 0:
        return "–"
    lo, hi = c["ci95"]
    return f"{pct(c['rate'])} ({c['deaths']}/{c['n']}; CI {pct(lo, 0)}–{pct(hi, 0)})"


def _paging_limits(q1: dict) -> tuple[bool, int | None]:
    """(our max_pages cap was hit, deepest page at which the API itself refused paging)."""
    rows = list(q1.get("experiments", [])) + list((q1.get("cohort") or {}).get("slices", []))
    ours = any("max_pages" in (e.get("stop_reason") or "") for e in rows)
    api_cap = None
    for e in rows:
        r = e.get("stop_reason") or ""
        if r.startswith("error") and e.get("pages_ok", 0) > 0:
            api_cap = max(api_cap or 0, e["pages_ok"])
    return ours, api_cap


def decide(res: dict) -> dict:
    out: dict = {"verdict": None, "reasons": [], "insurable": [], "rates_source": "cohort_rates"}
    if res.get("blocking_errors"):
        out["reasons"] += [f"Blocked: {e}" for e in res["blocking_errors"]]
    if "q3" not in res:
        out["verdict"] = "INCONCLUSIVE"
        out["reasons"].append("Run did not reach Q3; no death-rate data.")
        return out
    q3 = res["q3"]
    # --- K1: dead pools with usable OHLCV history (decided on the DIRECT count) --------
    direct = q3["dead_now_usable"]
    usable_rate = direct / q3["dead_now_fetched"] if q3["dead_now_fetched"] else 0.0
    unfetched = q3["dead_now_total"] - q3["dead_now_fetched"]
    extrapolated = direct + round(unfetched * usable_rate)
    k1_fail = direct < KILL_DEAD_MIN
    ours, api_cap = _paging_limits(res["q1"])
    out["k1"] = {"direct": direct, "extrapolated": extrapolated, "fail": k1_fail, "usable_rate": usable_rate,
                 "our_page_cap_hit": ours, "api_page_cap": api_cap}
    note = []
    if unfetched:
        note.append(f"~{extrapolated} if the {unfetched} unfetched dead pools have the same {pct(usable_rate)} usable rate")
    if ours:
        note.append("our --max-pages cap was hit, so the same queries return more pools")
    if api_cap:
        note.append(f"the API refused paging past page ~{api_cap}; more pools only via narrower age slices")
    out["reasons"].append(
        f"K1 dead-now pools with usable OHLCV history (measured): **{direct}** (kill if < {KILL_DEAD_MIN}) → "
        f"{'FAIL' if k1_fail else 'pass'}" + (f" ({'; '.join(note)})" if note else ""))

    # --- K2: 7-day conditional death rate per age bucket (cohort only) ---------------
    rates = q3["cohort_rates"]
    ages_ok = [a for a in SURVIVAL_AGES if rates["overall"][str(a)]["7"]["n"] >= MIN_N]
    if not ages_ok:
        out["reasons"].append(
            f"K2 not evaluable: no age bucket in the outcome-independent cohort has >= {MIN_N} at-risk pools "
            "with 7d follow-up (the dead-targeted table is outcome-selected and is not used for decisions)")
        out["verdict"] = "NO-GO" if k1_fail else "INCONCLUSIVE"
        return out
    r7 = {a: rates["overall"][str(a)]["7"]["rate"] for a in ages_ok}
    k2_fail = all(v > KILL_RATE_7D for v in r7.values())
    out["k2"] = {"rates_7d": r7, "fail": k2_fail}
    skipped = [a for a in SURVIVAL_AGES if a not in ages_ok]
    out["reasons"].append(
        "K2 7d conditional death rate by survived age (cohort): " + ", ".join(f"{a}d={pct(v)}" for a, v in r7.items())
        + (f" (ages {skipped} have n < {MIN_N})" if skipped else "")
        + f" — kill if ALL > {pct(KILL_RATE_7D, 0)} → {'FAIL' if k2_fail else 'pass'}")

    # --- insurable buckets ------------------------------------------------------
    for a in SURVIVAL_AGES:
        ov = rates["overall"][str(a)]
        if ov["7"]["n"] >= MIN_N and ov["7"]["rate"] <= KILL_RATE_7D:
            out["insurable"].append({"age": a, "bucket": "all volumes", "p7": ov["7"], "p1": ov["1"]})
        for b, *_ in VOLUME_BUCKETS:
            c7 = rates["by_volume"][str(a)][b]["7"]
            c1 = rates["by_volume"][str(a)][b]["1"]
            if c7["n"] >= MIN_N and c7["rate"] <= KILL_RATE_7D:
                out["insurable"].append({"age": a, "bucket": b, "p7": c7, "p1": c1})
    if res.get("blocking_errors"):
        out["verdict"] = "NO-GO" if (k1_fail or k2_fail) else "INCONCLUSIVE"
    else:
        out["verdict"] = "NO-GO" if (k1_fail or k2_fail) else "GO"
    return out


def cost_model(res: dict) -> list[str]:
    st, q1, q2 = res["stats"], res["q1"], res["q2"]
    by = st["live_calls_by_endpoint"]
    mf_calls = by.get("/onchain/pools/megafilter", 0) + st["cache_hits_by_endpoint"].get("/onchain/pools/megafilter", 0)
    union = max(1, q1["union"]["unique"])
    mf_per_pool = mf_calls / union
    hour_pp = q2["hour_calls_per_pool"]
    day_pp = q2.get("day_calls_per_pool") or 1.0
    tr_ok = [t for t in (res.get("q4") or []) if not t.get("error") and t["pages"] > 0]
    tr_measured = bool(tr_ok)
    tr_pp = sum(t["pages"] for t in tr_ok) / len(tr_ok) if tr_ok else 1.0   # fallback: documented minimum
    plan = res.get("plan") or {}
    per_min = plan.get("rate_used_for_projection") or st["rate_per_min_used"]
    rate_src = plan.get("rate_source", "unknown")
    monthly = (res.get("plan") or {}).get("monthly_call_credit")
    lines = ["| Dataset size | Discovery (megafilter) | Daily OHLCV | Hourly OHLCV | Trades (first 7d) | Holders | Total calls | Time at plan limit | % of monthly credits |",
             "|---|---|---|---|---|---|---|---|---|"]
    for n in FULL_DATASET_SIZES:
        parts = [math.ceil(n / 20), n * day_pp, n * hour_pp, n * tr_pp, n]
        total = sum(parts)
        mins = total / per_min if per_min else float("nan")
        share = pct(total / monthly) if monthly else "n/a"
        lines.append(f"| {n:,} pools | {parts[0]:,.0f} | {parts[1]:,.0f} | {parts[2]:,.0f} | {parts[3]:,.0f} | {parts[4]:,.0f} | "
                     f"{total:,.0f} | {mins:,.1f} min | {share} |")
    lines.append("")
    lines.append(f"Assumptions (measured in this run): discovery ≈ 20 pools/call at best (this run used {mf_per_pool:.3f} "
                 f"megafilter calls per unique pool because experiments overlap); daily OHLCV = {day_pp:.2f} calls/pool (≤6-month range per call); "
                 f"hourly OHLCV = {hour_pp:.2f} calls/pool; trades = {tr_pp:.2f} pages/pool for the first 7 days "
                 + ("(capped at 3 pages, so a lower bound for busy pools)" if tr_measured else "(NOT measured — trades calls failed; assumed 1)")
                 + f"; holders = 1 call/token. Rate used for timing: {per_min}/min (source: {rate_src}; the client itself throttles to 85%).")
    return lines


def write_report(res: dict, path: str) -> None:
    d = decide(res)
    now = datetime.fromtimestamp(res["now_ts"], tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    L: list[str] = []
    w = L.append
    fake = res.get("args", {}).get("fake")
    w("# PROBE_REPORT — Solana long-tail pool death insurance (feasibility probe)")
    w("")
    if fake:
        w("> ⚠️ **SYNTHETIC RUN (`--fake`)** — numbers below come from a fake API used to test the pipeline. They mean nothing.")
        w("")
    w(f"## VERDICT: **{d['verdict']}**")
    w("")
    for r in d["reasons"]:
        w(f"- {r}")
    w("")
    if res.get("warnings"):
        w("**Warnings (do not change the verdict):**")
        w("")
        for x in res["warnings"]:
            w(f"- {x}")
        w("")
    if d["verdict"] == "GO" or d["insurable"]:
        w(f"### Insurable buckets (7d conditional death rate ≤ {pct(KILL_RATE_7D, 0)}, n ≥ {MIN_N})")
        w("")
        w("Fair premium = conditional death rate over the cover period (no loading, no expenses). "
          f"Source table: `{d['rates_source']}`.")
        w("")
        if d["insurable"]:
            w("| Survived age | 24h volume at that age | Fair premium 24h cover | Fair premium 7d cover |")
            w("|---|---|---|---|")
            for b in d["insurable"]:
                w(f"| {b['age']}d | {b['bucket']} | {cell_str(b['p1'])} | {cell_str(b['p7'])} |")
        else:
            w("_None met the threshold with enough data._")
        w("")
    w("## Run metadata")
    w("")
    plan = res.get("plan") or {}
    st = res.get("stats") or {}
    w(f"- Run time (\"now\"): {now}; elapsed {res.get('elapsed_s', 'n/a')} s")
    w(f"- Plan: `{plan.get('plan')}` — {plan.get('rate_limit_request_per_minute')} req/min, "
      f"{plan.get('monthly_call_credit')} credits/month, {plan.get('current_remaining_monthly_calls')} remaining before this run "
      f"(from `GET /key`; rate source: {plan.get('rate_source')})" + (f" — /key error: {plan['error']}" if plan.get("error") else ""))
    w(f"- Live API calls: **{st.get('live_calls_total')}** (cache hits {st.get('cache_hits_total')}, retries {st.get('retries')}, "
      f"throttle wait {st.get('throttle_wait_seconds')} s)")
    w("")
    if "q1" in res:
        _q1(res, w)
    if "q2" in res:
        _q2(res, w)
    if "q3" in res:
        _q3(res, d, w)
    if "q4" in res:
        _q4(res, w)
    if "q5" in res:
        _q5(res, w)
    if "q2" in res and "q1" in res:
        w("## Q6 — Rate limit / cost")
        w("")
        w("Live calls by endpoint in this run:")
        w("")
        w("| Endpoint | Live calls | Cache hits |")
        w("|---|---|---|")
        keys = sorted(set(st["live_calls_by_endpoint"]) | set(st["cache_hits_by_endpoint"]))
        for k in keys:
            w(f"| `{k}` | {st['live_calls_by_endpoint'].get(k, 0)} | {st['cache_hits_by_endpoint'].get(k, 0)} |")
        w(f"| **total** | **{st['live_calls_total']}** | {st['cache_hits_total']} |")
        w("")
        if st.get("errors"):
            w(f"Errors by endpoint/status: `{st['errors']}`")
            w("")
        w("Projected cost for a full dataset:")
        w("")
        L.extend(cost_model(res))
        w("")
    Path(path).write_text("\n".join(L) + "\n", encoding="utf-8")


def _q1(res, w):
    q1 = res["q1"]
    w("## Q1 — Dead-pool supply via `/onchain/pools/megafilter`")
    w("")
    w("All queries: `networks=solana&pool_created_hour_min=336&pool_created_hour_max=4320` (14–180 days old), 20 pools/page. "
      "\"Dead now\" = `reserve_in_usd < $1k` OR `volume_usd.h24 < $1k` at snapshot time.")
    w("")
    w("**Page-depth probe** (`sort=pool_created_at_desc`): " + ", ".join(
        f"page {p['page']} → {p['rows'] if not p['error'] else p['error']}" for p in q1["page_cap_probe"]))
    w("")
    w("| Experiment | Extra params | Pages | Stop reason | Pools | Alive | Dead | Unknown | reserve<$1k | vol24=0 |")
    w("|---|---|---|---|---|---|---|---|---|---|")
    for e in q1["experiments"]:
        w(f"| {e['name']} | `{e['params']}` | {e['pages_ok']} | {e['stop_reason']} | {e['unique']} | {e['alive']} | "
          f"{e['dead']} | {e.get('unknown', 0)} | {e['reserve_lt_1k']} | {e['vol24_eq_0']} |")
    c = q1["cohort"]
    w(f"| **cohort** ({len(c['slices'])} × {c['slice_hours']}h age slices, `sort=pool_created_at_desc`, ≤{c['pages_per_slice']} pages) | "
      f"slices across 14–180d | – | – | {c['unique']} | {c['alive']} | {c['dead']} | {c.get('unknown', 0)} | {c['reserve_lt_1k']} | {c['vol24_eq_0']} |")
    u = q1["union"]
    w(f"| **UNION (deduped)** | | | | **{u['unique']}** | **{u['alive']}** | **{u['dead']}** | {u.get('unknown', 0)} | {u['reserve_lt_1k']} | {u['vol24_eq_0']} |")
    w("")
    w("\"Unknown\" = megafilter reported neither reserve nor 24h volume; excluded from alive/dead counts and from the Q2 sample.")
    w("")
    oow = sum(e.get("out_of_window", 0) for e in q1["experiments"])
    if oow:
        w(f"⚠️ {oow} returned pools fell outside the requested age window (filter not honoured exactly).")
        w("")
    if q1.get("fatal"):
        w(f"⚠️ Collection stopped early: {q1['fatal']}")
        w("")
    w("Union by DEX (top 10): " + ", ".join(f"`{k}` {v['alive']}A/{v['dead']}D" for k, v in list(q1["union_by_dex"].items())[:10]))
    w("")
    if u["unique"] >= 1000 and u["dead"] >= KILL_DEAD_MIN:
        verdict = "YES"
    elif u["unique"] >= 1000:
        verdict = f"PARTIAL — 1000+ pools, but only {u['dead']} dead-now reachable"
    else:
        verdict = "NO"
    best = sorted(q1["experiments"], key=lambda e: -e["dead"])[:3]
    w(f"**Answer:** {verdict}. {u['unique']} unique Solana pools aged 14–180d collected: {u['dead']} dead-now and "
      f"{u['alive']} alive. Experiments that surfaced the most dead pools: "
      + "; ".join(f"`{e['name']}` {e['params']} → {e['dead']} dead / {e['unique']} ({e['stop_reason']})" for e in best)
      + f". The outcome-independent cohort gave {c['unique']} pools ({c['dead']} dead).")
    w("")


def _q2(res, w):
    q2 = res["q2"]
    w("## Q2 — OHLCV history for alive vs dead pools")
    w("")
    w("Random sample (seeded) from the Q1 union. `include_empty_intervals=false`, so candles = intervals with real trades. "
      "\"Covers creation\" = first candle within 24h (hour) / 48h (day) of `pool_created_at`.")
    w("")
    w("| Timeframe | Group | Pools | Non-empty | Covers creation | Errors | Median candles | Median start gap (h) | Median last-candle age (d) | Median active-interval share |")
    w("|---|---|---|---|---|---|---|---|---|---|")
    for tf in ("day", "hour"):
        for g in ("alive", "dead"):
            s = q2[tf][g]
            w(f"| {tf} | {g} | {s['pools']} | {s['non_empty_pct']}% | {s['covers_creation_pct']}% | {s['errors']} | "
              f"{s['median_candles']} | {s['median_start_gap_h']} | {s['median_last_candle_age_d']} | {s['median_active_frac']} |")
    w("")
    w(f"Hourly history needed {q2['hour_calls_per_pool']} calls/pool on average (1000 candles per call).")
    w("")
    ss = q2.get("sample_sizes", {})
    parts = []
    for g in ("dead", "alive"):
        parts.append(f"{g} (n={ss.get(g, q2['day'][g]['pools'])}): hourly non-empty {q2['hour'][g]['non_empty_pct']}% / "
                     f"from creation {q2['hour'][g]['covers_creation_pct']}%, daily non-empty {q2['day'][g]['non_empty_pct']}% / "
                     f"from creation {q2['day'][g]['covers_creation_pct']}%")
    w("**Answer — coverage:** " + "; ".join(parts) + ".")
    w("")
    no_dead = not q2["day"]["dead"]["pools"]
    trunc = [] if no_dead else [tf for tf in ("hour", "day")
                                if q2[tf]["dead"]["non_empty_pct"] - q2[tf]["dead"]["covers_creation_pct"] > 5]
    empty = [] if no_dead else [tf for tf in ("hour", "day") if q2[tf]["dead"]["non_empty_pct"] < 95]
    if no_dead:
        w("⚠️ No dead pools were sampled, so dead-pool coverage could not be measured.")
    elif not trunc and not empty:
        w("Dead pools have history from creation; it ends at their last trade (no candles afterwards). "
          "That is the death, not truncation. The analysis fills those days as zero volume.")
    else:
        if empty:
            w(f"⚠️ Some dead pools return EMPTY history for: {', '.join(empty)}.")
        if trunc:
            w(f"⚠️ TRUNCATED: some dead pools' {', '.join(trunc)} history starts > 24h/48h after creation "
              f"(median start gap: hour {q2['hour']['dead']['median_start_gap_h']} h, day {q2['day']['dead']['median_start_gap_h']} h).")
    w("")
    w("<details><summary>Per-pool rows</summary>")
    w("")
    w("| Group | Pool | DEX | Created | Day candles | Day gap h | Hour candles | Hour gap h | Last trade (d ago) |")
    w("|---|---|---|---|---|---|---|---|---|")
    for r in q2["rows"]:
        dd, hh = r["day"], r["hour"]
        w(f"| {r['group']} | `{r['address'][:10]}…` | {r['dex']} | {r['created_at'][:10]} | {dd.get('n', 0)} | {dd.get('start_gap_h', '–')} | "
          f"{hh.get('n', 0)} | {hh.get('start_gap_h', '–')} | {dd.get('last_candle_age_d', '–')} |")
    w("")
    w("</details>")
    w("")


def _rate_tables(rates: dict, w, volume: bool = True):
    w("| Survived ≥ | At risk (24h) | P(die ≤24h) | At risk (7d) | P(die ≤7d) | Censored (7d) | Already dead |")
    w("|---|---|---|---|---|---|---|")
    for a in SURVIVAL_AGES:
        o = rates["overall"][str(a)]
        w(f"| {a}d | {o['1']['n']} | {cell_str(o['1'])} | {o['7']['n']} | {cell_str(o['7'])} | "
          f"{rates['censored'][str(a)]['7']} | {rates['dead_before'][str(a)]} |")
    w("")
    if not volume:
        return
    w("By 24h volume on day a (7d horizon / 24h horizon):")
    w("")
    w("| Survived ≥ | " + " | ".join(b for b, *_ in VOLUME_BUCKETS) + " |")
    w("|---|" + "---|" * len(VOLUME_BUCKETS))
    for a in SURVIVAL_AGES:
        cells = []
        for b, *_ in VOLUME_BUCKETS:
            c7 = rates["by_volume"][str(a)][b]["7"]
            c1 = rates["by_volume"][str(a)][b]["1"]
            cells.append("–" if c7["n"] == 0 and c1["n"] == 0 else
                         f"7d {pct(c7['rate'], 0)} (n={c7['n']}) / 24h {pct(c1['rate'], 0)} (n={c1['n']})")
        w(f"| {a}d | " + " | ".join(cells) + " |")
    w("")


def _q3(res, d, w):
    q3 = res["q3"]
    w("## Q3 — Death label and conditional death rates")
    w("")
    w("**Death** = daily close ≤ 10% of the running peak **and** daily volume < $1k, for 3 consecutive UTC days. "
      "Peak = running max of daily closes"
      + (", merged with hourly closes of the first 48h (1 extra call/pool), so a same-day pump-and-rug is caught"
         if q3.get("early_hourly_used") else " (first-48h hourly peak disabled)")
      + ". Wicks (high) are not used. Days without trades are filled (volume 0, price = last close).")
    w("")
    w("**Event time** = the death day, i.e. the first of the 3 qualifying days (onset). \"Survived a days\" = no onset by the "
      "end of day a (day 0 = creation day, partial). A pool counts for horizon h at age a only if day a+h+2 is observed: "
      "the 2 extra days are needed to confirm an onset (right-censoring). The table dated at confirmation "
      "(end of the 3rd day, when a claim could be triggered) is shown below as a sensitivity check.")
    w("")
    w("**Liquidity bucketing:** pool OHLCV has no reserve/liquidity history, and megafilter only gives today's reserve "
      "(using it would leak the outcome). So buckets use **24h volume of day a** (known at the conditioning time). "
      "Historical liquidity could be rebuilt from `/pools/{addr}/liquidity_events` (Analyst+); not tested here.")
    w("")
    w(f"- Daily OHLCV fetched for {q3['targets']} of {q3['candidates']} candidate pools ({q3['dropped_by_cap']} skipped by the "
      f"`--max-daily` cap; cohort dropped by cap: {q3['cohort_dropped_by_cap']}); {q3['fetch_errors']} fetch errors; "
      f"usable history (non-empty, starts within 48h of creation): {q3['usable_total']}")
    w(f"- Dead-now pools: {q3['dead_now_total']} found, {q3['dead_now_fetched']} fetched, **{q3['dead_now_usable']} with usable history**")
    w(f"- Pools meeting the OHLCV death label: {q3['ohlcv_label_dead_usable']} "
      f"({q3['ohlcv_label_dead_among_dead_now']} of them also dead-now by snapshot; {q3['revived_after_death']} traded ≥ $1k/day again after death)")
    w(f"- Diagnostics: {q3['few_candles']} pools traded on < 3 days in total ({q3['few_candles_dead']} labelled dead; kept, not dropped). "
      f"{q3['stalled_no_crash']} pools went 3+ days under $1k volume **without** a 90% drop (abandoned; not dead by this definition). "
      f"{q3['day0_wick_10x']} pools had a day-0 high ≥ 10× the day-0 close (intraday rug; {q3['day0_wick_10x_dead']} labelled dead).")
    w(f"- Onset day histogram: {q3['onset_day_hist']}")
    w("")
    w(f"### Primary: outcome-independent cohort ({q3['cohort_usable']} usable of {q3['cohort_pools']}; {q3['cohort_dead_label']} deaths)")
    w("")
    w("Cohort = pools picked by creation time only (`sort=pool_created_at_desc` inside narrow age slices), so the sample is "
      "not selected on whether the pool is alive or dead today. **All GO/NO-GO decisions use this table.**")
    w("")
    _rate_tables(q3["cohort_rates"], w)
    w("#### Sensitivity: same cohort, death dated at confirmation (end of 3rd qualifying day)")
    w("")
    _rate_tables(q3["cohort_rates_confirm"], w, volume=False)
    w(f"#### Context: alternative \"abandonment\" label (NOT the brief's definition, not used for the verdict)")
    w("")
    w(f"Abandoned = 24h volume < $1k for 3 consecutive days **after** at least one day ≥ $1k; price is ignored. "
      f"{q3.get('never_active_1k', 'n/a')} usable pools never reached $1k/day at all (born dead: they can never meet either label). "
      f"Cohort pools abandoned: {q3.get('cohort_abandoned', 'n/a')}.")
    w("")
    if "cohort_rates_abandon" in q3:
        _rate_tables(q3["cohort_rates_abandon"], w)
    w("### Context only: every pool with usable history (outcome-selected — dead-targeted queries over-sample deaths)")
    w("")
    _rate_tables(q3["all_rates"], w)
    w(f"Decision cells need at least {MIN_N} at-risk pools.")
    w("")


def _q4(res, w):
    w("## Q4 — Trades in a time range (`/pools/{addr}/trades/range`)")
    w("")
    w("Params: `from`/`to` = first 7 days after creation (ISO), `per_page=300`, `include_anomalous=true`, up to 3 cursor pages.")
    w("")
    w("| Pool | Dead now | Trades | Pages (more?) | tx_from_address | block_timestamp | is_anomalous | Anomalous trades | Unique senders | Top sender share | Error |")
    w("|---|---|---|---|---|---|---|---|---|---|---|")
    for t in res["q4"]:
        fp = t["fields_present"]
        w(f"| `{t['pool'][:10]}…` | {t['dead_now']} | {t['trades']} | {t['pages']} ({'yes' if t['more_pages'] else 'no'}) | "
          f"{'✅' if fp['tx_from_address'] else '❌'} | {'✅' if fp['block_timestamp'] else '❌'} | {'✅' if fp['is_anomalous'] else '❌'} | "
          f"{t['anomalous']} | {t['unique_senders']} | {t['top_sender_trade_share']} | {t['error'] or ''} |")
    w("")
    fields = sorted({f for t in res["q4"] for f in t["all_fields"]})
    w(f"All attribute fields seen: `{', '.join(fields)}`")
    w("")
    ok = [t for t in res["q4"] if t["trades"]]
    all_ok = ok and all(all(t["fields_present"].values()) for t in ok)
    w(f"**Answer:** {'confirmed' if all_ok else 'NOT fully confirmed'}. `tx_from_address`, `block_timestamp` and `is_anomalous` "
      f"are {'present on every returned trade' if all_ok else 'missing in some responses (see table)'}.")
    w("")


def _q5(res, w):
    w("## Q5 — Top holders (`/tokens/{addr}/top_holders`)")
    w("")
    w("| Token | holders= | Returned | `label` field | `wallet_tag` field | Labelled | Label values | Top-10 % supply | Error |")
    w("|---|---|---|---|---|---|---|---|---|")
    rows = list(res["q5"]) + [res[k] for k in ("q5_max_test", "q5_cap_test") if res.get(k)]
    for h in rows:
        if h.get("error"):
            w(f"| `{h['token'][:10]}…` | {h['holders_param']} | – | – | – | – | – | – | {h['error']} |")
            continue
        w(f"| `{h['token'][:10]}…` | {h['holders_param']} | {h['returned']} | {h['has_label_field']} | {h['has_wallet_tag_field']} | "
          f"{h['labelled_count']} | {h['label_values']} | {h['top10_pct_supply']} | |")
    w("")
    ok = [h for h in res["q5"] if not h.get("error")]
    mx = max((h["returned"] for h in ok), default=0)
    wt = any(h["has_wallet_tag_field"] for h in ok)
    mt = res.get("q5_max_test") or {}
    ct = res.get("q5_cap_test") or {}
    w(f"`holders=max` returned {mt.get('returned', 'n/a')}; `holders=50` → {ct.get('error') or ct.get('returned')}.")
    w("")
    w(f"**Answer:** max holders returned with `holders=40` = **{mx}** (docs say 40 for Solana). `wallet_tag` field "
      f"{'IS present' if wt else 'is NOT present'}; the docs and the response use a nullable `label` instead.")
    w("")
