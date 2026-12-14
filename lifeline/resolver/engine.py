"""Fair Settle engine: resolve(bundle) -> Verdict. Pure and deterministic (no I/O, no clock, no randomness).

Decision procedure (rule set 1.0.0):
1. Completeness: OHLCV for < 90% of the pool weight, or a failed source -> DELAY 403 / 404 (before the final
   attempt; on the final attempt the missing pools are dropped and the weights renormalized).
2. Triggers -> episodes in time order (price: LW clean close <= 20% of ref; liquidity: reserves -90%).
3. Per episode, every check is evaluated; the reported code follows REFUSE_PRECEDENCE (202, 205, 204, 203, 201).
   Price episodes run 202-205 and 201; liquidity episodes run 202.
4. PAYOUT if any episode passes all its checks (after its 2h hold). REFUSE only after the window has ended
   (a refused manipulation must not hide a later organic death): before that the refusal is provisional and
   the verdict is DELAY 402. No trigger: NO_EVENT once the window has ended and data is complete.
5. Settler retry policy: DELAY is retried every 30 min, max 6 attempts; attempt 6 is final and must decide.
"""
from __future__ import annotations

from dataclasses import replace

from .. import codes as C
from ..codec.canonical import canonical_json, evidence_commit
from . import checks as K
from . import rules as R
from .evidence import build_evidence
from .numeric import ctx, ppm
from .series import Series, build_series
from .triggers import (Episode, LiquidityFacts, effective_threshold, liquidity_facts, pre_start_ratio,
                       price_episodes)
from .types import EvidenceBundle, Verdict

V = C.VerdictKind


def _trades_cover(bundle: EvidenceBundle, series: Series, ep: Episode) -> bool:
    """Every priced pool has a complete trade window covering the episode's CW (+1h activity lookahead)."""
    need_lo, need_hi = ep.cw[0], min(ep.cw[1] + (R.ACTIVITY_PAD_S if ep.kind == "price" else 0), bundle.as_of - 60)
    for p in series.weights or {tp.pool: 1 for tp in bundle.policy.terms.pools}:
        ws = [w for w in bundle.trade_windows if w.pool == p and w.from_ts <= need_lo and w.to_ts >= need_hi]
        if not ws or not all(w.complete for w in ws):
            return False
    return True


def _evaluate_episode(bundle: EvidenceBundle, series: Series, ep: Episode, final: bool,
                      notes: set[int], thr: int) -> tuple[list[K.CheckResult], str | None]:
    """Run the episode's checks. Returns (checks, pending_delay_code_or_None) and sets ep.outcome/code."""
    res: list[K.CheckResult] = [K.self_dealing(bundle, ep)]
    if ep.kind == "price":
        res += [K.anomalous_only(bundle, series, ep, thr), K.spike_and_revert(bundle, series, ep, thr),
                K.cross_pool_divergence(bundle, series, ep, thr), K.dominant_seller(bundle, ep)]
        if len(series.weights) < 2:
            notes.add(R.N_SINGLE_POOL)
        if any(c.numeric == 201 and c.fired and c.facts.get("seller_is_creator") for c in res):
            notes.add(R.N_CREATOR_DUMP)
    hold_end = ep.confirmed_at + R.TRIGGER_HOLD_S + R.SETTLE_FINALITY_DELAY_S
    trades_ok = _trades_cover(bundle, series, ep)
    if not trades_ok:
        notes.add(R.N_TRADES_PARTIAL)
    if not final:
        if bundle.as_of < hold_end or any(c.pending for c in res):
            ep.outcome, ep.pending_reason = "PENDING", "trigger_hold"
            return res, "402"
        if not trades_ok:
            ep.outcome, ep.pending_reason = "PENDING", "trades_incomplete"
            return res, "403"
        if any(not c.established for c in res if c.numeric == 202):
            ep.outcome, ep.pending_reason = "PENDING", "funding_scan_failed"
            return res, "404"
    elif any(not c.established for c in res if c.numeric == 202):
        notes.add(R.N_FUNDING_PARTIAL)
    fired = {c.numeric for c in res if c.fired and c.applicable}
    code = next((c for c in R.REFUSE_PRECEDENCE if c in fired), 0)
    ep.outcome, ep.code = ("REFUSED", code) if code else ("PASS", 0)
    return res, None


