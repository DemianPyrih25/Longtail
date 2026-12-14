"""Backend service + HTTP API with a fake chain, a fake pricer and a fake resolver (no network)."""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from solders.pubkey import Pubkey

from lifeline import codes as C
from lifeline.api.adapters import ReserveReader, Resolver
from lifeline.api.app import create_app
from lifeline.api.db import DB
from lifeline.api.pricing_adapter import Priced, normalize
from lifeline.api.service import HOUSE_BUYER, Service, house_policy_key
from lifeline.chain.fake import fake_from_signers
from lifeline.chain.ix import parse_ed25519_instruction
from lifeline.codec.canonical import canonical_json, terms_commit
from lifeline.codec.keys import Signer, verify
from lifeline.codec.merkle import verify_proof
from lifeline.codec.messages import parse_quote_message, parse_verdict_message, uuid7

T0 = 1_797_000_000
MINT = str(Pubkey.new_unique())
BUYER = str(Pubkey.new_unique())


def fake_price(mint, buyer, cover_usdc, *, now):
    if mint.startswith("1111"):
        return Priced(ok=False, mint=mint, buyer=buyer, cover_usdc=cover_usdc, refusal_code=1001,
                      refusal_text=C.describe(1001), issued_at=now)
    qid = uuid7(now * 1000 + hash(mint + buyer) % 1000).bytes
    terms = {"schema": "lifeline.terms/1", "quote_id": str(uuid.UUID(bytes=qid)), "salt": "ab" * 32, "mint": mint,
             "buyer": buyer, "issued_at": now, "ref_boundary": now // 3600 * 3600, "ref_price": "0.00123",
             "pools": [{"pool": "PooL" + mint[:8], "weight_ppm": 1_000_000, "is_main": True}]}
    return Priced(ok=True, mint=mint, buyer=buyer, cover_usdc=cover_usdc, quote_id=qid, tier="frontier",
                  premium_usdc=cover_usdc * 2 // 100, hazard="0.012600", model_version="1.0.0", issued_at=now,
                  expires_at=now + 90, terms_doc=terms, terms_commit=terms_commit(terms), symbol="TEST")


@dataclass
class V:
    verdict: int
    code: int
    rule_version: str
    decided_at: int
    evidence_commit: bytes
    evidence: dict


class FakeResolver(Resolver):
    def __init__(self):
        super().__init__(collect=lambda *a, **k: None, resolve=lambda b: None)
        self.script: dict[str, list[tuple[int, int]]] = {}   # mint -> queue of (verdict, code)
        self.calls: list[dict] = []

    def decide(self, policy_dict, cg, rpc, *, attempt, as_of, reserve_samples):
        self.calls.append({"policy": policy_dict, "attempt": attempt, "as_of": as_of, "samples": reserve_samples})
        q = self.script.get(policy_dict["mint"], [])
        verdict, code = q.pop(0) if q else ((2, 0) if as_of > policy_dict["end_ts"] else (4, 402))
        ev = {"policy": policy_dict["policy"], "verdict": verdict, "attempt": attempt}
        return V(verdict, code, "1.0.0", as_of, hashlib.sha256(canonical_json(ev)).digest(), ev)


class FakeReserves(ReserveReader):
    def __init__(self):
        super().__init__(fn=lambda rpc, addrs, mint: {a: {"quote_raw": 10**9, "quote_mint": "So1", "ts": self.now}
                                                       for a in addrs})
        self.now = 0

    def read(self, pools, rpc, now):
        self.now = now
        return super().read(pools, rpc, now)


@pytest.fixture
def env():
    from types import SimpleNamespace
    e = SimpleNamespace(now=T0)
    pricing, settler = Signer.generate(), Signer.generate()
    chain = fake_from_signers(pricing, settler)
    chain.now = lambda: e.now
    resolver = FakeResolver()
    cands = [str(Pubkey.new_unique()) for _ in range(3)] + ["11111111111111111111111111111112"]
    svc = Service(DB(":memory:"), chain, fake_price, pricing, settler, resolver=resolver, reserves=FakeReserves(),
                  house_candidates=lambda now: cands)
    e.svc, e.chain, e.resolver, e.pricing, e.settler = svc, chain, resolver, pricing, settler
    return e


