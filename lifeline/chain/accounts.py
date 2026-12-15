"""Decoders for the program's Anchor accounts (8-byte discriminator + Borsh fields).

Field order follows docs/CONTRACTS.md section 4; keep LAYOUTS in sync with programs/lifeline/src/state.rs.
"""
from __future__ import annotations

import struct
from typing import Any

import base58

from .ix import account_discriminator

# field kinds: pk (32), u8, bool, u16, u32, u64, i64, b16, b32
LAYOUTS: dict[str, list[tuple[str, str]]] = {
    "Config": [("admin", "pk"), ("pricing_key", "pk"), ("settler_key", "pk"), ("usdc_mint", "pk"),
               ("treasury", "pk"), ("protocol_fee_bps", "u16"), ("max_quote_ttl_secs", "i64"),
               ("expire_grace_secs", "i64"), ("paused", "bool"), ("bump", "u8")],
    "Vault": [("tier", "u8"), ("usdc_vault", "pk"), ("total_assets", "u64"), ("total_shares", "u64"),
              ("locked", "u64"), ("max_utilization_bps", "u16"), ("per_token_cap_usdc", "u64"),
              ("per_policy_max_usdc", "u64"), ("daily_cap_bps_of_assets", "u16"), ("day_index", "i64"),
              ("day_sold", "u64"), ("bump", "u8"), ("usdc_vault_bump", "u8"), ("pending_payouts", "u64")],
    "Position": [("owner", "pk"), ("vault", "pk"), ("shares", "u64"), ("bump", "u8"), ("last_deposit_ts", "i64")],
    "TokenExposure": [("open_cover", "u64"), ("vault", "pk"), ("token_mint", "pk"), ("bump", "u8")],
    "Policy": [("quote_id", "b16"), ("buyer", "pk"), ("token_mint", "pk"), ("vault", "pk"), ("cover", "u64"),
               ("premium", "u64"), ("start_ts", "i64"), ("end_ts", "i64"), ("terms_commit", "b32"),
               ("model_version", "u32"), ("flags", "u8"), ("status", "u8"), ("verdict_code", "u16"),
               ("rule_version", "u32"), ("evidence_commit", "b32"), ("decided_at", "i64"), ("bump", "u8"),
               ("premium_net", "u64")],
    "BookCommit": [("seq", "u64"), ("root", "b32"), ("count", "u32"), ("from_ts", "i64"), ("to_ts", "i64"),
                   ("kind", "u8"), ("committer", "pk"), ("committed_at", "i64"), ("bump", "u8")],
    # P1 creator bonds (CONTRACTS section 8); new accounts, the ones above are unchanged
    "Bond": [("token_mint", "pk"), ("owner", "pk"), ("bond_usdc", "pk"), ("amount", "u64"), ("reserved", "u64"),
             ("paid_total", "u64"), ("posted_total", "u64"), ("last_post_ts", "i64"), ("bump", "u8"),
             ("bond_usdc_bump", "u8")],
    "BondCover": [("policy", "pk"), ("bond", "pk"), ("vault", "pk"), ("amount", "u64"), ("status", "u8"),
                  ("resolved_at", "i64"), ("bump", "u8")],
}

_FMT = {"u8": ("<B", 1), "bool": ("<?", 1), "u16": ("<H", 2), "u32": ("<I", 4), "u64": ("<Q", 8), "i64": ("<q", 8)}


def decode(name: str, data: bytes, check_discriminator: bool = True) -> dict[str, Any]:
    if check_discriminator and data[:8] != account_discriminator(name):
        raise ValueError(f"not a {name} account")
    off = 8
    out: dict[str, Any] = {}
    for field, kind in LAYOUTS[name]:
        if kind == "pk":
            out[field] = base58.b58encode(data[off:off + 32]).decode()
            off += 32
        elif kind in ("b16", "b32"):
            n = 16 if kind == "b16" else 32
            out[field] = data[off:off + n].hex()
            off += n
        else:
            fmt, n = _FMT[kind]
            out[field] = struct.unpack_from(fmt, data, off)[0]
            off += n
    return out


def encode(name: str, values: dict[str, Any]) -> bytes:
    """Inverse of decode (used by the fake chain and tests)."""
    out = bytearray(account_discriminator(name))
    for field, kind in LAYOUTS[name]:
        v = values[field]
        if kind == "pk":
            out += base58.b58decode(v) if isinstance(v, str) else bytes(v)
        elif kind in ("b16", "b32"):
            out += bytes.fromhex(v) if isinstance(v, str) else bytes(v)
        else:
            out += struct.pack(_FMT[kind][0], v)
    return bytes(out)
