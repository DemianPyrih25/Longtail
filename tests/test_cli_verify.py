"""`lifeline verify` / `replay` / `resolve-bundle`: match, mismatch and error paths with fake API, CoinGecko, chain."""
from __future__ import annotations

import base64
import copy
import json

import pytest
from solders.pubkey import Pubkey

from lifeline import cli
from lifeline.chain.accounts import LAYOUTS, encode
from lifeline.codec.canonical import terms_commit
from lifeline.resolver import verify as VF
from lifeline.resolver.collect import collect_bundle
from lifeline.resolver.engine import resolve
from lifeline.resolver.testing import (MINT, POOL_A, START, T0, FakeCG, crash_from, fake_scanner, flat, make_bundle,
                                       organic_sells, trade)

H = 3600
PID = "Policy1111111111111111111111111111111111111"   # = make_bundle policy id


def _settle(src, attempt=1):
    b = collect_bundle(src.policy, FakeCG(src), object(), as_of=src.as_of, attempt=attempt,
                       reserve_samples=src.reserve_samples, reserve_source="sampler", funding_scanner=fake_scanner())
    return resolve(b)


@pytest.fixture()
def world():
    tr = organic_sells(POOL_A, T0 + 7 * H, T0 + 10 * H - 60, price="0.1")
    tr += [trade(POOL_A, T0 + 9 * H, "Whale" + "w" * 39, "sell", 50_000, "0.11")]
    src = make_bundle({POOL_A: crash_from(flat("1"), 10, "0.1")}, trades=tr)
    v = _settle(src)
    terms = src.policy.terms.to_dict()
    rec = {"policy": PID, "buyer": src.policy.buyer, "mint": src.policy.mint, "start_ts": src.policy.start_ts,
           "end_ts": src.policy.end_ts, "verdict": v.verdict.name, "verdict_code": v.code,
           "decided_at": v.decided_at, "evidence_commit": v.evidence_commit.hex(),
           "terms_commit": terms_commit(terms).hex(), "rule_version": "1.0.0", "quote_id": src.policy.quote_id}
    routes = {f"/v1/policies/{PID}": rec, f"/v1/policies/{PID}/terms": terms,
              f"/v1/policies/{PID}/evidence": v.evidence,
              f"/v1/policies/{PID}/reserve-samples": [s.to_dict() for s in src.reserve_samples]}
    return {"src": src, "v": v, "routes": routes}


def _get(routes):
    def get(url):
        path = "/" + url.split("://", 1)[1].split("/", 1)[1]
        return copy.deepcopy(routes.get(path))
    return get


def _verify(world, **kw):
    return VF.verify_policy(PID, cg=FakeCG(world["src"]), rpc_mainnet=object(), rpc_devnet=None,
                            get=_get(world["routes"]), collect_kw={"funding_scanner": fake_scanner()}, **kw)


def test_verify_match(world):
    assert world["v"].code == 201
    res = _verify(world)
    assert res.match, res.checks
    names = {n for n, ok, _ in res.checks if ok}
    assert {"terms_commit", "published_evidence", "verdict", "code", "evidence_commit"} <= names
    assert res.diff == []


def test_verify_detects_tampered_commit(world):
    world["routes"][f"/v1/policies/{PID}"]["evidence_commit"] = "ab" * 32
    res = _verify(world)
    assert not res.match
    bad = {n for n, ok, _ in res.checks if ok is False}
    assert {"evidence_commit", "published_evidence"} <= bad


def test_verify_detects_tampered_terms(world):
    world["routes"][f"/v1/policies/{PID}/terms"]["ref_price"] = "2"
    res = _verify(world)
    assert not res.match and ("terms_commit", False) in {(n, ok) for n, ok, _ in res.checks}


def test_verify_detects_wrong_verdict_and_shows_diff(world):
    # The settler claimed PAYOUT; our recomputation refuses (dominant seller)
    world["routes"][f"/v1/policies/{PID}"]["verdict"] = "PAYOUT"
    world["routes"][f"/v1/policies/{PID}"]["verdict_code"] = 0
    ev = world["routes"][f"/v1/policies/{PID}/evidence"]
    ev["decision"]["verdict"] = "PAYOUT"
    res = _verify(world)
    assert not res.match
    assert any(line.startswith("$.decision.verdict") for line in res.diff)


