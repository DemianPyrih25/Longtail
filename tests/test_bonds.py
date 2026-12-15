"""P1 creator bonds (docs/CONTRACTS.md section 8): badge math, creator proof, instruction builders, the BONDED
quote path through the service, the settler/claim/expire transactions and the /bonds page with its JSON helpers.
The program side is covered by the LiteSVM tests in programs/lifeline/tests/suite/t_bond.rs."""
from __future__ import annotations

import base64
import struct
import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from solders.hash import Hash
from solders.keypair import Keypair
from solders.pubkey import Pubkey
from solders.transaction import Transaction

from lifeline import bonds as B
from lifeline.api.app import create_app
from lifeline.api.db import DB
from lifeline.api.service import Service
from lifeline.chain import accounts as A
from lifeline.chain import ix as IX
from lifeline.chain.client import LifelineChain
from lifeline.chain.fake import fake_from_signers
from lifeline.codec.keys import Signer
from lifeline.codec.messages import FLAG_BONDED, FLAG_REPLAY, QuoteFields, sign_quote, sign_verdict, VerdictFields
from lifeline.codec.pda import (
    ata, bond_cover_pda, bond_pda, bond_usdc_pda, config_pda, exposure_pda, policy_pda, vault_pda, vault_usdc_pda,
)
from tests.test_api_service import BUYER, MINT, T0, FakeReserves, FakeResolver, fake_price

PID = Pubkey.from_string("FqqS8sjGb2Durn8z1z115DK4AzD9RuScwjZM4axdU2T2")
USDC = 1_000_000


# ------------------------------------------------------------------ badge math
def test_bonded_bps_and_label():
    assert B.bonded_bps(0, 5_000 * USDC) == 0
    assert B.bonded_bps(50 * USDC, 5_000 * USDC) == 100          # 1%
    assert B.bonded_bps(2_500 * USDC, 5_000 * USDC) == 5_000
    assert B.bonded_bps(9_000 * USDC, 5_000 * USDC) == 10_000    # capped at 100%
    assert B.bonded_bps(10 * USDC, 0) == 0                       # no cap known
    assert B.bonded_bps(1, 5_000 * USDC) == 0                    # rounds down
    assert B.badge_label(0) == "Bonded 0%"
    assert B.badge_label(40) == "Bonded <1%"
    assert B.badge_label(4_999) == "Bonded 49%"
    assert B.badge_label(10_000) == "Bonded 100%"


def test_bond_summary_split_matches_program_rule():
    bond = {"token_mint": MINT, "owner": BUYER, "amount": 60 * USDC, "reserved": 40 * USDC, "paid_total": 0,
            "posted_total": 60 * USDC, "last_post_ts": T0, "pubkey": "x"}
    s = B.bond_summary(bond, 300 * USDC, cover=50 * USDC)
    assert s["free"] == 20 * USDC
    assert s["bonded_bps"] == 666 and s["label"] == "Bonded 6%"
    assert s["for_cover"] == {"cover": 50 * USDC, "from_bond": 20 * USDC, "from_vault": 30 * USDC,
                              "policy_bonded_bps": 4_000}
    assert s["withdraw_after"] == T0 + 86_400
    assert B.bond_summary(None, 300 * USDC) == {"exists": False, "bonded_bps": 0, "label": None}
    assert B.bond_part(10, 0) == 0 and B.bond_part(10, 99) == 10


# ------------------------------------------------------------------ creator proof
class MintRpc:
    def __init__(self, mint_authority: str | None, update_authority: str | None, fail: bool = False):
        self.ma, self.ua, self.fail = mint_authority, update_authority, fail

    def call(self, method, params):
        if self.fail:
            raise RuntimeError("down")
        key = params[0]
        if key == MINT:
            data = (struct.pack("<I", 1) + bytes(Pubkey.from_string(self.ma))) if self.ma else struct.pack("<I", 0) + bytes(32)
            data += bytes(82 - len(data))
        elif key == str(B.metadata_pda(MINT)) and self.ua:
            data = bytes([4]) + bytes(Pubkey.from_string(self.ua)) + bytes(Pubkey.from_string(MINT)) + bytes(100)
        else:
            return {"value": None}
        return {"value": {"data": [base64.b64encode(data).decode(), "base64"]}}


