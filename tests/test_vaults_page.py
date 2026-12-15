"""P1 vault page (/vaults) and its /web/api/vaults helpers.

A fake JSON-RPC serves real account bytes (lifeline.chain.accounts.encode) for Config, Vault, Position,
TokenExposure, Policy and the Clock sysvar, so the router reads them exactly as it reads a cluster. The integer math
is checked against the Rust constants and against hand-computed program results.
"""
from __future__ import annotations

import base64
import hashlib
import re
import struct
import uuid
from pathlib import Path
from types import SimpleNamespace

import base58
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from solders.pubkey import Pubkey
from solders.transaction import Transaction

from lifeline.api import vaults_page as VP
from lifeline.api.db import DB
from lifeline.chain import accounts as A
from lifeline.chain import ix as IX
from lifeline.codec.pda import ata, config_pda, exposure_pda, policy_pda, position_pda, vault_pda, vault_usdc_pda

ROOT = Path(__file__).resolve().parent.parent
PID = Pubkey.from_string("FqqS8sjGb2Durn8z1z115DK4AzD9RuScwjZM4axdU2T2")
USDC = Pubkey.from_bytes(hashlib.sha256(b"test-usdc").digest())
OWNER = str(Pubkey.from_bytes(hashlib.sha256(b"underwriter").digest()))
STRANGER = str(Pubkey.from_bytes(hashlib.sha256(b"stranger").digest()))
MINT_A = str(Pubkey.from_bytes(hashlib.sha256(b"mint-a").digest()))
MINT_B = str(Pubkey.from_bytes(hashlib.sha256(b"mint-b").digest()))
NOW = 1_797_300_000
CORE = str(vault_pda(0, PID)[0])
FRONTIER = str(vault_pda(1, PID)[0])
ZERO32 = "00" * 32


def vault_acc(tier: int, **kw) -> dict:
    v = {"tier": tier, "usdc_vault": str(vault_usdc_pda(vault_pda(tier, PID)[0], PID)[0]),
         "total_assets": 1_005_400_000, "total_shares": 1_000_000_000_000_000, "locked": 200_000_000,
         "max_utilization_bps": 8000, "per_token_cap_usdc": 5_000_000_000, "per_policy_max_usdc": 1_000_000_000,
         "daily_cap_bps_of_assets": 2500, "day_index": NOW // 86400, "day_sold": 200_000_000, "bump": 255,
         "usdc_vault_bump": 254, "pending_payouts": 0}
    v.update(kw)
    return v


def policy_acc(qid: str, mint: str, cover: int, premium: int, status: int, flags: int = 0, code: int = 0,
               evidence: str = ZERO32, vault: str = CORE) -> dict:
    net = premium - premium * 1000 // 10000
    return {"quote_id": uuid.UUID(qid).bytes.hex(), "buyer": STRANGER, "token_mint": mint, "vault": vault,
            "cover": cover, "premium": premium, "start_ts": NOW - 3600, "end_ts": NOW + 82800, "terms_commit": "11" * 32,
            "model_version": 65792, "flags": flags, "status": status, "verdict_code": code, "rule_version": 65536,
            "evidence_commit": evidence, "decided_at": 0, "bump": 250, "premium_net": net}


