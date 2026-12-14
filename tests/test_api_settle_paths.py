"""Settlement edge paths: replay NO_EVENT, unposted verdicts, unconfirmed purchases, stub exclusion, book anchoring."""
from __future__ import annotations

import dataclasses
import uuid

import pytest
from solders.pubkey import Pubkey

from lifeline.api import replay as RP
from lifeline.api.service import EXPIRE_GRACE_S, KIND_POLICY, KIND_QUOTE, Service
from lifeline.codec.messages import VerdictFields, sign_verdict
from lifeline import cluster

from tests.test_api_service import BUYER, MINT, T0, _buy, env, fake_price  # noqa: F401  (fixture)
from tests.test_integration_replay import HIST, replay_env  # noqa: F401  (fixture)


def _end(e, q):
    return e.svc.policy_view(q["quote_id"])["policy"]["end_ts"]


# ------------------------------------------------------------------------------------------------ fake chain rules
def test_fake_settle_mirrors_program_time_and_code_rules(env):  # noqa: F811
    q, pv = _buy(env)
    key, end = pv["policy"]["policy_pda"], pv["policy"]["end_ts"]
    vault, mint = pv["policy"]["vault"], pv["policy"]["mint"]

    def post(verdict, code, decided_at):
        v = VerdictFields(verdict=verdict, code=code, rule_version="1.0.0", decided_at=decided_at,
                          evidence_commit=b"\x01" * 32)
        return env.chain.settle(key, vault, mint, v, sign_verdict(v, key, env.settler, env.chain.pid,
                                                                  cluster.genesis()))
    env.now = end + 60
    with pytest.raises(RuntimeError, match="TooEarly"):
        post(2, 0, end - 1)                                  # live NO_EVENT decided before end_ts
    env.now = end
    with pytest.raises(RuntimeError, match="TooEarly"):
        post(2, 0, end)                                      # now must be > end_ts
    env.now = end + 60
    post(2, 0, end + 60)
    assert env.chain.policies[key]["status"] == 2


def test_fake_expire_requires_active_and_grace(env):  # noqa: F811
    q, pv = _buy(env)
    p = pv["policy"]
    env.now = p["end_ts"] + EXPIRE_GRACE_S
    with pytest.raises(RuntimeError, match="TooEarly"):
        env.chain.expire(p["policy_pda"], p["buyer"], p["vault"], p["mint"])
    env.now += 1
    env.chain.expire(p["policy_pda"], p["buyer"], p["vault"], p["mint"])
    with pytest.raises(RuntimeError, match="PolicyNotActive"):
        env.chain.expire(p["policy_pda"], p["buyer"], p["vault"], p["mint"])


# ------------------------------------------------------------------------------------------------ replay NO_EVENT
def test_replay_without_crash_settles_no_event_immediately(replay_env):  # noqa: F811
    e = replay_env
    mint = str(Pubkey.new_unique())
    e.resolver.script[mint] = [(2, 0)]                       # the historical window had no crash
    q = RP.create_replay_quote(e.svc, mint, HIST, BUYER, 100_000_000, now=e.now)
    sig = e.chain.simulate_wallet_submit(uuid.UUID(q["quote_id"]).bytes, at=e.now)
    e.svc.confirm_policy(q["quote_id"], sig, now=e.now)
    out = e.svc.settle_once(now=e.now)
    assert any(o.get("posted") and o["verdict"] == "NO_EVENT" for o in out), out
    pv = e.svc.policy_view(q["quote_id"])["policy"]
    assert pv["status"] == "no_event" and pv["decided_at"] < pv["start_ts"]
    assert e.chain.policies[pv["policy_pda"]]["status"] == 2


# ------------------------------------------------------------------------------------------------ unposted verdicts
def _settle_always_fails(env, msg="TooEarly (6016)"):
    def boom(*a, **k):
        raise RuntimeError(msg)
    env.chain.settle = boom


def test_unposted_no_event_is_expired_after_grace(env):  # noqa: F811
    q, _ = _buy(env)
    end = _end(env, q)
    _settle_always_fails(env)
    env.now = end + 15 * 60
    out = env.svc.settle_once(now=env.now)
    assert out[0]["verdict"] == "NO_EVENT" and not out[0]["posted"]
    env.now = end + EXPIRE_GRACE_S - 60
    env.svc.settle_once(now=env.now)
    assert env.svc.policy_view(q["quote_id"])["policy"]["status"] == "active"
    env.now = end + EXPIRE_GRACE_S + 1
    out = env.svc.settle_once(now=env.now)
    assert any(o.get("expired") for o in out)
    assert env.svc.policy_view(q["quote_id"])["policy"]["status"] == "expired"
    assert env.chain.policy(uuid.UUID(q["quote_id"]).bytes)["status"] == 5


