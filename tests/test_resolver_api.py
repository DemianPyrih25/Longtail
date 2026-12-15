"""Public resolver API (/v1/resolver/*): rules, verdict list, one policy, server-side verify, rate limit, CORS, ETag.

The REFUSE 201 policy below runs the real path end to end, in process: a REPLAY quote signed by the pricing key,
bought on the fake chain, settled by the real resolver (collect_bundle + resolve on a synthetic market served in
CoinGecko response shapes), the verdict signed by the settler and posted. The verify endpoint then re-runs
`lifeline verify` against it, reading the Policy account through a fake RPC that serves real account bytes.
"""
from __future__ import annotations

import base64
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from solders.pubkey import Pubkey

from lifeline import codes as C
from lifeline.api import replay as RP
from lifeline.api.adapters import Resolver
from lifeline.api.db import DB
from lifeline.api.resolver_api import CHECK_RULES, RateLimiter, register_resolver_api
from lifeline.api.service import Service
from lifeline.chain.accounts import encode
from lifeline.chain.fake import fake_from_signers
from lifeline.codec.keys import Signer
from lifeline.codec.messages import pack_version
from lifeline.resolver import rules as R
from lifeline.resolver import testing as RT
from lifeline.resolver.checks import CODE_NAMES
from lifeline.resolver.collect import collect_bundle
from lifeline.resolver.engine import resolve
from lifeline.resolver.types import PolicyView

from tests.test_api_service import BUYER, T0, env, fake_price  # noqa: F401  (fixture)

H = 3600
NOW = RT.END + 3 * 86_400          # the replay is decided well after its historical window
WHALE = "Whale" + "w" * 39


