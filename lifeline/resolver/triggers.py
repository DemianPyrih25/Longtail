"""Death triggers (docs/CONTRACTS.md section 6) and their trigger episodes.

Price trigger: LW clean hourly close <= 20% of P_ref at any boundary in (start, end].
Liquidity trigger: main-pool quote reserves drained >= 90% vs purchase, confirmed by 2 samples >= 5 min apart
with every sample between them also drained.

The CONTRACTS rule "sum of quote-side reserves <= 0.10 x the sum at purchase" is evaluated as the
weight-averaged per-pool drain, D = sum(w_p * drain_p) / sum(w_p) with w_p = TermsDoc weight_ppm. Because
w_p is proportional to the pool's quote reserve USD at purchase, this is exactly the sum of reserves valued
at the purchase-time quote price (so SOL and USDC pools can be added, and a SOL price move cannot trip it).

A window can hold several crashes; a refused manipulation must not hide a later organic death, so each
crash is an episode with its own crash window (CW) and its own checks.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from . import rules as R
from .numeric import ctx, ppm, qprice
from .series import Series
from .types import EvidenceBundle, ReserveSample, TermsDoc, TermsPool


@dataclass
class Episode:
    index: int
    kind: str                         # "price" | "liquidity"
    trigger_at: int                   # b* (price) or s* (liquidity)
    confirmed_at: int                 # b* (price) or the confirming sample (liquidity)
    end_at: int                       # last boundary / sample still at or past the threshold
    cs: int                           # crash start (boundary or sample time)
    cw: tuple[int, int]               # crash window [from, to] in unix seconds (trades block_ts)
    min_ratio_ppm: int | None = None
    max_drain_ppm: int | None = None
    outcome: str = "PENDING"          # PASS | REFUSED | PENDING | VOID
    code: int = 0
    pending_reason: str | None = None
    void_reason: str | None = None    # VOID only: "pre_start_crash" | "not_below_pre_start" | "pre_start_drain"
    pre_start_ppm: int | None = None  # VOID only: pre-start price ratio (price) or drain (liquidity), ppm


# ----------------------------------------------------------------------------------------------- price at purchase
def quote_ratio_ppm(terms: TermsDoc) -> int | None:
    """price_at_quote / P_ref in ppm, when the TermsDoc pins a price at quote below the reference."""
    if terms.price_at_quote is None or terms.ref_price <= 0:
        return None
    r = ppm(terms.price_at_quote, terms.ref_price)
    return r if r is not None and r < R.PPM else None


def effective_threshold(terms: TermsDoc) -> int:
    """Price trigger threshold vs P_ref: 20% x min(1, price_at_quote / P_ref)."""
    q = quote_ratio_ppm(terms)
    thr = terms.price_ratio_ppm
    return thr if q is None else thr * max(q, 0) // R.PPM


def pre_start_ratio(bundle: EvidenceBundle, series: Series) -> tuple[int | None, dict]:
    """LW price at purchase from trades in (ref_boundary, start_ts], as ppm of P_ref.

    Per priced pool: median of the last PRE_START_TRADES non-anomalous trade prices in that interval; a pool
    with no such trade keeps its clean reference close. None when no priced pool traded in the interval."""
    lo, hi = series.ref_boundary, bundle.policy.start_ts
    per: dict[str, list] = {}
    for t in bundle.trades:
        if lo < t.block_ts <= hi and t.pool in series.weights and not t.is_anomalous and t.price_usd > 0:
            per.setdefault(t.pool, []).append(t)
    if not per:
        return None, {}
    num, den, used = Decimal(0), 0, {}
    with ctx():
        for p, w in sorted(series.weights.items()):
            ts = sorted(per.get(p, []), key=lambda t: t.sort_key())[-R.PRE_START_TRADES:]
            if ts:
                xs = sorted(t.price_usd for t in ts)
                m = len(xs) // 2
                c = xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2
                used[p] = len(ts)
            else:
                c = series.pools[p].clean.get(series.ref_boundary)
            if c is None:
                continue
            num += Decimal(w) * c
            den += w
        if den == 0:
            return None, {}
        return ppm(qprice(num / Decimal(den)), series.ref_price), {"trades_per_pool": dict(sorted(used.items()))}


# ----------------------------------------------------------------------------------------------- price
def price_episodes(series: Series, start: int, end: int, threshold_ppm: int) -> tuple[list[Episode], bool]:
    """Price-trigger episodes in time order (max 4). Returns (episodes, truncated)."""
    evals = [b for b in series.window_boundaries(start, end) if b in series.ratio]
    eps: list[Episode] = []
    truncated = False
    i = 0
    prev_end = series.ref_boundary
    while i < len(evals):
        b = evals[i]
        if series.ratio[b] > threshold_ppm:
            i += 1
            continue
        if len(eps) >= R.MAX_TRIGGER_EPISODES:
            truncated = True
            break
        last_below, min_r, above, j = b, series.ratio[b], 0, i + 1
        while j < len(evals):
            r = series.ratio[evals[j]]
            if r > threshold_ppm:
                above += 1
                if above >= R.EPISODE_RECOVERY_CLOSES:
                    break
            else:
                above, last_below = 0, evals[j]
                min_r = min(min_r, r)
            j += 1
        cs = crash_start(series, b, max(prev_end, series.ref_boundary))
        cw_from = cs - R.HOUR - R.CW_PAD_BEFORE_S
        eps.append(Episode(index=len(eps), kind="price", trigger_at=b, confirmed_at=b, end_at=last_below, cs=cs,
                           cw=(cw_from, b), min_ratio_ppm=min_r))
        prev_end = last_below
        i = j + 1
    return eps, truncated


def crash_start(series: Series, b_star: int, lower: int) -> int:
    """First boundary of the run of closes <= 50% of ref that ends at b*, not before lower + 1h."""
    cs = b_star
    b = b_star - R.HOUR
    while b > lower and series.ratio.get(b) is not None and series.ratio[b] <= R.CW_HALF_PPM:
        cs = b
        b -= R.HOUR
    return cs


# ----------------------------------------------------------------------------------------------- liquidity
@dataclass
class LiquidityFacts:
    main_pools: list[str]
    weights: dict[str, int]
    baseline_raw: dict[str, int]
    baseline_source: dict[str, str]
    status: str                                   # ok | no_samples | no_baseline | gap | not_required
    max_gap_s: int | None
    drain: list[tuple[int, int]] = field(default_factory=list)   # (sample time, D ppm)
    episodes: list[Episode] = field(default_factory=list)
    sample_count: int = 0
    pre_start_drain_ppm: int | None = None        # weighted drain at the last sample at or before start_ts


def main_pools(pools: tuple[TermsPool, ...]) -> list[TermsPool]:
    flagged = [p for p in pools if p.is_main]
    if flagged:
        return sorted(flagged, key=lambda p: (-p.weight_ppm, p.pool))[:R.MAX_MAIN_POOLS]
    ranked = sorted(pools, key=lambda p: (-p.weight_ppm, p.pool))
    out = ranked[:1] + [p for p in ranked[1:] if p.weight_ppm >= R.MAIN_POOL_MIN_WEIGHT_PPM]
    return out[:R.MAX_MAIN_POOLS]


def _median_int(xs: list[int]) -> int:
    xs = sorted(xs)
    m = len(xs) // 2
    return xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) // 2


def liquidity_facts(bundle: EvidenceBundle, threshold_ppm: int) -> LiquidityFacts:
    pol = bundle.policy
    start, end = pol.start_ts, pol.end_ts
    mains = main_pools(pol.terms.pools)
    names = [p.pool for p in mains]
    w = {p.pool: max(p.weight_ppm, 1) for p in mains}
    upto = min(end, bundle.as_of)
    by_pool: dict[str, list[ReserveSample]] = {p: [] for p in names}
    for s in bundle.reserve_samples:
        if s.pool in by_pool and s.ts <= bundle.as_of:
            by_pool[s.pool].append(s)
    for p in names:
        by_pool[p].sort(key=lambda s: (s.ts, s.slot))

    base: dict[str, int] = {}
    src: dict[str, str] = {}
    for tp in mains:
        ss = by_pool[tp.pool]
        if tp.quote_reserve_raw_at_quote:
            base[tp.pool], src[tp.pool] = int(tp.quote_reserve_raw_at_quote), "terms"
            continue
        pre = [s.quote_reserve_raw for s in ss if start - R.RESERVE_BASELINE_S <= s.ts <= start]
        if pre:
            base[tp.pool], src[tp.pool] = _median_int(pre), "median_pre_start"
            continue
        post = [s.quote_reserve_raw for s in ss if start < s.ts <= start + R.RESERVE_BASELINE_S]
        if post:
            base[tp.pool], src[tp.pool] = post[0], "first_post_start"

    total = sum(len(v) for v in by_pool.values())
    facts = LiquidityFacts(main_pools=names, weights=w, baseline_raw=base, baseline_source=src, status="ok",
                           max_gap_s=None, sample_count=total)
    if not names:
        facts.status = "no_samples"
        return facts
    if total == 0:
        facts.status = "no_samples"
        return facts
    if any(p not in base or base[p] <= 0 for p in names):
        facts.status = "no_baseline"

    # gaps inside [start, min(end, as_of)]
    gap = 0
    for p in names:
        ts = [s.ts for s in by_pool[p] if start <= s.ts <= upto]
        edges = [start] + ts + [upto]
        gap = max(gap, max(b - a for a, b in zip(edges, edges[1:])))
    facts.max_gap_s = gap
    if facts.status == "ok" and gap > R.RESERVE_GAP_MAX_S:
        facts.status = "gap"

    # drain already present at purchase: the last sample at or before start_ts per main pool
    num = den = 0
    for p in names:
        pre = [s for s in by_pool[p] if start - R.RESERVE_BASELINE_S <= s.ts <= start]
        b0 = base.get(p)
        if pre and b0:
            frac = ppm(pre[-1].quote_reserve_raw, b0) or 0
            num += w[p] * max(0, R.PPM - frac)
            den += w[p]
    if den:
        facts.pre_start_drain_ppm = num // den

    # drain series D(s) at every sample time in (start, upto]
    times = sorted({s.ts for p in names for s in by_pool[p] if start < s.ts <= upto})
    idx = {p: 0 for p in names}
    last: dict[str, int | None] = {p: None for p in names}
    for t in times:
        num = den = 0
        for p in names:
            ss = by_pool[p]
            while idx[p] < len(ss) and ss[idx[p]].ts <= t:
                last[p] = ss[idx[p]].quote_reserve_raw
                idx[p] += 1
            b0 = base.get(p)
            if not b0 or last[p] is None:
                continue
            frac = ppm(last[p], b0) or 0
            num += w[p] * max(0, R.PPM - frac)
            den += w[p]
        if den:
            facts.drain.append((t, num // den))

    # episodes: first s with D >= thr held for >= 5 min (every sample in between >= thr)
    d = facts.drain
    i = 0
    while i < len(d) and len(facts.episodes) < R.MAX_TRIGGER_EPISODES:
        t1, v1 = d[i]
        if v1 < threshold_ppm or t1 > end:
            i += 1
            continue
        j, confirmed = i, None
        while j < len(d) and d[j][1] >= threshold_ppm:
            if d[j][0] - t1 >= R.LIQ_CONFIRM_SPAN_S and confirmed is None:
                confirmed = d[j][0]
            j += 1
        if confirmed is None:
            i = j if j > i else i + 1
            continue
        # episode end: D < 50% for 2 consecutive samples
        k, low, end_at = j, 0, d[j - 1][0]
        max_d = max(v for _, v in d[i:j])
        while k < len(d):
            if d[k][1] < R.LIQ_EPISODE_END_PPM:
                low += 1
                if low >= 2:
                    break
            else:
                low, end_at = 0, d[k][0]
                max_d = max(max_d, d[k][1])
            k += 1
        cs = next((t for t, v in reversed(d[:i]) if v < R.LIQ_EPISODE_END_PPM), start)
        facts.episodes.append(Episode(index=-1, kind="liquidity", trigger_at=t1, confirmed_at=confirmed,
                                      end_at=end_at, cs=cs, cw=(cs - R.CW_PAD_BEFORE_S, t1), max_drain_ppm=max_d))
        i = k + 1
    return facts
