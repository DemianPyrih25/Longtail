"""PublicEvidence (`lifeline.evidence/1`): the committed document behind `evidence_commit`.

It holds only Lifeline-computed facts (ratios, clean-close series of the policy's own window, weights, check
results) and chain-native identifiers (wallets, tx signatures, timestamps, reserve raw amounts). It never holds
raw CoinGecko rows. Every number is an int or a fixed-precision string, so canonical JSON is byte-stable.
"""
from __future__ import annotations

from typing import Any

from .. import codes as C
from . import rules as R
from .checks import CheckResult
from .numeric import pstr
from .series import Series
from .triggers import Episode, LiquidityFacts, effective_threshold
from .types import EvidenceBundle

SCHEMA = "lifeline.evidence/1"


def _episode(e: Episode) -> dict:
    d = {"index": e.index, "kind": e.kind, "trigger_at": e.trigger_at, "confirmed_at": e.confirmed_at,
            "end_at": e.end_at, "crash_start": e.cs, "cw": [e.cw[0], e.cw[1]], "min_ratio_ppm": e.min_ratio_ppm,
            "max_drain_ppm": e.max_drain_ppm, "outcome": e.outcome, "code": e.code,
            "pending_reason": e.pending_reason}
    if e.outcome == "VOID":        # only on VOID episodes, so every other evidence document is unchanged
        d.update(void_reason=e.void_reason, pre_start_ppm=e.pre_start_ppm)
    return d


def _drain_points(liq: LiquidityFacts) -> list[list[int]]:
    keep: dict[int, tuple[int, int]] = {}
    pins = {e.trigger_at for e in liq.episodes} | {e.confirmed_at for e in liq.episodes}
    for t, v in liq.drain:
        keep[t // 300] = (t, v)
    pts = {t: v for t, v in keep.values()}
    for t, v in liq.drain:
        if t in pins:
            pts[t] = v
    return [[t, pts[t]] for t in sorted(pts)]


def build_evidence(*, bundle: EvidenceBundle, rule_version: str, series: Series, liq: LiquidityFacts,
                   episodes: list[Episode], checks: list[CheckResult], verdict: C.VerdictKind, code: int,
                   trigger_kind: int, trigger_at: int | None, notes: set[int], provisional: tuple[str, int] | None,
                   next_attempt_at: int | None, trades_complete: bool) -> dict[str, Any]:
    pol, terms = bundle.policy, bundle.policy.terms
    shown = [b for b in series.boundaries if b >= terms.ref_boundary]
    recomputed = series.lwcc.get(terms.ref_boundary)
    drift = None
    if recomputed is not None and terms.ref_price > 0:
        from .numeric import ppm
        r = ppm(recomputed, terms.ref_price)
        drift = None if r is None else r - R.PPM
    pools_pub: dict[str, Any] = {}
    removed: list[dict] = []
    for p, ps in sorted(series.pools.items()):
        pools_pub[p] = {"priced": ps.priced, "ohlcv_ok": ps.ok, "weight_ppm": ps.weight_ppm,
                        "clean": [pstr(ps.clean.get(b)) for b in shown],
                        "real": [ps.real(b) for b in shown],
                        "ratio_ppm": [ps.ratio(b, terms.ref_boundary) for b in shown]}
        for rp in ps.removed:
            if rp["b"] >= terms.ref_boundary:
                removed.append({"pool": p, "b": rp["b"], "close": pstr(rp["close"]), "prev": pstr(rp["prev"]),
                                "next": pstr(rp["next"])})
    try:
        cname = C.code(code).name if code else None
    except KeyError:
        cname = None
    return {
        "schema": SCHEMA,
        "rule_version": rule_version,
        "policy": pol.policy,
        "replay": pol.replay,
        "terms": {"mint": terms.mint, "buyer": pol.buyer, "quote_id": pol.quote_id,
                  "window_start": pol.start_ts, "window_end": pol.end_ts, "ref_boundary": terms.ref_boundary,
                  "ref_price": pstr(terms.ref_price), "terms_commit": pol.terms_commit,
                  "price_ratio_ppm": terms.price_ratio_ppm, "liq_drain_ppm": terms.liq_drain_ppm,
                  "weights_source": terms.weights_source, "creators": list(terms.creators),
                  "pools": [{"pool": tp.pool, "weight_ppm": tp.weight_ppm, "is_main": tp.is_main,
                             "token_side": tp.token_side} for tp in terms.pools],
                  **({} if terms.price_at_quote is None else
                     {"price_at_quote": pstr(terms.price_at_quote), "price_ratio_eff_ppm": effective_threshold(terms)})},
        "reference": {"ref_price": pstr(terms.ref_price), "recomputed": pstr(recomputed), "drift_ppm": drift},
        "series": {"boundaries": shown, "horizon": series.horizon,
                   "lwcc": [pstr(series.lwcc.get(b)) for b in shown],
                   "ratio_ppm": [series.ratio.get(b) for b in shown],
                   "traded": [series.traded(b) for b in shown],
                   "pools": pools_pub, "removed_prints": removed},
        "liquidity": {"main_pools": liq.main_pools,
                      "baseline_raw": {p: str(v) for p, v in sorted(liq.baseline_raw.items())},
                      "baseline_source": dict(sorted(liq.baseline_source.items())),
                      "status": liq.status, "max_gap_s": liq.max_gap_s, "sample_count": liq.sample_count,
                      "drain_ppm": _drain_points(liq),
                      **({} if not any(e.void_reason == "pre_start_drain" for e in episodes)
                         else {"pre_start_drain_ppm": liq.pre_start_drain_ppm})},
        "trigger": {"kind": trigger_kind, "at": trigger_at, "episodes": [_episode(e) for e in episodes]},
        "checks": [c.to_public() for c in checks],
        "completeness": {"ohlcv_weight_ppm": series.coverage_ppm,
                         "priced_pools": sorted(series.weights),
                         "trades_complete": trades_complete,
                         "trade_windows": [w.to_dict() for w in sorted(bundle.trade_windows,
                                                                        key=lambda w: (w.pool, w.from_ts, w.to_ts))],
                         "scans": [s.to_dict() for s in sorted(bundle.scans, key=lambda s: s.wallet)],
                         "sources_failed": [s.to_dict() for s in sorted(bundle.sources, key=lambda s: (s.family, s.key))
                                            if not s.ok],
                         "attempt": bundle.attempt, "final_attempt": bundle.final_attempt},
        "decision": {"verdict": verdict.name, "code": code, "code_name": cname, "trigger_kind": trigger_kind,
                     "trigger_at": trigger_at, "decided_at": bundle.as_of, "notes": sorted(notes),
                     "note_text": [R.NOTE_TEXT.get(n, "") for n in sorted(notes)],
                     "provisional": list(provisional) if provisional else None,
                     "next_attempt_at": next_attempt_at},
        "attribution": dict(R.ATTRIBUTION),
    }
