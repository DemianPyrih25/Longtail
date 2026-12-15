"""Transaction builders: discriminators, Ed25519 ix layout, account metas, PDAs, account decoding."""
import hashlib
import json
import struct
from pathlib import Path

from nacl.signing import VerifyKey
from solders.pubkey import Pubkey

from lifeline.chain import accounts as A
from lifeline.chain import ix as IX
from lifeline.codec.keys import Signer
from lifeline.codec.messages import QuoteFields, VerdictFields, sign_quote, sign_verdict
from lifeline.codec.pda import ED25519_PROGRAM_ID, SYSVAR_INSTRUCTIONS_ID, policy_pda, vault_pda

PID = Pubkey.new_unique()


def _quote():
    return QuoteFields(quote_id=bytes(range(16)), buyer=Pubkey.new_unique(), token_mint=Pubkey.new_unique(),
                       vault=vault_pda(0, PID)[0], cover_usdc=10_000_000, premium_usdc=100_000,
                       issued_at=1_000, expires_at=1_090, terms_commit=b"\x01" * 32, flags=0, model_version="1.0.0")


def test_discriminator():
    assert IX.discriminator("buy_policy") == hashlib.sha256(b"global:buy_policy").digest()[:8]


def test_ed25519_ix_layout():
    s = Signer.generate()
    signed = sign_quote(_quote(), s, PID)
    ix = IX.ed25519_instruction(signed.pubkey, signed.signature, signed.message)
    d = bytes(ix.data)
    assert ix.program_id == ED25519_PROGRAM_ID and len(ix.accounts) == 0
    assert d[0] == 1 and d[1] == 0
    sig_off, sig_ix, pk_off, pk_ix, msg_off, msg_len, msg_ix = struct.unpack_from("<7H", d, 2)
    assert (sig_ix, pk_ix, msg_ix) == (0xFFFF,) * 3
    assert d[pk_off:pk_off + 32] == s.public and msg_len == 266
    VerifyKey(d[pk_off:pk_off + 32]).verify(d[msg_off:msg_off + msg_len], d[sig_off:sig_off + 64])
    assert IX.parse_ed25519_instruction(d) == (signed.pubkey, signed.signature, signed.message)


def test_buy_policy_ix():
    q = _quote()
    signed = sign_quote(q, Signer.generate(), PID)
    usdc, treasury = Pubkey.new_unique(), Pubkey.new_unique()
    ixs = IX.with_ed25519(signed, IX.buy_policy(q, usdc, treasury, PID))
    assert ixs[0].program_id == ED25519_PROGRAM_ID
    b = ixs[1]
    data = bytes(b.data)
    assert data[:8] == IX.discriminator("buy_policy")
    assert data[8:24] == q.quote_id
    assert struct.unpack_from("<QQIqq", data, 24) == (10_000_000, 100_000, 86_400, 1_000, 1_090)
    assert data[60:92] == b"\x01" * 32 and data[92] == 0 and struct.unpack_from("<I", data, 93)[0] == 65536
    assert len(data) == 97
    names = [n for n, _, _ in IX.ACCOUNTS["buy_policy"]]
    metas = {n: m for n, m in zip(names, b.accounts)}
    assert metas["buyer"].is_signer and metas["buyer"].pubkey == q.buyer
    assert metas["policy"].pubkey == policy_pda(q.quote_id, PID)[0] and metas["policy"].is_writable
    assert metas["instructions"].pubkey == SYSVAR_INSTRUCTIONS_ID


def test_settle_and_commit_ix():
    pol = Pubkey.new_unique()
    v = VerdictFields(verdict=2, code=0, rule_version="1.0.0", decided_at=99, evidence_commit=b"\x02" * 32)
    ixs = IX.with_ed25519(sign_verdict(v, pol, Signer.generate(), PID),
                          IX.settle_policy(Pubkey.new_unique(), pol, vault_pda(1, PID)[0], Pubkey.new_unique(), v, PID))
    d = bytes(ixs[1].data)
    assert d[8] == 2 and struct.unpack_from("<HIq", d, 9) == (0, 65536, 99) and d[23:55] == b"\x02" * 32
    c = bytes(IX.commit_book(Pubkey.new_unique(), 7, b"\x03" * 32, 12, 100, 200, 1, PID).data)
    assert struct.unpack_from("<Q", c, 8)[0] == 7 and c[16:48] == b"\x03" * 32
    assert struct.unpack_from("<Iqq", c, 48) == (12, 100, 200) and c[68] == 1


def test_account_roundtrip():
    vals = {"seq": 3, "root": "aa" * 32, "count": 5, "from_ts": 1, "to_ts": 2, "kind": 3,
            "committer": str(Pubkey.new_unique()), "committed_at": 9, "bump": 254}
    assert A.decode("BookCommit", A.encode("BookCommit", vals)) == vals


def test_accounts_match_idl_if_present():
    """When the program stream publishes an IDL, the account order here must match it."""
    root = Path(__file__).resolve().parents[1]
    for p in (root / "idl" / "lifeline.json", root / "target" / "idl" / "lifeline.json",
              root / "programs" / "lifeline" / "idl" / "lifeline.json"):
        if p.exists():
            idl = json.loads(p.read_text())
            for ixd in idl.get("instructions", []):
                if ixd["name"] in IX.ACCOUNTS:
                    assert [a["name"] for a in ixd["accounts"]] == [n for n, _, _ in IX.ACCOUNTS[ixd["name"]]], ixd["name"]
                    for a, (n, w, s) in zip(ixd["accounts"], IX.ACCOUNTS[ixd["name"]]):
                        # Python may mark the fee payer writable, never less writable than the IDL
                        assert a.get("writable", False) <= w, (ixd["name"], n, "writable")
                        assert a.get("signer", False) == s, (ixd["name"], n, "signer")
                    if "discriminator" in ixd:
                        assert bytes(ixd["discriminator"]) == IX.discriminator(ixd["name"]), ixd["name"]


