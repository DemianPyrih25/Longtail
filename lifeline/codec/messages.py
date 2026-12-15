"""Signed message byte layouts (docs/CONTRACTS.md section 3) and their signing.

`quote_message` / `verdict_message` accept the dataclasses below OR any object with the same attribute
names (duck typing), so the model / resolver streams can pass their own Quote / Verdict types.
Accepted value forms are converted by `_pk`, `_b16`, `_b32`, `_version`, `_verdict_byte`, `_code_num`.
"""
from __future__ import annotations

import os
import struct
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from .. import codes as C
from .keys import Signer, verify
from .pda import DEVNET_GENESIS, pk_bytes, to_pubkey, vault_pda

QUOTE_DOMAIN = b"LIFELINE_QUOTE_V1"
VERDICT_DOMAIN = b"LIFELINE_VERDICT_V1"
QUOTE_LEN = 266
VERDICT_LEN = 162
WINDOW_SECS = 86_400
QUOTE_TTL_S = 90
MAX_QUOTE_TTL_S = 120

FLAG_REPLAY = 1 << 0
FLAG_BLINK_ORIGIN = 1 << 1
# P1 creator bonds (CONTRACTS section 8): the purchase must go through buy_policy_bonded.
FLAG_BONDED = 1 << 2


# ---------------------------------------------------------------------------- value coercion
def _pk(x: Any) -> bytes:
    return pk_bytes(x)


def _b16(x: Any) -> bytes:
    if isinstance(x, uuid.UUID):
        return x.bytes
    if isinstance(x, str):
        return uuid.UUID(x).bytes
    b = bytes(x)
    if len(b) != 16:
        raise ValueError("quote_id must be 16 bytes")
    return b


def _b32(x: Any) -> bytes:
    if isinstance(x, str):
        x = bytes.fromhex(x)
    b = bytes(x)
    if len(b) != 32:
        raise ValueError("expected 32 bytes")
    return b


def pack_version(v: Any) -> int:
    """'MAJOR.MINOR.PATCH' (or an already packed int) -> u32 MAJOR<<16 | MINOR<<8 | PATCH."""
    if isinstance(v, int):
        if not 0 <= v < 1 << 32:
            raise ValueError("version out of range")
        return v
    parts = str(v).split("-")[0].split("+")[0].split(".")
    if len(parts) != 3:
        raise ValueError(f"bad version {v!r}")
    a, b, c = (int(p) for p in parts)
    if not (0 <= a < 1 << 16 and 0 <= b < 256 and 0 <= c < 256):
        raise ValueError(f"version component out of range: {v!r}")
    return (a << 16) | (b << 8) | c


def unpack_version(n: int) -> str:
    return f"{n >> 16}.{(n >> 8) & 0xFF}.{n & 0xFF}"


_version = pack_version


def _verdict_byte(v: Any) -> int:
    if isinstance(v, str):
        return int(C.VerdictKind[v.upper()])
    return int(C.VerdictKind(int(v)))


def _code_num(c: Any) -> int:
    if c in (None, "", 0):
        return 0
    if isinstance(c, C.Code):
        return c.num
    if isinstance(c, str):
        return C.code(c).num
    return int(c)


def uuid7(now_ms: int | None = None) -> uuid.UUID:
    """RFC 9562 UUIDv7: 48-bit unix ms ‖ ver 7 ‖ 12 random bits ‖ variant ‖ 62 random bits."""
    ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    rnd = int.from_bytes(os.urandom(10), "big")
    rand_a = rnd >> 68 & 0xFFF
    rand_b = rnd & ((1 << 62) - 1)
    n = (ms & ((1 << 48) - 1)) << 80 | 0x7 << 76 | rand_a << 64 | 0b10 << 62 | rand_b
    return uuid.UUID(int=n)


# ---------------------------------------------------------------------------- dataclasses
@dataclass
class QuoteFields:
    quote_id: bytes
    buyer: Any
    token_mint: Any
    vault: Any
    cover_usdc: int
    premium_usdc: int
    issued_at: int
    expires_at: int
    terms_commit: bytes
    flags: int = 0
    model_version: Any = "1.0.0"
    window_secs: int = WINDOW_SECS


@dataclass
class VerdictFields:
    verdict: Any                 # 1..4 or "PAYOUT" / "NO_EVENT" / "REFUSE" / "DELAY"
    code: Any = 0                # number, name or None
    rule_version: Any = "1.0.0"
    decided_at: int = 0
    evidence_commit: bytes = field(default=b"\x00" * 32)


def _get(q: Any, *names: str, default: Any = None) -> Any:
    for n in names:
        if isinstance(q, dict) and n in q:
            return q[n]
        if hasattr(q, n):
            return getattr(q, n)
    if default is not None:
        return default
    raise AttributeError(f"missing field {names[0]!r}")


def quote_fields(q: Any, program_id: Any = None) -> QuoteFields:
    """Normalize any Quote-like object to QuoteFields (derives vault from `tier` if needed)."""
    if isinstance(q, QuoteFields):
        return q
    try:
        vault = _get(q, "vault")
    except AttributeError:
        tier = _get(q, "tier")
        tier = {"core": 0, "frontier": 1}.get(tier, tier) if isinstance(tier, str) else tier
        vault = vault_pda(int(tier), to_pubkey(program_id) if program_id is not None else None)[0]
    return QuoteFields(
        quote_id=_b16(_get(q, "quote_id")),
        buyer=_get(q, "buyer"),
        token_mint=_get(q, "token_mint", "mint"),
        vault=vault,
        cover_usdc=int(_get(q, "cover_usdc", "cover_usdc_raw", "cover")),
        premium_usdc=int(_get(q, "premium_usdc", "premium_usdc_raw", "premium")),
        issued_at=int(_get(q, "issued_at")),
        expires_at=int(_get(q, "expires_at")),
        terms_commit=_b32(_get(q, "terms_commit")),
        flags=int(_get(q, "flags", default=0) or 0),
        model_version=_get(q, "model_version", "pricing_model_version", default="1.0.0"),
        window_secs=int(_get(q, "window_secs", default=WINDOW_SECS)),
    )


