"""Integration additions: cluster config, onchain REPLAY policies, claim tx, admin gating, no stub pricer."""
from __future__ import annotations

import json
import uuid
from decimal import Decimal

import base58
import pytest
from fastapi.testclient import TestClient
from solders.pubkey import Pubkey

from lifeline import cluster
from lifeline.api import replay as RP
from lifeline.api.app import create_app
from lifeline.codec.messages import FLAG_REPLAY, parse_quote_message
from lifeline.resolver.replay import default_as_of
from lifeline.resolver.types import PolicyView, TermsDoc

from tests.test_api_service import BUYER, T0, env  # noqa: F401  (fixture)

HIST = 1_794_967_200          # SOLV replay window start (docs/RESOLVER.md)


# ------------------------------------------------------------------------------------------------ cluster
def test_cluster_defaults_to_devnet(monkeypatch):
    for k in ("LIFELINE_CLUSTER", "LIFELINE_GENESIS_B58", "SOLANA_DEVNET_RPC", "LIFELINE_DB"):
        monkeypatch.delenv(k, raising=False)
    assert cluster.name() == "devnet"
    assert cluster.genesis_b58() == cluster.DEVNET_GENESIS_B58
    assert cluster.rpc_url() == "https://api.devnet.solana.com"
    assert cluster.explorer_tx("abc").endswith("/tx/abc?cluster=devnet")
    assert cluster.db_path().name == "lifeline.db"


def test_cluster_localnet_reads_state_genesis(monkeypatch, tmp_path):
    g = base58.b58encode(bytes(range(32))).decode()
    monkeypatch.setenv("LIFELINE_CLUSTER", "localnet")
    monkeypatch.delenv("LIFELINE_GENESIS_B58", raising=False)
    monkeypatch.delenv("SOLANA_DEVNET_RPC", raising=False)
    state = tmp_path / "localnet.json"
    state.write_text(json.dumps({"genesis_hash": g}))
    monkeypatch.setattr(cluster, "state_path", lambda: state)
    assert cluster.genesis() == bytes(range(32))
    assert cluster.rpc_url() == "http://127.0.0.1:8899"
    assert "cluster=custom" in cluster.explorer_suffix() and "127.0.0.1" in cluster.explorer_suffix()
    monkeypatch.setenv("LIFELINE_GENESIS_B58", cluster.DEVNET_GENESIS_B58)
    assert cluster.genesis_b58() == cluster.DEVNET_GENESIS_B58


def test_cluster_rejects_unknown(monkeypatch):
    monkeypatch.setenv("LIFELINE_CLUSTER", "mainnet")
    with pytest.raises(ValueError):
        cluster.name()


# ------------------------------------------------------------------------------------------------ resolver
def _terms(**kw):
    d = {"mint": "M", "buyer": "B", "ref_boundary": HIST, "ref_price": "1", "pools": [], "replay": True}
    d.update(kw)
    return TermsDoc.from_dict(d)


def test_resolver_view_uses_replay_window_only_for_replays():
    t = _terms(replay_window={"start_ts": HIST, "end_ts": HIST + 86_400})
    pv = PolicyView(policy="P", buyer="B", mint="M", start_ts=T0, end_ts=T0 + 86_400, terms=t, flags=FLAG_REPLAY)
    rv = pv.resolver_view()
    assert (rv.start_ts, rv.end_ts) == (HIST, HIST + 86_400) and rv.policy == "P"
    live = PolicyView(policy="P", buyer="B", mint="M", start_ts=T0, end_ts=T0 + 86_400,
                      terms=TermsDoc.from_dict({"mint": "M", "buyer": "B", "ref_boundary": T0, "ref_price": "1",
                                                "pools": [], "replay_window": {"start_ts": 1, "end_ts": 2}}))
    assert live.resolver_view() is live          # not flagged REPLAY: the window is never overridden


# ------------------------------------------------------------------------------------------------ replay flow
@pytest.fixture
def replay_env(env, monkeypatch):  # noqa: F811
    terms = _terms(pools=[{"pool": "PooL1", "weight_ppm": 1_000_000, "is_main": True}], ref_price="0.000245",
                   weights_source="replay_volume_24h")
    pv = PolicyView(policy=f"replay:M:{HIST}", buyer="11111111111111111111111111111111", mint="M",
                    start_ts=HIST, end_ts=HIST + 86_400, terms=terms, flags=1)
    monkeypatch.setattr(RP, "replay_policy", lambda *a, **k: pv)
    monkeypatch.setattr(RP, "price_replay", lambda *a, **k: {
        "model_version": "1.0.0", "cell": "age 7-14d x vol 2", "hazard_mean": 0.0136, "hazard_upper": 0.02,
        "age_days": 9.1, "activity_usd_24h": 50_000.0, "premium_raw": 2_340_000, "fee_raw": 234_000,
        "gross_rate": 0.0234, "model_refusal": None})
    env.svc._cg_factory = lambda: object()
    return env


def _replay_buy(e, mint):
    q = RP.create_replay_quote(e.svc, mint, HIST, BUYER, 100_000_000, now=e.now)
    sig = e.chain.simulate_wallet_submit(uuid.UUID(q["quote_id"]).bytes, at=e.now)
    e.svc.confirm_policy(q["quote_id"], sig, now=e.now)
    return q


