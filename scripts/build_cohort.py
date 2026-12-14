"""Build the research cohort into data/lifeline.db (resumable; every response is disk-cached).

Usage:
    uv run python scripts/build_cohort.py                    # all stages, target 10,000 pools
    uv run python scripts/build_cohort.py --stage pools --target 10000
    uv run python scripts/build_cohort.py --stage daily|hourly|events
    uv run python scripts/build_cohort.py --stage events     # offline: recompute events + exposure only
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lifeline.cg.client import CoinGeckoClient  # noqa: E402
from lifeline.data import cohort, events, store  # noqa: E402


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S ") + msg, flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", default="all", choices=["all", "pools", "daily", "hourly", "events"])
    ap.add_argument("--target", type=int, default=10_000)
    ap.add_argument("--rate", type=int, default=400, help="requests per minute (plan limit is 500)")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--db", default=str(store.DB_PATH))
    args = ap.parse_args()
    con = store.connect(args.db)
    store.set_meta(con, "data_end_ts", cohort.DATA_END_TS)
    t0 = time.time()
    client = None
    if args.stage in ("all", "pools", "daily", "hourly"):
        client = CoinGeckoClient(use_cache=True, write_cache=True)
        client.set_rate_limit(args.rate, safety=1.0)
    if args.stage in ("all", "pools"):
        log("stage pools")
        added = cohort.import_probe_cohort(con, ROOT / "data" / "q1_pools.json")
        log(f"  probe cohort pools added: {added}")
        cohort.collect_pools(con, client, args.target, workers=min(args.workers, 4), log=log)
    if args.stage in ("all", "daily"):
        log("stage daily")
        cohort.fetch_daily(con, client, workers=args.workers, log=log)
    if args.stage in ("all", "hourly"):
        log("stage screen")
        n = cohort.screen(con)
        log(f"  {n} pools can qualify")
        log("stage hourly")
        cohort.fetch_hourly(con, client, workers=args.workers, log=log)
    if args.stage in ("all", "events"):
        log("stage events")
        cohort.mark_duplicates(con)
        summary = events.build_events(con, data_end=cohort.DATA_END_TS, log=log)
        store.set_meta(con, "events_summary", summary)
        con.commit()
        log(json.dumps(summary, indent=1))
    if client is not None:
        st = client.stats()
        prev = store.get_meta(con, "live_calls_total", 0)
        store.set_meta(con, "live_calls_total", prev + st["live_calls_total"])
        con.commit()
        log(f"live calls this run {st['live_calls_total']} (all runs {prev + st['live_calls_total']}),"
            f" cache hits {st['cache_hits_total']}, errors {st['errors']}")
    log(f"done in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