class FakeRpc:
    def __init__(self):
        self.accounts: dict[str, bytes] = {}
        self.lamports: dict[str, int] = {OWNER: 50_000_000}
        self.sim_err = None
        self.sim_logs: list[str] = []
        self.calls: list[str] = []
        self.gpa_fails = False
        self.sigs: dict[str, list[dict]] = {}
        self.txs: dict[str, dict] = {}
        self.now = NOW

    def put(self, key, name: str, values: dict) -> None:
        self.accounts[str(key)] = A.encode(name, values)

    def put_token(self, owner: str, amount: int) -> None:
        self.accounts[str(ata(owner, USDC))] = bytes(USDC) + bytes(Pubkey.from_string(owner)) + struct.pack("<Q", amount) + bytes(93)

    def _info(self, data: bytes | None):
        return None if data is None else {"data": [base64.b64encode(data).decode(), "base64"], "lamports": 1}

    def call(self, method: str, params=None, retries: int = 3):
        self.calls.append(method)
        p = params or []
        if method == "getAccountInfo":
            if p[0] == VP.CLOCK_SYSVAR:
                return {"value": self._info(struct.pack("<QqQQq", 1, 0, 0, 0, self.now))}
            return {"value": self._info(self.accounts.get(p[0]))}
        if method == "getMultipleAccounts":
            return {"value": [self._info(self.accounts.get(k)) for k in p[0]]}
        if method == "getProgramAccounts":
            if self.gpa_fails:
                raise RuntimeError("getProgramAccounts disabled")
            disc = base58.b58decode(p[1]["filters"][0]["memcmp"]["bytes"])
            vault = base58.b58decode(p[1]["filters"][1]["memcmp"]["bytes"])
            return [{"pubkey": k, "account": self._info(d)} for k, d in self.accounts.items()
                    if d[:8] == disc and d[16:48] == vault]
        if method == "getBalance":
            return {"value": self.lamports.get(p[0], 0)}
        if method == "getLatestBlockhash":
            return {"value": {"blockhash": "EtWTRABZaYq6iMfeYKouRu166VU2xqa1wcaWoxPkrZBG"}}
        if method == "simulateTransaction":
            self.last_sim = p[0]
            return {"value": {"err": self.sim_err, "logs": self.sim_logs, "unitsConsumed": 12345}}
        if method == "getSignaturesForAddress":
            return self.sigs.get(p[0], [])
        if method == "getTransaction":
            return self.txs.get(p[0])
        raise AssertionError(f"unexpected RPC {method}")


def event(name: str, owner: str, amount: int, shares: int, vault: str = CORE) -> str:
    raw = (hashlib.sha256(f"event:{name}".encode()).digest()[:8] + bytes(Pubkey.from_string(vault))
           + bytes(Pubkey.from_string(owner)) + struct.pack("<QQ", amount, shares))
    return "Program data: " + base64.b64encode(raw).decode()


@pytest.fixture()
def env(tmp_path):
    rpc = FakeRpc()
    rpc.put(config_pda(PID)[0], "Config", {"admin": OWNER, "pricing_key": OWNER, "settler_key": OWNER,
                                           "usdc_mint": str(USDC), "treasury": OWNER, "protocol_fee_bps": 1000,
                                           "max_quote_ttl_secs": 120, "expire_grace_secs": 21600, "paused": False,
                                           "bump": 255})
    rpc.put(CORE, "Vault", vault_acc(0))
    rpc.put(FRONTIER, "Vault", vault_acc(1, total_assets=0, total_shares=0, locked=0, day_sold=0,
                                         per_token_cap_usdc=2_000_000_000, per_policy_max_usdc=500_000_000))
    db = DB(tmp_path / "t.db")
    qids = {}
    specs = [("live_open", MINT_A, 200_000_000, 6_000_000, 0, 0, 0, ZERO32),
             ("replay_payout", MINT_B, 100_000_000, 2_350_000, 4, 1, 0, "ab" * 32),
             ("replay_noevent_expired", MINT_B, 100_000_000, 2_350_000, 5, 1, 0, "cd" * 32),
             ("live_refunded", MINT_A, 50_000_000, 500_000, 5, 0, 0, ZERO32),
             ("frontier_open", MINT_A, 10_000_000, 400_000, 0, 0, 0, ZERO32)]
    for i, (name, mint, cover, prem, st, flags, code, ev) in enumerate(specs):
        qid = str(uuid.UUID(int=(0x01A2 << 112) + i + 1))
        qids[name] = qid
        db.insert("quotes", {"quote_id": qid, "created_at": NOW - 100 + i, "mint": mint, "buyer": STRANGER,
                             "tier": "core", "status": "bought", "house": 0, "flags": flags, "hazard": "0.0134",
                             "signature_hex": "aa" * 64, "symbol": "AAA" if mint == MINT_A else None})
        vault = FRONTIER if name == "frontier_open" else CORE
        rpc.put(policy_pda(uuid.UUID(qid).bytes, PID)[0], "Policy",
                policy_acc(qid, mint, cover, prem, st, flags, code, ev, vault=vault))
    # a house quote: never scanned
    db.insert("quotes", {"quote_id": str(uuid.UUID(int=99)), "created_at": NOW, "mint": MINT_B, "buyer": STRANGER,
                         "status": "quoted", "house": 1, "signature_hex": "bb" * 64})
    rpc.put(exposure_pda(CORE, MINT_A, PID)[0], "TokenExposure",
            {"open_cover": 200_000_000, "vault": CORE, "token_mint": MINT_A, "bump": 1})
    rpc.put(exposure_pda(CORE, MINT_B, PID)[0], "TokenExposure",
            {"open_cover": 0, "vault": CORE, "token_mint": MINT_B, "bump": 1})
    chain = SimpleNamespace(cluster="localnet", rpc=rpc, pid=PID, usdc_mint=USDC, treasury=None)
    s = SimpleNamespace(chain=chain, db=db, pid=PID, pricing=SimpleNamespace(pubkey_b58=OWNER),
                        settler=SimpleNamespace(pubkey_b58=OWNER))
    app = FastAPI()
    app.include_router(VP.build_router(lambda: s))
    return SimpleNamespace(rpc=rpc, db=db, s=s, client=TestClient(app), qids=qids)


