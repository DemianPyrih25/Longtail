"""Feasibility probe: Solana long-tail pool death insurance (CoinGecko onchain data).

Usage:
    python run_probe.py                 # real run (needs COINGECKO_API_KEY in env or .env)
    python run_probe.py --no-cache      # real run, ignore cached responses (fresh "now")
    python run_probe.py --fake          # offline end-to-end run against a synthetic API
Outputs: PROBE_REPORT.md (+ raw/intermediate JSON under data/, gitignored).
Fake runs write only under data/fake/ and never touch PROBE_REPORT.md.
"""
from __future__ import annotations

import argparse
import json
import random
import time
from pathlib import Path

from probe import history, micro, pools, survival
from probe.client import CACHE_DIR, FatalApiError
from probe.report import write_report

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
NOW_FILE = CACHE_DIR / "now.json"
STALE_NOW_H = 6


def save(name: str, obj) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / name).write_text(json.dumps(obj, indent=1, default=str), encoding="utf-8")


def resolve_now(no_cache: bool) -> float:
    """'now' is tied to the response cache so a cached re-run stays self-consistent.

    --no-cache moves the old cache aside (data/cache_prev_<ts>, nothing is deleted) and starts a
    fresh one, so a fresh "now" can never be paired with responses fetched at an older time.
    """
    if no_cache and CACHE_DIR.exists() and any(CACHE_DIR.iterdir()):
        CACHE_DIR.rename(CACHE_DIR.parent / f"cache_prev_{int(time.time())}")
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    has_cache = any(p.name != "now.json" for p in CACHE_DIR.glob("*.json"))
    if not no_cache and has_cache and NOW_FILE.exists():
        now_ts = json.loads(NOW_FILE.read_text())["now_ts"]
        age_h = (time.time() - now_ts) / 3600
        if age_h > STALE_NOW_H:
            print(f"WARNING: reusing cached run from {age_h:.1f}h ago. Use --no-cache for fresh data.")
        return now_ts
    now_ts = time.time()
    NOW_FILE.write_text(json.dumps({"now_ts": now_ts}))
    return now_ts


def main() -> None:
    global DATA
    ap = argparse.ArgumentParser()
    ap.add_argument("--fake", action="store_true", help="offline run against a synthetic API")
    ap.add_argument("--max-pages", type=int, default=50, help="max megafilter pages per experiment")
    ap.add_argument("--cohort-slices", type=int, default=30)
    ap.add_argument("--cohort-pages", type=int, default=3)
    ap.add_argument("--max-daily", type=int, default=5000, help="cap on pools fetched with daily OHLCV for Q3")
    ap.add_argument("--no-early-hourly", action="store_true",
                    help="skip the 1 extra hourly call/pool used to catch same-day pump-and-rug peaks")
    ap.add_argument("--sample-per-group", type=int, default=25)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--no-cache", action="store_true", help="don't read cached responses (still writes them)")
    ap.add_argument("--report", default=None)
    ap.add_argument("--rate", type=int, default=None, help="override requests/min if /key doesn't report it")
    args = ap.parse_args()

    t_start = time.time()
    if args.fake:
        from tests.fake_api import FakeClient
        DATA = ROOT / "data" / "fake"
        args.report = args.report or str(DATA / "FAKE_REPORT.md")
        client = FakeClient(seed=args.seed)
        now_ts = client.now_ts
    else:
        from probe.client import CoinGeckoClient
        args.report = args.report or str(ROOT / "PROBE_REPORT.md")
        now_ts = resolve_now(args.no_cache)          # before the client: may move the cache dir
        client = CoinGeckoClient(use_cache=True, write_cache=True)

    res: dict = {"args": vars(args), "now_ts": now_ts, "blocking_errors": [], "warnings": []}

    def finish() -> None:
        res["stats"] = client.stats()
        res["elapsed_s"] = round(time.time() - t_start, 1)
        save("results.json", res)
        write_report(res, args.report)
        print(f"done in {res['elapsed_s']}s, live calls {res['stats']['live_calls_total']} -> {args.report}")

    try:
        run(client, args, now_ts, res)
    except FatalApiError as e:
        # After Q3 the verdict inputs are complete; a later outage only loses Q4/Q5 detail.
        (res["warnings"] if res.get("q3_complete") else res["blocking_errors"]).append(f"stopped early: {e}")
        print(f"FATAL: {e} — writing a partial report")
    except Exception as e:  # noqa: BLE001 — never lose a paid-for run without a report
        (res["warnings"] if res.get("q3_complete") else res["blocking_errors"]).append(f"crashed: {type(e).__name__}: {str(e)[:200]}")
        print(f"ERROR: {type(e).__name__}: {e} — writing a partial report")
        import traceback
        traceback.print_exc()
    finally:
        finish()


