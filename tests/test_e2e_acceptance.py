"""Acceptance-run logic (scripts/e2e_acceptance.py) and the fake chain's expire rules (mirror of the program)."""
from __future__ import annotations

import copy
import importlib.util
from pathlib import Path

import pytest

from lifeline import cluster
from lifeline.api.service import EXPIRE_GRACE_S
from lifeline.codec.messages import VerdictFields, sign_verdict

from tests.test_api_service import _buy, env  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("e2e_acceptance", ROOT / "scripts" / "e2e_acceptance.py")
E = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(E)

W1, W2, W3 = ("78zAsTbEW2qc7vKkP2VSEGhbNokpbLBvHKM5nVxvoAy9", "CaqgoXXYU81RhufY2MSZTuaCYS1YZ1mDaD5tASZZjFBB",
              "XcGhHJBmdCC7VmLENZJ1ukrE2v7JzRwhcJmCdGqnsUz")
SNAP = {"buyer_usdc": 5, "vault_usdc": 10, "total_assets": 10, "locked": 0, "pending_payouts": 0, "open_cover": 0}
VER = {"match": True, "anchored": True, "exit_code": 0}


def good_run() -> dict:
    return {"steps": {
        "deposit": {"tx": "d", "amount": 200, "shares_minted": 190, "total_assets_delta": 200},
        "live": {"buy_tx": "b", "onchain_status": 0, "premium_usdc": 500_000},
        "no_event": {"verdict": "NO_EVENT", "settle_tx": "s", "status_after_settle": 2, "expire_tx": "e",
                     "status_after_expire": 5, "no_fund_movement_on_expire": True, "verdict_kept_onchain": True},
        "payout": {"verdict": "PAYOUT", "claim_tx": "c", "claimed_usdc": 100, "cover_usdc": 100, "onchain_status": 4},
        "refuse": {"verdict": "REFUSE", "code": 201, "onchain_status": 3, "wallets_published": [W1, W2, W3],
                   "wallets_verify": [W3, W1, W2]},
        "verify": {"no_event": dict(VER), "payout": dict(VER), "refuse": dict(VER)},
        "commits": {"total": 3, "onchain_matching": 3},
    }}


def test_evaluate_passes_a_complete_run():
    assert E.evaluate(good_run()) == []


@pytest.mark.parametrize("path,value,needle", [
    (("deposit", "shares_minted"), 0, "deposit"),
    (("deposit", "total_assets_delta"), 199, "deposit"),
    (("live", "buy_tx"), None, "live buy"),
    (("no_event", "verdict"), "REFUSE", "no_event: verdict"),
    (("no_event", "status_after_settle"), 0, "status after settle"),
    (("no_event", "status_after_expire"), 2, "expire tx"),
    (("no_event", "expire_tx"), None, "expire tx"),
    (("no_event", "no_fund_movement_on_expire"), False, "moved funds"),
    (("no_event", "verdict_kept_onchain"), False, "verdict_code"),
    (("payout", "claimed_usdc"), 0, "payout: claimed"),
    (("payout", "onchain_status"), 1, "payout: claimed"),
    (("refuse", "code"), 202, "refuse: verdict"),
    (("refuse", "wallets_published"), [], "names no wallet"),
    (("refuse", "wallets_verify"), [W1], "same wallets"),
    (("commits", "onchain_matching"), 2, "commits"),
    (("commits", "total"), 0, "commits"),
])
def test_evaluate_flags_each_broken_condition(path, value, needle):
    run = good_run()
    run["steps"][path[0]][path[1]] = value
    fails = E.evaluate(run)
    assert any(needle in f for f in fails), fails


@pytest.mark.parametrize("name", ["no_event", "payout", "refuse"])
@pytest.mark.parametrize("field,value", [("match", False), ("anchored", False), ("exit_code", 1)])
def test_evaluate_requires_anchored_verify_match(name, field, value):
    run = good_run()
    run["steps"]["verify"][name][field] = value
    assert any(f.startswith(f"verify {name}") for f in E.evaluate(run))