def test_unposted_payout_is_never_expired(env):  # noqa: F811
    q, _ = _buy(env)
    env.resolver.script[MINT] = [(1, 0)]
    _settle_always_fails(env, "rpc down")
    env.now = T0 + 1800
    env.svc.settle_once(now=env.now)
    env.now = _end(env, q) + EXPIRE_GRACE_S + 3600
    out = env.svc.settle_once(now=env.now)
    assert not any(o.get("expired") for o in out)
    assert env.svc.policy_view(q["quote_id"])["policy"]["status"] == "active"   # cover owed: keep retrying
    assert env.chain.policy(uuid.UUID(q["quote_id"]).bytes)["status"] == 0


def test_verdict_that_landed_unrecorded_is_mirrored_not_expired(env):  # noqa: F811
    q, pv = _buy(env)
    _settle_always_fails(env, "timeout")
    env.now = _end(env, q) + 15 * 60
    env.svc.settle_once(now=env.now)
    env.chain.policies[pv["policy"]["policy_pda"]]["status"] = 2   # the tx actually landed
    env.now = _end(env, q) + EXPIRE_GRACE_S + 1
    out = env.svc.settle_once(now=env.now)
    assert {"quote_id": q["quote_id"], "mirrored": "no_event"} in out
    assert env.svc.policy_view(q["quote_id"])["policy"]["status"] == "no_event"


# ------------------------------------------------------------------------------------------------ unconfirmed buys
def test_unconfirmed_onchain_policy_is_discovered_and_settled(env):  # noqa: F811
    q = env.svc.create_quote(MINT, BUYER, 50_000_000, now=T0)
    env.chain.simulate_wallet_submit(uuid.UUID(q["quote_id"]).bytes, at=T0 + 5)
    lapsed = env.svc.create_quote(str(Pubkey.new_unique()), BUYER, 50_000_000, now=T0)   # never bought
    env.resolver.script[MINT] = [(1, 0)]
    env.now = T0 + 90 + 20
    assert not [o for o in env.svc.settle_once(now=env.now) if o.get("discovered")]   # too soon after expiry
    env.now = T0 + 90 + 31
    out = env.svc.settle_once(now=env.now)
    assert {"quote_id": q["quote_id"], "discovered": True, "policy": q["policy_pda"]} in out
    pv = env.svc.policy_view(q["quote_id"])
    assert pv["policy"]["status"] == "active" and pv["policy"]["buy_tx"] is None
    assert pv["policy"]["start_ts"] == T0 + 5 and pv["quote"]["status"] == "bought"
    assert env.svc.db.one("SELECT 1 FROM book_records WHERE id=?", [f"p:{q['quote_id']}"])
    rows = {r["quote_id"]: r for r in env.svc.book(limit=10)["rows"]}
    assert rows[q["quote_id"]]["policy_status"] == "active"           # visible on the public book
    env.now = T0 + 5 + 1800                                  # first in-window check of the discovered policy
    out = env.svc.settle_once(now=env.now)
    assert any(o.get("posted") and o["verdict"] == "PAYOUT" for o in out)
    assert env.svc.policy_view(q["quote_id"])["policy"]["status"] == "payout"
    # the unbought quote is polled until expires_at + 120, then lapses and is never polled again
    assert env.svc.policy_view(lapsed["quote_id"])["quote"]["status"] == "lapsed"
    # a late confirm attaches the buy tx without duplicating the policy
    sig = env.chain.policies[q["policy_pda"]]["_sig"]
    env.svc.confirm_policy(q["quote_id"], sig, now=env.now)
    assert env.svc.policy_view(q["quote_id"])["policy"]["buy_tx"] == sig
    assert env.svc.db.one("SELECT COUNT(*) n FROM policies")["n"] == 1


