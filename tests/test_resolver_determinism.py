"""Bit-reproducibility: same bundle -> identical evidence bytes; order and serialization never matter."""
from __future__ import annotations

import json
import random

from lifeline import codes as C
from lifeline.codec.canonical import canonical_json, evidence_commit
from lifeline.codec.messages import VERDICT_LEN, parse_verdict_message, verdict_message
from lifeline.resolver import rules as R
from lifeline.resolver.collect import collect_bundle
from lifeline.resolver.engine import resolve
from lifeline.resolver.testing import (BUYER, CREATOR, POOL_A, POOL_B, T0, FakeCG, crash_from, fake_scanner, flat,
                                       make_bundle, organic_sells, trade)
from lifeline.resolver.types import EvidenceBundle, TransferEdge

H = 3600


def _bundle():
    tr = organic_sells(POOL_A, T0 + 7 * H, T0 + 10 * H - 60, price="0.1")
    tr += [trade(POOL_A, T0 + 9 * H, "Whale" + "w" * 39, "sell", 50_000, "0.11")]
    return make_bundle({POOL_A: crash_from(flat("0.000123456789"), 10, "0.0000123"), POOL_B: flat("0.00012")},
                       weights={POOL_A: 900_001, POOL_B: 99_999}, trades=tr)


def test_same_bundle_same_bytes():
    bundle = _bundle()
    a, b = resolve(bundle), resolve(bundle)
    assert a.evidence_bytes == b.evidence_bytes
    assert a.evidence_commit == b.evidence_commit == evidence_commit(a.evidence)
    assert canonical_json(json.loads(a.evidence_bytes)) == a.evidence_bytes


def test_json_roundtrip_preserves_commit():
    b = _bundle()
    v1 = resolve(b)
    b2 = EvidenceBundle.from_json(b.to_json())
    assert b2.to_json() == b.to_json()
    assert resolve(b2).evidence_commit == v1.evidence_commit


def test_input_order_does_not_matter():
    b = _bundle()
    v1 = resolve(b)
    rnd = random.Random(7)
    b.trades = rnd.sample(b.trades, len(b.trades))
    b.reserve_samples = rnd.sample(b.reserve_samples, len(b.reserve_samples))
    for p in b.hourly:
        b.hourly[p] = rnd.sample(b.hourly[p], len(b.hourly[p]))
    assert resolve(b).evidence_commit == v1.evidence_commit


def test_duplicate_rows_do_not_matter():
    b = _bundle()
    v1 = resolve(b)
    b.trades = b.trades + b.trades[:5]
    b.hourly[POOL_A] = b.hourly[POOL_A] + b.hourly[POOL_A][:3]
    assert resolve(b).evidence_commit == v1.evidence_commit


def test_evidence_has_no_floats_and_prices_are_12_sig_digits():
    v = resolve(_bundle())

    def walk(x):
        assert not isinstance(x, float)
        if isinstance(x, dict):
            for y in x.values():
                walk(y)
        elif isinstance(x, list):
            for y in x:
                walk(y)
    walk(v.evidence)
    ref = v.evidence["terms"]["ref_price"]
    assert len(ref.replace("0.", "").lstrip("0")) <= 12 and ref.startswith("0.000123")
    assert v.evidence["attribution"]["text"].startswith("Data by CoinGecko")


def test_any_change_changes_the_commit():
    b = _bundle()
    v1 = resolve(b)
    b.as_of += 1
    assert resolve(b).evidence_commit != v1.evidence_commit
    b.as_of -= 1
    assert resolve(b).evidence_commit == v1.evidence_commit
    b.attempt = 2
    assert resolve(b).evidence_commit != v1.evidence_commit


def test_verdict_message_roundtrip():
    v = resolve(_bundle())
    policy = bytes(range(32))
    pid = bytes([7] * 32)
    m = verdict_message(v, policy, pid)
    assert len(m) == VERDICT_LEN
    d = parse_verdict_message(m)
    assert d["verdict"] == v.verdict.name and d["code"] == v.code and d["rule_version"] == "1.0.0"
    assert C.VerdictKind[d["verdict"]] == v.verdict


def test_collect_bundle_is_deterministic_and_matches_resolve():
    src = _bundle()
    edges = [TransferEdge(src=CREATOR, dst="Whale" + "w" * 39, asset="SOL", amount_raw=2 * 10**9,
                          block_ts=T0 - H, tx_sig="fund1")]
    cg1, cg2 = FakeCG(src), FakeCG(src)
    kw = dict(as_of=src.as_of, attempt=1, reserve_samples=src.reserve_samples, reserve_source="sampler",
              funding_scanner=fake_scanner(edges))
    b1 = collect_bundle(src.policy, cg1, object(), **kw)
    b2 = collect_bundle(src.policy, cg2, object(), **kw)
    assert b1.to_json() == b2.to_json()
    assert cg1.calls == cg2.calls
    v = resolve(b1)
    assert v.verdict == C.VerdictKind.REFUSE and v.code == 202          # creator-funded whale
    assert {s.wallet for s in b1.scans} >= {"Whale" + "w" * 39}
    ohlcv = [p for p, q in cg1.calls if "/ohlcv/" in p]
    assert len(ohlcv) == 2 and all(q["before_timestamp"] % H == 0 for _, q in cg1.calls if "/ohlcv/" in _)
    windows = [q for p, q in cg1.calls if p.endswith("/trades/range")]
    assert windows and all(q["include_anomalous"] == "true" for q in windows)


def test_collect_records_source_errors_as_delay():
    src = _bundle()
    b = collect_bundle(src.policy, FakeCG(src, fail_pools=[POOL_B]), None, as_of=src.as_of,
                       reserve_samples=src.reserve_samples)
    v = resolve(b)
    assert (v.verdict, v.code) == (C.VerdictKind.DELAY, 404)
    b.attempt = R.MAX_ATTEMPTS
    assert resolve(b).verdict != C.VerdictKind.DELAY


def test_collect_no_trigger_fetches_no_trades():
    src = make_bundle({POOL_A: flat("1")})
    cg = FakeCG(src)
    b = collect_bundle(src.policy, cg, None, as_of=src.as_of, reserve_samples=src.reserve_samples)
    assert not [p for p, _ in cg.calls if "trades" in p]
    assert resolve(b).verdict == C.VerdictKind.NO_EVENT
    assert BUYER == b.policy.buyer