def test_evaluate_live_optional():
    run = good_run()
    del run["steps"]["live"]
    assert E.evaluate(run, require_live=False) == []
    assert E.evaluate(run)


def test_fired_wallets_only_from_fired_checks():
    ev = {"checks": [{"fired": False, "wallets": ["X"]}, {"fired": True, "wallets": [W1, W2]},
                     {"fired": True, "wallets": [W2, W3]}, {"fired": True}]}
    assert E.fired_wallets(ev) == [W1, W2, W3]
    assert E.fired_wallets(None) == [] and E.fired_wallets({}) == []


def test_wallets_in_verify_text():
    text = (f"  check 201 R_DOMINANT_SELLER        FIRED share_ppm=784000 wallets={W1},{W2},{W3}\n"
            "  check 202 R_SELF_DEALING           pass\n")
    assert E.wallets_in_text(text) == [W1, W2, W3]
    assert E.wallets_in_text("MATCH") == []


def test_no_fund_movement():
    assert E.no_fund_movement(SNAP, copy.deepcopy(SNAP))
    for k in SNAP:
        moved = dict(SNAP, **{k: SNAP[k] + 1})
        assert not E.no_fund_movement(SNAP, moved), k


def test_cases_are_labelled_historical_windows():
    assert {c["expect"] for c in E.CASES.values()} == {"NO_EVENT", "PAYOUT", "REFUSE"}
    assert E.CASES["refuse"]["code"] == 201
    for c in E.CASES.values():
        assert c["at"] % 3600 == 0 and c["pools"]


# ------------------------------------------------------------------------------------------------ fake chain expire
def _settle(env, pv, verdict, code, decided_at):  # noqa: F811
    p = pv["policy"]
    v = VerdictFields(verdict=verdict, code=code, rule_version="1.0.0", decided_at=decided_at,
                      evidence_commit=b"\x07" * 32)
    env.chain.settle(p["policy_pda"], p["vault"], p["mint"], v,
                     sign_verdict(v, p["policy_pda"], env.settler, env.chain.pid, cluster.genesis()))


def _expire(env, p):  # noqa: F811
    return env.chain.expire(p["policy_pda"], p["buyer"], p["vault"], p["mint"])


def test_fake_expire_finalizes_settled_no_event(env):  # noqa: F811
    _, pv = _buy(env)
    p = pv["policy"]
    env.now = p["end_ts"] + 60
    _settle(env, pv, 2, 0, p["end_ts"] + 60)
    onchain = env.chain.policies[p["policy_pda"]]
    assert onchain["status"] == 2
    _expire(env, p)                                          # no grace needed: nothing economic happens
    assert onchain["status"] == 5
    assert onchain["evidence_commit"] == (b"\x07" * 32).hex() and onchain["verdict_code"] == 0
    with pytest.raises(RuntimeError, match="PolicyNotActive"):
        _expire(env, p)


def test_fake_expire_finalizes_refused_in_window(env):  # noqa: F811
    _, pv = _buy(env)
    p = pv["policy"]
    env.now = p["start_ts"] + 3600
    _settle(env, pv, 3, 201, env.now)
    _expire(env, p)
    assert env.chain.policies[p["policy_pda"]]["status"] == 5
    assert env.chain.policies[p["policy_pda"]]["verdict_code"] == 201


def test_fake_expire_never_touches_a_payout(env):  # noqa: F811
    _, pv = _buy(env)
    p = pv["policy"]
    env.now = p["start_ts"] + 3600
    _settle(env, pv, 1, 0, env.now)
    env.now = p["end_ts"] + EXPIRE_GRACE_S + 1
    with pytest.raises(RuntimeError, match="PolicyNotActive"):
        _expire(env, p)
    assert env.chain.policies[p["policy_pda"]]["status"] == 1