def test_creator_proof_rule():
    poster = str(Pubkey.new_unique())
    other = str(Pubkey.new_unique())
    assert B.creator_proof(MINT, poster, MintRpc(poster, other)) | {} == {
        "verified": True, "role": "mint authority", "mint_authority": poster, "update_authority": other, "checked": True}
    p = B.creator_proof(MINT, poster, MintRpc(None, poster))
    assert p["verified"] and p["role"] == "metadata update authority"
    # pump.fun-like: mint authority revoked, metadata update authority = the launchpad -> not proven
    p = B.creator_proof(MINT, poster, MintRpc(None, other))
    assert not p["verified"] and p["role"] is None and p["checked"]
    p = B.creator_proof(MINT, poster, MintRpc(None, None))
    assert not p["verified"] and p["update_authority"] is None
    p = B.creator_proof(MINT, poster, MintRpc(poster, None, fail=True))
    assert not p["verified"] and not p["checked"] and "error" in p
    assert not B.creator_proof(MINT, poster, None)["verified"]


# ------------------------------------------------------------------ instruction builders
def _quote(flags=FLAG_BONDED):
    return QuoteFields(quote_id=uuid.UUID("0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b").bytes, buyer=str(Pubkey.new_unique()),
                       token_mint=MINT, vault=vault_pda(0, PID)[0], cover_usdc=50 * USDC, premium_usdc=USDC,
                       issued_at=T0, expires_at=T0 + 90, terms_commit=b"\x11" * 32, flags=flags,
                       model_version="1.1.0")


def test_buy_policy_bonded_builder():
    q = _quote()
    usdc, treasury = Pubkey.new_unique(), Pubkey.new_unique()
    plain = IX.buy_policy(q, usdc, treasury, PID)
    ix = IX.buy_policy_bonded(q, usdc, treasury, PID)
    assert bytes(ix.data)[:8] == IX.discriminator("buy_policy_bonded")
    assert bytes(ix.data)[8:] == bytes(plain.data)[8:], "same instruction data as buy_policy"
    keys = [m.pubkey for m in ix.accounts]
    assert keys[:12] == [m.pubkey for m in plain.accounts], "same 12 accounts first"
    pol = policy_pda(q.quote_id, PID)[0]
    assert keys[12:] == [bond_pda(MINT, PID)[0], bond_cover_pda(pol, PID)[0]]
    assert ix.accounts[12].is_writable and ix.accounts[13].is_writable


def test_post_withdraw_resolve_builders():
    owner, usdc = Pubkey.new_unique(), Pubkey.new_unique()
    bond = bond_pda(MINT, PID)[0]
    ix = IX.post_bond(owner, usdc, MINT, 25 * USDC, PID)
    assert bytes(ix.data) == IX.discriminator("post_bond") + struct.pack("<Q", 25 * USDC)
    assert [m.pubkey for m in ix.accounts][:7] == [owner, config_pda(PID)[0], Pubkey.from_string(MINT), usdc, bond,
                                                   bond_usdc_pda(bond, PID)[0], ata(owner, usdc)]
    ix = IX.withdraw_bond(owner, usdc, MINT, 7, PID)
    assert bytes(ix.data) == IX.discriminator("withdraw_bond") + struct.pack("<Q", 7)
    assert ix.accounts[2].pubkey == bond and ix.accounts[4].pubkey == ata(owner, usdc)
    pol, vault = Pubkey.new_unique(), vault_pda(0, PID)[0]
    ix = IX.resolve_bond(owner, pol, vault, MINT, PID)
    assert bytes(ix.data) == IX.discriminator("resolve_bond")
    assert [m.pubkey for m in ix.accounts][:7] == [owner, pol, bond_cover_pda(pol, PID)[0], bond,
                                                   bond_usdc_pda(bond, PID)[0], vault, vault_usdc_pda(vault, PID)[0]]


def test_bond_account_layouts_roundtrip():
    b = {"token_mint": MINT, "owner": BUYER, "bond_usdc": str(Pubkey.new_unique()), "amount": 5, "reserved": 3,
         "paid_total": 1, "posted_total": 9, "last_post_ts": -2, "bump": 254, "bond_usdc_bump": 253}
    assert A.decode("Bond", A.encode("Bond", b)) == b
    assert len(A.encode("Bond", b)) == 8 + 32 * 3 + 8 * 5 + 2
    bc = {"policy": str(Pubkey.new_unique()), "bond": MINT, "vault": BUYER, "amount": 4, "status": 1,
          "resolved_at": 77, "bump": 250}
    assert A.decode("BondCover", A.encode("BondCover", bc)) == bc
    assert len(A.encode("BondCover", bc)) == 8 + 32 * 3 + 8 + 1 + 8 + 1