# ------------------------------------------------------------------------------------------------ stub exclusion
def test_settled_stub_house_policy_does_not_change_house_stats(env):  # noqa: F811
    stub_mint = str(Pubkey.new_unique())
    real_mint = str(Pubkey.new_unique())

    def price(mint, buyer, cover, *, now):
        p = fake_price(mint, buyer, cover, now=now)
        return dataclasses.replace(p, stub=True, hazard="0.007200") if mint == stub_mint else p
    env.svc.price = price
    env.svc.house_candidates = lambda now: [stub_mint, real_mint]
    env.resolver.script[stub_mint] = [(1, 0)]                # the stub-priced token "dies"
    assert len(env.svc.house_book_once(now=T0)) == 2
    st = env.svc.stats()
    assert st["house"]["active"] == 1 and st["stub"]["active"] == 1 and st["stub"]["quotes"] == 1
    env.now = T0 + 86_400 + 15 * 60
    env.svc.settle_once(now=env.now)
    st = env.svc.stats()
    h = st["house"]
    assert h["settled"] == 1 and h["observed_payouts"] == 0 and h["expected_events"] == "0.0126"
    assert h["payouts_usdc"] == 0 and sum(b["n"] for b in h["calibration"]) == 1
    assert st["stub"]["settled"] == 1 and st["stub"]["observed_payouts"] == 1
    assert st["stub"]["excluded_from_stats"] is True
    assert [r["stub"] for r in env.svc.book(house=True)["rows"]].count(True) == 1   # still on the book


# ------------------------------------------------------------------------------------------------ book anchoring
def test_outcome_deadline_rules():
    q = [{"issued_at": 100, "flags": 0}, {"issued_at": 50, "flags": 0}, {"issued_at": 10, "flags": 1}]
    assert Service.outcome_deadline(KIND_QUOTE, q) == 50 + 86_400              # replay quotes ignored
    assert Service.outcome_deadline(KIND_POLICY, [{"end_ts": 7, "replay": True}]) is None
    assert Service.outcome_deadline(KIND_POLICY, [{"end_ts": 9}, {"end_ts": 8}]) == 8
    assert Service.outcome_deadline(3, [{"anything": 1}]) is None


def test_commits_report_anchored_before_outcome(env):  # noqa: F811
    q, _ = _buy(env)                                          # quote + policy at T0, window ends T0 + 86400
    env.svc.commit_book_once(now=T0 + 600)
    by_kind = {c["kind"]: c for c in env.svc.commits(now=T0 + 700)}
    assert by_kind[KIND_QUOTE]["anchored_before_outcome"] is True
    assert by_kind[KIND_QUOTE]["anchored_at"] == T0 and by_kind[KIND_QUOTE]["outcome_deadline"] == T0 + 86_400
    assert by_kind[KIND_POLICY]["anchored_before_outcome"] is True
    # a commit that cannot be anchored: None while still in time, False once its first window has ended
    env.svc.create_quote(str(Pubkey.new_unique()), BUYER, 5_000_000, now=T0 + 1000)
    env.chain.commit_book = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no SOL"))
    env.svc.commit_book_once(now=T0 + 1200)
    pending = [c for c in env.svc.commits(now=T0 + 1300) if c["status"] == "pending"][0]
    assert pending["anchored_before_outcome"] is None and pending["outcome_deadline"] == T0 + 1000 + 86_400
    late = [c for c in env.svc.commits(now=T0 + 1000 + 86_400) if c["status"] == "pending"][0]
    assert late["anchored_before_outcome"] is False


def test_commits_backfill_deadline_for_old_rows(env):  # noqa: F811
    _buy(env)
    env.svc.commit_book_once(now=T0 + 600)
    env.svc.db.execute("UPDATE book_commits SET outcome_deadline=NULL, anchored_at=NULL")
    cs = {c["kind"]: c for c in env.svc.commits(now=T0 + 700)}
    assert cs[KIND_QUOTE]["outcome_deadline"] == T0 + 86_400 and cs[KIND_QUOTE]["anchored_at"] == T0
    assert cs[KIND_QUOTE]["anchored_before_outcome"] is True


def test_roots_manifest_reads_db_readonly(tmp_path):
    from lifeline.api.db import DB
    from lifeline.api.roots import manifest
    from lifeline.chain.fake import fake_from_signers
    from lifeline.codec.keys import Signer
    from tests.test_api_service import FakeReserves, FakeResolver
    pricing, settler = Signer.generate(), Signer.generate()
    chain = fake_from_signers(pricing, settler)
    path = tmp_path / "book.db"
    svc = Service(DB(path), chain, fake_price, pricing, settler, resolver=FakeResolver(), reserves=FakeReserves())
    svc.create_quote(MINT, BUYER, 5_000_000, now=T0)
    svc.commit_book_once(now=T0 + 600)
    m = manifest(str(path), now=T0 + 700)
    assert [c["seq"] for c in m["commits"]] == [0] and m["commits"][0]["root_hex"] == chain.commits[0]["root"]
    assert m["commits"][0]["outcome_deadline"] == T0 + 86_400 and len(m["manifest_sha256"]) == 64
