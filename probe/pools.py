"""Q1 — dead-pool supply via /onchain/pools/megafilter (networks=solana).

Strategy (params verified against docs.coingecko.com/reference/pools-megafilter):
- 20 pools per page (fixed), `page` has no documented max -> we discover the cap empirically.
- Age window 14-180 days = pool_created_hour_min=336, pool_created_hour_max=4320.
- Several "experiments" (sort/filter combos) show which ones surface dead pools.
- A "cohort" sample: many narrow age slices, sort=pool_created_at_desc. Ordering by creation
  time is independent of the pool's *current* state, so this sample is not selected on the
  outcome (alive/dead now). It is the primary input for death-rate estimation (Q3).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

from .client import ApiError, CoinGeckoClient, FatalApiError

MEGAFILTER = "/onchain/pools/megafilter"
PAGE_SIZE = 20
AGE_MIN_H = 14 * 24     # 336
AGE_MAX_H = 180 * 24    # 4320

# "Dead now" snapshot thresholds (megafilter attributes). The OHLCV-based death label
# in survival.py is the real label; this is only for the alive/dead supply count.
DEAD_RESERVE_USD = 1_000.0
DEAD_VOLUME_24H_USD = 1_000.0

# Major quote assets on Solana. If a pool's base token is one of these, the "interesting"
# token is the quote side and OHLCV is requested with token=quote.
MAJOR_MINTS = {
    "So11111111111111111111111111111111111111112",   # wSOL
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",  # USDC
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",  # USDT
}

EXPERIMENTS: list[dict[str, Any]] = [
    {"name": "default_sort", "params": {}},
    {"name": "created_desc", "params": {"sort": "pool_created_at_desc"}},
    {"name": "volume_asc", "params": {"sort": "h24_volume_usd_asc"}},
    {"name": "reserve_asc", "params": {"sort": "reserve_in_usd_asc"}},
    {"name": "vol_max_1k_created_desc", "params": {"h24_volume_usd_max": 1000, "sort": "pool_created_at_desc"}},
    {"name": "reserve_max_1k_created_desc", "params": {"reserve_in_usd_max": 1000, "sort": "pool_created_at_desc"}},
    {"name": "reserve_max_10_created_desc", "params": {"reserve_in_usd_max": 10, "sort": "pool_created_at_desc"}},
    {"name": "alive_vol_min_1k_vol_desc", "params": {"h24_volume_usd_min": 1000, "sort": "h24_volume_usd_desc"}},
]


def _f(x: Any) -> float | None:
    try:
        return float(x) if x is not None else None
    except (TypeError, ValueError):
        return None


def _rel_id(rel: dict, key: str) -> str | None:
    d = rel.get(key)
    d = d.get("data") if isinstance(d, dict) else None
    if isinstance(d, list):
        d = d[0] if d else None
    return d.get("id") if isinstance(d, dict) else None


def _strip_net(rel_id: str | None) -> str | None:
    if not rel_id:
        return None
    return rel_id.split("_", 1)[1] if "_" in rel_id else rel_id


@dataclass
class Pool:
    address: str
    name: str
    created_at: str
    created_ts: float
    reserve_usd: float | None
    volume_24h_usd: float | None
    base_token: str | None
    quote_token: str | None
    dex: str | None
    dead_now: bool | None          # None = unknown (no reserve and no volume reported)
    source: str          # first experiment / slice that surfaced it

    @property
    def ohlcv_token_side(self) -> str:
        """'quote' when the base side is SOL/USDC/USDT and the quote is the long-tail token."""
        return "quote" if self.base_token in MAJOR_MINTS and self.quote_token not in MAJOR_MINTS else "base"

    @property
    def target_token(self) -> str | None:
        return self.quote_token if self.ohlcv_token_side == "quote" else self.base_token


def is_dead_now(reserve: float | None, vol24: float | None) -> bool | None:
    """True/False, or None when neither reserve nor 24h volume is reported (unknown)."""
    if (reserve is not None and reserve < DEAD_RESERVE_USD) or (vol24 is not None and vol24 < DEAD_VOLUME_24H_USD):
        return True
    if reserve is None and vol24 is None:
        return None
    return False


def parse_pool(item: dict, source: str) -> Pool | None:
    if not isinstance(item, dict):
        return None
    a = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
    rel = item.get("relationships") if isinstance(item.get("relationships"), dict) else {}
    created = a.get("pool_created_at")
    if not created or not a.get("address"):
        return None
    try:
        dt = datetime.fromisoformat(str(created).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    ts = dt.astimezone(timezone.utc).timestamp()
    reserve = _f(a.get("reserve_in_usd"))
    vol = _f((a.get("volume_usd") if isinstance(a.get("volume_usd"), dict) else {}).get("h24"))
    return Pool(
        address=a["address"], name=a.get("name") or "", created_at=created, created_ts=ts,
        reserve_usd=reserve, volume_24h_usd=vol,
        base_token=_strip_net(_rel_id(rel, "base_token")),
        quote_token=_strip_net(_rel_id(rel, "quote_token")),
        dex=_rel_id(rel, "dex"),
        dead_now=is_dead_now(reserve, vol), source=source,
    )


def page_through(client: CoinGeckoClient, params: dict[str, Any], max_pages: int, source: str,
                 now_ts: float) -> tuple[list[Pool], dict]:
    """Page a megafilter query until empty/short page/error/max_pages."""
    pools: list[Pool] = []
    info: dict[str, Any] = {"pages_ok": 0, "stop_reason": None, "error": None, "out_of_window": 0}
    for page in range(1, max_pages + 1):
        q = {"networks": "solana", "pool_created_hour_min": AGE_MIN_H, "pool_created_hour_max": AGE_MAX_H,
             **params, "page": page}
        try:
            resp = client.get(MEGAFILTER, q)
        except ApiError as e:
            info["stop_reason"] = f"error HTTP {e.status} at page {page}"
            info["error"] = e.body[:300]
            break
        rows = resp.get("data") if isinstance(resp.get("data"), list) else []
        info["pages_ok"] = page
        for it in rows:
            p = parse_pool(it, source)
            if p:
                age_h = (now_ts - p.created_ts) / 3600
                lo, hi = q["pool_created_hour_min"], q["pool_created_hour_max"]
                if not (lo - 2 <= age_h <= hi + 2):
                    info["out_of_window"] += 1    # filter not honoured: count, but keep out of the sample
                    continue
                pools.append(p)
        if not rows:
            info["stop_reason"] = f"empty page {page}"
            info["pages_ok"] = page - 1
            break
        if len(rows) < PAGE_SIZE:
            info["stop_reason"] = f"short page {page} ({len(rows)} rows) = end of results"
            break
    else:
        info["stop_reason"] = f"hit our max_pages={max_pages} (more results available)"
    return pools, info


def summarize(pools: list[Pool]) -> dict:
    n_raw = len(pools)
    pools = list({p.address: p for p in pools}.values())   # pages can overlap (live snapshot re-sorts)
    alive = sum(1 for p in pools if p.dead_now is False)
    dead = sum(1 for p in pools if p.dead_now is True)
    unknown = sum(1 for p in pools if p.dead_now is None)
    tiny_res = sum(1 for p in pools if p.reserve_usd is not None and p.reserve_usd < DEAD_RESERVE_USD)
    tiny_vol = sum(1 for p in pools if p.volume_24h_usd is not None and p.volume_24h_usd < DEAD_VOLUME_24H_USD)
    zero_vol = sum(1 for p in pools if p.volume_24h_usd is not None and p.volume_24h_usd == 0)
    return {"pools": n_raw, "unique": len(pools), "duplicates": n_raw - len(pools), "alive": alive, "dead": dead, "unknown": unknown,
            "reserve_lt_1k": tiny_res, "vol24_lt_1k": tiny_vol, "vol24_eq_0": zero_vol}


def collect(client: CoinGeckoClient, now_ts: float, max_pages: int = 50,
            cohort_slices: int = 30, cohort_slice_hours: int = 6, cohort_pages: int = 3,
            page_cap_probe: tuple[int, ...] = (11, 25, 50, 100, 200, 500)) -> dict:
    results: dict[str, Any] = {"experiments": [], "cohort": {}, "page_cap_probe": [], "fatal": None}
    union: dict[str, Pool] = {}
    cohort: dict[str, Pool] = {}
    slice_infos: list[dict] = []
    try:
        _collect_into(client, now_ts, max_pages, cohort_slices, cohort_slice_hours, cohort_pages,
                      page_cap_probe, results, union, cohort, slice_infos)
    except FatalApiError as e:          # keep whatever was gathered; caller re-raises
        results["fatal"] = str(e)
    results["cohort"] = {"slices": slice_infos, "slice_hours": cohort_slice_hours, "pages_per_slice": cohort_pages,
                         **summarize(list(cohort.values()))}
    results["union"] = summarize(list(union.values()))
    dexes: dict[str, dict[str, int]] = {}
    for p in union.values():
        d = dexes.setdefault(p.dex or "?", {"alive": 0, "dead": 0, "unknown": 0})
        d["unknown" if p.dead_now is None else ("dead" if p.dead_now else "alive")] += 1
    results["union_by_dex"] = dict(sorted(dexes.items(), key=lambda kv: -sum(kv[1].values())))
    results["pools"] = [asdict(p) for p in union.values()]
    results["cohort_addresses"] = list(cohort.keys())
    return results


def _collect_into(client, now_ts, max_pages, cohort_slices, cohort_slice_hours, cohort_pages,
                  page_cap_probe, results, union, cohort, slice_infos) -> None:

    # 0) Empirical page-depth probe on the broadest query (one call per probed page).
    for pg in page_cap_probe:
        q = {"networks": "solana", "pool_created_hour_min": AGE_MIN_H, "pool_created_hour_max": AGE_MAX_H,
             "sort": "pool_created_at_desc", "page": pg}
        try:
            rows = client.get(MEGAFILTER, q).get("data") or []
            results["page_cap_probe"].append({"page": pg, "rows": len(rows), "error": None})
        except ApiError as e:
            results["page_cap_probe"].append({"page": pg, "rows": 0, "error": f"HTTP {e.status}: {e.body[:200]}"})

    # 1) Sort / filter experiments over the whole 14-180d window.
    for exp in EXPERIMENTS:
        pools, info = page_through(client, exp["params"], max_pages, exp["name"], now_ts)
        for p in pools:
            union.setdefault(p.address, p)
        results["experiments"].append({"name": exp["name"], "params": exp["params"], **info, **summarize(pools)})
        print(f"  [megafilter] {exp['name']}: {summarize(pools)} stop={info['stop_reason']}")

    # 2) Outcome-independent cohort: narrow age slices, creation-time ordering.
    span = AGE_MAX_H - AGE_MIN_H - cohort_slice_hours
    for i in range(cohort_slices):
        lo = AGE_MIN_H + int(span * i / max(1, cohort_slices - 1))
        params = {"pool_created_hour_min": lo, "pool_created_hour_max": lo + cohort_slice_hours,
                  "sort": "pool_created_at_desc"}
        pools, info = page_through(client, params, cohort_pages, f"cohort_{lo}h", now_ts)
        for p in pools:
            cohort.setdefault(p.address, p)
            union.setdefault(p.address, p)
        slice_infos.append({"age_hours": [lo, lo + cohort_slice_hours], **info, **summarize(pools)})
    print(f"  [megafilter] cohort: {summarize(list(cohort.values()))}")


def pools_from_dicts(rows: list[dict]) -> list[Pool]:
    return [Pool(**r) for r in rows]
