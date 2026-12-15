"""Web pages served by the backend (/protect, /policy/{id}, /proof, /book) and their /web/api helpers.

Fake chain, fake pricer and a scripted resolver that publishes evidence in the real PublicEvidence shape
(series, trigger episodes, checks, liquidity, decision notes), so every page section renders from data.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from solders.hash import Hash
from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.message import Message
from solders.pubkey import Pubkey
from solders.transaction import Transaction

from lifeline import codes as C
from lifeline.api import pages
from lifeline.api.app import create_app
from lifeline.api.db import DB
from lifeline.api.pricing_adapter import Priced
from lifeline.api.service import Service
from lifeline.chain.fake import fake_from_signers
from lifeline.codec.canonical import canonical_json
from lifeline.codec.keys import Signer
from tests.test_api_service import BUYER, MINT, T0, FakeReserves, FakeResolver, V, fake_price

YOUNG = "1111" + str(Pubkey.new_unique())[4:]          # fake_price refuses mints starting with 1111
SELLER = str(Pubkey.new_unique())
OTHER_SELLER = str(Pubkey.new_unique())
SELL_TX = "5" * 87


def young_aware_price(mint, buyer, cover_usdc, *, now):
    """Same shape as the real adapter for a 3-day-old token: 1001 with the model's facts."""
    if mint == YOUNG:
        return Priced(ok=False, mint=mint, buyer=buyer, cover_usdc=cover_usdc, refusal_code=1001,
                      refusal_text=C.BY_NUM[1001].text, issued_at=now, breakdown={"facts": {"age_days": 3.0}})
    p = fake_price(mint, buyer, cover_usdc, now=now)
    p.breakdown = {"cell": "7-14d | $1k-10k", "signal_multiplier": "1.10", "explanation": "x",
                   "factors": [{"key": "base", "label": "Base risk", "value": "1.26% per day", "effect": "base",
                                "text": "Tokens aged 7-14d crashed in 21 of 1,822 pool-days."},
                               {"key": "adverse", "label": "Adverse-selection load", "value": "+50%",
                                "effect": "+0.63%", "text": "Buyers choose when to buy cover."}]}
    return p


def evidence(policy: dict, verdict: int, code: int) -> dict:
    s = policy["start_ts"] // 3600 * 3600
    bounds = [s + 3600 * i for i in range(26)]
    ratios = [1_000_000 - 10_000 * i for i in range(20)] + [150_000, 120_000, 110_000, 100_000, 90_000, 80_000]
    trig_at = bounds[20]
    fired_201 = verdict == 3 and code == 201
    return {
        "schema": "lifeline.evidence/1", "rule_version": "1.0.0", "policy": policy["policy"],
        "terms": {"mint": policy["mint"], "window_start": policy["start_ts"], "window_end": policy["end_ts"],
                  "ref_price": "0.00123", "price_ratio_ppm": 200_000, "liq_drain_ppm": 900_000,
                  "pools": [{"pool": "PooL" + policy["mint"][:8], "weight_ppm": 1_000_000}]},
        "reference": {"ref_price": "0.00123", "recomputed": "0.00123", "drift_ppm": 0},
        "series": {"boundaries": bounds, "ratio_ppm": ratios, "traded": [True] * 26, "removed_prints": [],
                   "lwcc": [], "pools": {}, "horizon": bounds[-1]},
        "liquidity": {"main_pools": ["PooL" + policy["mint"][:8]], "status": "ok", "sample_count": 3,
                      "max_gap_s": 300, "baseline_raw": {}, "baseline_source": {},
                      "drain_ppm": [[bounds[0], 0], [bounds[10], 400_000], [bounds[20], 950_000]]},
        "trigger": {"kind": 1, "at": trig_at, "episodes": [
            {"index": 0, "kind": "price", "trigger_at": trig_at, "min_ratio_ppm": 150_000,
             "cw": [trig_at - 10_800, trig_at], "outcome": "REFUSED" if verdict == 3 else "PASS", "code": code}]},
        "checks": [
            {"code": "R_DOMINANT_SELLER", "numeric": 201, "applicable": True, "established": True, "fired": fired_201,
             "metrics": {"share_ppm": 784_142 if fired_201 else 33_604, "top_wallet_share_ppm": 642_041,
                         "n_sells": 300, "threshold_ppm": 500_000},
             "facts": {"top_sellers": [{"wallet": SELLER, "share_ppm": 642_041, "qty": "1", "n_sells": 1},
                                       {"wallet": OTHER_SELLER, "share_ppm": 13_806, "qty": "1", "n_sells": 1}],
                       "entity": {"id": SELLER, "wallets": [SELLER], "share_ppm": 642_041}},
             "wallets": [SELLER], "tx_sigs": [SELL_TX]},
            {"code": "R_CROSS_POOL_DIVERGENCE", "numeric": 203, "applicable": False, "established": True,
             "fired": False, "metrics": {"n_pools": 1, "healthy_weight_ppm": 0}, "facts": {}, "wallets": [],
             "tx_sigs": []},
        ],
        "decision": {"verdict": C.VerdictKind(verdict).name, "code": code,
                     "note_text": ["Only one priced pool: cross-pool divergence is not applicable."]},
        "attribution": {"text": "Data by CoinGecko API", "url": "https://www.coingecko.com/en/api"},
    }


