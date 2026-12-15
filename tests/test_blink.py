"""P2 Blink "Insure this bag" (lifeline/api/blink.py): Solana Actions shapes, CORS, refusals, the BLINK_ORIGIN quote.

Runs in process: FastAPI TestClient, the in-memory fake chain and either a fake pricer or the real pricing model on
fake CoinGecko data (tests/test_model_pricing.py). No network, no server.
"""
from __future__ import annotations

import base64
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from solders.pubkey import Pubkey
from solders.transaction import Transaction

from lifeline.api import blink as B
from lifeline.api.db import DB
from lifeline.api.pricing_adapter import make_pricer
from lifeline.api.service import Service
from lifeline.chain.fake import fake_from_signers
from lifeline.chain.ix import parse_ed25519_instruction
from lifeline.codec.keys import Signer
from lifeline.codec.messages import FLAG_BLINK_ORIGIN, FLAG_REPLAY, parse_quote_message
from tests.test_api_service import fake_price
from tests.test_model_pricing import MINT as MODEL_MINT, NOW as MODEL_NOW, FakeCG, setup  # noqa: F401 (fixture)

MINT = str(Pubkey.new_unique())
BUYER = str(Pubkey.new_unique())
YOUNG = str(Pubkey.from_bytes(bytes(4) + bytes(range(1, 29))))   # starts "1111": fake_price refuses it with 1001
OTHER_MINT = str(Pubkey.new_unique())
ED25519 = "Ed25519SigVerify111111111111111111111111111"


# ------------------------------------------------------------------ spec shapes (@solana/actions-spec 2.4.x)
def _is_url_or_path(s):
    return isinstance(s, str) and (s.startswith("/") or s.startswith("https://") or s.startswith("http://"))


PARAM_TYPES = {"text", "email", "url", "number", "date", "datetime-local", "textarea", "select", "radio", "checkbox"}


def check_action_get(r: dict) -> None:
    """ActionGetResponse = Omit<Action<"action">, "type"> & {type?: "action"} (actions-spec index.d.ts)."""
    assert r.get("type", "action") == "action"
    for k in ("icon", "title", "description", "label"):
        assert isinstance(r.get(k), str) and r[k], k
    assert r["icon"].startswith(("http://", "https://")), "icon must be an absolute URL"
    assert r["icon"].rsplit(".", 1)[-1] in ("png", "svg", "webp")
    if "disabled" in r:
        assert isinstance(r["disabled"], bool)
    if "error" in r:
        assert isinstance(r["error"], dict) and isinstance(r["error"].get("message"), str)
    if "links" in r:
        acts = r["links"]["actions"]
        assert isinstance(acts, list) and acts
        for a in acts:
            assert a["type"] in ("transaction", "message", "post", "external-link")
            assert _is_url_or_path(a["href"]) and isinstance(a["label"], str) and a["label"]
            for p in a.get("parameters", []):
                assert isinstance(p["name"], str) and p["name"]
                assert p.get("type", "text") in PARAM_TYPES
                assert "{" + p["name"] + "}" in a["href"], "every parameter is templated into the href"
                if "label" in p:
                    assert isinstance(p["label"], str)
                if "required" in p:
                    assert isinstance(p["required"], bool)
                if p.get("type") == "number":
                    for m in ("min", "max"):
                        if m in p:
                            assert isinstance(p[m], (int, float)) and not isinstance(p[m], bool)


def check_action_post(r: dict) -> None:
    """TransactionResponse: {type: "transaction", transaction: base64, message?, links?: {next: NextActionLink}}."""
    assert r["type"] == "transaction" and isinstance(r["transaction"], str)
    base64.b64decode(r["transaction"], validate=True)
    if "message" in r:
        assert isinstance(r["message"], str)
    if "links" in r:
        nxt = r["links"]["next"]
        assert nxt["type"] in ("post", "inline")
        if nxt["type"] == "post":
            assert nxt["href"].startswith("/")          # same-origin callback


def check_completed(r: dict) -> None:
    assert r["type"] == "completed" and "links" not in r
    for k in ("icon", "title", "description", "label"):
        assert isinstance(r.get(k), str) and r[k]


def check_error(r: dict) -> None:
    assert isinstance(r.get("message"), str) and r["message"]