def _buy(e, mint=MINT, cover=50_000_000):
    q = e.svc.create_quote(mint, BUYER, cover, now=e.now)
    assert q["ok"], q
    qid = uuid.UUID(q["quote_id"]).bytes
    sig = e.chain.simulate_wallet_submit(qid, at=e.now)
    return q, e.svc.confirm_policy(q["quote_id"], sig, now=e.now)


def test_quote_is_signed_and_tx_carries_ed25519(env):
    q = env.svc.create_quote(MINT, BUYER, 50_000_000, now=T0)
    assert q["ok"] and q["transaction"] and q["policy_pda"]
    m = bytes.fromhex(q["signed"]["message_hex"])
    assert len(m) == 266 and verify(env.pricing.public, m, bytes.fromhex(q["signed"]["signature_hex"]))
    pm = parse_quote_message(m)
    assert pm["buyer"] == BUYER and pm["token_mint"] == MINT and pm["cover_usdc"] == 50_000_000
    assert pm["premium_usdc"] == 1_000_000 and pm["expires_at"] == T0 + 90 and pm["program_id"] == str(env.chain.pid)
    from solders.transaction import Transaction
    import base64
    tx = Transaction.from_bytes(base64.b64decode(q["transaction"]))
    keys = tx.message.account_keys
    progs = [str(keys[ix.program_id_index]) for ix in tx.message.instructions]
    i = progs.index("Ed25519SigVerify111111111111111111111111111")
    assert progs[i + 1] == str(env.chain.pid)           # Ed25519 ix immediately before buy_policy
    ed_ix = tx.message.instructions[i]
    pk, sig, msg = parse_ed25519_instruction(bytes(ed_ix.data))
    assert pk == env.pricing.public and msg == m
    assert str(keys[0]) == BUYER  # buyer pays fees and signs


def test_refusal_is_recorded_in_book(env):
    r = env.svc.create_quote("11111111111111111111111111111112", BUYER, 50_000_000, now=T0)
    assert not r["ok"] and r["refusal"]["code"] == 1001 and r["refusal"]["name"] == "Q_TOO_YOUNG"
    rows = env.svc.book()["rows"]
    assert rows[0]["quote_status"] == "refused" and rows[0]["refusal_name"] == "Q_TOO_YOUNG"


def test_bad_inputs(env):
    from lifeline.api.service import ApiFailure
    with pytest.raises(ApiFailure):
        env.svc.create_quote("not-a-key", BUYER, 1, now=T0)
    with pytest.raises(ApiFailure):
        env.svc.create_quote(MINT, BUYER, 0, now=T0)


def test_confirm_requires_onchain_policy(env):
    from lifeline.api.service import ApiFailure
    q = env.svc.create_quote(MINT, BUYER, 50_000_000, now=T0)
    with pytest.raises(ApiFailure) as e:
        env.svc.confirm_policy(q["quote_id"], "fakesig", now=T0)
    assert e.value.status == 409
    _, pv = _buy(env)
    assert pv["policy"]["status"] == "active" and pv["terms"] is None  # terms hidden while active


def test_expired_quote_rejected_by_program_rules(env):
    q = env.svc.create_quote(MINT, BUYER, 50_000_000, now=T0)
    with pytest.raises(RuntimeError, match="QuoteExpired"):
        env.chain.simulate_wallet_submit(uuid.UUID(q["quote_id"]).bytes, at=T0 + 91)


