"""Historical replays: a labelled REPLAY policy on a real token at a past time.

Historical pool reserves are not available, so replay weights are each pool's USD volume share in the 24h before
the reference hour (note N_REPLAY_WEIGHTS), the liquidity trigger is not established (note 503), and the buyer
is a placeholder (no wallet can be self-dealing). Everything else runs exactly as for a live policy.
"""
from __future__ import annotations

import time
from decimal import Decimal
from typing import Any

from . import rules as R
from .collect import fetch_hourly, parse_ts
from .series import build_series, data_horizon
from .types import EvidenceBundle, PolicyView, TermsDoc, TermsPool

REPLAY_BUYER = "11111111111111111111111111111111"      # system program: nobody can sign as it
MIN_REPLAY_WEIGHT_PPM = 20_000


def discover_pools(cg: Any, mint: str, created_before: int, limit: int = 8) -> list[tuple[str, str]]:
    """(pool, token_side) for the mint's pools that existed before `created_before`."""
    resp = cg.get(f"/onchain/networks/solana/tokens/{mint}/pools", {"page": 1})
    out = []
    for row in (resp or {}).get("data") or []:
        a = row.get("attributes") or {}
        rel = row.get("relationships") or {}
        base_id = ((rel.get("base_token") or {}).get("data") or {}).get("id", "")
        created = a.get("pool_created_at")
        if created and parse_ts(created) > created_before:
            continue
        addr = a.get("address") or str(row.get("id", "")).split("_", 1)[-1]
        out.append((addr, "base" if base_id.endswith(mint) else "quote"))
        if len(out) >= limit:
            break
    return out


def _largest_remainder(raw: dict[str, Decimal]) -> dict[str, int]:
    tot = sum(raw.values())
    if tot <= 0:
        return {}
    base = {p: int(v * R.PPM / tot) for p, v in raw.items()}
    rest = R.PPM - sum(base.values())
    order = sorted(raw, key=lambda p: (-(raw[p] * R.PPM / tot - base[p]), p))
    for p in order[:rest]:
        base[p] += 1
    return base


def default_as_of(at_ts: int, now: int | None = None) -> int:
    now = int(now if now is not None else time.time())
    return min(now - 60, at_ts + R.WINDOW_S + R.LOOKAHEAD_S + R.SETTLE_FINALITY_DELAY_S)


def replay_policy(cg: Any, mint: str, at_ts: int, *, pools: list[tuple[str, str]] | None = None,
                  as_of: int | None = None, creators: tuple[str, ...] = ()) -> PolicyView:
    ref_b = at_ts // R.HOUR * R.HOUR
    start, end = at_ts, at_ts + R.WINDOW_S
    as_of = default_as_of(at_ts) if as_of is None else as_of
    horizon = data_horizon(as_of, end)
    lo = ref_b - R.PRE_REF_S
    cands = pools if pools is not None else discover_pools(cg, mint, ref_b - R.HOUR)
    if not cands:
        raise ValueError(f"no pools found for {mint} before {ref_b}")
    vol: dict[str, Decimal] = {}
    sides = dict(cands)
    for pool, side in cands:
        cs = fetch_hourly(cg, pool, side, lo, horizon)       # same request collect_bundle makes (cache reuse)
        v = sum((c.v for c in cs if ref_b - R.PRE_REF_S <= c.open_ts < ref_b), Decimal(0))
        if v > 0:
            vol[pool] = v
    if not vol:
        raise ValueError("no traded pool in the 24h before the reference hour")
    w = _largest_remainder(vol)
    keep = sorted((p for p in w if w[p] >= MIN_REPLAY_WEIGHT_PPM), key=lambda p: (-w[p], p))[:R.MAX_POOLS]
    w = _largest_remainder({p: vol[p] for p in keep})
    ranked = sorted(keep, key=lambda p: (-w[p], p))
    tps = tuple(TermsPool(pool=p, weight_ppm=w[p], token_side=sides[p],
                          is_main=(i == 0 or w[p] >= R.MAIN_POOL_MIN_WEIGHT_PPM) and i < R.MAX_MAIN_POOLS)
                for i, p in enumerate(ranked))
    draft = TermsDoc(mint=mint, buyer=REPLAY_BUYER, ref_boundary=ref_b, ref_price=Decimal(1), pools=tps,
                     issued_at=at_ts, creators=creators, replay=True, weights_source="replay_volume_24h")
    pv = PolicyView(policy=f"replay:{mint}:{at_ts}", buyer=REPLAY_BUYER, mint=mint, start_ts=start, end_ts=end,
                    terms=draft, flags=1)
    b = EvidenceBundle(policy=pv, as_of=as_of)
    for pool, side in cands:
        if pool in w:
            b.hourly[pool] = fetch_hourly(cg, pool, side, lo, horizon)
    ref = build_series(b).lwcc.get(ref_b)
    if ref is None or ref <= 0:
        raise ValueError("no reference price at the reference hour")
    terms = TermsDoc(mint=mint, buyer=REPLAY_BUYER, ref_boundary=ref_b, ref_price=ref, pools=tps,
                     issued_at=at_ts, creators=creators, replay=True, weights_source="replay_volume_24h",
                     quote_id=None)
    return PolicyView(policy=pv.policy, buyer=REPLAY_BUYER, mint=mint, start_ts=start, end_ts=end, terms=terms,
                      flags=1)
