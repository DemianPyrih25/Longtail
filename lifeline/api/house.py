"""HOUSE book: an hourly rotating sample of eligible real tokens, quoted (never bought) so that
predicted vs realized accumulates from day one. One CoinGecko megafilter call per run.
"""
from __future__ import annotations

import logging
from typing import Any, Callable

log = logging.getLogger("lifeline.house")

MAJOR_MINTS = {
    "So11111111111111111111111111111111111111112", "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",
}
MEGAFILTER = "/onchain/pools/megafilter"
MAX_PAGE = 10
AGE_SLICES_H = [(7 * 24, 14 * 24), (14 * 24, 30 * 24), (30 * 24, 90 * 24), (90 * 24, 180 * 24)]


def megafilter_candidates(cg_getter: Callable[[], Any]) -> Callable[[int], list[str]]:
    """Pools with >= $1k 24h volume, sliced by creation age (7-14d, 14-30d, 30-90d, 90-180d) and paged by
    creation time: the slice and page rotate by the hour, so the sample never depends on outcomes."""

    def candidates(now: int) -> list[str]:
        hour = now // 3600
        lo, hi = AGE_SLICES_H[hour % len(AGE_SLICES_H)]
        page = (hour // len(AGE_SLICES_H)) % MAX_PAGE + 1
        params = {"networks": "solana", "pool_created_hour_min": lo, "pool_created_hour_max": hi,
                  "h24_volume_usd_min": 1000, "reserve_in_usd_min": 5000, "sort": "pool_created_at_desc",
                  "page": page}
        try:
            data = cg_getter().get(MEGAFILTER, params, cache=False)
        except Exception as e:  # noqa: BLE001
            log.warning("house candidates fetch failed: %s", type(e).__name__)
            return []
        out: list[str] = []
        for row in (data or {}).get("data") or []:
            rel = row.get("relationships") or {}
            ids = [((rel.get(k) or {}).get("data") or {}).get("id", "") for k in ("base_token", "quote_token")]
            mints = [i.split("_", 1)[-1] for i in ids if i]
            mint = next((m for m in mints if m not in MAJOR_MINTS), None)
            if mint and mint not in out:
                out.append(mint)
        return out

    return candidates