def test_payout_in_window_is_signed_and_posted(env):
    q, pv = _buy(env)
    env.resolver.script[MINT] = [(4, 402), (1, 0)]
    env.now = T0 + 1800
    assert env.svc.settle_once(now=env.now) == []          # in-window DELAY: keep watching, nothing posted
    env.now = T0 + 3600
    out = env.svc.settle_once(now=env.now)
    assert out and out[0]["posted"] and out[0]["verdict"] == "PAYOUT"
    pv = env.svc.policy_view(q["quote_id"])
    assert pv["policy"]["status"] == "payout" and pv["terms"]["matches_commit"]
    v = pv["verdicts"][-1]
    vm = bytes.fromhex(v["message_hex"])
    assert len(vm) == 162 and verify(env.settler.public, vm, bytes.fromhex(v["signature_hex"]))
    assert parse_verdict_message(vm)["policy"] == pv["policy"]["policy_pda"]


def test_manipulation_refusal_waits_for_window_end(env):
    q, _ = _buy(env)
    env.resolver.script[MINT] = [(3, 201), (3, 201)]
    env.now = T0 + 1800
    assert env.svc.settle_once(now=env.now) == []          # 201 inside the window is not final
    env.now = T0 + 86_400 + 15 * 60
    out = env.svc.settle_once(now=env.now)
    assert out[0]["verdict"] == "REFUSE" and out[0]["posted"]
    assert env.svc.policy_view(q["quote_id"])["policy"]["verdict_code"] == 201


def test_no_event_after_end_and_delay_retries(env):
    q, _ = _buy(env)
    env.resolver.script[MINT] = [(4, 401), (4, 401)]
    end = T0 + 86_400 + 15 * 60
    for i in range(2):
        env.now = end + i * 1800
        out = env.svc.settle_once(now=env.now)
        assert out[0]["verdict"] == "DELAY"
    env.now = end + 2 * 1800
    out = env.svc.settle_once(now=env.now)
    assert out[0]["verdict"] == "NO_EVENT" and out[0]["posted"]
    assert [c["attempt"] for c in env.resolver.calls[-3:]] == [1, 2, 3]
    assert env.svc.policy_view(q["quote_id"])["policy"]["status"] == "no_event"


def test_settle_tx_failure_retries_same_signed_verdict(env):
    q, _ = _buy(env)
    env.resolver.script[MINT] = [(1, 0)]
    env.chain.fail_next = "rpc down"
    env.now = T0 + 1800
    out = env.svc.settle_once(now=env.now)
    assert out[0]["posted"] is False
    n_calls = len(env.resolver.calls)
    env.now += 301
    out = env.svc.settle_once(now=env.now)
    assert out[0]["posted"] is True and len(env.resolver.calls) == n_calls   # not re-decided
    assert len(env.svc.policy_view(q["quote_id"])["verdicts"]) == 1


def test_expire_when_settler_never_decides(env):
    env.svc.resolver = Resolver(collect=None, resolve=None)
    env.svc.resolver._collect = None
    q, _ = _buy(env)
    env.now = T0 + 86_400 + 21_600 + 1
    out = env.svc.settle_once(now=env.now)
    assert out[0]["expired"]
    assert env.svc.policy_view(q["quote_id"])["policy"]["status"] == "expired"


def test_house_book_shadow_quotes_and_offchain_settlement(env):
    out = env.svc.house_book_once(now=T0)
    assert len(out) == 4 and sum(o["ok"] for o in out) == 3
    rows = env.svc.book(house=True)["rows"]
    assert all(r["house"] for r in rows) and rows[0]["buyer"] == HOUSE_BUYER
    assert env.svc.house_book_once(now=T0 + 3600) == []    # same mints within 6h are skipped
    env.now = T0 + 86_400 + 15 * 60
    res = env.svc.settle_once(now=env.now)
    assert len(res) == 3 and all(r.get("house") and r["verdict"] == "NO_EVENT" for r in res)
    assert not [s for s in env.chain.sent if s[0] == "settle"]   # never posted onchain
    st = env.svc.stats()
    assert st["house"]["settled"] == 3 and st["house"]["expected_events"] == "0.0378"
    assert st["house"]["observed_payouts"] == 0 and st["live"]["settled"] == 0
    first = env.resolver.calls[0]["policy"]
    assert first["policy"] == str(house_policy_key(first["quote_id"]))