def test_replay_quote_is_flagged_and_pins_window(replay_env):
    e = replay_env
    mint = str(Pubkey.new_unique())
    q = RP.create_replay_quote(e.svc, mint, HIST, BUYER, 100_000_000, now=e.now)
    pm = parse_quote_message(bytes.fromhex(q["signed"]["message_hex"]))
    assert pm["flags"] == FLAG_REPLAY and pm["issued_at"] == e.now and pm["premium_usdc"] == 2_340_000
    row = e.svc.db.one("SELECT * FROM quotes WHERE quote_id=?", [q["quote_id"]])
    terms = json.loads(row["terms_json"])
    assert terms["replay"] is True and terms["replay_window"] == {"start_ts": HIST, "end_ts": HIST + 86_400}
    assert terms["buyer"] == BUYER and len(terms["salt"]) == 64
    assert q["transaction"] and q["policy_pda"]


def test_replay_policy_decided_on_historical_clock_and_excluded_from_live_stats(replay_env):
    e = replay_env
    mint = str(Pubkey.new_unique())
    e.resolver.script[mint] = [(1, 0)]                      # PAYOUT
    q = _replay_buy(e, mint)
    out = e.svc.settle_once(now=e.now)
    call = e.resolver.calls[-1]
    assert call["as_of"] == default_as_of(HIST, e.now) and call["samples"] == [] and call["attempt"] == 1
    assert any(o.get("posted") for o in out)
    pv = e.svc.policy_view(q["quote_id"])
    assert pv["policy"]["status"] == "payout" and pv["policy"]["replay"] is True
    assert pv["policy"]["decided_at"] == default_as_of(HIST, e.now)
    st = e.svc.stats()
    assert st["live"]["settled"] == 0 and st["replay"]["settled"] == 1 and st["policies"] == 0
    rows = e.svc.book(limit=5)["rows"]
    assert rows[0]["replay"] is True
    # claim tx for the buyer; once the chain says Claimed the backend mirrors it
    ct = e.svc.claim_tx(q["quote_id"])
    assert ct["transaction"] and ct["buyer"] == BUYER
    e.chain.policies[pv["policy"]["policy_pda"]]["status"] = 4
    e.svc.settle_once(now=e.now + 60)
    assert e.svc.policy_view(q["quote_id"])["policy"]["status"] == "claimed"


def test_claim_tx_refused_unless_payout(replay_env):
    from lifeline.api.service import ApiFailure
    e = replay_env
    mint = str(Pubkey.new_unique())
    e.resolver.script[mint] = [(3, 201)]                    # REFUSE 201
    q = _replay_buy(e, mint)
    e.svc.settle_once(now=e.now)
    assert e.svc.policy_view(q["quote_id"])["policy"]["status"] == "refused"
    with pytest.raises(ApiFailure):
        e.svc.claim_tx(q["quote_id"])


def test_live_policy_not_affected_by_replay_rules(env):  # noqa: F811
    from tests.test_api_service import _buy
    q, _ = _buy(env)
    env.svc.settle_once(now=T0 + 3600)
    assert env.resolver.calls[-1]["as_of"] == T0 + 3600     # live policies are judged on the wall clock


# ------------------------------------------------------------------------------------------------ HTTP
def test_admin_endpoints_need_the_token(env, monkeypatch):  # noqa: F811
    client = TestClient(create_app(env.svc, loops=False))
    body = {"mint": str(Pubkey.new_unique()), "at": HIST, "buyer": BUYER, "cover_usdc": 1_000_000}
    monkeypatch.delenv("LIFELINE_ADMIN_TOKEN", raising=False)
    assert client.post("/v1/admin/replay-quotes", json=body).status_code == 404
    assert client.post("/v1/admin/settle-now").status_code == 404
    monkeypatch.setenv("LIFELINE_ADMIN_TOKEN", "s3cret")
    assert client.post("/v1/admin/settle-now", headers={"x-admin-token": "wrong"}).status_code == 404
    r = client.post("/v1/admin/settle-now", headers={"x-admin-token": "s3cret"})
    assert r.status_code == 200 and "settled" in r.json()


def test_pricer_refuses_without_model(monkeypatch):
    import lifeline.model.pricing as MP
    from lifeline.api.pricing_adapter import make_pricer

    def boom():
        raise FileNotFoundError("data/model.json")
    monkeypatch.setattr(MP, "get_model", boom)
    price = make_pricer(lambda: None)
    p = price("M", "B", 1_000_000, now=T0)
    assert not p.ok and p.refusal_code == 5002 and not getattr(price, "is_stub")


def test_replay_as_of_is_deterministic():
    q = {"terms_json": json.dumps({"replay_window": {"start_ts": HIST, "end_ts": HIST + 86_400}})}
    assert RP.replay_as_of(q, T0) == RP.replay_as_of(q, T0 + 10_000) == default_as_of(HIST, T0)
    assert RP.is_replay({"flags": 1}) and not RP.is_replay({"flags": 0}) and not RP.is_replay(None)
    _ = Decimal
