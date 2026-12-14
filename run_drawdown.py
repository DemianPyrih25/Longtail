"""Follow-up to PROBE_REPORT.md: 24h drawdown rates for active pools aged >= 7 days.

Reuses the first run's cached data (data/q1_pools.json, data/results.json, cached daily OHLCV).
Hourly candles are fetched only for pools whose cached daily history shows they can qualify,
and only over the span where they can qualify. Responses go to the same disk cache.

Usage:
    python run_drawdown.py               # fetch missing hourly data, write PROBE_REPORT_2.md
    python run_drawdown.py --cache-only  # no network: pools without cached hourly data are skipped
Outputs: PROBE_REPORT_2.md, data/drawdown_results.json.
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np

from probe import drawdown as dd
from probe import history, pools
from probe.client import ApiError, CoinGeckoClient, FatalApiError
from probe.shape import clean_candles, data_attributes
from probe.report_drawdown import write_report

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"


class CacheOnlyClient(CoinGeckoClient):
    """Serves cached responses only; a miss raises ApiError(404-like) instead of calling the API."""

    def __init__(self):  # noqa: D401 — no key, no session
        from collections import Counter
        self.live_calls, self.cache_hits, self.errors = Counter(), Counter(), Counter()
        self.retries, self.wait_seconds, self.rate_per_min, self.consecutive_failures = 0, 0.0, 0, 0
        self.use_cache, self.write_cache = True, False

    def get(self, path, params=None, *, cache=None, max_retries=5):
        params = {k: v for k, v in (params or {}).items() if v is not None}
        cp = self._cache_path(path, params)
        if cp.exists():
            data = json.loads(cp.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self.cache_hits["cache-only"] += 1
                return data
        raise ApiError(0, path, "not in cache (--cache-only)")


def cached_daily(client: CoinGeckoClient, p: pools.Pool) -> list[list[float]] | None:
    """The daily candles fetched by run_probe.py (first page: before_timestamp=None, 1000 days)."""
    params = {"aggregate": 1, "limit": history.LIMIT, "currency": "usd", "token": p.ohlcv_token_side}
    cp = client._cache_path(history.ohlcv_path(p.address, "day"), params)
    if not cp.exists():
        return None
    try:
        return clean_candles(data_attributes(json.loads(cp.read_text(encoding="utf-8"))).get("ohlcv_list"))
    except ValueError:
        return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache-only", action="store_true")
    ap.add_argument("--rate", type=int, default=None, help="requests/min (default: plan rate from results.json)")
    ap.add_argument("--report", default=str(ROOT / "PROBE_REPORT_2.md"))
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--boot", type=int, default=2000)
    args = ap.parse_args()
    t_start = time.time()

    q1 = json.loads((DATA / "q1_pools.json").read_text(encoding="utf-8"))
    base = json.loads((DATA / "results.json").read_text(encoding="utf-8"))
    now_ts = float(base["now_ts"])
    all_pools = {p.address: p for p in pools.pools_from_dicts(q1["pools"])}
    cohort = set(q1["cohort_addresses"])

    if args.cache_only:
        client = CacheOnlyClient()
    else:
        client = CoinGeckoClient(use_cache=True, write_cache=True)
        rate = args.rate or (base.get("plan") or {}).get("rate_used_for_projection") or 500
        client.set_rate_limit(int(rate))

    res: dict = {"now_ts": now_ts, "args": vars(args), "warnings": [], "screen": {}, "fetch": {}}
    # ---- screen with cached daily candles ------------------------------------------------------
    spans: dict[str, tuple[int, int]] = {}
    no_daily = 0
    for addr in sorted(all_pools):
        p = all_pools[addr]
        daily = cached_daily(client, p)
        if daily is None:
            no_daily += 1
            continue
        span = dd.qualifying_span(p, daily, now_ts)
        if span:
            spans[addr] = span
    res["screen"] = {
        "pools_total": len(all_pools), "cohort_total": len(cohort & set(all_pools)),
        "no_cached_daily": no_daily, "no_cached_daily_cohort": sum(1 for a in cohort if a in all_pools and cached_daily(client, all_pools[a]) is None),
        "candidates": len(spans), "candidates_cohort": sum(1 for a in spans if a in cohort),
    }
    print(f"screen: {res['screen']}")

    # ---- hourly fetch: cohort first (primary sample) -------------------------------------------
    order = sorted(spans, key=lambda a: (a not in cohort, a))
    per_pool: list[tuple[int, dict[str, np.ndarray]]] = []
    meta: list[dict] = []
    calls = errors = incomplete = 0
    try:
        for i, addr in enumerate(order):
            p = all_pools[addr]
            lo, hi = spans[addr]
            side = dd.price_side(p)
            f = dd.fetch_hourly_span(client, p, lo, hi, side=side)
            calls += f["calls"]
            if f["error"]:
                errors += 1
                if args.cache_only:
                    continue
            if not f["complete"]:
                incomplete += 1
            sp = dd.start_points(p, f["candles"], f["covered_from"], f["covered_to"], now_ts)
            pid = len(meta)
            sym = dd.priced_symbol(p, side)
            meta.append({"address": addr, "cohort": addr in cohort, "created_at": p.created_at,
                         "dex": p.dex, "name": p.name, "side": side,
                         "side_changed": side != p.ohlcv_token_side, "priced_symbol": sym,
                         "priced_class": dd.symbol_class(sym), "n_t": 0 if sp is None else int(len(sp["t"])),
                         "calls": f["calls"], "error": f["error"], "complete": f["complete"]})
            if sp is not None:
                per_pool.append((pid, sp))
            if (i + 1) % 100 == 0:
                print(f"    {i + 1}/{len(order)} pools, live calls {client.stats()['live_calls_total']}")
    except FatalApiError as e:
        res["warnings"].append(f"stopped early after {len(meta)}/{len(order)} pools: {e}")
        print(f"FATAL: {e} — analysing what was fetched")
    res["fetch"] = {"pools_attempted": len(meta), "pools_planned": len(order), "calls": calls,
                    "errors": errors, "incomplete_span": incomplete,
                    "pools_with_start_points": len(per_pool),
                    "cohort_pools_with_start_points": sum(1 for pid, _ in per_pool if meta[pid]["cohort"]),
                    "cohort_hourly_calls": sum(m["calls"] for m in meta if m["cohort"])}
    if errors:
        res["warnings"].append(f"{errors} pools had an hourly fetch error")

    # ---- analysis ------------------------------------------------------------------------------
    rows = dd.concat(per_pool)
    is_coh = np.array([meta[pid]["cohort"] for pid in rows["pool"]], dtype=bool) if len(rows["t"]) else np.array([], dtype=bool)
    last30 = rows["t"] >= now_ts - 30 * dd.DAY
    rng = np.random.default_rng(args.seed)
    coh = dd.subset(rows, is_coh)
    coh30 = dd.subset(rows, is_coh & last30)
    res["cohort"] = dd.aggregate(coh, rng, n_boot=args.boot)
    res["cohort_last30"] = dd.aggregate(coh30, rng, n_boot=args.boot)
    res["cohort_low"] = dd.aggregate(coh, rng, drop_key="drop_low", n_boot=args.boot)
    res["cohort_robust"] = dd.aggregate(coh, rng, drop_key="drop_robust", n_boot=args.boot)
    res["cohort_robust_last30"] = dd.aggregate(coh30, rng, drop_key="drop_robust", n_boot=args.boot)
    res["cohort_period_compare"] = dd.period_compare(coh, coh["t"] >= now_ts - 30 * dd.DAY, rng, n_boot=args.boot)
    cls = np.array([meta[pid]["priced_class"] for pid in coh["pool"]]) if len(coh["t"]) else np.array([])
    res["cohort_longtail"] = dd.aggregate(dd.subset(coh, cls == "longtail"), rng, n_boot=args.boot)
    comp: dict = {}
    for c in ("longtail", "major", "stock"):
        pids = {int(x) for x in coh["pool"][cls == c]}
        comp[c] = {"pools": len(pids), "n_t": int((cls == c).sum()),
                   "symbols": sorted({meta[x]["priced_symbol"] for x in pids})[:40]}
    res["cohort_composition"] = comp
    res["side_changed"] = [{"name": m["name"], "cohort": m["cohort"], "n_t": m["n_t"]}
                           for m in meta if m["side_changed"]]
    res["all"] = dd.aggregate(rows, rng, n_boot=args.boot)
    res["all_last30"] = dd.aggregate(dd.subset(rows, last30), rng, n_boot=args.boot)
    # stability: cohort rate by calendar month of t (UTC)
    months: dict[str, dict] = {}
    if len(coh["t"]):
        mkeys = np.array([time.strftime("%Y-%m", time.gmtime(int(x))) for x in coh["t"]])
        for m in sorted(set(mkeys)):
            mk = mkeys == m
            months[m] = dd.cell_stats(coh, mk, rng, n_boot=args.boot)
    res["cohort_by_month"] = months
    res["t_range"] = {"first": int(rows["t"].min()) if len(rows["t"]) else None,
                      "last": int(rows["t"].max()) if len(rows["t"]) else None}
    res["pools"] = meta
    res["stats"] = client.stats()
    res["elapsed_s"] = round(time.time() - t_start, 1)
    # running ledger of live calls over all runs of this follow-up (cache-only runs add 0)
    ledger_path = DATA / "drawdown_calls_log.json"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8")) if ledger_path.exists() else []
    ledger.append({"at": int(time.time()), "live_calls": res["stats"]["live_calls_total"],
                   "cache_only": args.cache_only})
    ledger_path.write_text(json.dumps(ledger, indent=1), encoding="utf-8")
    res["live_calls_all_runs"] = sum(x["live_calls"] for x in ledger)
    res["runs"] = len(ledger)
    DATA.mkdir(exist_ok=True)
    (DATA / "drawdown_results.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    write_report(res, args.report)
    print(f"done in {res['elapsed_s']}s, live calls {res['stats']['live_calls_total']} -> {args.report}")


if __name__ == "__main__":
    main()