def _void_pre_start(bundle: EvidenceBundle, series: Series, liq: LiquidityFacts, episodes: list[Episode],
                    thr: int, notes: set[int]) -> None:
    """No cover for a crash that began before start_ts (the buyer could have seen it). See rules.py."""
    pol = bundle.policy
    evals = series.window_boundaries(pol.start_ts, pol.end_ts)
    first_b = evals[0] if evals else None
    pre_r, _ = pre_start_ratio(bundle, series)
    crashed_before = pre_r is not None and pre_r <= R.PRE_START_MAX_RATIO_PPM
    drained_before = liq.pre_start_drain_ppm is not None and liq.pre_start_drain_ppm >= R.PRE_START_DRAIN_PPM
    for ep in episodes:
        if ep.kind == "price" and crashed_before:
            assert pre_r is not None
            if first_b is not None and ep.cs <= first_b:
                ep.outcome, ep.void_reason, ep.pre_start_ppm = "VOID", "pre_start_crash", pre_r
            elif ep.min_ratio_ppm is not None and ep.min_ratio_ppm > thr * pre_r // R.PPM:
                ep.outcome, ep.void_reason, ep.pre_start_ppm = "VOID", "not_below_pre_start", pre_r
            if ep.outcome == "VOID":
                notes.add(R.N_PRE_START_CRASH)
        elif ep.kind == "liquidity" and drained_before and ep.cs <= pol.start_ts:
            ep.outcome, ep.void_reason, ep.pre_start_ppm = "VOID", "pre_start_drain", liq.pre_start_drain_ppm
            notes.add(R.N_PRE_START_DRAIN)


def resolve(bundle: EvidenceBundle, rule_version: str = R.RULE_VERSION) -> Verdict:
    if rule_version not in R.SUPPORTED_RULE_VERSIONS:
        raise ValueError(f"unsupported rule_version {rule_version!r}")
    with ctx():
        return _resolve(normalized(bundle), rule_version)


def normalized(bundle: EvidenceBundle) -> EvidenceBundle:
    """A copy with every list in a total order and duplicates removed, so input order never matters."""
    hourly = {}
    for p, cs in bundle.hourly.items():
        by = {c.open_ts: c for c in sorted(cs, key=lambda c: (c.open_ts, c.c, c.v))}
        hourly[p] = [by[k] for k in sorted(by)]
    trades = {t.id: t for t in sorted(bundle.trades, key=lambda t: (t.id, t.sort_key()))}
    return replace(
        bundle, hourly=hourly, trades=sorted(trades.values(), key=lambda t: t.sort_key()),
        trade_windows=sorted(bundle.trade_windows, key=lambda w: (w.pool, w.from_ts, w.to_ts, w.complete)),
        reserve_samples=sorted(set(bundle.reserve_samples), key=lambda s: (s.ts, s.pool, s.slot, s.quote_reserve_raw)),
        transfers=sorted(set(bundle.transfers), key=lambda e: (e.block_ts, e.tx_sig, e.src, e.dst, e.asset, e.amount_raw)),
        scans=sorted(bundle.scans, key=lambda s: (s.wallet, s.complete)),
        sources=sorted(bundle.sources, key=lambda s: (s.family, s.key, s.ok)))