def check_cors(h) -> None:
    assert h["access-control-allow-origin"] == "*"
    assert h["access-control-allow-methods"] == "GET,POST,PUT,OPTIONS"
    allow = {x.strip() for x in h["access-control-allow-headers"].split(",")}
    assert {"Content-Type", "Authorization", "Content-Encoding", "Accept-Encoding", "X-Action-Version",
            "X-Blockchain-Ids", "X-Accept-Action-Version", "X-Accept-Blockchain-Ids"} <= allow
    assert {x.strip() for x in h["access-control-expose-headers"].split(",")} == {"X-Action-Version", "X-Blockchain-Ids"}
    assert h["x-action-version"] == B.ACTION_VERSION
    assert h["x-blockchain-ids"] == "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1"


# ------------------------------------------------------------------ fixtures
def _service(price):
    pricing, settler = Signer.generate(), Signer.generate()
    chain = fake_from_signers(pricing, settler)
    return Service(DB(":memory:"), chain, price, pricing, settler), pricing


def _client(svc) -> TestClient:
    app = FastAPI()
    app.include_router(B.build_router(lambda: svc))
    return TestClient(app)


@pytest.fixture
def env(monkeypatch):
    monkeypatch.delenv("LIFELINE_PUBLIC_URL", raising=False)
    svc, pricing = _service(fake_price)
    return svc, pricing, _client(svc)


# ------------------------------------------------------------------ actions.json, OPTIONS, CORS
def test_actions_json_rules_and_cors(env):
    _, _, c = env
    r = c.get("/actions.json")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    check_cors(r.headers)
    rules = r.json()["rules"]
    assert {"pathPattern": "/insure/**", "apiPath": "/api/actions/insure/**"} in rules
    assert {"pathPattern": "/api/actions/**", "apiPath": "/api/actions/**"} in rules
    for rule in rules:   # spec: `**` must be the last operator, `?` unsupported
        for k in ("pathPattern", "apiPath"):
            assert "?" not in rule[k] and ("**" not in rule[k] or rule[k].endswith("**"))


@pytest.mark.parametrize("path", ["/actions.json", "/api/actions/insure", f"/api/actions/insure?mint={MINT}",
                                  "/api/actions/insure/confirm", f"/api/actions/insure/{MINT}"])
def test_options_preflight(env, path):
    _, _, c = env
    r = c.options(path, headers={"Origin": "https://dial.to", "Access-Control-Request-Method": "POST"})
    assert r.status_code in (200, 204)
    check_cors(r.headers)


def test_cors_on_errors_too(env):
    _, _, c = env
    for r in (c.get("/api/actions/insure"), c.get("/api/actions/insure?mint=not-a-key"),
              c.post(f"/api/actions/insure?mint={MINT}&cover=50", json={}),
              c.post(f"/api/actions/insure?mint={MINT}&cover=50", content=b"nope")):
        assert r.status_code == 400
        check_cors(r.headers)
        check_error(r.json())
    assert "mint" in c.get("/api/actions/insure?mint=not-a-key").json()["message"]


# ------------------------------------------------------------------ GET
def test_get_eligible_card(env, monkeypatch):
    svc, _, c = env
    r = c.get(f"/api/actions/insure?mint={MINT}")
    assert r.status_code == 200, r.text
    check_cors(r.headers)
    d = r.json()
    check_action_get(d)
    assert d["title"] == "Insure this bag — TEST (offline fake chain · test USDC)"
    assert d["icon"] == "http://testserver/static/img/cover-og.png" and not d.get("disabled")
    # the real preview premium for the default 50 USDC cover (fake_price: 2% -> 1.00), and the attribution
    assert "50.00 test USDC of cover costs 1.00 test USDC (2.00% of cover)" in d["description"]
    assert "P(event, 24 h) 1.260%" in d["description"] and "model 1.0.0" in d["description"]
    assert d["description"].endswith("Data by CoinGecko API.") and d["data_attribution"] == "Data by CoinGecko API"
    assert "test USDC only, no real money" in d["description"]
    # the refusal rule is on the card: manipulated crashes, single-seller dumps included, are not paid
    assert ("Not paid when Fair Settle refuses the crash as manipulated (REFUSE 201-205), including when one seller "
            "makes more than 50% of the crash selling.") in d["description"]
    acts = d["links"]["actions"]
    assert [a["label"] for a in acts] == ["Cover 25 USDC", "Cover 50 USDC", "Cover 100 USDC", "Cover 250 USDC",
                                          "Insure"]
    assert acts[1]["href"] == f"/api/actions/insure?mint={MINT}&cover=50"
    custom = acts[-1]
    assert custom["href"] == f"/api/actions/insure?mint={MINT}&cover={{cover}}"
    p = custom["parameters"][0]
    assert p == {"type": "number", "name": "cover", "required": True, "min": 25, "max": 1000,
                 "label": "Cover in test USDC (25–1,000)"}
    # the preview is a real quote on the book, flagged BLINK_ORIGIN, for the read-only preview buyer
    row = svc.db.one("SELECT * FROM quotes WHERE quote_id=?", [d["lifeline"]["preview_quote_id"]])
    assert row["buyer"] == B.PREVIEW_BUYER and row["flags"] & FLAG_BLINK_ORIGIN and not row["flags"] & FLAG_REPLAY
    # cached: a second unfurl within a minute adds no quote
    n = svc.db.one("SELECT COUNT(*) n FROM quotes")["n"]
    assert c.get(f"/api/actions/insure/{MINT}").json()["lifeline"]["preview_quote_id"] == row["quote_id"]
    assert svc.db.one("SELECT COUNT(*) n FROM quotes")["n"] == n