class EvidenceResolver(FakeResolver):
    def decide(self, policy_dict, cg, rpc, *, attempt, as_of, reserve_samples):
        q = self.script.get(policy_dict["mint"], [])
        verdict, code = q.pop(0) if q else (4, 402)
        ev = evidence(policy_dict, verdict, code)
        return V(verdict, code, "1.0.0", as_of, hashlib.sha256(canonical_json(ev)).digest(), ev)


class FakeMainnetRpc:
    def __init__(self, accounts):
        self.accounts = accounts            # program id -> list of (mint, raw amount, decimals)
        self.calls = []

    def call(self, method, params, **_):
        self.calls.append((method, params))
        assert method == "getTokenAccountsByOwner"
        rows = self.accounts.get(params[1]["programId"], [])
        return {"value": [{"account": {"data": {"parsed": {"info": {
            "mint": m, "tokenAmount": {"amount": str(a), "decimals": d}}}}}} for m, a, d in rows]}


@pytest.fixture
def env():
    e = SimpleNamespace(now=T0)
    pricing, settler = Signer.generate(), Signer.generate()
    chain = fake_from_signers(pricing, settler)
    chain.now = lambda: e.now
    e.resolver = EvidenceResolver()
    e.rpc = FakeMainnetRpc({pages.TOKEN_PROGRAM: [(MINT, 5_000_000, 6), (MINT, 1_000_000, 6), ("NFTmint" + "1" * 37, 1, 0),
                                                   ("EmptyMint" + "1" * 35, 0, 6)],
                            pages.TOKEN_2022_PROGRAM: [(YOUNG, 42, 0)]})
    e.svc = Service(DB(":memory:"), chain, young_aware_price, pricing, settler, resolver=e.resolver,
                    reserves=FakeReserves(), rpc_factory=lambda: e.rpc)
    e.chain = chain
    e.client = TestClient(create_app(e.svc, loops=False))
    return e


def _buy(e, mint=MINT):
    q = e.svc.create_quote(mint, BUYER, 50_000_000, now=e.now)
    sig = e.chain.simulate_wallet_submit(uuid.UUID(q["quote_id"]).bytes, at=e.now)
    pv = e.svc.confirm_policy(q["quote_id"], sig, now=e.now)
    return q, pv["policy"]["policy_pda"]


NAV = ('href="/book"', 'href="/protect"', 'href="/proof"', 'href="/policy"', 'href="/"')


# ------------------------------------------------------------------------------------------- protect
def test_protect_page_renders_with_nav_attribution_and_assets(env):
    r = env.client.get("/protect")
    assert r.status_code == 200
    t = r.text
    for s in NAV + ("Pick the bag. See the price.", "Data by CoinGecko API", "/static/js/protect.js",
                    "/static/vendor/solana-web3-1.98.0.iife.min.js", "Get 1,000 test USDC", "fake"):
        assert s in t, s
    cfg = json.loads(re.search(r"window\.PROTECT = (\{.*?\});</script>", t).group(1))
    assert cfg["codes"]["1001"]["name"] == "Q_TOO_YOUNG" and cfg["cover_min"] < cfg["cover_max"]


def test_protect_prefill_mint_is_escaped(env):
    r = env.client.get("/protect", params={"mint": '"><script>x</script>'})
    assert r.status_code == 200 and "<script>x</script>" not in r.text