def test_stats_predicted_vs_realized(env):
    _buy(env, mint=str(Pubkey.new_unique()))
    m2 = str(Pubkey.new_unique())
    _buy(env, mint=m2)
    env.resolver.script[m2] = [(1, 0)]
    env.now = T0 + 86_400 + 15 * 60
    env.svc.settle_once(now=env.now)
    s = env.svc.stats()["live"]
    assert s["settled"] == 2 and s["observed_payouts"] == 1 and s["expected_events"] == "0.0252"
    assert s["premium_usdc"] == 2_000_000 and s["payouts_usdc"] == 50_000_000
    assert s["underwriter_pnl_usdc"] == -48_000_000
    b = [x for x in s["calibration"] if x["n"]]
    assert b == [{"lo": "0.01", "hi": "0.02", "n": 2, "events": 1, "predicted_mean": "0.0126", "observed_rate": "0.5"}]


def test_book_commits_and_inclusion_proofs(env):
    q, _ = _buy(env)
    env.svc.create_quote("11111111111111111111111111111112", BUYER, 5_000_000, now=T0)
    done = env.svc.commit_book_once(now=T0 + 600)
    assert [d["seq"] for d in done] == [0, 1]            # quotes (2 records), policies (1)
    assert env.chain.commits[0]["count"] == 2 and env.chain.commits[0]["kind"] == 1
    for rid in (f"q:{q['quote_id']}", f"p:{q['quote_id']}"):
        pr = env.svc.proof(rid)
        assert pr["committed"] and pr["verified_locally"] and pr["commit_status"] == "onchain"
        onchain_root = bytes.fromhex(env.chain.commits[pr["seq"]]["root"])
        leaf = hashlib.sha256(b"\x00" + pr["record_canonical"].encode()).digest()
        assert leaf.hex() == pr["leaf"]
        assert verify_proof(leaf, pr["leaf_index"], [bytes.fromhex(x) for x in pr["proof"]], onchain_root)
    assert env.svc.commit_book_once(now=T0 + 1200) == []   # nothing new


def test_book_commit_retry_keeps_seq_and_root(env):
    env.svc.create_quote(MINT, BUYER, 5_000_000, now=T0)
    env.chain.fail_next = "no SOL"
    assert env.svc.commit_book_once(now=T0) == []
    cm = env.svc.commits()[0]
    assert cm["status"] == "pending" and "no SOL" in cm["last_error"]
    env.svc.create_quote(str(Pubkey.new_unique()), BUYER, 5_000_000, now=T0 + 5)
    done = env.svc.commit_book_once(now=T0 + 600)
    assert [d["seq"] for d in done] == [0, 1]
    assert env.chain.commits[0]["root"] == cm["root_hex"] and env.chain.commits[0]["count"] == 1


def test_reserve_sampler(env):
    _buy(env)
    env.now = T0 + 60
    assert env.svc.sample_reserves_once(now=env.now) == 1
    assert env.svc.sample_reserves_once(now=env.now + 60) == 0     # too soon (5 min cadence)
    assert env.svc.sample_reserves_once(now=env.now + 300) == 1
    env.resolver.script[MINT] = [(1, 0)]
    env.svc.settle_once(now=T0 + 1800)
    assert len(env.resolver.calls[-1]["samples"]) == 2


def test_faucet_rate_limit(env):
    from lifeline.api.service import ApiFailure
    w = str(Pubkey.new_unique())
    assert env.svc.faucet(w, now=T0)["amount_usdc"] == 1_000_000_000
    with pytest.raises(ApiFailure) as e:
        env.svc.faucet(w, now=T0 + 60)
    assert e.value.status == 429
    assert env.svc.faucet(w, now=T0 + 86_401)["tx"]


