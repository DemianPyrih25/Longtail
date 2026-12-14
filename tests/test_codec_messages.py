"""Golden vectors and byte layouts of LIFELINE_QUOTE_V1 / LIFELINE_VERDICT_V1 (CONTRACTS section 3)."""
import json
import struct
import uuid
from pathlib import Path

import pytest
from solders.pubkey import Pubkey

from lifeline import codes as C
from lifeline.codec import golden
from lifeline.codec.keys import Signer, verify
from lifeline.codec.messages import (
    QUOTE_LEN, VERDICT_LEN, QuoteFields, VerdictFields, pack_version, parse_quote_message,
    parse_verdict_message, quote_message, sign_quote, unpack_version, uuid7, verdict_message,
)
from lifeline.codec.pda import DEVNET_GENESIS

GOLDEN = Path(__file__).parent / "golden" / "messages.json"
RUST = Path(__file__).parent / "golden" / "messages_rust.json"


def test_golden_file_matches_generator():
    assert json.loads(GOLDEN.read_text()) == json.loads(json.dumps(golden.build()))


def test_golden_lengths_and_signatures():
    g = json.loads(GOLDEN.read_text())
    qm = bytes.fromhex(g["quote"]["hex"])
    assert len(qm) == QUOTE_LEN == 266
    assert verify(Pubkey.from_string(g["pricing_pubkey"]).__bytes__(), qm, bytes.fromhex(g["quote"]["signature"]))
    for v in g["verdicts"]:
        vm = bytes.fromhex(v["hex"])
        assert len(vm) == VERDICT_LEN == 162
        assert verify(bytes(Pubkey.from_string(g["settler_pubkey"])), vm, bytes.fromhex(v["signature"]))


def _pk(v):
    return Pubkey.from_string(v["base58"]) if isinstance(v, dict) else Pubkey.from_string(v)


def _hexb(v):
    return bytes.fromhex(v["hex"] if isinstance(v, dict) else v)


@pytest.mark.skipif(not RUST.exists(), reason="no Rust golden output yet (cargo test -p lifeline writes it)")
def test_rust_golden_equal():
    """Rebuild every Rust-generated vector with the Python codec: byte-for-byte equality."""
    r = json.loads(RUST.read_text())
    pid, gen = _pk(r["program_id"]), _hexb(r["genesis_hash"])
    qi = r["quote_v1"]["inputs"]
    q = QuoteFields(quote_id=_hexb(qi["quote_id"]), buyer=_pk(qi["buyer"]), token_mint=_pk(qi["token_mint"]),
                    vault=_pk(qi["vault"]), cover_usdc=qi["cover_usdc"], premium_usdc=qi["premium_usdc"],
                    issued_at=qi["issued_at"], expires_at=qi["expires_at"], terms_commit=_hexb(qi["terms_commit"]),
                    flags=qi["flags"], model_version=qi["model_version"], window_secs=qi["window_secs"])
    assert quote_message(q, pid, gen).hex() == r["quote_v1"]["hex"]
    for v in r["verdict_v1"]:
        i = v["inputs"]
        vf = VerdictFields(verdict=i["verdict"], code=i["code"], rule_version=i["rule_version"],
                           decided_at=i["decided_at"], evidence_commit=_hexb(i["evidence_commit"]))
        assert verdict_message(vf, _pk(i["policy"]), pid, gen).hex() == v["hex"], v["name"]
    pd = r.get("pdas", {})
    from lifeline.codec.pda import config_pda, policy_pda, vault_pda
    if "config" in pd:
        assert str(config_pda(pid)[0]) == _pk(pd["config"]).__str__()
        assert str(vault_pda(0, pid)[0]) == str(_pk(pd["vault_tier0"]))
        assert str(policy_pda(_hexb(qi["quote_id"]), pid)[0]) == str(_pk(pd["policy_for_quote_id"]))


def _q(**kw):
    base = dict(quote_id=uuid.UUID("0193c4a2-7b00-7abc-8def-0123456789ab").bytes, buyer=Pubkey.new_unique(),
                token_mint=Pubkey.new_unique(), vault=Pubkey.new_unique(), cover_usdc=123_000_000,
                premium_usdc=1_234_567, issued_at=1_700_000_000, expires_at=1_700_000_090,
                terms_commit=bytes(range(32)), flags=1, model_version="2.3.4")
    base.update(kw)
    return QuoteFields(**base)