def test_verify_reads_onchain_policy(world):
    pda = str(Pubkey.new_unique())
    v = world["v"]
    rec = world["routes"].pop(f"/v1/policies/{PID}")
    for k in ("terms", "evidence", "reserve-samples"):
        world["routes"][f"/v1/policies/{pda}/{k}"] = world["routes"].pop(f"/v1/policies/{PID}/{k}")
    world["routes"][f"/v1/policies/{pda}"] = {**rec, "policy": PID, "verdict": None, "evidence_commit": None}
    vals = {"quote_id": "00" * 16, "start_ts": rec["start_ts"], "end_ts": rec["end_ts"],
            "terms_commit": rec["terms_commit"], "status": 3, "verdict_code": v.code, "rule_version": 0x010000,
            "evidence_commit": v.evidence_commit.hex(), "decided_at": v.decided_at, "bump": 255}
    for f, kind in LAYOUTS["Policy"]:          # any other field of the (evolving) layout: a neutral value
        vals.setdefault(f, str(Pubkey.new_unique()) if kind == "pk" else "00" * (16 if kind == "b16" else 32)
                        if kind in ("b16", "b32") else 1)
    acc = encode("Policy", vals)

    class Devnet:
        def get_account_info(self, addr):
            assert addr == pda
            return {"data": [base64.b64encode(acc).decode(), "base64"]}

    res = VF.verify_policy(pda, cg=FakeCG(world["src"]), rpc_mainnet=object(), rpc_devnet=Devnet(),
                           get=_get(world["routes"]), collect_kw={"funding_scanner": fake_scanner()})
    assert res.published["source"] == "onchain" and res.published["verdict"] == "REFUSE"
    assert res.match, res.checks