def put_position(rpc: FakeRpc, shares: int, last_deposit_ts: int, owner: str = OWNER, tier: int = 0) -> str:
    vk = vault_pda(tier, PID)[0]
    key = str(position_pda(vk, owner, PID)[0])
    rpc.put(key, "Position", {"owner": owner, "vault": str(vk), "shares": shares, "bump": 1,
                              "last_deposit_ts": last_deposit_ts})
    return key


# ---------------------------------------------------------------------------------------------- constants and math
def test_constants_match_the_rust_source():
    src = (ROOT / "programs" / "lifeline" / "src" / "constants.rs").read_text(encoding="utf-8")

    def const(name):
        return int(re.search(rf"pub const {name}: \w+ = ([\d_]+);", src).group(1).replace("_", ""))
    assert const("WITHDRAW_COOLDOWN_SECS") == VP.WITHDRAW_COOLDOWN_SECS
    assert const("VIRTUAL_SHARES") == VP.VIRTUAL_SHARES
    assert const("VIRTUAL_ASSETS") == VP.VIRTUAL_ASSETS
    assert const("BPS_DENOM") == VP.BPS_DENOM
    assert const("SECS_PER_DAY") == VP.SECS_PER_DAY
    errs = (ROOT / "programs" / "lifeline" / "src" / "error.rs").read_text(encoding="utf-8")
    names = re.findall(r"^\s+(\w+), // (\d+)", errs, re.M)
    assert names and all(VP.PROGRAM_ERRORS[int(c)]["name"] == n for n, c in names)


def test_share_math_matches_the_program_tests():
    # math.rs unit tests
    assert VP.shares_for_deposit(1_000_000, 0, 0) == 1_000_000_000_000
    assert VP.assets_for_shares(1_000_000_000_000, 1_000_000, 1_000_000_000_000) == 1_000_000
    assert VP.share_price_micro(0, 0) == 1_000_000
    # t_vault.rs withdraw_breaching_locked_capital: 1,000 deposited, 200 cover locked, premium 6 (net 5.40)
    ta, ts, locked = 1_005_400_000, VP.shares_for_deposit(1_000_000_000, 0, 0), 200_000_000
    s = VP.max_withdrawable_shares(ts, ta, ts, locked)
    assert VP.assets_for_shares(s, ta, ts) <= ta - locked < VP.assets_for_shares(s + 1, ta, ts)
    assert VP.assets_for_shares(s, ta, ts) == 805_400_000
    # all shares when nothing is locked
    assert VP.max_withdrawable_shares(ts, ta, ts, 0) == ts
    # a target amount never pays more than free capital
    sh = VP.shares_for_amount(805_400_000, ts, ta, ts, locked)
    assert VP.assets_for_shares(sh, ta, ts) <= ta - locked