# ------------------------------------------------------------------ LifelineChain transactions (no network)
class RecRpc:
    """Records sent instructions; serves accounts from a dict."""

    def __init__(self, accounts: dict[str, bytes] | None = None):
        self.accounts = accounts or {}
        self.sent: list = []

    def account_data(self, pubkey):
        return self.accounts.get(str(pubkey))

    def account_datas(self, keys):
        return [self.accounts.get(str(k)) for k in keys]

    def blockhash(self):
        return Hash.default()

    def send(self, ixs, signers, **kw):
        self.sent.append(ixs)
        return "sig"


def _chain(accounts=None):
    relayer = Signer.generate()
    rpc = RecRpc(accounts)
    c = LifelineChain(rpc=rpc, relayer=relayer, config={"program_id": str(PID), "usdc_mint": str(Pubkey.new_unique()),
                                                         "treasury": str(Pubkey.new_unique())})
    return c, rpc, relayer


def _cover_bytes(policy, status=0, amount=40 * USDC):
    return A.encode("BondCover", {"policy": str(policy), "bond": str(bond_pda(MINT, PID)[0]),
                                  "vault": str(vault_pda(0, PID)[0]), "amount": amount, "status": status,
                                  "resolved_at": 0, "bump": 255})


def _ix_names(ixs):
    names = {IX.discriminator(n): n for n in IX.ACCOUNTS}
    return [names.get(bytes(i.data)[:8], str(i.program_id)[:8]) for i in ixs]


def test_settle_and_expire_append_resolve_bond_only_when_reserved():
    pricing, settler = Signer.generate(), Signer.generate()
    pol = policy_pda(_quote().quote_id, PID)[0]
    v = VerdictFields(verdict=1, code=0, rule_version="1.0.0", decided_at=T0, evidence_commit=b"\x01" * 32)
    from lifeline import cluster
    signed = sign_verdict(v, pol, settler, PID, cluster.genesis())
    vault = str(vault_pda(0, PID)[0])

    c, rpc, _ = _chain()
    c.settle(str(pol), vault, MINT, v, signed)
    assert _ix_names(rpc.sent[-1])[1:] == ["settle_policy"], "no BondCover: P0 transaction unchanged"
    c.expire(str(pol), BUYER, vault, MINT)
    assert _ix_names(rpc.sent[-1]) == ["expire"]

    c, rpc, _ = _chain({str(bond_cover_pda(pol, PID)[0]): _cover_bytes(pol)})
    c.settle(str(pol), vault, MINT, v, signed)
    assert _ix_names(rpc.sent[-1])[1:] == ["settle_policy", "resolve_bond"]
    c.expire(str(pol), BUYER, vault, MINT)
    assert _ix_names(rpc.sent[-1]) == ["expire", "resolve_bond"]

    c, rpc, _ = _chain({str(bond_cover_pda(pol, PID)[0]): _cover_bytes(pol, status=1)})
    c.settle(str(pol), vault, MINT, v, signed)
    assert _ix_names(rpc.sent[-1])[1:] == ["settle_policy"], "already resolved: nothing appended"
    del pricing


def test_claim_tx_never_carries_resolve_bond():
    # claim pays the full cover either way; resolve_bond in it would race the service's bond sweeper (6031)
    pol = policy_pda(_quote().quote_id, PID)[0]
    vault = str(vault_pda(0, PID)[0])
    names = {IX.discriminator(n): n for n in IX.ACCOUNTS}
    for accounts in ({str(bond_cover_pda(pol, PID)[0]): _cover_bytes(pol)}, None):
        c, _, _ = _chain(accounts)
        tx = Transaction.from_bytes(base64.b64decode(c.claim_tx(BUYER, str(pol), vault, MINT)))
        assert [names.get(bytes(i.data)[:8], "other") for i in tx.message.instructions] == ["other", "claim"]


def test_relayer_resolve_bond_sends_one_instruction():
    pol = policy_pda(_quote().quote_id, PID)[0]
    c, rpc, relayer = _chain()
    assert c.resolve_bond(str(pol), str(vault_pda(0, PID)[0]), MINT) == "sig"
    assert _ix_names(rpc.sent[-1]) == ["resolve_bond"]
    assert rpc.sent[-1][0].accounts[0].pubkey == relayer.solders().pubkey()


