"""/gallery: real manipulation cases (P1). The source file holds only chain-native facts and Lifeline-computed shares;
every case has at least one verified mainnet transaction and is labelled REPLAY; the page links each signature to
Solscan and carries the CoinGecko attribution."""
from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from solders.pubkey import Pubkey
from solders.signature import Signature

from lifeline.api import gallery_page as G
from lifeline.api.pages import STATIC

ROOT = Path(__file__).resolve().parents[1]
DOC = json.loads(G.CASES_PATH.read_text(encoding="utf-8"))
GOLDEN = {g["name"]: g for g in json.loads((ROOT / "tests" / "golden" / "resolver_episodes.json").read_text(encoding="utf-8"))}
SOLV_REPLAY_PDA = "DAYsrjWim3UouiMf7gmpAafW9yMoQ6Ybnm1AoWBTC5jS"   # devnet REPLAY policy of flow C (docs/P0_STATUS.md)

# Field names that would mean market data leaked into the source file (it must hold no CoinGecko rows).
FORBIDDEN_KEYS = re.compile(r"usd|price|ohlcv|close_|volume|fdv|market_cap|liquidity_usd|reserve_usd", re.I)


def _svc(cluster: str):
    chain = SimpleNamespace(cluster=cluster, usdc_mint=None)
    return SimpleNamespace(chain=chain, pid="FqqS8sjGb2Durn8z1z115DK4AzD9RuScwjZM4axdU2T2",
                           pricing=SimpleNamespace(pubkey_b58="P" * 32), settler=SimpleNamespace(pubkey_b58="S" * 32))


def _client(cluster: str = "fake") -> TestClient:
    app = FastAPI()
    app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")
    s = _svc(cluster)
    app.include_router(G.build_gallery_router(lambda: s))
    return TestClient(app)


def _keys(o, path=""):
    if isinstance(o, dict):
        for k, v in o.items():
            yield f"{path}.{k}", k
            yield from _keys(v, f"{path}.{k}")
    elif isinstance(o, list):
        for i, v in enumerate(o):
            yield from _keys(v, f"{path}[{i}]")


# ---------------------------------------------------------------------------------------------- source file
def test_source_file_holds_only_chain_facts_and_our_shares():
    assert DOC["schema"] == "lifeline.gallery/1"
    assert DOC["cases"], "the page must not exist without a verified case"
    bad = [p for p, k in _keys(DOC) if FORBIDDEN_KEYS.search(k)]
    assert not bad, bad
    assert "getTransaction" in DOC["verification"]["sell_rule"]


@pytest.mark.parametrize("case", DOC["cases"], ids=[c["id"] for c in DOC["cases"]])
def test_case_is_replay_with_verified_mainnet_transactions(case):
    assert case["label"] == "REPLAY"
    assert case["verdict"] == "REFUSE" and 201 <= case["check_code"] <= 205
    for addr in [case["mint"], case["pool"], case["pool_vault"], *case["entity"], *(w["wallet"] for w in case["wallets"])]:
        Pubkey.from_string(addr)                                   # every address is a real 32-byte key
    txs = case["transactions"]
    sells = [t for t in txs if t["kind"] == "sell"]
    assert sells, "a case is included only with at least one verified sell"
    assert [t["block_time"] for t in txs] == sorted(t["block_time"] for t in txs)
    assert len({t["sig"] for t in txs}) == len(txs)
    cw0, cw1 = case["crash_window"]
    for t in txs:
        Signature.from_string(t["sig"])                            # 64-byte ed25519 signature, base58
        assert t["checks"] and t["checks"][0] == "finalized, no error"
        assert t["slot"] > 0
    for t in sells:
        assert cw0 <= t["block_time"] <= cw1                       # the sells counted by the check
        assert t["wallet"] in {w["wallet"] for w in case["wallets"]}
        assert float(t["token_amount"]) > 0
    for t in txs:
        if t["kind"] == "transfer":
            assert t["block_time"] <= cw1 and t["from"] in case["entity"] and t["to"] in case["entity"]
    # shares from our own evidence: the entity is over the limit, and its top wallet has verified sells onchain
    assert case["share"]["entity_share_ppm"] > case["share"]["threshold_ppm"]
    top = max(case["wallets"], key=lambda w: w["share_ppm"] or 0)
    assert top["in_entity"] and top["n_sells_verified"] >= 1