def test_young_token_refusal_is_rendered_with_code_and_explanation(env):
    r = env.client.post("/v1/quotes", json={"mint": YOUNG, "buyer": BUYER, "cover_usdc": 50_000_000})
    body = r.json()
    assert r.status_code == 200 and body["ok"] is False
    assert body["refusal"] == {"code": 1001, "name": "Q_TOO_YOUNG", "text": "The token is younger than 7 days."}
    assert body["breakdown"]["facts"] == {"age_days": 3.0}
    # the refusal has its own public page: code, name and plain-English reason
    page = env.client.get(f"/policy/{body['quote_id']}")
    assert page.status_code == 200
    assert "This is a quote, not a policy." in page.text and "refused with 1001" in page.text
    assert "younger than 7 days" in page.text
    # the Protect page script renders refusals from that exact response shape
    js = env.client.get("/static/js/protect.js").text
    for s in ("renderRefusal", "REFUSED ·", "r.code", "r.name", "r.text", "Deterministic: the same inputs give the same refusal"):
        assert s in js, s


def test_static_assets_are_served(env):
    for path, needle in (("/static/css/lifeline.css", "#D6A465"), ("/static/js/common.js", "signAndRelay"),
                         ("/static/js/policy.js", "claim-tx"), ("/static/favicon.svg", "<svg"),
                         ("/static/vendor/solana-web3-1.98.0.iife.min.js", "var solanaWeb3")):
        r = env.client.get(path)
        assert r.status_code == 200 and needle in r.text, path


# ------------------------------------------------------------------------------------------- policy
def test_policy_page_active(env):
    _, pda = _buy(env)
    r = env.client.get(f"/policy/{pda}")
    assert r.status_code == 200
    t = r.text
    for s in ("Covered. The window is open.", 'id="clock"', "ACTIVE",
              "No hourly evidence published yet", "Data by CoinGecko API") + NAV:
        assert s in t, s
    # terms are revealed only at settlement: no copyable verify command yet, and a plain note says why
    assert "verify becomes available after settlement (terms are revealed then)" in t
    assert f'data-copy="uv run lifeline verify {pda}"' not in t and "exits 3 (not settled yet)" in t
    assert f'data-end="{T0 + 86_400}"' in t
    assert 'id="claim-btn"' not in t


def test_policy_page_payout_has_chart_evidence_and_claim(env):
    q, pda = _buy(env)
    env.resolver.script[MINT] = [(1, 0)]
    env.now = T0 + 3600
    out = env.svc.settle_once(now=env.now)
    assert out and out[0]["verdict"] == "PAYOUT"
    t = env.client.get(f"/policy/{q['quote_id']}").text        # quote id and PDA both resolve
    assert "It died. The $50.00 is yours." in t
    assert '<svg class="chart"' in t and "trigger · 20% of reference" in t and "0.15×" in t
    assert 'id="claim-btn"' in t and f'data-ident="{pda}"' in t and f'data-buyer="{BUYER}"' in t
    assert "dominant_seller" in t and "PASS" in t and "N/A" in t
    assert f"https://explorer.solana.com/address/{SELLER}\"" in t   # evidence wallets link to MAINNET
    assert "explorer.solana.com/tx/" in t and "?cluster=devnet" in t   # program txs link to the program cluster
    assert "Only one priced pool" in t and "REPLAY" not in t.split("<main>")[1].split("</main>")[0].replace(
        "REPLAY policies", "")
    assert "Main-pool reserve" in t and "Reserve now" in t


def test_policy_page_refuse_names_the_wallet(env):
    _, pda = _buy(env)
    env.resolver.script[MINT] = [(3, 201)]
    env.now = T0 + 86_400 + 15 * 60
    env.svc.settle_once(now=env.now)
    t = env.client.get(f"/policy/{pda}").text
    assert "REFUSE" in t and "201" in t and "R_DOMINANT_SELLER" in t
    assert "The price did cross the trigger. The checks refused it." in t
    assert "Dominant sellers named in the evidence" not in t and "FIRED" in t
    # only the wallets check 201 names are called named; other top sellers are context
    assert "Check 201 names 1 wallet as one selling entity" in t and "Top sellers in the crash window" in t
    assert f'title="{SELLER}">{SELLER}</a>' in t
    assert t.count('class="seller named"') == 1 and OTHER_SELLER[:6] in t
    assert f'data-copy="uv run lifeline verify {pda}"' in t and "verify becomes available" not in t
    assert 'id="claim-btn"' not in t