def test_bonded_buy_tx_fits_the_size_limit():
    pricing = Signer.generate()
    c, _, _ = _chain()
    buyer = Keypair()
    q = _quote()
    q = QuoteFields(**{**q.__dict__, "buyer": str(buyer.pubkey())})
    from lifeline import cluster
    signed = sign_quote(q, pricing, PID, cluster.genesis())
    raw = base64.b64decode(c.buy_tx(q, signed))
    tx = Transaction.from_bytes(raw)
    names = {IX.discriminator(n): n for n in IX.ACCOUNTS}
    assert [names.get(bytes(i.data)[:8], "ed25519") for i in tx.message.instructions] == ["ed25519", "buy_policy_bonded"]
    assert len(raw) <= 1232, len(raw)
    q0 = QuoteFields(**{**q.__dict__, "flags": 0})
    tx0 = Transaction.from_bytes(base64.b64decode(c.buy_tx(q0, sign_quote(q0, pricing, PID, cluster.genesis()))))
    assert [names.get(bytes(i.data)[:8], "other") for i in tx0.message.instructions][-1] == "buy_policy"


# ------------------------------------------------------------------ service + web
@pytest.fixture
def env():
    e = SimpleNamespace(now=T0)
    pricing, settler = Signer.generate(), Signer.generate()
    chain = fake_from_signers(pricing, settler)
    chain.now = lambda: e.now
    e.rpc = None
    e.svc = Service(DB(":memory:"), chain, fake_price, pricing, settler, resolver=FakeResolver(),
                    reserves=FakeReserves(), rpc_factory=lambda: e.rpc)
    e.chain = chain
    app = create_app(e.svc, loops=False)        # create_app registers /bonds since the P1 integration
    e.client = TestClient(app)
    return e


def test_quote_without_bond_is_unchanged(env):
    q = env.svc.create_quote(MINT, BUYER, 50 * USDC, now=env.now)
    assert q["ok"] and q["quote"]["flags"] & FLAG_BONDED == 0
    assert q["quote"]["bond"] is None


def test_quote_on_bonded_token_is_flagged_and_reserves(env):
    creator = str(Pubkey.new_unique())
    env.chain.simulate_post_bond(creator, MINT, 30 * USDC, at=env.now)
    q = env.svc.create_quote(MINT, BUYER, 50 * USDC, now=env.now)
    assert q["ok"] and q["quote"]["flags"] & FLAG_BONDED
    b = q["quote"]["bond"]
    assert b["for_cover"] == {"cover": 50 * USDC, "from_bond": 30 * USDC, "from_vault": 20 * USDC,
                              "policy_bonded_bps": 6_000}
    # the signed message carries the flag; the backend-built tx calls buy_policy_bonded
    assert bytes.fromhex(q["signed"]["message_hex"])[261] & FLAG_BONDED
    tx = Transaction.from_bytes(base64.b64decode(q["transaction"]))
    assert any(bytes(i.data)[:8] == IX.discriminator("buy_policy_bonded") for i in tx.message.instructions)
    env.chain.simulate_wallet_submit(uuid.UUID(q["quote_id"]).bytes, at=env.now)
    assert env.chain.bond(MINT)["reserved"] == 30 * USDC
    # bond exhausted: the next quote is not flagged
    q2 = env.svc.create_quote(MINT, BUYER, 50 * USDC, now=env.now)
    assert q2["quote"]["flags"] & FLAG_BONDED == 0
    assert q2["quote"]["bond"]["for_cover"]["from_bond"] == 0


def test_house_quotes_are_never_flagged(env):
    env.chain.simulate_post_bond(str(Pubkey.new_unique()), MINT, 30 * USDC, at=env.now)
    q = env.svc.create_quote(MINT, BUYER, 50 * USDC, now=env.now, house=True)
    assert q["ok"] and q["quote"]["flags"] & FLAG_BONDED == 0 and q["quote"]["bond"] is None


def test_quote_survives_a_bond_read_failure(env):
    def boom(_mint):
        raise RuntimeError("rpc down")
    env.chain.bond = boom
    q = env.svc.create_quote(MINT, BUYER, 50 * USDC, now=env.now)
    assert q["ok"] and q["quote"]["flags"] & FLAG_BONDED == 0