def test_caps_follow_buy_policy():
    v = vault_acc(0, day_index=NOW // 86400 - 1, day_sold=999)   # sold on another day -> 0 today
    c = VP.caps(v, NOW, [{"open_cover": 200_000_000, "token_mint": MINT_A}], [{"cover": 200_000_000}])
    rows = {r["key"]: r for r in c["rows"]}
    assert rows["day"]["used"] == 0 and rows["day"]["cap"] == 1_005_400_000 * 2500 // 10000
    assert rows["utilization"]["cap"] == 1_005_400_000 * 8000 // 10000 and rows["utilization"]["used"] == 200_000_000
    assert rows["token"]["mint"] == MINT_A and rows["policy"]["program_error"] == 6008
    assert [r["program_error"] for r in c["rows"]] == [6008, 6009, 6010, 6011]
    assert [r["quote_code"] for r in c["rows"]] == [4002, 4006, 4008, 4009]
    assert c["largest_new_policy"] == min(1_000_000_000, 5_000_000_000, 251_350_000, 804_320_000 - 200_000_000)


def test_parse_program_error():
    assert VP.parse_program_error({"InstructionError": [0, {"Custom": 6012}]}) == 6012
    assert VP.parse_program_error("Transaction simulation failed: custom program error: 0x1770") == 6000
    assert VP.parse_program_error("nothing") is None


# ---------------------------------------------------------------------------------------------- state and page
def test_state_reads_vault_caps_exposure_and_pnl(env):
    st = env.client.get("/web/api/vaults/state?tier=core").json()
    assert st["available"] and st["now"] == NOW and st["now_source"] == "Clock sysvar"
    v = st["vault"]
    assert v["free"] == 1_005_400_000 - 200_000_000 and v["pubkey"] == CORE
    assert v["share_price_micro"] == VP.share_price_micro(1_005_400_000, 1_000_000_000_000_000)
    assert [x["name"] for x in st["vaults"]] == ["core", "frontier"]
    assert st["policies_read"] == 4 and st["open_policies"] == 1          # frontier policy excluded
    exp = {e["mint"]: e for e in st["exposure"]}
    assert exp[MINT_A]["open_cover"] == 200_000_000 and exp[MINT_A]["kinds"] == ["LIVE"] and exp[MINT_A]["symbol"] == "AAA"
    assert exp[MINT_B]["kinds"] == ["REPLAY"] and exp[MINT_B]["statuses"] == {"CLAIMED": 1, "NO_EVENT → EXPIRED": 1}
    p = st["pnl"]
    net = lambda prem: prem - prem * 1000 // 10000  # noqa: E731
    assert p["live"]["premiums_net"] == net(6_000_000) and p["live"]["refunds"] == net(500_000)
    assert p["replay"]["premiums_net"] == 2 * net(2_350_000) and p["replay"]["payouts"] == 100_000_000
    assert p["total"]["net"] == net(6_000_000) + 2 * net(2_350_000) - 100_000_000


def test_exposure_falls_back_to_book_mints_without_get_program_accounts(env):
    env.rpc.gpa_fails = True
    st = env.client.get("/web/api/vaults/state?tier=core&fresh=1").json()
    assert {e["mint"] for e in st["exposure"]} == {MINT_A, MINT_B}
    assert {e["mint"]: e["open_cover"] for e in st["exposure"]}[MINT_A] == 200_000_000


def test_page_renders_risks_numbers_and_attribution(env):
    r = env.client.get("/vaults")
    assert r.status_code == 200
    h = r.text
    for s in ("What can go wrong with your deposit.", "6012 InsufficientFreeCapital", "6016 TooEarly · 86,400 s",
              "Caps on every purchase", "Exposure per token", "1,005.40", "805.40", "Data by CoinGecko API",
              "REPLAY", "/static/js/vaults.js", "/static/css/vaults.css", "6008 · 4002", "expire_grace 21,600 s"):
        assert s in h, s
    assert h.index("What can go wrong") < h.index("Where the capital is right now")   # risks first
    assert env.client.get("/vaults?tier=frontier").status_code == 200
    assert env.client.get("/vaults?tier=nonsense").status_code == 200   # falls back to core


def test_page_without_rpc_shows_no_actions(env):
    env.s.chain = SimpleNamespace(cluster="fake", pid=PID, usdc_mint=USDC, vaults=lambda: [])
    h = env.client.get("/vaults?fresh=1").text
    assert "Vault state is not available" in h and "vaults.js" not in h and "vx-dep-btn" not in h
    r = env.client.post("/web/api/vaults/deposit-tx", json={"owner": OWNER, "amount_usdc": 1})
    assert r.status_code == 501


# ---------------------------------------------------------------------------------------------- position
def test_position_cooldown_and_withdrawable(env):
    put_position(env.rpc, 500_000_000_000_000, NOW - 3600)
    p = env.client.get(f"/web/api/vaults/position?owner={OWNER}&history=0").json()
    assert p["blocked_by"] == "cooldown" and p["withdrawable_amount"] == 0
    assert p["unlock_at"] == NOW - 3600 + 86400 and p["cooldown_left"] == 86400 - 3600
    assert p["value"] == VP.assets_for_shares(500_000_000_000_000, 1_005_400_000, 1_000_000_000_000_000)
    put_position(env.rpc, 1_000_000_000_000_000, NOW - 90_000)     # all shares, cooldown over, 200 locked
    p = env.client.get(f"/web/api/vaults/position?owner={OWNER}&history=0").json()
    assert p["blocked_by"] == "partly_locked" and 0 < p["withdrawable_amount"] <= 805_400_000
    assert p["withdrawable_shares"] < p["shares"]


def test_position_history_from_program_events(env):
    key = put_position(env.rpc, 1_000_000_000_000_000, NOW - 90_000)
    env.rpc.sigs[key] = [{"signature": "sigA", "err": None, "blockTime": NOW - 90_000}]
    env.rpc.txs["sigA"] = {"meta": {"logMessages": [event("Deposited", OWNER, 1_000_000_000, 1_000_000_000_000_000)]}}
    p = env.client.get(f"/web/api/vaults/position?owner={OWNER}").json()
    h = p["history"]
    assert h["complete"] and h["deposited"] == 1_000_000_000 and h["pnl"] == p["value"] - 1_000_000_000
    # a missing deposit (RPC without full history) -> no P&L claimed
    put_position(env.rpc, 1_500_000_000_000_000, NOW - 90_000)
    h = env.client.get(f"/web/api/vaults/position?owner={OWNER}").json()["history"]
    assert not h["complete"] and "pnl" not in h


def test_position_rejects_bad_owner(env):
    assert env.client.get("/web/api/vaults/position?owner=nope").status_code == 400


# ---------------------------------------------------------------------------------------------- deposit
def _decode(tx_b64: str) -> Transaction:
    return Transaction.from_bytes(base64.b64decode(tx_b64))


def test_deposit_builds_the_real_instruction(env):
    env.rpc.put_token(OWNER, 500_000_000)
    r = env.client.post("/web/api/vaults/deposit-tx", json={"owner": OWNER, "tier": "core", "amount_usdc": 200_000_000})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["shares"] == VP.shares_for_deposit(200_000_000, 1_005_400_000, 1_000_000_000_000_000)
    tx = _decode(d["transaction"])
    keys = [str(k) for k in tx.message.account_keys]
    assert str(tx.message.account_keys[0]) == OWNER
    ix = tx.message.instructions[-1]
    want = IX.deposit(OWNER, USDC, 0, 200_000_000, PID)
    assert keys[ix.program_id_index] == str(PID) and bytes(ix.data) == bytes(want.data)
    assert [keys[i] for i in ix.accounts] == [str(m.pubkey) for m in want.accounts]
    assert env.rpc.last_sim == d["transaction"] and d["simulation"]["ok"]


def test_deposit_errors_are_mapped(env):
    r = env.client.post("/web/api/vaults/deposit-tx", json={"owner": OWNER, "amount_usdc": 200_000_000})
    assert r.status_code == 409 and "faucet" in r.json()["error"]                      # no test USDC
    env.rpc.put_token(OWNER, 500_000_000)
    r = env.client.post("/web/api/vaults/deposit-tx", json={"owner": OWNER, "amount_usdc": 0})
    assert r.status_code == 400 and r.json()["program_error"]["code"] == 6019
    env.rpc.sim_err = {"InstructionError": [0, {"Custom": 6000}]}
    r = env.client.post("/web/api/vaults/deposit-tx", json={"owner": OWNER, "amount_usdc": 1_000_000})
    j = r.json()
    assert r.status_code == 409 and j["program_error"]["name"] == "Paused" and "hint" in j["program_error"]
    env.rpc.sim_err = "AccountNotFound"
    r = env.client.post("/web/api/vaults/deposit-tx", json={"owner": OWNER, "amount_usdc": 1_000_000})
    assert r.status_code == 409 and "no SOL" in r.json()["error"]
    assert env.client.post("/web/api/vaults/deposit-tx", json={"owner": OWNER, "tier": "x", "amount_usdc": 1}).status_code == 400


def test_deposit_blocked_while_paused(env):
    env.rpc.put(config_pda(PID)[0], "Config", {"admin": OWNER, "pricing_key": OWNER, "settler_key": OWNER,
                                               "usdc_mint": str(USDC), "treasury": OWNER, "protocol_fee_bps": 1000,
                                               "max_quote_ttl_secs": 120, "expire_grace_secs": 21600, "paused": True,
                                               "bump": 255})
    env.rpc.put_token(OWNER, 500_000_000)
    r = env.client.post("/web/api/vaults/deposit-tx", json={"owner": OWNER, "amount_usdc": 1_000_000})
    assert r.status_code == 409 and r.json()["program_error"]["code"] == 6000


# ---------------------------------------------------------------------------------------------- withdraw
def test_withdraw_requires_a_position_and_the_cooldown(env):
    r = env.client.post("/web/api/vaults/withdraw-tx", json={"owner": OWNER, "max": True})
    assert r.status_code == 404
    put_position(env.rpc, 10**15, NOW - 10)
    r = env.client.post("/web/api/vaults/withdraw-tx", json={"owner": OWNER, "max": True})
    j = r.json()
    assert r.status_code == 409 and j["program_error"]["code"] == 6016 and j["unlock_at"] == NOW - 10 + 86400


def test_withdraw_only_free_capital(env):
    put_position(env.rpc, 10**15, NOW - 90_000)
    r = env.client.post("/web/api/vaults/withdraw-tx", json={"owner": OWNER, "amount_usdc": 900_000_000})
    assert r.status_code == 409 and r.json()["program_error"]["code"] == 6012
    r = env.client.post("/web/api/vaults/withdraw-tx", json={"owner": OWNER, "shares": 10**15 + 1})
    assert r.status_code == 409 and r.json()["program_error"]["code"] == 6023
    r = env.client.post("/web/api/vaults/withdraw-tx", json={"owner": OWNER, "max": True})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["amount"] <= 805_400_000 and d["shares"] == VP.max_withdrawable_shares(10**15, 1_005_400_000, 10**15, 200_000_000)
    tx = _decode(d["transaction"])
    keys = [str(k) for k in tx.message.account_keys]
    ix = tx.message.instructions[-1]
    want = IX.withdraw(OWNER, USDC, 0, d["shares"], PID)
    assert bytes(ix.data) == bytes(want.data) and [keys[i] for i in ix.accounts] == [str(m.pubkey) for m in want.accounts]
    r = env.client.post("/web/api/vaults/withdraw-tx", json={"owner": OWNER, "amount_usdc": 100_000_000})
    d = r.json()
    assert r.status_code == 200 and d["amount"] >= 100_000_000 and d["amount"] - 100_000_000 <= 1


def test_withdraw_simulation_error_is_mapped(env):
    put_position(env.rpc, 10**15, NOW - 90_000)
    env.rpc.sim_err = {"InstructionError": [1, {"Custom": 6012}]}
    r = env.client.post("/web/api/vaults/withdraw-tx", json={"owner": OWNER, "amount_usdc": 1_000_000})
    j = r.json()
    assert r.status_code == 409 and j["program_error"]["name"] == "InsufficientFreeCapital"
    assert "simulated before signing" in j["error"]