def test_public_url_env(env, monkeypatch):
    _, _, c = env
    monkeypatch.setenv("LIFELINE_PUBLIC_URL", "https://example-tunnel.test/")
    d = c.get(f"/api/actions/insure?mint={MINT}").json()
    assert d["icon"] == "https://example-tunnel.test/static/img/cover-og.png"


def test_max_follows_vault_caps(env):
    svc, _, c = env
    v = svc.chain.vault_state[1]           # fake_price quotes tier "frontier"
    v.update(per_policy_max_usdc=200_000_000)
    d = c.get(f"/api/actions/insure?mint={MINT}").json()
    assert [a["label"] for a in d["links"]["actions"]] == ["Cover 25 USDC", "Cover 50 USDC", "Cover 100 USDC",
                                                         "Insure"]
    assert d["links"]["actions"][-1]["parameters"][0]["max"] == 200
    assert d["lifeline"]["cover_max_bound"] == "per_policy"


def test_vault_full_disables(env):
    svc, _, c = env
    v = svc.chain.vault_state[1]
    v.update(locked=v["total_assets"] * v["max_utilization_bps"] // 10_000 - 10_000_000)   # 10 USDC of room
    d = c.get(f"/api/actions/insure?mint={MINT}").json()
    check_action_get(d)
    assert d["disabled"] is True and "links" not in d and "6011 CapUtilization" in d["error"]["message"]


def test_refused_token_is_disabled_with_code(env):
    _, _, c = env
    r = c.get(f"/api/actions/insure?mint={YOUNG}")
    assert r.status_code == 200
    d = r.json()
    check_action_get(d)
    assert d["disabled"] is True and d["label"] == "Not coverable" and "links" not in d
    assert d["error"]["message"] == "Not quoted: refusal 1001 Q_TOO_YOUNG. The token is younger than 7 days."
    assert "Data by CoinGecko API" in d["description"] and "(offline fake chain · test USDC)" in d["title"]


def test_three_day_old_token_refused_by_the_real_model(setup):
    """The fitted-model path (make_pricer -> model.pricing.quote) on fake CoinGecko data for a 3-day-old pool."""
    setup(cg=FakeCG(age_d=3.0))
    svc, _ = _service(make_pricer(lambda: None))
    d = B.get_response(svc, MODEL_MINT, "http://x", now=MODEL_NOW,
                       preview=B.blink_quote(svc, MODEL_MINT, B.PREVIEW_BUYER, 50_000_000, now=MODEL_NOW))
    check_action_get(d)
    assert d["disabled"] is True and "1001 Q_TOO_YOUNG" in d["error"]["message"]


def test_real_model_quote_is_blink_flagged(setup):
    setup(cg=FakeCG(age_d=20.0))
    svc, pricing = _service(make_pricer(lambda: None))
    q = B.blink_quote(svc, MODEL_MINT, str(Pubkey.new_unique()), 50_000_000, now=MODEL_NOW)
    assert q["ok"], q
    m = parse_quote_message(bytes.fromhex(q["signed"]["message_hex"]))
    assert m["flags"] & FLAG_BLINK_ORIGIN and q["quote"]["flags"] == m["flags"]
    d = B.get_response(svc, MODEL_MINT, "http://x", now=MODEL_NOW, preview=q)
    check_action_get(d)
    assert d["title"].startswith("Insure this bag — Tok111…1111 (") and "Data by CoinGecko API" in d["description"]
    assert not d.get("disabled") and d["links"]["actions"][-1]["parameters"][0]["min"] == 25


# ------------------------------------------------------------------ POST
def _tx(b64: str) -> Transaction:
    return Transaction.from_bytes(base64.b64decode(b64))


def test_post_returns_blink_flagged_buy_tx(env):
    svc, pricing, c = env
    r = c.post(f"/api/actions/insure?mint={MINT}&cover=100", json={"account": BUYER})
    assert r.status_code == 200, r.text
    check_cors(r.headers)
    d = r.json()
    check_action_post(d)
    tx = _tx(d["transaction"])
    keys = tx.message.account_keys
    assert str(keys[0]) == BUYER and tx.message.header.num_required_signatures == 1   # fee payer = account only
    progs = [str(keys[ix.program_id_index]) for ix in tx.message.instructions]
    i = progs.index(ED25519)
    assert progs[i + 1] == str(svc.chain.pid)                  # ed25519 verify right before buy_policy
    pk, _sig, msg = parse_ed25519_instruction(bytes(tx.message.instructions[i].data))
    assert pk == pricing.public
    m = parse_quote_message(msg)
    assert m["flags"] == FLAG_BLINK_ORIGIN and m["buyer"] == BUYER and m["token_mint"] == MINT
    assert m["cover_usdc"] == 100_000_000 and m["premium_usdc"] == 2_000_000
    assert d["message"].startswith("100.00 test USDC cover on TEST for 24h at 2.00 test USDC premium")
    assert "not a REPLAY" in d["message"] and "Data by CoinGecko API" in d["message"]
    qid = d["lifeline"]["quote_id"]
    assert d["links"]["next"] == {"type": "post", "href": f"/api/actions/insure/confirm?quote={qid}"}
    assert svc.db.one("SELECT flags FROM quotes WHERE quote_id=?", [qid])["flags"] == FLAG_BLINK_ORIGIN


def test_post_cover_from_body_data(env):
    _, _, c = env
    r = c.post(f"/api/actions/insure?mint={MINT}&cover={{cover}}", json={"account": BUYER, "data": {"cover": "75.5"}})
    assert r.status_code == 200, r.text
    assert r.json()["lifeline"]["cover_usdc"] == 75_500_000


@pytest.mark.parametrize("cover,status,needle", [
    ("10", 422, "at least 25.00"), ("5000", 422, "per-policy maximum"), ("abc", 400, "number"),
    ("-5", 400, "positive"), ("1.0000001", 400, "6 decimals"),
])
def test_post_cover_errors(env, cover, status, needle):
    _, _, c = env
    r = c.post(f"/api/actions/insure?mint={MINT}&cover={cover}", json={"account": BUYER})
    assert r.status_code == status and needle in r.json()["message"], r.text
    check_cors(r.headers)


def test_post_refused_token(env):
    _, _, c = env
    r = c.post(f"/api/actions/insure?mint={YOUNG}&cover=50", json={"account": BUYER})
    assert r.status_code == 422 and "1001 Q_TOO_YOUNG" in r.json()["message"]


def test_post_vault_cap(env):
    svc, _, c = env
    svc.chain.vault_state[1].update(per_policy_max_usdc=200_000_000)
    r = c.post(f"/api/actions/insure?mint={MINT}&cover=300", json={"account": BUYER})
    assert r.status_code == 422 and "6008 CapPolicyMax" in r.json()["message"]


def test_post_without_test_usdc_points_to_faucet(env):
    svc, _, c = env

    class Rpc:
        def balance(self, _):
            return 5_000_000

        def call(self, method, params):
            raise RuntimeError("Invalid param: could not find account")

    svc.chain.rpc = Rpc()
    r = c.post(f"/api/actions/insure?mint={MINT}&cover=50", json={"account": BUYER})
    assert r.status_code == 422, r.text
    msg = r.json()["message"]
    assert "holds 0.00 test USDC" in msg and "http://testserver/protect" in msg and "faucet" in msg


# ------------------------------------------------------------------ chained confirm
def test_confirm_records_the_purchase(env):
    svc, _, c = env
    d = c.post(f"/api/actions/insure?mint={MINT}&cover=50", json={"account": BUYER}).json()
    qid = d["lifeline"]["quote_id"]
    sig = svc.chain.simulate_wallet_submit(uuid.UUID(qid).bytes)
    r = c.post(d["links"]["next"]["href"], json={"account": BUYER, "signature": sig})
    assert r.status_code == 200, r.text
    check_cors(r.headers)
    out = r.json()
    check_completed(out)
    assert out["label"] == "Covered" and f"/policy/{d['lifeline']['policy_pda']}" in out["description"]
    assert svc.db.one("SELECT buy_tx FROM policies WHERE quote_id=?", [qid])["buy_tx"] == sig
    # someone else's wallet cannot confirm it
    other = c.post(d["links"]["next"]["href"], json={"account": str(Pubkey.new_unique()), "signature": sig})
    assert other.status_code == 400


def test_confirm_unverified_is_completed_with_tracking_link(env):
    svc, _, c = env
    d = c.post(f"/api/actions/insure?mint={MINT}&cover=50", json={"account": BUYER}).json()
    r = c.post(d["links"]["next"]["href"], json={"account": BUYER, "signature": "1" * 64})
    out = r.json()
    check_completed(out)
    assert out["label"] == "Sent" and "/policy/" in out["description"]


def test_share_link_redirects_people_to_protect(env):
    _, _, c = env
    r = c.get(f"/insure/{MINT}", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == f"/protect?mint={MINT}"


def test_mounted_in_the_app(monkeypatch):
    """app.py includes the Blink router: the real app answers actions.json and the Action with CORS."""
    monkeypatch.delenv("LIFELINE_PUBLIC_URL", raising=False)
    from lifeline.api.app import create_app
    svc, _ = _service(fake_price)
    c = TestClient(create_app(svc, loops=False))
    r = c.get("/actions.json")
    assert r.status_code == 200 and r.json()["rules"]
    check_cors(r.headers)
    d = c.get(f"/api/actions/insure?mint={MINT}").json()
    check_action_get(d)
    assert c.get("/static/img/cover-og.png").status_code == 200      # the icon is served by the same app
    assert "access-control-allow-origin" not in c.get("/v1/book/stats").headers   # CORS only on Action routes


# ------------------------------------------------------------------ abuse limits
def _limited_client(svc, **buckets):
    from lifeline.api.resolver_api import RateLimiter
    base = {"blink_read": (1e-6, 100), "blink_post": (1e-6, 100), "blink_price": (1e-6, 100),
            "blink_price_all": (1e-6, 100)}
    base.update(buckets)
    app = FastAPI()
    app.include_router(B.build_router(lambda: svc, limiter=RateLimiter(base, clock=lambda: 0.0)))
    return TestClient(app)


def test_new_mint_unfurls_are_rate_limited(env):
    svc, _, _ = env
    c = _limited_client(svc, blink_price=(1e-6, 1))
    assert c.get(f"/api/actions/insure?mint={MINT}").status_code == 200
    assert c.get(f"/api/actions/insure?mint={MINT}").status_code == 200        # cached preview: no pricing token
    n = svc.db.one("SELECT COUNT(*) n FROM quotes")["n"]
    r = c.get(f"/api/actions/insure?mint={OTHER_MINT}")                          # a new mint needs pricing
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
    check_cors(r.headers)
    check_error(r.json())
    assert svc.db.one("SELECT COUNT(*) n FROM quotes")["n"] == n                # nothing priced or recorded


def test_post_is_rate_limited_per_client(env, monkeypatch):
    svc, _, _ = env
    c = _limited_client(svc, blink_post=(1e-6, 1))
    url = f"/api/actions/insure?mint={MINT}&cover=50"
    assert c.post(url, json={"account": BUYER}).status_code == 200
    r = c.post(url, json={"account": BUYER})
    assert r.status_code == 429 and "Too many requests" in r.json()["message"]
    check_cors(r.headers)
    # behind a trusted proxy the bucket is the address the proxy appended (the last X-Forwarded-For entry)
    monkeypatch.setenv("LIFELINE_TRUST_PROXY", "1")
    assert c.post(url, json={"account": BUYER}, headers={"x-forwarded-for": "198.51.100.7"}).status_code == 200
    assert c.post(url, json={"account": BUYER},
                  headers={"x-forwarded-for": "203.0.113.1, 198.51.100.7"}).status_code == 429


def test_server_wide_pricing_budget(env):
    svc, _, _ = env
    c = _limited_client(svc, blink_price_all=(1e-6, 1))
    assert c.post(f"/api/actions/insure?mint={MINT}&cover=50", json={"account": BUYER}).status_code == 200
    r = c.get(f"/api/actions/insure?mint={OTHER_MINT}")
    assert r.status_code == 429 and "pricing too many tokens" in r.json()["message"]