def run(client, args, now_ts: float, res: dict) -> None:
    # ---- plan / rate limit --------------------------------------------------
    print("[0] /key (plan & limits)")
    res["plan"] = {}
    try:
        key = client.get("/key", cache=False)
        res["plan"] = {k: key.get(k) for k in (
            "plan", "rate_limit_request_per_minute", "monthly_call_credit", "current_total_monthly_calls",
            "current_remaining_monthly_calls", "api_key_rate_limit_request_per_minute", "api_key_monthly_call_credit")}
    except FatalApiError:
        raise
    except Exception as e:  # noqa: BLE001
        res["plan"] = {"error": str(e)[:300]}
    per_min = None
    for k in ("api_key_rate_limit_request_per_minute", "rate_limit_request_per_minute"):
        try:
            per_min = int(float(res["plan"].get(k)))
            break
        except (TypeError, ValueError):
            continue
    if args.rate:
        per_min = args.rate
        res["plan"]["rate_source"] = "--rate override"
    elif per_min:
        res["plan"]["rate_source"] = "GET /key"
    else:
        per_min = 30
        res["plan"]["rate_source"] = "UNKNOWN (fallback 30/min; pass --rate)"
        res["warnings"].append("/key did not report a rate limit; throttling at a 30/min fallback")
    res["plan"]["rate_used_for_projection"] = per_min
    client.set_rate_limit(per_min)
    print(f"    plan={res['plan']}")

    # ---- Q1 -----------------------------------------------------------------
    print("[1] megafilter collection")
    q1 = pools.collect(client, now_ts, max_pages=args.max_pages, cohort_slices=args.cohort_slices,
                       cohort_pages=args.cohort_pages)
    save("q1_pools.json", q1)
    res["q1"] = {k: v for k, v in q1.items() if k not in ("pools", "cohort_addresses")}
    if q1.get("fatal"):
        raise FatalApiError(f"during megafilter collection: {q1['fatal']}")
    all_pools = {p.address: p for p in pools.pools_from_dicts(q1["pools"])}
    if not all_pools:
        errs = [e["stop_reason"] for e in q1["experiments"]]
        res["blocking_errors"].append(f"megafilter returned no pools: {errs[:3]}")
        return
    cohort_set = set(q1["cohort_addresses"])

    # ---- Q2 -----------------------------------------------------------------
    print("[2] OHLCV coverage sample (hour + day)")
    rng = random.Random(args.seed)
    alive = sorted(a for a, p in all_pools.items() if p.dead_now is False)
    dead = sorted(a for a, p in all_pools.items() if p.dead_now is True)
    unknown = sorted(a for a, p in all_pools.items() if p.dead_now is None)
    sample = [("alive", a) for a in rng.sample(alive, min(args.sample_per_group, len(alive)))] + \
             [("dead", a) for a in rng.sample(dead, min(args.sample_per_group, len(dead)))]
    q2_rows = []
    daily_cache: dict[str, dict] = {}
    hourly_cache: dict[str, dict] = {}
    fatal = None
    try:
        for grp, addr in sample:
            p = all_pools[addr]
            row = {"group": grp, "address": addr, "dex": p.dex, "created_at": p.created_at}
            for tf in ("day", "hour"):
                f = history.fetch_ohlcv(client, p, tf, max_calls=3 if tf == "day" else 10, now_ts=now_ts)
                row[tf] = history.coverage(p, f["candles"], tf, now_ts)
                row[f"{tf}_calls"] = f["calls"]
                row[f"{tf}_error"] = f["error"]
                (daily_cache if tf == "day" else hourly_cache)[addr] = f
            q2_rows.append(row)
    except FatalApiError as e:
        fatal = e
    res["q2"] = {"rows": q2_rows, "day": history.summarize_coverage(q2_rows, "day"),
                 "hour": history.summarize_coverage(q2_rows, "hour"),
                 "sample_sizes": {"alive": sum(1 for g, _ in sample if g == "alive"),
                                  "dead": sum(1 for g, _ in sample if g == "dead")},
                 "hour_calls_per_pool": round(sum(r["hour_calls"] for r in q2_rows) / max(1, len(q2_rows)), 2),
                 "day_calls_per_pool": round(sum(r["day_calls"] for r in q2_rows) / max(1, len(q2_rows)), 2)}
    save("q2_history.json", res["q2"])
    if fatal:
        raise FatalApiError(f"during Q2 ({len(q2_rows)}/{len(sample)} pools done): {fatal}")

    # ---- Q3 -----------------------------------------------------------------
    print("[3] daily OHLCV (+ first-48h hourly) for survival analysis")
    cohort = sorted(a for a in cohort_set if a in all_pools)
    rng.shuffle(cohort)                                         # if the cap bites, drop a random subset
    targets = cohort[: args.max_daily]
    rest_cap = args.max_daily - len(targets)
    others_dead = [a for a in dead if a not in cohort_set]      # dead first: needed for kill criterion 1
    others_alive = [a for a in alive + unknown if a not in cohort_set]
    targets += (others_dead + others_alive)[: max(0, rest_cap)]
    n_candidates = len(cohort) + len(others_dead) + len(others_alive)
    series: dict[str, survival.DailySeries] = {}
    usable: dict[str, bool] = {}
    errors = 0
    early_calls = 0
    fatal = None
    done = 0
    try:
        for i, addr in enumerate(targets):
            done = i                                            # pools fully processed so far
            p = all_pools[addr]
            f = daily_cache.get(addr) or history.fetch_ohlcv(client, p, "day", max_calls=3, now_ts=now_ts)
            errors += 1 if f["error"] else 0
            cov = history.coverage(p, f["candles"], "day", now_ts)
            ok = history.usable_daily(cov)
            early = None
            if ok:
                if addr in hourly_cache:
                    early = [c for c in hourly_cache[addr]["candles"] if c[0] <= p.created_ts + 48 * 3600]
                elif not args.no_early_hourly:
                    early = history.fetch_early_hourly(client, p)["candles"]
                    early_calls += 1
                s = survival.build_daily_series(f["candles"], p.created_ts, now_ts, early_hourly=early)
                if s:
                    series[addr] = s
            usable[addr] = ok
            if (i + 1) % 250 == 0:
                print(f"    {i + 1}/{len(targets)} pools, live calls so far {client.stats()['live_calls_total']}")
        done = len(targets)
    except FatalApiError as e:
        fatal = e
    targets = targets[:done]

    def rates_for(addrs, event="onset"):
        return survival.rates_to_dict(survival.conditional_rates(
            [(series[a], 1.0) for a in addrs if a in series], event=event))

    cohort_fetched = [a for a in targets if a in cohort_set]
    fetched_dead = [a for a in targets if all_pools[a].dead_now]
    labelled = {a: s for a, s in series.items() if s.onset_day is not None}
    few = [a for a, s in series.items() if s.n_candles < 3]
    stalled = [a for a, s in series.items() if s.onset_day is None and _stalled(s)]
    wick = [a for a, s in series.items() if (s.day0_wick_ratio or 0) >= 10]
    res["q3"] = {
        "targets": len(targets), "candidates": n_candidates, "dropped_by_cap": n_candidates - len(targets),
        "cohort_total": len(cohort), "cohort_dropped_by_cap": max(0, len(cohort) - args.max_daily),
        "fetch_errors": errors, "early_hourly_calls": early_calls, "early_hourly_used": not args.no_early_hourly,
        "usable_total": sum(usable.values()),
        "dead_now_total": len(dead), "dead_now_fetched": len(fetched_dead),
        "dead_now_usable": sum(1 for a in fetched_dead if usable[a]),
        "ohlcv_label_dead_usable": len(labelled),
        "ohlcv_label_dead_among_dead_now": sum(1 for a in labelled if all_pools[a].dead_now),
        "revived_after_death": sum(1 for s in labelled.values() if s.revived),
        "few_candles": len(few), "few_candles_dead": sum(1 for a in few if a in labelled),
        "stalled_no_crash": len(stalled),
        "day0_wick_10x": len(wick), "day0_wick_10x_dead": sum(1 for a in wick if a in labelled),
        "cohort_pools": len(cohort_fetched), "cohort_usable": sum(1 for a in cohort_fetched if usable[a]),
        "cohort_dead_label": sum(1 for a in cohort_fetched if a in labelled),
        "cohort_rates": rates_for(cohort_fetched),
        "cohort_rates_confirm": rates_for(cohort_fetched, event="confirm"),
        "cohort_rates_abandon": rates_for(cohort_fetched, event="abandon"),
        "cohort_abandoned": sum(1 for a in cohort_fetched if a in series and series[a].abandon_onset_day is not None),
        "never_active_1k": sum(1 for s in series.values() if max(s.volume, default=0) < survival.VOL_FLOOR_USD),
        "all_rates": rates_for(list(series)),
        "onset_day_hist": _hist([s.onset_day for s in labelled.values()]),
    }
    res["q3"]["unknown_state_pools"] = len(unknown)
    if fatal:
        raise FatalApiError(f"during Q3 ({done} pools done; rates use those): {fatal}")
    res["q3_complete"] = True
    if res["q3"]["dropped_by_cap"]:
        print(f"    NOTE: {res['q3']['dropped_by_cap']} candidate pools not fetched because of --max-daily cap")

    # ---- Q4 / Q5 ------------------------------------------------------------
    print("[4] trades/range  [5] top_holders")
    with_hist = [r for r in q2_rows if not r["day"].get("empty")]
    pick = [r for r in with_hist if r["group"] == "dead"][:3] + [r for r in with_hist if r["group"] == "alive"][:2]
    if len(pick) < 5:
        pick += [r for r in q2_rows if r not in pick][: 5 - len(pick)]
    res["q4"], res["q5"] = [], []
    for r in pick:
        try:
            res["q4"].append(micro.probe_trades(client, all_pools[r["address"]], now_ts))
        except FatalApiError:
            raise
        except Exception as e:  # noqa: BLE001
            res["warnings"].append(f"Q4 {r['address'][:10]}: {type(e).__name__}: {str(e)[:120]}")
    toks = list(dict.fromkeys(all_pools[r["address"]].target_token for r in pick if all_pools[r["address"]].target_token))
    for t in toks[:5]:
        try:
            res["q5"].append(micro.probe_holders(client, t, holders="40"))
        except FatalApiError:
            raise
        except Exception as e:  # noqa: BLE001
            res["warnings"].append(f"Q5 {t[:10]}: {type(e).__name__}: {str(e)[:120]}")
    if toks:
        res["q5_cap_test"] = micro.probe_holders(client, toks[0], holders="50")
        res["q5_max_test"] = micro.probe_holders(client, toks[0], holders="max")


def _stalled(s: survival.DailySeries) -> bool:
    """Volume < floor for CONSEC_DAYS in a row but price never fell 90%: abandoned, not 'dead' by the label."""
    run = 0
    for v in s.volume[1:]:
        run = run + 1 if v < survival.VOL_FLOOR_USD else 0
        if run >= survival.CONSEC_DAYS:
            return True
    return False


def _hist(xs: list[int]) -> dict[str, int]:
    edges = [(0, 3), (4, 7), (8, 14), (15, 30), (31, 60), (61, 10_000)]
    return {f"day {lo}-{hi if hi < 10_000 else '+'}": sum(1 for x in xs if lo <= x <= hi) for lo, hi in edges}


if __name__ == "__main__":
    main()