@pytest.mark.parametrize("case", DOC["cases"], ids=[c["id"] for c in DOC["cases"]])
def test_case_matches_its_golden_episode(case):
    name = case["golden_test"].split("[", 1)[1].rstrip("]")
    g = GOLDEN[name]
    assert (g["verdict"], g["code"]) == (case["verdict"], case["check_code"])
    assert g["evidence_commit"] == case["golden_evidence_commit"]
    assert g["mint"] == case["mint"] and [case["pool"], "base"] in g["pools"]
    assert g["fired_wallets"][str(case["check_code"])] in case["entity"]
    assert case["replay_command"].startswith(f"uv run lifeline replay {case['mint']} --at ")


def test_solv_case_carries_the_devnet_replay_policy():
    solv = next(c for c in DOC["cases"] if c["symbol"] == "SOLV")
    assert set(solv["entity"]) == {"78zAsTbEW2qc7vKkP2VSEGhbNokpbLBvHKM5nVxvoAy9", "CaqgoXXYU81RhufY2MSZTuaCYS1YZ1mDaD5tASZZjFBB",
                                   "XcGhHJBmdCC7VmLENZJ1ukrE2v7JzRwhcJmCdGqnsUz"}
    assert solv["share"]["entity_share_ppm"] == 784142
    assert solv["replay_policy"]["policy_pda"] == SOLV_REPLAY_PDA
    assert solv["replay_policy"]["verify_command"] == f"uv run lifeline verify {SOLV_REPLAY_PDA}"
    sigs = {t["sig"] for t in solv["transactions"]}
    assert "5TewTvd22E4nYHSLqXS6WrDuWTVVdb3N2gK2YEcBprCmMEjkJHana6C2wACbvdgt1KG99AfGn8d1pqJrqQk7D6oD" in sigs


# ---------------------------------------------------------------------------------------------- page
def test_gallery_page_renders_every_case_and_signature():
    r = _client().get("/gallery")
    assert r.status_code == 200
    html = r.text
    assert "Data by CoinGecko API" in html
    assert html.count("REPLAY") >= len(DOC["cases"]) + 1
    for c in DOC["cases"]:
        assert f'id="{c["id"]}"' in html
        assert f"{c['verdict']} {c['check_code']}" in html
        assert c["replay_command"] in html
        for t in c["transactions"]:
            assert f'href="https://solscan.io/tx/{t["sig"]}"' in html
    assert f"$ uv run lifeline verify {SOLV_REPLAY_PDA}" in html
    assert "/static/css/gallery.css" in html
    # no buttons or forms: the page only links and copies commands
    assert "<form" not in html and "<button" not in html.split('<main>', 1)[1].split('</main>', 1)[0]


def test_policy_page_link_only_on_the_cluster_of_the_replay_policy():
    assert f'href="/policy/{SOLV_REPLAY_PDA}"' in _client("devnet").get("/gallery").text
    off = _client("localnet").get("/gallery").text
    assert f'href="/policy/{SOLV_REPLAY_PDA}"' not in off
    assert f"explorer.solana.com/address/{SOLV_REPLAY_PDA}?cluster=devnet" in off


def test_gallery_json_serves_the_source_file():
    r = _client().get("/gallery.json")
    assert r.status_code == 200 and r.json() == DOC


def test_no_cases_means_no_gallery(tmp_path, monkeypatch):
    monkeypatch.setattr(G, "CASES_PATH", tmp_path / "missing.json")
    monkeypatch.setattr(G.load_cases, "__defaults__", (tmp_path / "missing.json",))
    c = _client()
    html = c.get("/gallery").text
    assert "No verified manipulation cases on this server." in html
    assert "solscan.io/tx/" not in html
    assert c.get("/gallery.json").status_code == 404


def test_formatting():
    assert G.ratio_pct(26388) == "2.64%"
    assert G.ratio_pct(1014) == "0.10%"
    assert G.ratio_pct(40) == "0.004%"
    assert G.ratio_pct(51) == "0.0051%"
    assert G.share_pct(784142) == "78.4%"
    assert G.solscan("tx", "abc") == "https://solscan.io/tx/abc"