def test_bonds_page_and_api(env):
    r = env.client.get("/bonds")
    assert r.status_code == 200
    assert "First loss sits with the bond." in r.text and "/static/js/bonds.js" in r.text
    assert "Data by CoinGecko API" in r.text      # base footer

    r = env.client.get(f"/web/api/bonds/{MINT}?cover={50 * USDC}")
    assert r.status_code == 200 and r.json()["exists"] is False

    creator = str(Pubkey.new_unique())
    env.chain.simulate_post_bond(creator, MINT, 100 * USDC, at=env.now)
    d = env.client.get(f"/web/api/bonds/{MINT}?cover={50 * USDC}").json()
    assert d["exists"] and d["owner"] == creator and d["free"] == 100 * USDC
    assert d["per_token_cap"] == 5_000 * USDC and d["bonded_bps"] == 200 and d["label"] == "Bonded 2%"
    assert d["for_cover"]["from_bond"] == 50 * USDC
    assert d["creator"]["verified"] is False         # no mainnet RPC configured: never claimed

    lst = env.client.get("/web/api/bonds?fresh=1").json()
    assert lst["count"] == 1 and lst["bonds"][0]["token_mint"] == MINT

    q = env.svc.create_quote(MINT, BUYER, 50 * USDC, now=env.now)
    env.chain.simulate_wallet_submit(uuid.UUID(q["quote_id"]).bytes, at=env.now)
    pol = q["policy_pda"]
    other = str(Pubkey.new_unique())
    b = env.client.get(f"/web/api/bonds/badges?mints={MINT},{other}&policies={pol}").json()
    assert set(b["mints"]) == {MINT} and b["mints"][MINT]["label"] == "Bonded 1%"
    assert b["policies"][pol] == {"amount": 50 * USDC, "status": "reserved", "resolved_at": None,
                                  "pubkey": str(bond_cover_pda(pol, env.chain.pid)[0]),
                                  "bond": str(bond_pda(MINT, env.chain.pid)[0])}
    assert env.client.get("/web/api/bonds/badges?mints=nope").status_code == 400


def test_bonds_page_shows_verified_creator_only_when_proven(env):
    creator = str(Pubkey.new_unique())
    env.chain.simulate_post_bond(creator, MINT, 20 * USDC, at=env.now)
    env.rpc = MintRpc(None, creator)
    d = env.client.get(f"/web/api/bonds/{MINT}").json()
    assert d["creator"]["verified"] and d["creator"]["role"] == "metadata update authority"


def test_bond_tx_endpoint(env):
    owner = str(Pubkey.new_unique())
    r = env.client.post("/web/api/bonds/tx", json={"action": "post", "owner": owner, "mint": MINT,
                                                   "amount_usdc": 25 * USDC})
    assert r.status_code == 200
    tx = Transaction.from_bytes(base64.b64decode(r.json()["transaction"]))
    assert bytes(tx.message.instructions[-1].data) == IX.discriminator("post_bond") + struct.pack("<Q", 25 * USDC)

    bad = env.client.post("/web/api/bonds/tx", json={"action": "post", "owner": owner, "mint": MINT,
                                                     "amount_usdc": USDC})
    assert bad.status_code == 400
    assert env.client.post("/web/api/bonds/tx", json={"action": "burn", "owner": owner, "mint": MINT,
                                                      "amount_usdc": 25 * USDC}).status_code == 400
    assert env.client.post("/web/api/bonds/tx", json={"action": "withdraw", "owner": owner, "mint": MINT,
                                                      "amount_usdc": USDC}).status_code == 404

    env.chain.simulate_post_bond(owner, MINT, 30 * USDC, at=env.now)
    other = str(Pubkey.new_unique())
    assert env.client.post("/web/api/bonds/tx", json={"action": "post", "owner": other, "mint": MINT,
                                                      "amount_usdc": 25 * USDC}).status_code == 409
    assert env.client.post("/web/api/bonds/tx", json={"action": "withdraw", "owner": other, "mint": MINT,
                                                      "amount_usdc": USDC}).status_code == 403
    # cooldown measured against the wall clock: the fake bond was posted at T0 (long ago) -> allowed
    ok = env.client.post("/web/api/bonds/tx", json={"action": "withdraw", "owner": owner, "mint": MINT,
                                                    "amount_usdc": 30 * USDC})
    assert ok.status_code == 200
    assert env.client.post("/web/api/bonds/tx", json={"action": "withdraw", "owner": owner, "mint": MINT,
                                                      "amount_usdc": 31 * USDC}).status_code == 409


def test_badge_script_wired_on_book_and_protect(env):
    assert "/static/js/bond_badge.js" in env.client.get("/protect").text
    assert 'id="q-bond"' in env.client.get("/protect").text
    assert "/static/js/bond_badge.js" in env.client.get("/book").text
    assert env.client.get("/static/js/bond_badge.js").status_code == 200
    assert env.client.get("/static/js/bonds.js").status_code == 200


