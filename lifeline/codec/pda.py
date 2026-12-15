"""Program id resolution and PDA derivation (docs/CONTRACTS.md section 4)."""
from __future__ import annotations

import json
import os
import re
from functools import lru_cache

import base58
from solders.pubkey import Pubkey

from .keys import ROOT, load_env

DEVNET_GENESIS_B58 = "EtWTRABZaYq6iMfeYKouRu166VU2xqa1wcaWoxPkrZBG"
DEVNET_GENESIS = base58.b58decode(DEVNET_GENESIS_B58)

TIER_CORE = 0
TIER_FRONTIER = 1
TIERS = {"core": TIER_CORE, "frontier": TIER_FRONTIER}

TOKEN_PROGRAM_ID = Pubkey.from_string("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA")
ASSOCIATED_TOKEN_PROGRAM_ID = Pubkey.from_string("ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL")
SYSTEM_PROGRAM_ID = Pubkey.from_string("11111111111111111111111111111111")
SYSVAR_RENT_ID = Pubkey.from_string("SysvarRent111111111111111111111111111111111")
SYSVAR_INSTRUCTIONS_ID = Pubkey.from_string("Sysvar1nstructions1111111111111111111111111")
ED25519_PROGRAM_ID = Pubkey.from_string("Ed25519SigVerify111111111111111111111111111")


def to_pubkey(x) -> Pubkey:
    if isinstance(x, Pubkey):
        return x
    if isinstance(x, (bytes, bytearray)):
        if len(x) != 32:
            raise ValueError("pubkey must be 32 bytes")
        return Pubkey.from_bytes(bytes(x))
    if isinstance(x, str):
        return Pubkey.from_string(x)
    raise TypeError(f"cannot make a pubkey from {type(x).__name__}")


def pk_bytes(x) -> bytes:
    return bytes(to_pubkey(x))


@lru_cache(maxsize=1)
def _program_id_cached(_env_val: str) -> Pubkey:
    if _env_val:
        return Pubkey.from_string(_env_val)
    from .. import cluster
    dj = cluster.state_path()
    if dj.exists():
        try:
            pid = json.loads(dj.read_text(encoding="utf-8")).get("program_id")
            if pid:
                return Pubkey.from_string(pid)
        except ValueError:
            pass
    at = ROOT / "Anchor.toml"
    if at.exists():
        m = re.search(r"\[programs\.devnet\][^\[]*?lifeline\s*=\s*\"([1-9A-HJ-NP-Za-km-z]{32,44})\"",
                      at.read_text(encoding="utf-8"), re.S)
        if m:
            return Pubkey.from_string(m.group(1))
    lib = ROOT / "programs" / "lifeline" / "src" / "lib.rs"
    if lib.exists():
        m = re.search(r"declare_id!\(\"([1-9A-HJ-NP-Za-km-z]{32,44})\"\)", lib.read_text(encoding="utf-8"))
        if m:
            return Pubkey.from_string(m.group(1))
    raise RuntimeError("program id unknown: set LIFELINE_PROGRAM_ID or deploy (data/devnet.json / Anchor.toml)")


def program_id() -> Pubkey:
    load_env()
    return _program_id_cached(os.environ.get("LIFELINE_PROGRAM_ID", "").strip())


def _find(seeds: list[bytes], pid: Pubkey | None) -> tuple[Pubkey, int]:
    return Pubkey.find_program_address(seeds, pid or program_id())


def config_pda(pid: Pubkey | None = None) -> tuple[Pubkey, int]:
    return _find([b"config"], pid)


def vault_pda(tier: int, pid: Pubkey | None = None) -> tuple[Pubkey, int]:
    return _find([b"vault", bytes([tier])], pid)


def vault_usdc_pda(vault, pid: Pubkey | None = None) -> tuple[Pubkey, int]:
    return _find([b"vault_usdc", pk_bytes(vault)], pid)


def position_pda(vault, owner, pid: Pubkey | None = None) -> tuple[Pubkey, int]:
    return _find([b"position", pk_bytes(vault), pk_bytes(owner)], pid)


def exposure_pda(vault, token_mint, pid: Pubkey | None = None) -> tuple[Pubkey, int]:
    return _find([b"exposure", pk_bytes(vault), pk_bytes(token_mint)], pid)


def policy_pda(quote_id: bytes, pid: Pubkey | None = None) -> tuple[Pubkey, int]:
    if len(quote_id) != 16:
        raise ValueError("quote_id must be 16 bytes")
    return _find([b"policy", bytes(quote_id)], pid)


def book_pda(seq: int, pid: Pubkey | None = None) -> tuple[Pubkey, int]:
    return _find([b"book", int(seq).to_bytes(8, "little")], pid)


def ata(owner, mint) -> Pubkey:
    """Associated token account (classic SPL Token program)."""
    return Pubkey.find_program_address(
        [pk_bytes(owner), bytes(TOKEN_PROGRAM_ID), pk_bytes(mint)], ASSOCIATED_TOKEN_PROGRAM_ID)[0]


# ---------------------------------------------------------------------------- P1 creator bonds (CONTRACTS section 8)
def bond_pda(token_mint, pid: Pubkey | None = None) -> tuple[Pubkey, int]:
    return _find([b"bond", pk_bytes(token_mint)], pid)


def bond_usdc_pda(bond, pid: Pubkey | None = None) -> tuple[Pubkey, int]:
    return _find([b"bond_usdc", pk_bytes(bond)], pid)


def bond_cover_pda(policy, pid: Pubkey | None = None) -> tuple[Pubkey, int]:
    return _find([b"bond_cover", pk_bytes(policy)], pid)