def quote_message(q: Any, program_id: Any, genesis: bytes = DEVNET_GENESIS) -> bytes:
    """LIFELINE_QUOTE_V1, 266 bytes."""
    f = quote_fields(q, program_id)
    if not 0 <= f.flags <= 0xFF:
        raise ValueError("flags must fit in u8")
    msg = b"".join([
        QUOTE_DOMAIN,
        _pk(program_id),
        _b32(genesis),
        _b16(f.quote_id),
        _pk(f.buyer),
        _pk(f.token_mint),
        _pk(f.vault),
        struct.pack("<Q", f.cover_usdc),
        struct.pack("<Q", f.premium_usdc),
        struct.pack("<I", f.window_secs),
        struct.pack("<q", f.issued_at),
        struct.pack("<q", f.expires_at),
        _b32(f.terms_commit),
        bytes([f.flags]),
        struct.pack("<I", pack_version(f.model_version)),
    ])
    assert len(msg) == QUOTE_LEN, len(msg)
    return msg


def verdict_fields(v: Any) -> VerdictFields:
    if isinstance(v, VerdictFields):
        return v
    return VerdictFields(
        verdict=_get(v, "verdict", "kind"),
        code=_get(v, "code", default=0),
        rule_version=_get(v, "rule_version", default="1.0.0"),
        decided_at=int(_get(v, "decided_at")),
        evidence_commit=_b32(_get(v, "evidence_commit", "evidence_commit_hex")),
    )


def verdict_message(v: Any, policy_pda: Any, program_id: Any, genesis: bytes = DEVNET_GENESIS) -> bytes:
    """LIFELINE_VERDICT_V1, 162 bytes. Validates the code range like the program does."""
    f = verdict_fields(v)
    vb = _verdict_byte(f.verdict)
    code = _code_num(f.code)
    C.check_verdict_code(vb, code)
    msg = b"".join([
        VERDICT_DOMAIN,
        _pk(program_id),
        _b32(genesis),
        _pk(policy_pda),
        bytes([vb]),
        struct.pack("<H", code),
        struct.pack("<I", pack_version(f.rule_version)),
        struct.pack("<q", int(f.decided_at)),
        _b32(f.evidence_commit),
    ])
    assert len(msg) == VERDICT_LEN, len(msg)
    return msg


# ---------------------------------------------------------------------------- parsing (for verify / tests)
def parse_quote_message(m: bytes) -> dict:
    if len(m) != QUOTE_LEN or m[:17] != QUOTE_DOMAIN:
        raise ValueError("not a LIFELINE_QUOTE_V1 message")
    import base58
    b58 = lambda b: base58.b58encode(b).decode()  # noqa: E731
    return {
        "program_id": b58(m[17:49]), "genesis_hash": b58(m[49:81]), "quote_id": str(uuid.UUID(bytes=m[81:97])),
        "buyer": b58(m[97:129]), "token_mint": b58(m[129:161]), "vault": b58(m[161:193]),
        "cover_usdc": struct.unpack_from("<Q", m, 193)[0], "premium_usdc": struct.unpack_from("<Q", m, 201)[0],
        "window_secs": struct.unpack_from("<I", m, 209)[0], "issued_at": struct.unpack_from("<q", m, 213)[0],
        "expires_at": struct.unpack_from("<q", m, 221)[0], "terms_commit": m[229:261].hex(), "flags": m[261],
        "model_version": unpack_version(struct.unpack_from("<I", m, 262)[0]),
    }


def parse_verdict_message(m: bytes) -> dict:
    if len(m) != VERDICT_LEN or m[:19] != VERDICT_DOMAIN:
        raise ValueError("not a LIFELINE_VERDICT_V1 message")
    import base58
    b58 = lambda b: base58.b58encode(b).decode()  # noqa: E731
    return {
        "program_id": b58(m[19:51]), "genesis_hash": b58(m[51:83]), "policy": b58(m[83:115]),
        "verdict": C.VerdictKind(m[115]).name, "code": struct.unpack_from("<H", m, 116)[0],
        "rule_version": unpack_version(struct.unpack_from("<I", m, 118)[0]),
        "decided_at": struct.unpack_from("<q", m, 122)[0], "evidence_commit": m[130:162].hex(),
    }


# ---------------------------------------------------------------------------- signing
@dataclass
class Signed:
    message: bytes
    signature: bytes
    pubkey: bytes

    def ok(self) -> bool:
        return verify(self.pubkey, self.message, self.signature)


def sign_quote(q: Any, signer: Signer, program_id: Any, genesis: bytes = DEVNET_GENESIS) -> Signed:
    m = quote_message(q, program_id, genesis)
    return Signed(m, signer.sign(m), signer.public)


def sign_verdict(v: Any, policy_pda: Any, signer: Signer, program_id: Any,
                 genesis: bytes = DEVNET_GENESIS) -> Signed:
    m = verdict_message(v, policy_pda, program_id, genesis)
    return Signed(m, signer.sign(m), signer.public)