def test_cli_verify_exit_codes(world, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_cg_verify", lambda fresh=False: FakeCG(world["src"]))
    monkeypatch.setattr(cli, "_rpc", lambda cluster: object())
    monkeypatch.setattr(VF, "_get_json", _get(world["routes"]))
    import lifeline.resolver.collect as col
    orig = col.collect_bundle
    monkeypatch.setattr(col, "collect_bundle", lambda *a, **k: orig(*a, **{**k, "funding_scanner": fake_scanner()}))
    assert cli.main(["verify", PID, "--no-chain"]) == cli.EXIT_MATCH
    out = capsys.readouterr().out
    assert "MATCH (UNANCHORED" in out and "R_DOMINANT_SELLER" in out
    world["routes"][f"/v1/policies/{PID}"]["evidence_commit"] = "cd" * 32
    assert cli.main(["verify", PID, "--no-chain", "--json"]) == cli.EXIT_MISMATCH
    assert json.loads(capsys.readouterr().out)["match"] is False
    assert cli.main(["verify", "unknown-id", "--no-chain"]) == cli.EXIT_ERROR


def test_cli_resolve_bundle(tmp_path, capsys):
    b = make_bundle({POOL_A: flat("1")})
    p = tmp_path / "b.json"
    p.write_text(b.to_json(), encoding="utf-8")
    assert cli.main(["resolve-bundle", str(p)]) == 0
    assert "NO_EVENT" in capsys.readouterr().out
    assert cli.main(["resolve-bundle", str(tmp_path / "missing.json")]) == cli.EXIT_ERROR


def test_cli_replay_with_pinned_pool(monkeypatch, capsys):
    src = make_bundle({POOL_A: crash_from(flat("1"), 10, "0.1")},
                      trades=organic_sells(POOL_A, T0 + 7 * H, T0 + 10 * H - 60, price="0.1"))
    monkeypatch.setattr(cli, "_cg", lambda fresh=False: FakeCG(src))
    rc = cli.main(["replay", MINT, "--at", str(START), "--pool", f"{POOL_A}:base", "--no-funding", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["evidence"]["replay"] is True and out["summary"]["verdict"] == "PAYOUT"
    assert out["evidence"]["terms"]["weights_source"] == "replay_volume_24h"


# ------------------------------------------------------------------------------------------- anchoring
class _NoAccount:
    """A devnet RPC on which the Policy account does not exist."""
    cluster = "devnet"

    def get_account_info(self, addr):
        return None


class _Broken:
    cluster = "devnet"

    def get_account_info(self, addr):
        raise ConnectionError("rpc down")


def _pda_world(world):
    pda = str(Pubkey.new_unique())
    for k in ("", "/terms", "/evidence", "/reserve-samples"):
        world["routes"][f"/v1/policies/{pda}{k}"] = world["routes"][f"/v1/policies/{PID}{k}"]
    return pda


@pytest.mark.parametrize("rpc,needle", [(_NoAccount(), "not found on"), (_Broken(), "could not be read")])
def test_verify_missing_onchain_account_is_a_mismatch(world, rpc, needle):
    pda = _pda_world(world)
    res = VF.verify_policy(pda, cg=FakeCG(world["src"]), rpc_mainnet=object(), rpc_devnet=rpc,
                           get=_get(world["routes"]), collect_kw={"funding_scanner": fake_scanner()})
    assert not res.match and not res.anchored
    ok = {n: (o, d) for n, o, d in res.checks}
    assert ok["onchain_account"][0] is False and needle in ok["onchain_account"][1]
    assert ok["verdict"][0] is True            # the API data agrees with itself, which proves nothing


def test_verify_unknown_pda_with_chain_is_a_mismatch(world):
    res = VF.verify_policy(PID, cg=FakeCG(world["src"]), rpc_mainnet=object(), rpc_devnet=_NoAccount(),
                           get=_get(world["routes"]), collect_kw={"funding_scanner": fake_scanner()})
    # PID is a backend id, not a pubkey, and the API record has no policy_pda: nothing can be read onchain
    assert not res.match
    o, d = next((o, d) for n, o, d in res.checks if n == "onchain_account")
    assert o is False and "no Policy PDA known" in d


def test_cli_verify_missing_account_exits_1(world, monkeypatch, capsys):
    pda = _pda_world(world)
    monkeypatch.setattr(cli, "_cg_verify", lambda fresh=False: FakeCG(world["src"]))
    monkeypatch.setattr(cli, "_rpc", lambda cluster: _NoAccount() if cluster == "devnet" else object())
    monkeypatch.setattr(VF, "_get_json", _get(world["routes"]))
    import lifeline.resolver.collect as col
    orig = col.collect_bundle
    monkeypatch.setattr(col, "collect_bundle", lambda *a, **k: orig(*a, **{**k, "funding_scanner": fake_scanner()}))
    assert cli.main(["verify", pda]) == cli.EXIT_MISMATCH
    out = capsys.readouterr().out
    assert "[MISMATCH] onchain_account" in out and out.strip().endswith("MISMATCH")
    assert cli.main(["verify", pda, "--json"]) == cli.EXIT_MISMATCH
    d = json.loads(capsys.readouterr().out)
    assert d["match"] is False and d["anchored"] is False
    # an explicit --no-chain is the only way to accept API-only data, and it is labelled UNANCHORED
    assert cli.main(["verify", pda, "--no-chain"]) == cli.EXIT_MATCH
    assert "UNANCHORED" in capsys.readouterr().out


def test_verify_cache_is_separate_from_the_settler_cache(monkeypatch, tmp_path):
    from lifeline.cg import client as cgc
    monkeypatch.setenv("LIFELINE_VERIFY_CG_CACHE", str(tmp_path / "vc"))
    monkeypatch.setattr(cgc, "load_api_key", lambda: "k")
    c = cli._cg_verify()
    p = c._cache_path("/onchain/networks/solana/pools/X/ohlcv/hour", {"limit": 1})
    assert p.parent == tmp_path / "vc"
    assert p.parent != cgc.CACHE_DIR
    assert p.name == cgc.CoinGeckoClient._cache_path("/onchain/networks/solana/pools/X/ohlcv/hour", {"limit": 1}).name


def test_verify_active_policy_is_not_settled_yet(world, monkeypatch, capsys):
    """An Active policy has no revealed TermsDoc yet: verify says so with its own exit code (3), not a generic error."""
    rec = world["routes"][f"/v1/policies/{PID}"]
    rec.update(status="active", verdict=None, verdict_code=None, decided_at=None, evidence_commit=None)
    for k in ("terms", "evidence"):
        world["routes"].pop(f"/v1/policies/{PID}/{k}")
    with pytest.raises(VF.NotSettledError, match="not settled yet"):
        _verify(world)
    monkeypatch.setattr(cli, "_cg_verify", lambda fresh=False: FakeCG(world["src"]))
    monkeypatch.setattr(cli, "_rpc", lambda cluster: object())
    monkeypatch.setattr(VF, "_get_json", _get(world["routes"]))
    assert cli.main(["verify", PID, "--no-chain"]) == cli.EXIT_NOT_SETTLED == 3
    err = capsys.readouterr().err
    assert "not settled yet" in err and "after settlement" in err


def test_verify_onchain_active_status_is_not_settled_yet(world):
    pda = str(Pubkey.new_unique())
    rec = world["routes"].pop(f"/v1/policies/{PID}")
    world["routes"].pop(f"/v1/policies/{PID}/terms")
    world["routes"][f"/v1/policies/{pda}"] = {**rec, "policy": pda, "status": "active", "verdict": None}
    vals = {"quote_id": "00" * 16, "start_ts": rec["start_ts"], "end_ts": rec["end_ts"],
            "terms_commit": rec["terms_commit"], "status": 0, "verdict_code": 0, "rule_version": 0,
            "evidence_commit": "00" * 32, "decided_at": 0, "bump": 255}
    for f, kind in LAYOUTS["Policy"]:
        vals.setdefault(f, str(Pubkey.new_unique()) if kind == "pk" else "00" * (16 if kind == "b16" else 32)
                        if kind in ("b16", "b32") else 1)
    acc = encode("Policy", vals)

    class Devnet:
        def get_account_info(self, addr):
            return {"data": [base64.b64encode(acc).decode(), "base64"]}

    with pytest.raises(VF.NotSettledError):
        VF.verify_policy(pda, cg=FakeCG(world["src"]), rpc_mainnet=object(), rpc_devnet=Devnet(),
                         get=_get(world["routes"]), collect_kw={"funding_scanner": fake_scanner()})