def test_settled_policy_finalized_with_expire_is_not_shown_as_refunded(env):
    _, pda = _buy(env)
    env.resolver.script[MINT] = [(3, 201)]
    env.now = T0 + 86_400 + 15 * 60
    env.svc.settle_once(now=env.now)
    pol = env.svc.policy_view(pda)["policy"]
    env.chain.expire(pda, pol["buyer"], pol["vault"], pol["mint"])     # onchain status 3 -> 5, no funds move
    t = env.client.get(f"/policy/{pda}").text
    assert "finalized onchain with expire" in t and "nothing was refunded" in t
    assert '<span class="chip slate on">EXPIRED</span>' in t and "R_DOMINANT_SELLER" in t
    assert "refunded (net)" not in t
    env.svc.db.update("policies", "quote_id", pol["quote_id"], {"status": "expired"})   # mirrored status 5
    t = env.client.get(f"/policy/{pda}").text
    assert "Finalized after the verdict. Nothing was refunded." in t and "kept by the vault" in t
    assert "The net premium was refunded" not in t and "refunded (net)" not in t


def test_replay_policy_is_labelled(env):
    q, pda = _buy(env)
    env.svc.db.update("quotes", "quote_id", q["quote_id"], {"flags": 1})
    t = env.client.get(f"/policy/{pda}").text
    assert 'class="chip replay"' in t and "REPLAY" in t


