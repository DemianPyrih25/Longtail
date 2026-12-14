"""Liquidity-weighted clean hourly closes (docs/CONTRACTS.md section 6).

- Boundary b = an hour edge; the close at b is the close of the candle that opens at b - 3600.
- No candle in an hour = no trade: the price is carried forward (volume 0).
- Clean close: a real close < 50% of the previous real close whose next real close is back >= 50% of it is a
  bad print and is replaced by the previous close (port of probe/drawdown.remove_single_print_reversals,
  same loop, Decimal math). A print with no following real close in the fetched horizon stays.
- Weights: TermsDoc weight_ppm (quote-side reserve USD at purchase) over the pools that are priced at the
  reference hour (a pool with no trade in [ref - 24h, ref] is unpriced and left out); renormalized.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from . import rules as R
from .numeric import ctx, ppm, qprice
from .types import Candle, EvidenceBundle


@dataclass
class PoolSeries:
    pool: str
    weight_ppm: int
    raw: dict[int, Decimal | None] = field(default_factory=dict)     # boundary -> real close or None
    clean: dict[int, Decimal | None] = field(default_factory=dict)   # boundary -> clean ffilled close
    removed: list[dict] = field(default_factory=list)                # bad prints {b, close, prev, next}
    ok: bool = True                                                  # OHLCV fetched without error
    priced: bool = False                                             # has a clean close at ref_boundary

    def real(self, b: int) -> bool:
        return self.raw.get(b) is not None

    def ratio(self, b: int, ref_b: int) -> int | None:
        c, c0 = self.clean.get(b), self.clean.get(ref_b)
        if c is None or c0 is None or c0 == 0:
            return None
        return ppm(c, c0)


@dataclass
class Series:
    boundaries: list[int]                   # every hour edge in [ref - 24h, horizon]
    horizon: int                            # last final boundary used
    ref_boundary: int
    ref_price: Decimal
    pools: dict[str, PoolSeries]
    weights: dict[str, int]                 # priced pools only: TermsDoc weight_ppm
    lwcc: dict[int, Decimal]
    ratio: dict[int, int]
    coverage_ppm: int                       # share of TermsDoc weight whose OHLCV was fetched OK

    def traded(self, b: int) -> bool:
        return any(self.pools[p].real(b) for p in self.weights)

    def window_boundaries(self, start: int, end: int) -> list[int]:
        """Evaluated closes: every boundary b with start < b <= end that is within the data horizon."""
        return [b for b in self.boundaries if start < b <= end]


def hour_floor(t: int) -> int:
    return t // R.HOUR * R.HOUR


def hour_ceil(t: int) -> int:
    return -(-t // R.HOUR) * R.HOUR


def data_horizon(as_of: int, end_ts: int) -> int:
    """Last boundary whose close is final at as_of, capped at the lookahead end."""
    return min(hour_floor(as_of - R.SETTLE_FINALITY_DELAY_S), hour_ceil(end_ts) + R.LOOKAHEAD_S)


def clean_closes(raw: list[Decimal | None]) -> tuple[list[Decimal | None], list[int]]:
    """Bad-print filter + forward fill. Returns (clean ffilled closes, indices of removed prints)."""
    out = list(raw)
    ks = [i for i, x in enumerate(raw) if x is not None]
    removed: list[int] = []
    half = Decimal(R.BAD_PRINT_FRAC_PPM) / Decimal(R.PPM)
    with ctx():
        for j in range(1, len(ks) - 1):
            prev, cur, nxt = out[ks[j - 1]], raw[ks[j]], raw[ks[j + 1]]
            assert prev is not None and cur is not None and nxt is not None
            if prev > 0 and cur < half * prev and nxt >= half * prev:
                out[ks[j]] = prev
                removed.append(ks[j])
    last: Decimal | None = None
    filled: list[Decimal | None] = []
    for x in out:
        if x is not None:
            last = x
        filled.append(last)
    return filled, removed


def build_series(bundle: EvidenceBundle) -> Series:
    pol, terms = bundle.policy, bundle.policy.terms
    ref_b = terms.ref_boundary
    horizon = data_horizon(bundle.as_of, pol.end_ts)
    lo = ref_b - R.PRE_REF_S
    boundaries = list(range(lo, horizon + 1, R.HOUR)) if horizon >= lo else []
    failed = {s.key for s in bundle.sources if s.family == "ohlcv_hour" and not s.ok}

    pools: dict[str, PoolSeries] = {}
    total_w = sum(tp.weight_ppm for tp in terms.pools)
    ok_w = 0
    for tp in terms.pools:
        ps = PoolSeries(pool=tp.pool, weight_ppm=tp.weight_ppm, ok=tp.pool not in failed and tp.pool in bundle.hourly)
        by_open: dict[int, Candle] = {}
        for c in bundle.hourly.get(tp.pool, []):
            if c.open_ts % R.HOUR == 0:
                by_open[c.open_ts] = c          # duplicates: last wins after the collector's sort (deterministic)
        raw = [by_open[b - R.HOUR].c if (b - R.HOUR) in by_open else None for b in boundaries]
        clean, removed = clean_closes(raw)
        ps.raw = dict(zip(boundaries, raw))
        ps.clean = dict(zip(boundaries, clean))
        for i in removed:
            k = boundaries[i]
            prev = next((clean[j] for j in range(i - 1, -1, -1) if raw[j] is not None), None)
            nxt = next((raw[j] for j in range(i + 1, len(raw)) if raw[j] is not None), None)
            ps.removed.append({"b": k, "close": raw[i], "prev": prev, "next": nxt})
        ps.priced = ps.ok and ps.clean.get(ref_b) is not None
        if ps.ok:
            ok_w += tp.weight_ppm
        pools[tp.pool] = ps

    weights = {p: ps.weight_ppm for p, ps in pools.items() if ps.priced and ps.weight_ppm > 0}
    lwcc: dict[int, Decimal] = {}
    ratio: dict[int, int] = {}
    with ctx():
        for b in boundaries:
            num = Decimal(0)
            den = 0
            for p, w in sorted(weights.items()):
                c = pools[p].clean.get(b)
                if c is None:
                    continue
                num += Decimal(w) * c
                den += w
            if den == 0:
                continue
            lwcc[b] = qprice(num / Decimal(den))
            r = ppm(lwcc[b], terms.ref_price)
            if r is not None:
                ratio[b] = r
    cov = ppm(ok_w, total_w) if total_w else 0
    return Series(boundaries=boundaries, horizon=horizon, ref_boundary=ref_b, ref_price=terms.ref_price,
                  pools=pools, weights=weights, lwcc=lwcc, ratio=ratio, coverage_ppm=cov or 0)