def test_http_routes(env):
    app = create_app(env.svc, loops=False)
    with TestClient(app) as c:
        r = c.post("/v1/quotes", json={"mint": MINT, "buyer": BUYER, "cover_usdc": 50_000_000})
        assert r.status_code == 200 and r.json()["ok"]
        qid = r.json()["quote_id"]
        assert c.post("/v1/quotes", json={"mint": "x", "buyer": BUYER, "cover_usdc": 5}).status_code == 400
        assert c.post("/v1/policies/confirm", json={"quote_id": qid, "signature": "nope"}).status_code == 409
        sig = env.chain.simulate_wallet_submit(uuid.UUID(qid).bytes, at=int(__import__("time").time()))
        r = c.post("/v1/policies/confirm", json={"quote_id": qid, "signature": sig})
        assert r.status_code == 200 and r.json()["policy"]["status"] == "active"
        assert c.get(f"/v1/policies/{qid}").json()["policy"]["policy_pda"]
        assert c.get("/v1/policies/nope").status_code == 404
        assert c.get("/v1/book").json()["total"] == 1
        assert c.get("/v1/book/stats").json()["policies"] == 1
        assert c.get("/v1/vaults").json()["vaults"][0]["name"] == "core"
        assert c.get(f"/v1/book/proof/q:{qid}").json()["committed"] is False
        assert c.get("/v1/book/proof/q:none").status_code == 404
        assert c.post("/v1/faucet", json={"wallet": BUYER}).status_code == 200
        assert c.post("/v1/faucet", json={"wallet": BUYER}).status_code == 429
        h = c.get("/v1/health").json()
        assert h["cluster"] == "fake" and h["resolver"] is True
        page = c.get("/")
        assert page.status_code == 200 and "Data by" in page.text and "CoinGecko API" in page.text
        assert c.get("/book").status_code == 200


def test_normalize_model_outputs():
    @dataclass
    class Refusal:
        code: str
        reason: str
    p = normalize(Refusal("Q_TOO_QUIET", "quiet"), MINT, BUYER, 5, T0)
    assert not p.ok and p.refusal_code == 1002 and p.refusal_text == "quiet"
    terms = {"mint": MINT, "salt": "00" * 32}

    @dataclass
    class Quote:
        quote_id: str
        premium_usdc: int
        hazard: float
        tier: str
        terms_doc: dict
    qid = str(uuid7())
    p = normalize(Quote(qid, 123, 0.0126, "Frontier", dict(terms)), MINT, BUYER, 5_000_000, T0)
    assert p.ok and p.premium_usdc == 123 and p.hazard == "0.0126" and p.tier == "frontier"
    assert p.expires_at == T0 + 90 and p.terms_doc["quote_id"] == qid and p.terms_commit == terms_commit(p.terms_doc)
    assert json.dumps(p.terms_doc)


def test_verify_cli_can_read_decided_policy(env):
    verify = pytest.importorskip("lifeline.resolver.verify")
    q, _ = _buy(env)
    env.svc.sample_reserves_once(now=T0 + 60)
    env.resolver.script[MINT] = [(1, 0)]
    env.svc.settle_once(now=T0 + 1800)
    app = create_app(env.svc, loops=False)
    with TestClient(app) as c:
        def get(url):
            r = c.get(url.replace("http://t", ""))
            return r.json() if r.status_code == 200 else None
        api = verify.fetch_api(q["quote_id"], "http://t", get=get)
        assert api["terms"]["mint"] == MINT and api["reserve_samples"] and api["reserve_samples"][0]["pool"]
        pv, published = verify.policy_view(q["quote_id"], api, None)
        assert pv.policy == q["policy_pda"] and published["verdict"] == "PAYOUT"
        assert published["terms_commit"] == q["quote"]["terms_commit"]
        assert c.get(f"/v1/policies/{q['quote_id']}/terms").status_code == 200
        q2 = env.svc.create_quote(str(Pubkey.new_unique()), BUYER, 5_000_000, now=T0)
        assert c.get(f"/v1/policies/{q2['quote_id']}/terms").status_code == 404   # hidden while not decided