# ------------------------------------------------------------------ IDL-driven Borsh args vs the Python encoders
_PRIM = {"u8": "<B", "u16": "<H", "u32": "<I", "u64": "<Q", "i64": "<q", "bool": "<?"}


def _borsh(ty, v, types):
    if isinstance(ty, str):
        if ty == "pubkey":
            return bytes(Pubkey.from_string(str(v)))
        return struct.pack(_PRIM[ty], v)
    if "array" in ty:
        inner, n = ty["array"]
        assert inner == "u8" and len(v) == n
        return bytes(v)
    if "option" in ty:
        return b"\x00" if v is None else b"\x01" + _borsh(ty["option"], v, types)
    if "defined" in ty:
        fields = types[ty["defined"]["name"]]["type"]["fields"]
        return b"".join(_borsh(f["type"], v[f["name"]], types) for f in fields)
    raise AssertionError(f"unhandled IDL type {ty}")


def _idl():
    p = Path(__file__).resolve().parents[1] / "programs" / "lifeline" / "idl" / "lifeline.json"
    return json.loads(p.read_text()) if p.exists() else None


def test_ix_args_match_idl_borsh_layout():
    """Every instruction builder's data == Borsh(IDL args) for the same values, including the paths the e2e
    never runs (withdraw, update_config, expire, initialize_config, create_vault)."""
    import pytest
    idl = _idl()
    if idl is None:
        pytest.skip("no IDL")
    types = {t["name"]: t for t in idl.get("types", [])}
    args = {i["name"]: i["args"] for i in idl["instructions"]}
    u, k1, k2 = Pubkey.new_unique(), Pubkey.new_unique(), Pubkey.new_unique()
    q = _quote()
    v = VerdictFields(verdict=3, code=203, rule_version="1.2.3", decided_at=-5, evidence_commit=b"\x07" * 32)
    vp = IX.VaultParams()
    cases = {
        "initialize_config": (IX.initialize_config(u, k1, k2, k1, k2, 750, PID),
                              {"pricing_key": k1, "settler_key": k2, "protocol_fee_bps": 750}),
        "create_vault": (IX.create_vault(u, k1, 1, vp, PID),
                         {"tier": 1, "params": {"max_utilization_bps": vp.max_utilization_bps,
                                                "per_token_cap_usdc": vp.per_token_cap_usdc,
                                                "per_policy_max_usdc": vp.per_policy_max_usdc,
                                                "daily_cap_bps_of_assets": vp.daily_cap_bps_of_assets}}),
        "deposit": (IX.deposit(u, k1, 0, 123_456, PID), {"amount": 123_456}),
        "withdraw": (IX.withdraw(u, k1, 1, 987_654, PID), {"shares": 987_654}),
        "buy_policy": (IX.buy_policy(q, k1, k2, PID),
                       {"quote_id": q.quote_id, "cover": q.cover_usdc, "premium": q.premium_usdc,
                        "window_secs": 86_400, "issued_at": q.issued_at, "expires_at": q.expires_at,
                        "terms_commit": q.terms_commit, "flags": q.flags, "model_version": 65536}),
        "settle_policy": (IX.settle_policy(u, k1, vault_pda(0, PID)[0], k2, v, PID),
                          {"verdict": 3, "code": 203, "rule_version": (1 << 16) | (2 << 8) | 3, "decided_at": -5,
                           "evidence_commit": b"\x07" * 32}),
        "claim": (IX.claim(u, k1, k2, vault_pda(0, PID)[0], k1, PID), {}),
        "expire": (IX.expire(u, k2, k1, k2, vault_pda(1, PID)[0], k1, PID), {}),
        "commit_book": (IX.commit_book(u, 9, b"\x03" * 32, 4, 10, 20, 2, PID),
                        {"seq": 9, "root": b"\x03" * 32, "count": 4, "from_ts": 10, "to_ts": 20, "kind": 2}),
        "update_config": (IX.update_config(u, settler_key=k2, max_quote_ttl_secs=60, paused=True, pid=PID),
                          {"update": {"admin": None, "pricing_key": None, "settler_key": k2,
                                      "protocol_fee_bps": None, "max_quote_ttl_secs": 60,
                                      "expire_grace_secs": None, "paused": True}}),
        # P1 creator bonds (CONTRACTS section 8)
        "post_bond": (IX.post_bond(u, k1, k2, 25_000_000, PID), {"amount": 25_000_000}),
        "withdraw_bond": (IX.withdraw_bond(u, k1, k2, 7, PID), {"amount": 7}),
        "buy_policy_bonded": (IX.buy_policy_bonded(q, k1, k2, PID),
                              {"quote_id": q.quote_id, "cover": q.cover_usdc, "premium": q.premium_usdc,
                               "window_secs": 86_400, "issued_at": q.issued_at, "expires_at": q.expires_at,
                               "terms_commit": q.terms_commit, "flags": q.flags, "model_version": 65536}),
        "resolve_bond": (IX.resolve_bond(u, k1, vault_pda(0, PID)[0], k2, PID), {}),
    }
    assert set(cases) == set(args), "every IDL instruction has a Python builder case"
    for name, (ix, vals) in cases.items():
        assert [a["name"] for a in args[name]] == list(vals), name
        want = IX.discriminator(name) + b"".join(_borsh(a["type"], vals[a["name"]], types) for a in args[name])
        assert bytes(ix.data) == want, name
        assert len(ix.accounts) == len(IX.ACCOUNTS[name]), name