def test_policy_unknown_and_lookup(env):
    r = env.client.get("/policy/doesnotexist")
    assert r.status_code == 404 and "No policy or quote with that id." in r.text
    _buy(env)
    r = env.client.get("/policy")
    assert r.status_code == 200 and "Recent policies" in r.text and "/policy/" in r.text
    r = env.client.get("/policy", params={"id": "abc"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/policy/abc"


# ------------------------------------------------------------------------------------------- proof
def _write_artifacts(root):
    (root / "data").mkdir()
    (root / "docs").mkdir()
    rel = [{"pred_mean": 0.0005, "pred_min": 0.0001, "pred_max": 0.0008, "units": 1066, "events": 3, "obs": 0.0028,
            "obs_lo": 0.001, "obs_hi": 0.008},
           {"pred_mean": 0.009, "pred_min": 0.005, "pred_max": 0.018, "units": 1065, "events": 13, "obs": 0.0122,
            "obs_lo": 0.007, "obs_hi": 0.021}]
    book = {"policies": 5329, "refused": 0, "payouts": 25, "premium_usdc": 4571.3, "payout_usdc": 2500.0,
            "fee_usdc": 457.13, "loss_ratio": 0.5469, "loss_ratio_vault": 0.6077, "underwriter_pnl_usdc": 1614.17,
            "loss_ratio_p5_p50_p95": [0.377, 0.546, 0.735], "p_loss_ratio_gt_1": 0.0}
    cal = {"units": 5329, "pool_days": 4423.46, "pools": 541, "events": 28, "pred_events": 16.342993522705743,
           "pred_events_baseline": 20.89, "brier": 0.005214907516058853, "brier_baseline": 0.005230034323909934,
           "brier_skill": 0.00289, "loglik": -176.005, "loglik_baseline": -178.716, "loglik_gain": 2.711,
           "reliability": rel, "book": book, "book_baseline": dict(book, loss_ratio=0.5938),
           "cells": [{"cell": "7-14d | $1k-10k", "pool_days": 391.0, "pools": 178, "pred_events": 4.82, "pred_lo": 1,
                      "pred_hi": 10, "events": 5, "inside": True}]}
    consts = {"ADVERSE_LOAD": 0.5, "CAPITAL_CHARGE_K": 0.25, "PROTOCOL_FEE_BPS": 1000, "MIN_PREMIUM_USDC": 0.5,
              "PREMIUM_TICK_USDC": 0.01, "EVENT_THRESHOLD": 0.8, "MIN_COVER_USDC": 25.0, "MAX_COVER_USDC": 1000.0}
    model = lambda ev, pd: {"model_version": "1.1.0", "constants": consts,  # noqa: E731
                            "totals": {"events": ev, "pool_days": pd, "pools": 1049}}
    (root / "data" / "calibration.json").write_text(json.dumps(cal))
    (root / "data" / "model_train.json").write_text(json.dumps(model(82, 17365.67)))
    (root / "data" / "model.json").write_text(json.dumps(model(111, 21988.8)))
    (root / "docs" / "PROOF.md").write_text("# PROOF\n")


def test_proof_page_renders_artifacts_honestly(env, tmp_path, monkeypatch):
    _write_artifacts(tmp_path)
    monkeypatch.setattr(pages, "ROOT", tmp_path)
    r = env.client.get("/proof")
    assert r.status_code == 200
    t = r.text
    for s in ("the model under-predicted crashes", "0.005215", "0.005230", "16.3", "Poisson 95% range of the prediction 9–25",
              "×1.34", "Reliability diagram", '<svg class="chart"', "7-14d | $1k-10k", "54.7%", "ADVERSE_LOAD",
              "Data by CoinGecko API", "concentration") + NAV:
        assert s in t, s
    assert env.client.get("/proof.md").text.startswith("# PROOF")


def test_proof_page_without_artifacts_says_so(env, tmp_path, monkeypatch):
    monkeypatch.setattr(pages, "ROOT", tmp_path)
    r = env.client.get("/proof")
    assert r.status_code == 200 and "not on this server yet" in r.text and "0.005" not in r.text
    assert env.client.get("/proof.md").status_code == 404


def test_poisson_interval_matches_calibration_convention():
    assert pages.poisson_interval(16.342993522705743) == (9, 25)
    assert pages.poisson_interval(4.82321277788348) == (1, 10)
    assert pages.poisson_interval(0.19566926879826027) == (0, 1)


# ------------------------------------------------------------------------------------------- /web/api
def test_wallet_tokens_from_mainnet_rpc(env):
    env.svc.create_quote(YOUNG, BUYER, 50_000_000, now=T0)          # the book remembers the 1001 refusal
    d = env.client.get("/web/api/wallet-tokens", params={"owner": BUYER}).json()
    mints = {t["mint"]: t for t in d["tokens"]}
    assert set(mints) == {MINT, YOUNG}                                # NFT and empty accounts dropped
    assert mints[MINT]["raw"] == "6000000" and mints[MINT]["amount"] == 6.0   # two accounts aggregated
    assert mints[YOUNG]["last_quote"]["refusal_code"] == 1001
    assert {c[1][1]["programId"] for c in env.rpc.calls} == {pages.TOKEN_PROGRAM, pages.TOKEN_2022_PROGRAM}
    assert env.client.get("/web/api/wallet-tokens", params={"owner": "nope"}).status_code == 400


def test_wallet_tokens_without_rpc_is_503(env):
    env.svc._rpc_factory, env.svc._rpc = None, None
    r = env.client.get("/web/api/wallet-tokens", params={"owner": BUYER})
    assert r.status_code == 503 and "paste a mint" in r.json()["error"]


def test_balances_unavailable_on_fake_chain(env):
    d = env.client.get("/web/api/balances", params={"owner": BUYER}).json()
    assert d["available"] is False


class RelayRpc:
    def __init__(self):
        self.sent = []

    def call(self, method, params, retries=3):
        self.sent.append((method, params))
        return "SiG"

    def confirm(self, sig, timeout_s=60.0):
        return {"confirmationStatus": "confirmed"}


def _tx(program: Pubkey, signer: Keypair, sign: bool) -> str:
    ix = Instruction(program, b"\x01", [AccountMeta(signer.pubkey(), True, True)])
    msg = Message.new_with_blockhash([ix], signer.pubkey(), Hash.default())
    tx = Transaction([signer], msg, Hash.default()) if sign else Transaction.new_unsigned(msg)
    return base64.b64encode(bytes(tx)).decode()


def test_send_tx_relay_only_forwards_signed_lifeline_transactions(env):
    kp = Keypair()
    assert env.client.post("/web/api/send-tx", json={"transaction": _tx(env.svc.pid, kp, True)}).status_code == 501
    env.chain.rpc = RelayRpc()
    r = env.client.post("/web/api/send-tx", json={"transaction": _tx(Pubkey.new_unique(), kp, True)})
    assert r.status_code == 400 and "Lifeline program" in r.json()["error"]
    r = env.client.post("/web/api/send-tx", json={"transaction": _tx(env.svc.pid, kp, False)})
    assert r.status_code == 400 and "not fully signed" in r.json()["error"]
    assert env.client.post("/web/api/send-tx", json={"transaction": "!!"}).status_code == 400
    r = env.client.post("/web/api/send-tx", json={"transaction": _tx(env.svc.pid, kp, True)})
    assert r.status_code == 200 and r.json()["signature"] == "SiG"
    assert env.chain.rpc.sent[0][0] == "sendTransaction"


# ------------------------------------------------------------------------------------------- book
def test_book_page_has_nav_and_links_to_policy_pages(env):
    _buy(env)
    assert env.client.get("/").status_code == 200          # "/" is the landing (no app nav); the book lives at /book
    r = env.client.get("/book")
    assert r.status_code == 200
    for s in NAV + ("Data by", "CoinGecko API", "/policy/${esc(r.policy_pda || r.quote_id)}", "Public forward book"):
        assert s in r.text, s