def test_bonded_flag_bit():
    # bit2; buy_policy_bonded refuses REPLAY | BONDED (5) onchain, see t_bond.rs buy_bonded_rejects_the_replay_flag
    assert FLAG_BONDED == 4 and FLAG_REPLAY | FLAG_BONDED == 5


# ------------------------------------------------------------------ bond sweeper (settled policy, bond still reserved)
def _bonded_policy(env, verdicts):
    """A BONDED policy bought and confirmed on the fake chain; the fake settle never resolves the bond itself."""
    creator = str(Pubkey.new_unique())
    env.chain.simulate_post_bond(creator, MINT, 30 * USDC, at=env.now)
    q = env.svc.create_quote(MINT, BUYER, 50 * USDC, now=env.now)
    assert q["ok"] and q["quote"]["flags"] & FLAG_BONDED
    sig = env.chain.simulate_wallet_submit(uuid.UUID(q["quote_id"]).bytes, at=env.now)
    env.svc.confirm_policy(q["quote_id"], sig, now=env.now)
    env.svc.resolver.script[MINT] = verdicts
    return q


def test_sweeper_releases_a_bond_left_reserved_after_no_event(env):
    q = _bonded_policy(env, [(2, 0)])
    pol = q["policy_pda"]
    assert env.chain.bond(MINT)["reserved"] == 30 * USDC
    env.now = T0 + 86_400 + 15 * 60
    out = env.svc.settle_once(now=env.now)
    assert any(o.get("verdict") == "NO_EVENT" and o.get("posted") for o in out)
    assert any(o.get("bond_resolved") is True for o in out), out
    assert env.chain.bond_cover(pol)["status"] == 2 and env.chain.bond(MINT)["reserved"] == 0
    assert env.svc.db.meta_get(f"bond_resolved:{q['quote_id']}") == "1"
    # done once: the next loop neither reads nor sends again
    n = len(env.chain.sent)
    env.now += 60
    assert not any("bond_resolved" in o for o in env.svc.settle_once(now=env.now))
    assert len(env.chain.sent) == n


def test_sweeper_pays_the_bond_on_an_unclaimed_payout(env):
    q = _bonded_policy(env, [(1, 0)])
    env.now = T0 + 3600
    env.svc.settle_once(now=env.now)
    assert env.svc.policy_view(q["quote_id"])["policy"]["status"] == "payout"
    b = env.chain.bond(MINT)
    assert env.chain.bond_cover(q["policy_pda"])["status"] == 1
    assert b["amount"] == 0 and b["reserved"] == 0 and b["paid_total"] == 30 * USDC


def test_sweeper_retries_after_a_read_or_send_failure(env):
    q = _bonded_policy(env, [(2, 0)])
    real_read, real_send = env.chain.bond_covers_many, env.chain.resolve_bond

    def down(*_a):
        raise RuntimeError("rpc down")
    env.chain.bond_covers_many = down
    env.now = T0 + 86_400 + 15 * 60
    env.svc.settle_once(now=env.now)
    assert env.chain.bond_cover(q["policy_pda"])["status"] == 0
    assert env.svc.db.meta_get(f"bond_resolved:{q['quote_id']}") is None

    env.chain.bond_covers_many, env.chain.resolve_bond = real_read, down
    env.now += 60
    out = env.svc.settle_once(now=env.now)
    assert any(o.get("bond_resolved") is False for o in out)
    assert env.svc.db.meta_get(f"bond_resolved:{q['quote_id']}") is None

    env.chain.resolve_bond = real_send
    env.now += 60
    env.svc.settle_once(now=env.now)
    assert env.chain.bond_cover(q["policy_pda"])["status"] == 2
    assert env.svc.db.meta_get(f"bond_resolved:{q['quote_id']}") == "1"


def test_sweeper_marks_an_already_resolved_cover_without_sending(env):
    q = _bonded_policy(env, [(3, 201)])
    env.chain.bond_covers[q["policy_pda"]]["status"] = 2       # resolved by someone else
    env.now = T0 + 86_400 + 15 * 60
    out = env.svc.settle_once(now=env.now)
    assert not any("bond_resolved" in o for o in out)
    assert ("resolve_bond", q["policy_pda"]) not in env.chain.sent
    assert env.svc.db.meta_get(f"bond_resolved:{q['quote_id']}") == "1"