def _resolve(bundle: EvidenceBundle, rule_version: str) -> Verdict:
    view = bundle.policy.resolver_view()
    if view is not bundle.policy:
        bundle = replace(bundle, policy=view)
    pol, terms = bundle.policy, bundle.policy.terms
    final, as_of = bundle.final_attempt, bundle.as_of
    window_done = as_of >= pol.end_ts + R.SETTLE_FINALITY_DELAY_S
    notes: set[int] = set()
    if pol.replay:
        notes.add(R.N_REPLAY)
    if terms.weights_source != "reserves_at_purchase":
        notes.add(R.N_REPLAY_WEIGHTS)
    if not terms.creators:
        notes.add(R.N_NO_CREATOR)
    if final:
        notes.add(R.N_FINAL_RULE_APPLIED)

    series = build_series(bundle)
    if any(ps.ok and not ps.priced for ps in series.pools.values()):
        notes.add(R.N_POOL_UNPRICED)
    if any(rp["b"] > pol.start_ts for ps in series.pools.values() for rp in ps.removed):
        notes.add(R.N_BAD_PRINT_REMOVED)
    rec = series.lwcc.get(terms.ref_boundary)
    if rec is not None:
        r = ppm(rec, terms.ref_price)
        if r is not None and abs(r - R.PPM) > R.REF_TOL_PPM:
            notes.add(R.N_REF_DRIFT)

    # ---- global completeness --------------------------------------------------------------------------
    global_delay: int | None = None
    failed = [s for s in bundle.sources if not s.ok and s.family in ("ohlcv_hour", "trades", "reserves")]
    if failed:
        global_delay = 404
    elif series.coverage_ppm < R.COVERAGE_WEIGHT_MIN_PPM or not series.weights:
        global_delay = 403

    # ---- triggers -------------------------------------------------------------------------------------
    thr = effective_threshold(terms)
    if thr != terms.price_ratio_ppm:
        notes.add(R.N_PRICE_AT_QUOTE)
    p_eps, truncated = price_episodes(series, pol.start_ts, pol.end_ts, thr)
    if truncated:
        notes.add(R.N_EPISODES_TRUNCATED)
    liq: LiquidityFacts = liquidity_facts(bundle, terms.liq_drain_ppm)
    liq_delay = False
    if liq.status in ("no_samples", "no_baseline", "gap"):
        if pol.replay or final:
            notes.add(R.N_LIQ_NOT_ESTABLISHED)
        else:
            liq_delay = True
    episodes = sorted(p_eps + liq.episodes, key=lambda e: (e.trigger_at, e.kind))[:R.MAX_TRIGGER_EPISODES]
    for i, e in enumerate(episodes):
        e.index = i
    _void_pre_start(bundle, series, liq, episodes, thr, notes)

    all_checks: list[K.CheckResult] = []
    verdict, code = V.NO_EVENT, 0
    trigger_kind, trigger_at = 0, None
    provisional: tuple[str, int] | None = None
    next_at: int | None = None

    if global_delay and (not final or not series.weights):
        # On the final attempt missing pools are dropped and weights renormalized. With no priced pool at all
        # there is nothing to decide from: the verdict stays DELAY and the program's expire() refunds the premium.
        verdict, code = V.DELAY, global_delay
    else:
        pending: list[tuple[Episode, str]] = []
        first_refused: Episode | None = None
        first_pass: Episode | None = None
        for ep in episodes:
            if ep.outcome == "VOID":
                continue
            res, pend = _evaluate_episode(bundle, series, ep, final, notes, thr)
            all_checks += res
            if pend is not None:
                pending.append((ep, pend))
            elif ep.outcome == "PASS" and first_pass is None:
                first_pass = ep
            elif ep.outcome == "REFUSED" and first_refused is None:
                first_refused = ep
        decided = False
        if first_pass is not None:
            # any episode that passes all of its checks pays, whatever happened in the other episodes
            verdict, code, decided = V.PAYOUT, 0, True
            trigger_at = first_pass.trigger_at
            for ep in episodes:
                if ep.outcome == "PASS" and ep.trigger_at == trigger_at:
                    trigger_kind |= 1 if ep.kind == "price" else 2
        elif pending:
            ep, pend = pending[0]
            verdict, code, decided = V.DELAY, int(pend), True
            hold_end = ep.confirmed_at + R.TRIGGER_HOLD_S + R.SETTLE_FINALITY_DELAY_S
            next_at = hold_end if as_of < hold_end else as_of + R.RETRY_INTERVAL_S
            if first_refused is not None:
                provisional = ("REFUSE", first_refused.code)
        if not decided:
            if first_refused is not None:
                if window_done or final:
                    if liq_delay and not final and window_done:
                        verdict, code = V.DELAY, 410
                        provisional = ("REFUSE", first_refused.code)
                    else:
                        verdict, code = V.REFUSE, first_refused.code
                        trigger_at = first_refused.trigger_at
                        trigger_kind = 1 if first_refused.kind == "price" else 2
                else:
                    verdict, code = V.DELAY, 402
                    provisional = ("REFUSE", first_refused.code)
                    next_at = pol.end_ts + R.SETTLE_FINALITY_DELAY_S
            elif not window_done:
                verdict, code = V.DELAY, 401
                next_at = pol.end_ts + R.SETTLE_FINALITY_DELAY_S
            elif liq_delay:
                verdict, code = V.DELAY, 410
            else:
                verdict, code = V.NO_EVENT, 0

    if verdict == V.DELAY and next_at is None:
        next_at = as_of + R.RETRY_INTERVAL_S
    if verdict != V.DELAY:
        next_at = None
    trades_complete = all(_trades_cover(bundle, series, e) for e in episodes if e.outcome != "VOID")
    ev = build_evidence(bundle=bundle, rule_version=rule_version, series=series, liq=liq, episodes=episodes,
                        checks=all_checks, verdict=verdict, code=code, trigger_kind=trigger_kind,
                        trigger_at=trigger_at, notes=notes, provisional=provisional, next_attempt_at=next_at,
                        trades_complete=trades_complete)
    C.check_verdict_code(int(verdict), code)
    return Verdict(verdict=verdict, code=code, rule_version=rule_version, decided_at=as_of, evidence=ev,
                   evidence_bytes=canonical_json(ev), evidence_commit=evidence_commit(ev),
                   trigger_kind=trigger_kind, trigger_at=trigger_at, next_attempt_at=next_at,
                   provisional=provisional)


def collect_bundle(policy, cg, rpc, **kw) -> EvidenceBundle:  # noqa: ANN001 - see collect.collect_bundle
    """Gather every input of resolve() for `policy` (CONTRACTS section 7). See lifeline.resolver.collect."""
    from .collect import collect_bundle as _collect
    return _collect(policy, cg, rpc, **kw)