class FakeDevnetRpc:
    """getAccountInfo over the fake chain's Policy dicts, encoded with the real account layout."""

    def __init__(self, chain):
        self.chain = chain
        self.reads: list[str] = []

    def get_account_info(self, address: str, **_kw):
        self.reads.append(address)
        p = self.chain.policies.get(address)
        if not p:
            return None
        vals = {k: p[k] for k in ("buyer", "token_mint", "vault", "cover", "premium", "start_ts", "end_ts",
                                  "terms_commit", "flags", "status", "verdict_code", "evidence_commit", "decided_at")}
        vals.update(quote_id=p["quote_id"], model_version=pack_version("1.1.0"), bump=255,
                    rule_version=pack_version("1.0.0") if p["status"] else 0,
                    premium_net=p["premium"] - p["premium"] // 10)
        return {"data": [base64.b64encode(encode("Policy", vals)).decode(), "base64"]}


@pytest.fixture(autouse=True)
def _no_public_url(monkeypatch):
    for k in ("LIFELINE_PUBLIC_URL", "LIFELINE_TRUST_PROXY"):
        monkeypatch.delenv(k, raising=False)


def _limiter(per_s: float = 1000.0, burst: float = 1000.0, v_per_s: float = 1000.0, v_burst: float = 1000.0):
    return RateLimiter({"read": (per_s, burst), "verify": (v_per_s, v_burst)})


def _client(svc, **kw) -> TestClient:
    app = FastAPI()
    register_resolver_api(app, lambda: svc, **kw)
    return TestClient(app)


@pytest.fixture
def world(monkeypatch):
    """A real REFUSE 201 REPLAY policy: one wallet sells far more than half of the crash-window quantity."""
    from types import SimpleNamespace
    mint = str(Pubkey.from_bytes(b"\x07" * 32))
    monkeypatch.setattr(RT, "MINT", mint)
    tr = RT.organic_sells(RT.POOL_A, RT.T0 + 7 * H, RT.T0 + 10 * H - 60, price="0.1")
    tr += [RT.trade(RT.POOL_A, RT.T0 + 9 * H, WHALE, "sell", 50_000, "0.11")]
    src = RT.make_bundle({RT.POOL_A: RT.crash_from(RT.flat("1"), 10, "0.1")}, trades=tr, replay=True, creators=(),
                         buyer="11111111111111111111111111111111")
    pv = PolicyView(policy=f"replay:{mint}:{RT.START}", buyer="11111111111111111111111111111111", mint=mint,
                    start_ts=RT.START, end_ts=RT.END, terms=src.policy.terms, flags=1)
    monkeypatch.setattr(RP, "replay_policy", lambda *a, **k: pv)
    monkeypatch.setattr(RP, "price_replay", lambda *a, **k: {
        "model_version": "1.1.0", "cell": "age 7-14d x vol 2", "hazard_mean": 0.0136, "hazard_upper": 0.02,
        "age_days": 9.1, "activity_usd_24h": 50_000.0, "premium_raw": 2_340_000, "fee_raw": 234_000,
        "gross_rate": 0.0234, "model_refusal": None})

    def collect(view, cg, rpc, **kw):
        kw.pop("now", None)
        return collect_bundle(view, cg, rpc, funding_scanner=RT.fake_scanner(), **kw)

    pricing, settler = Signer.generate(), Signer.generate()
    chain = fake_from_signers(pricing, settler)
    chain.now = lambda: NOW
    svc = Service(DB(":memory:"), chain, fake_price, pricing, settler, resolver=Resolver(collect, resolve),
                  cg_factory=lambda: RT.FakeCG(src), rpc_factory=lambda: object())
    q = RP.create_replay_quote(svc, mint, RT.START, BUYER, 100_000_000, now=NOW)
    sig = chain.simulate_wallet_submit(uuid.UUID(q["quote_id"]).bytes, at=NOW)
    svc.confirm_policy(q["quote_id"], sig, now=NOW)
    out = svc.settle_once(now=NOW)
    assert any(o.get("posted") for o in out), out
    rpc = FakeDevnetRpc(chain)
    calls = []

    def deps(_s):
        calls.append(1)
        return {"cg": RT.FakeCG(src), "rpc_mainnet": object(), "rpc_devnet": rpc,
                "collect_kw": {"funding_scanner": RT.fake_scanner()}}
    return SimpleNamespace(svc=svc, chain=chain, q=q, pda=q["policy_pda"], src=src, rpc=rpc, deps=deps,
                           verify_calls=calls, mint=mint)


# ------------------------------------------------------------------------------------------------ rules
def test_rules_equal_the_resolver_constants(env):  # noqa: F811
    c = _client(env.svc, limiter=_limiter())
    r = c.get("/v1/resolver/rules")
    assert r.status_code == 200
    d = r.json()
    assert d["rule_version"] == R.RULE_VERSION == "1.0.0"
    assert d["program_id"] == str(env.svc.pid) and d["settler_pubkey"] == env.settler.pubkey_b58
    assert d["cluster"] == "fake"
    trig = {t["kind"]: t for t in d["triggers"]}
    assert trig["price"]["threshold_ppm"] == R.PRICE_TRIGGER_RATIO_PPM == 200_000
    assert trig["liquidity"]["threshold_ppm"] == R.LIQ_TRIGGER_DRAIN_PPM == 900_000
    assert trig["liquidity"]["confirm_span_s"] == R.LIQ_CONFIRM_SPAN_S
    checks = d["manipulation_checks"]
    assert [x["code"] for x in checks] == sorted(CODE_NAMES) == [201, 202, 203, 204, 205]
    for x in checks:
        assert x["name"] == CODE_NAMES[x["code"]] == C.code(x["code"]).name
        assert x["text"] == C.code(x["code"]).text
        assert x["precedence"] == R.REFUSE_PRECEDENCE.index(x["code"]) + 1
    by = {x["code"]: x for x in checks}
    assert by[201]["thresholds"] == {"share_ppm_gt": R.DS_SHARE_PPM, "min_sells": R.DS_MIN_SELLS}
    assert by[202]["thresholds"]["linked_share_ppm_gte"] == R.SD_OWN_MIN_PPM
    assert by[202]["thresholds"]["min_lamports"] == R.FUND_MIN_LAMPORTS and "v2" in by[202]["funding_scan"]
    assert by[203]["thresholds"]["healthy_weight_ppm_gte"] == R.DIV_MIN_WEIGHT_PPM
    assert by[204]["thresholds"]["revert_ratio_ppm_gte"] == R.SR_REVERT_RATIO_PPM
    assert by[205]["thresholds"]["flagged_share_ppm_gte"] == R.AO_FLAGGED_SHARE_PPM
    assert set(CHECK_RULES) == set(CODE_NAMES)
    assert d["refuse_precedence"] == list(R.REFUSE_PRECEDENCE)
    assert d["constants"] == R.rules_table()
    codes = {x["num"]: x for x in d["settlement_codes"]}
    assert set(codes) == {c_.num for c_ in C.BY_NUM.values() if c_.kind in ("refuse", "delay")}
    assert codes[201]["text"] == C.code(201).text and codes[402]["name"] == "D_TRIGGER_PENDING"
    assert [v["name"] for v in d["verdicts"]] == ["PAYOUT", "NO_EVENT", "REFUSE", "DELAY"]
    assert d["signed_verdict"]["length"] == 162 and d["signed_verdict"]["layout"][-1]["offset"] == 130
    assert d["verify"]["command"].startswith("uv run lifeline verify <policy> --api http://testserver")
    # CORS + caching
    assert r.headers["access-control-allow-origin"] == "*"
    assert "max-age=3600" in r.headers["cache-control"] and r.headers["etag"]
    assert c.get("/v1/resolver/rules", headers={"if-none-match": r.headers["etag"]}).status_code == 304


def test_public_base_url_from_env(env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("LIFELINE_PUBLIC_URL", "https://example.invalid/")
    d = _client(env.svc, limiter=_limiter()).get("/v1/resolver/rules").json()
    assert d["verify"]["endpoint"] == "https://example.invalid/v1/resolver/policies/{id}/verify"


def test_preflight_allows_get(env):  # noqa: F811
    r = _client(env.svc, limiter=_limiter()).options("/v1/resolver/verdicts")
    assert r.status_code == 204 and "GET" in r.headers["access-control-allow-methods"]


# ------------------------------------------------------------------------------------------------ one policy
def test_refuse_201_replay_names_the_wallet(world):
    c = _client(world.svc, limiter=_limiter(), verify_deps=world.deps)
    r = c.get(f"/v1/resolver/policies/{world.pda}")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["label"] == "REPLAY" and d["replay"] is True and "REPLAY" in d["replay_note"]
    assert d["status"] == "refused" and d["settled"] is True
    assert (d["verdict"], d["code"], d["code_name"]) == ("REFUSE", 201, "R_DOMINANT_SELLER")
    assert d["code_text"] == C.code(201).text
    # the signed message is the one the program checked: fields parsed, settler signature valid
    sv = d["signed_verdict"]
    assert sv["signature_valid"] is True and sv["fields_match_record"] is True and sv["posted_onchain"] is True
    f = sv["fields"]
    assert f["policy"] == world.pda and f["verdict"] == "REFUSE" and f["code"] == 201
    assert f["evidence_commit"] == d["evidence_commit"] and f["rule_version"] == "1.0.0"
    assert f["program_id"] == str(world.svc.pid) and sv["settler_pubkey"] == world.svc.settler.pubkey_b58
    onchain = world.chain.policies[world.pda]
    assert onchain["evidence_commit"] == d["evidence_commit"] and onchain["verdict_code"] == 201
    # evidence: commit recomputed from the published document, the wallet named
    ev = d["evidence"]
    assert ev["commit_matches"] is True and ev["url"].endswith(f"/v1/policies/{world.pda}/evidence")
    named = {w["wallet"]: w for w in d["named_wallets"]}
    assert WHALE in named and named[WHALE]["check"] == 201 and named[WHALE]["share_ppm"] > 500_000
    c201 = next(x for x in ev["checks"] if x["code"] == 201)
    assert c201["fired"] and WHALE in c201["wallets"] and c201["metrics"]["share_ppm"] > R.DS_SHARE_PPM
    assert d["data_attribution"]["text"].startswith("Data by CoinGecko API")
    assert d["chain"]["settle_tx_url"] and d["chain"]["policy_account_url"].endswith(f"{world.pda}?cluster=devnet")
    assert d["verify"]["command"] == f"uv run lifeline verify {world.pda} --api http://testserver"
    assert d["terms_revealed"] and d["terms_match_commit"] is True
    assert "public" in r.headers["cache-control"] and r.headers["access-control-allow-origin"] == "*"
    # same id by quote id; ETag revalidation
    assert c.get(f"/v1/resolver/policies/{world.q['quote_id']}").json()["policy"] == world.pda
    assert c.get(f"/v1/resolver/policies/{world.pda}", headers={"if-none-match": r.headers["etag"]}).status_code == 304


def test_unknown_policy_is_404_json(env):  # noqa: F811
    r = _client(env.svc, limiter=_limiter()).get("/v1/resolver/policies/nope")
    assert r.status_code == 404 and r.json() == {"error": "unknown policy or quote"}
    assert r.headers["access-control-allow-origin"] == "*"


def test_active_policy_has_no_verdict_and_verify_is_409(env):  # noqa: F811
    from tests.test_api_service import _buy
    q, pv = _buy(env)
    pda = pv["policy"]["policy_pda"]
    c = _client(env.svc, limiter=_limiter(), verify_deps=lambda s: pytest.fail("verify must not run"))
    d = c.get(f"/v1/resolver/policies/{pda}").json()
    assert d["status"] == "active" and d["settled"] is False and d["verdict"] is None and d["evidence"] is None
    assert "not settled yet" in d["pending"] and d["terms_revealed"] is False
    assert "data_attribution" not in d          # no market-derived figures in an unsettled answer
    r = c.get(f"/v1/resolver/policies/{pda}/verify")
    assert r.status_code == 409 and r.json()["error"].startswith("not settled yet") and r.json()["exit_code"] == 3


# ------------------------------------------------------------------------------------------------ verify
def test_verify_matches_and_is_cached(world):
    c = _client(world.svc, limiter=_limiter(), verify_deps=world.deps)
    r = c.get(f"/v1/resolver/policies/{world.pda}/verify")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["result"] == "MATCH" and d["anchored"] is True and d["exit_code"] == 0 and d["label"] == "MATCH"
    res = {x["name"]: x["result"] for x in d["checks"]}
    assert res == {"onchain_account": "MATCH", "terms_commit": "MATCH", "published_evidence": "MATCH",
                   "verdict": "MATCH", "code": "MATCH", "evidence_commit": "MATCH"}
    assert d["recomputed"]["verdict"] == "REFUSE" and d["recomputed"]["code"] == 201
    assert d["recomputed"]["evidence_commit"] == d["published"]["evidence_commit"]
    assert d["published"]["source"] == "onchain" and d["evidence_diff"] == [] and d["cached"] is False
    assert d["data_attribution"]["text"].startswith("Data by CoinGecko API")
    assert world.rpc.reads == [world.pda]
    r2 = c.get(f"/v1/resolver/policies/{world.pda}/verify")
    assert r2.json()["cached"] is True and len(world.verify_calls) == 1


def test_verify_reports_mismatch_when_onchain_commit_differs(world):
    world.chain.policies[world.pda]["evidence_commit"] = "ab" * 32
    d = _client(world.svc, limiter=_limiter(), verify_deps=world.deps).get(
        f"/v1/resolver/policies/{world.pda}/verify").json()
    assert d["result"] == "MISMATCH" and d["exit_code"] == 1
    bad = {x["name"] for x in d["checks"] if x["result"] == "MISMATCH"}
    assert {"evidence_commit", "published_evidence"} <= bad


def test_verify_without_chain_is_labelled_unanchored(world):
    def deps(s):
        return dict(world.deps(s), rpc_devnet=None)
    d = _client(world.svc, limiter=_limiter(), verify_deps=deps).get(
        f"/v1/resolver/policies/{world.pda}/verify").json()
    assert d["result"] == "MATCH" and d["anchored"] is False and d["label"].startswith("MATCH (UNANCHORED")


# ------------------------------------------------------------------------------------------------ verdict list
def _settle_many(env, n):  # noqa: F811
    from tests.test_api_service import _buy
    pdas = []
    for i in range(n):
        mint = str(Pubkey.new_unique())
        env.resolver.script[mint] = [(3, 201)] if i % 2 else [(1, 0)]
        env.now = T0 + i * 60
        _, pv = _buy(env, mint=mint)
        pdas.append(pv["policy"]["policy_pda"])
    env.now = T0 + 3 * 86_400
    env.svc.settle_once(now=env.now)
    return pdas


def test_verdict_list_paginates_and_filters(env):  # noqa: F811
    pdas = _settle_many(env, 5)
    env.svc.house_book_once(now=env.now)          # HOUSE quotes stay out of the default list
    c = _client(env.svc, limiter=_limiter())
    seen, cur, pages = [], None, 0
    while True:
        url = "/v1/resolver/verdicts?limit=2" + (f"&cursor={cur}" if cur else "")
        d = c.get(url).json()
        pages += 1
        seen += [x["policy"] for x in d["items"]]
        assert d["count"] == len(d["items"]) <= 2
        cur = d["next_cursor"]
        if not cur:
            break
        assert d["next"].endswith(f"cursor={cur}")
    assert pages == 3 and sorted(seen) == sorted(pdas) and len(set(seen)) == 5
    assert all(x["label"] == "LIVE" for x in c.get("/v1/resolver/verdicts").json()["items"])
    ref = c.get("/v1/resolver/verdicts?code=201").json()["items"]
    assert len(ref) == 2 and all(x["code"] == 201 and x["code_name"] == "R_DOMINANT_SELLER" for x in ref)
    assert {x["status"] for x in c.get("/v1/resolver/verdicts?status=payout").json()["items"]} == {"payout"}
    assert len(c.get("/v1/resolver/verdicts?verdict=PAYOUT").json()["items"]) == 3
    assert c.get("/v1/resolver/verdicts?kind=replay").json()["items"] == []
    x = c.get("/v1/resolver/verdicts?limit=1").json()["items"][0]
    assert x["links"]["self"] == f"http://testserver/v1/resolver/policies/{x['policy']}"
    assert x["settle_tx_url"]
    for bad in ("limit=0", "limit=abc", "status=nope", "verdict=DELAY", "cursor=%%%", "kind=x"):
        r = c.get(f"/v1/resolver/verdicts?{bad}")
        assert r.status_code == 400 and set(r.json()) == {"error"}, bad


def test_active_and_unposted_policies_are_not_listed(env):  # noqa: F811
    from tests.test_api_service import _buy
    _buy(env)
    assert _client(env.svc, limiter=_limiter()).get("/v1/resolver/verdicts").json()["items"] == []


def test_replay_kind_filter(world):
    c = _client(world.svc, limiter=_limiter())
    items = c.get("/v1/resolver/verdicts?kind=replay").json()["items"]
    assert [x["policy"] for x in items] == [world.pda] and items[0]["replay"] and items[0]["label"] == "REPLAY"
    assert c.get("/v1/resolver/verdicts?kind=live").json()["items"] == []


# ------------------------------------------------------------------------------------------------ rate limit
def test_rate_limit_429_with_retry_after(env):  # noqa: F811
    t = [1000.0]
    lim = RateLimiter({"read": (1.0, 3), "verify": (1 / 3600, 1)}, clock=lambda: t[0])
    c = _client(env.svc, limiter=lim)
    assert [c.get("/v1/resolver/rules").status_code for _ in range(3)] == [200, 200, 200]
    r = c.get("/v1/resolver/rules")
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
    assert r.json()["retry_after_s"] >= 1 and "rate limit" in r.json()["error"]
    assert r.headers["access-control-allow-origin"] == "*"
    t[0] += 1.0                                   # one token back after one second
    assert c.get("/v1/resolver/rules").status_code == 200
    assert c.get("/v1/resolver/rules").status_code == 429


def test_verify_has_its_own_tighter_bucket(world):
    t = [0.0]
    lim = RateLimiter({"read": (100.0, 100), "verify": (1 / 3600, 1)}, clock=lambda: t[0])
    c = _client(world.svc, limiter=lim, verify_deps=world.deps)
    assert c.get(f"/v1/resolver/policies/{world.pda}/verify").status_code == 200
    r = c.get(f"/v1/resolver/policies/{world.pda}/verify")
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 3000
    assert c.get(f"/v1/resolver/policies/{world.pda}").status_code == 200     # reads still served


def test_openapi_has_the_tag(env):  # noqa: F811
    app = FastAPI()
    register_resolver_api(app, lambda: env.svc, limiter=_limiter())
    spec = TestClient(app).get("/openapi.json").json()
    assert any(t["name"] == "Public resolver API" and "CoinGecko" in t["description"] for t in spec["tags"])
    for p in ("/v1/resolver/rules", "/v1/resolver/verdicts", "/v1/resolver/policies/{ident}",
              "/v1/resolver/policies/{ident}/verify"):
        assert spec["paths"][p]["get"]["tags"] == ["Public resolver API"]
    assert "/api" not in spec["paths"]


# ------------------------------------------------------------------------------------------------ /api page
def test_api_page_lists_real_routes_with_live_examples(world):
    from lifeline.api.app import create_app
    app = create_app(world.svc, loops=False)
    from lifeline.api.resolver_api import route_paths
    assert "/v1/resolver/rules" in route_paths(app.routes) and "/api" in route_paths(app.routes)   # wired in app.py
    c = TestClient(app)
    r = c.get("/api")
    assert r.status_code == 200, r.text[:500]
    h = r.text
    assert "/static/css/page-api.css" in h and "Read every quote, policy and verdict." in h
    assert "http://testserver" in h and "public URL not set" in h
    assert world.pda in h                                    # live example: the settled REFUSE 201 policy
    assert "R_DOMINANT_SELLER" in h and WHALE in h            # named wallet, straight from the evidence
    assert "Data by CoinGecko API" in h and "REPLAY" in h
    assert "/v1/book/proof/{record_id}" in h and "/v1/resolver/verdicts" in h
    assert "/v1/admin/replay-quotes" in h                     # only in the "Not public" note
    assert c.get("/static/css/page-api.css").status_code == 200


def test_trusted_proxy_buckets_per_forwarded_client(env, monkeypatch):  # noqa: F811
    lim = RateLimiter({"read": (1e-6, 1), "verify": (1e-6, 1)}, clock=lambda: 0.0)
    c = _client(env.svc, limiter=lim)
    monkeypatch.setenv("LIFELINE_TRUST_PROXY", "1")
    assert c.get("/v1/resolver/rules", headers={"x-forwarded-for": "198.51.100.1"}).status_code == 200
    assert c.get("/v1/resolver/rules", headers={"x-forwarded-for": "198.51.100.1"}).status_code == 429
    # the proxy appends the address it saw: only the LAST entry counts, so a spoofed first entry changes nothing
    assert c.get("/v1/resolver/rules", headers={"x-forwarded-for": "203.0.113.9, 198.51.100.1"}).status_code == 429
    assert c.get("/v1/resolver/rules", headers={"x-forwarded-for": "198.51.100.1, 198.51.100.2"}).status_code == 200
    monkeypatch.delenv("LIFELINE_TRUST_PROXY")    # untrusted: the header is ignored, the socket peer counts
    assert c.get("/v1/resolver/rules", headers={"x-forwarded-for": "198.51.100.3"}).status_code == 200
    assert c.get("/v1/resolver/rules", headers={"x-forwarded-for": "198.51.100.4"}).status_code == 429


# ------------------------------------------------------------------------------------------------ abuse limits
def test_limiter_memory_is_bounded_when_every_request_is_allowed():
    t = [0.0]
    lim = RateLimiter({"read": (1.0, 5)}, clock=lambda: t[0], max_keys=100)
    for i in range(5_000):                       # every request from a new address: all allowed
        t[0] += 0.001
        assert lim.take("read", f"10.0.{i // 256}.{i % 256}") == 0.0
    assert len(lim._state) <= 100


def test_failed_verify_is_cached_and_not_rerun(world):
    calls = []

    def broken(_s):
        calls.append(1)
        return {"cg": None, "rpc_mainnet": None, "rpc_devnet": None, "collect_kw": {}}
    c = _client(world.svc, limiter=_limiter(), verify_deps=broken)
    r1 = c.get(f"/v1/resolver/policies/{world.pda}/verify")
    assert r1.status_code == 502 and r1.json()["exit_code"] == 2 and "not a mismatch" in r1.json()["error"], r1.text
    r2 = c.get(f"/v1/resolver/policies/{world.pda}/verify")
    assert r2.status_code == r1.status_code and r2.json()["cached"] is True
    assert int(r2.headers["retry-after"]) > 60 and len(calls) == 1


def test_server_wide_verify_budget(world):
    lim = RateLimiter({"read": (1000.0, 1000), "verify": (1000.0, 1000), "verify_all": (1 / 3600, 1)},
                      clock=lambda: 0.0)
    c = _client(world.svc, limiter=lim, verify_deps=world.deps)
    assert c.get(f"/v1/resolver/policies/{world.pda}/verify").status_code == 200
    assert c.get(f"/v1/resolver/policies/{world.pda}/verify").json()["cached"] is True   # hits cost no budget
    world.chain.policies[world.pda]["evidence_commit"] = "ab" * 32
    world.svc.db.execute("UPDATE policies SET evidence_commit=? WHERE policy_pda=?", ["cd" * 32, world.pda])
    r = c.get(f"/v1/resolver/policies/{world.pda}/verify")        # a new cache key: needs the server budget
    assert r.status_code == 429 and "server-wide" in r.json()["error"] and int(r.headers["retry-after"]) > 3000


def test_verify_without_configured_keys_is_503_not_a_crash(world):
    def missing(_s):
        raise SystemExit("COINGECKO_API_KEY is not set")
    r = _client(world.svc, limiter=_limiter(), verify_deps=missing).get(f"/v1/resolver/policies/{world.pda}/verify")
    assert r.status_code == 503 and r.json()["exit_code"] == 2 and "not configured" in r.json()["error"]
    assert "COINGECKO_API_KEY" not in r.text