def test_quote_offsets():
    pid = Pubkey.new_unique()
    q = _q()
    m = quote_message(q, pid, DEVNET_GENESIS)
    assert m[:17] == b"LIFELINE_QUOTE_V1"
    assert m[17:49] == bytes(pid)
    assert m[49:81] == DEVNET_GENESIS
    assert m[81:97] == q.quote_id
    assert m[97:129] == bytes(q.buyer)
    assert m[129:161] == bytes(q.token_mint)
    assert m[161:193] == bytes(q.vault)
    assert struct.unpack_from("<Q", m, 193)[0] == 123_000_000
    assert struct.unpack_from("<Q", m, 201)[0] == 1_234_567
    assert struct.unpack_from("<I", m, 209)[0] == 86_400
    assert struct.unpack_from("<q", m, 213)[0] == 1_700_000_000
    assert struct.unpack_from("<q", m, 221)[0] == 1_700_000_090
    assert m[229:261] == bytes(range(32))
    assert m[261] == 1
    assert struct.unpack_from("<I", m, 262)[0] == (2 << 16) | (3 << 8) | 4
    p = parse_quote_message(m)
    assert p["cover_usdc"] == 123_000_000 and p["model_version"] == "2.3.4" and p["flags"] == 1


def test_quote_accepts_duck_typed_and_strings():
    class Q:  # e.g. the model stream's Quote with string forms
        quote_id = "0193c4a2-7b00-7abc-8def-0123456789ab"
        buyer = str(Pubkey.new_unique())
        mint = str(Pubkey.new_unique())
        tier = "frontier"
        cover_usdc = 1
        premium_usdc = 2
        issued_at = 3
        expires_at = 4
        terms_commit = "ab" * 32
        flags = 0
        model_version = 65536
    pid = Pubkey.new_unique()
    m = quote_message(Q(), pid, DEVNET_GENESIS)
    from lifeline.codec.pda import vault_pda
    assert m[161:193] == bytes(vault_pda(1, pid)[0])


def test_verdict_offsets_and_code_rules():
    pid, pol = Pubkey.new_unique(), Pubkey.new_unique()
    v = VerdictFields(verdict="REFUSE", code="R_SPIKE_AND_REVERT", rule_version="1.0.2", decided_at=-5,
                      evidence_commit=b"\x07" * 32)
    m = verdict_message(v, pol, pid, DEVNET_GENESIS)
    assert m[:19] == b"LIFELINE_VERDICT_V1" and m[19:51] == bytes(pid) and m[83:115] == bytes(pol)
    assert m[115] == 3 and struct.unpack_from("<H", m, 116)[0] == 204
    assert struct.unpack_from("<I", m, 118)[0] == (1 << 16) | 2
    assert struct.unpack_from("<q", m, 122)[0] == -5
    assert m[130:] == b"\x07" * 32
    assert parse_verdict_message(m)["verdict"] == "REFUSE"
    with pytest.raises(ValueError):
        verdict_message(VerdictFields(verdict=1, code=201, decided_at=0), pol, pid)
    with pytest.raises(ValueError):
        verdict_message(VerdictFields(verdict=3, code=0, decided_at=0), pol, pid)
    with pytest.raises(ValueError):
        verdict_message(VerdictFields(verdict=3, code=401, decided_at=0), pol, pid)
    verdict_message(VerdictFields(verdict=4, code=401, decided_at=0), pol, pid)  # DELAY is encodable offchain


def test_sign_and_tamper():
    s = Signer.generate()
    signed = sign_quote(_q(), s, Pubkey.new_unique())
    assert signed.ok()
    bad = bytearray(signed.message)
    bad[200] ^= 1
    assert not verify(signed.pubkey, bytes(bad), signed.signature)


def test_versions_and_uuid7():
    assert pack_version("1.0.0") == 65536 and unpack_version(pack_version("3.2.1")) == "3.2.1"
    with pytest.raises(ValueError):
        pack_version("1.256.0")
    u = uuid7(1_700_000_000_123)
    assert u.version == 7 and u.variant == uuid.RFC_4122
    assert int.from_bytes(u.bytes[:6], "big") == 1_700_000_000_123
    assert uuid7(1) < uuid7(2)


def test_codes_table():
    assert C.code(201).name == "R_DOMINANT_SELLER"
    assert C.code("D_RESERVE_GAP").num == 410
    assert C.code("3006").name == "Q_SIGNAL_RESERVE_DRAIN"
    assert len(C.BY_NUM) == len(C.BY_NAME) == 33
    for c in C.BY_NUM.values():
        assert c.text and c.name.startswith({"refuse": "R_", "delay": "D_", "quote": "Q_"}[c.kind])
