"""Instruction builders for the `lifeline` Anchor program (solders).

- Anchor instruction discriminator = sha256("global:<ix_name>")[:8]; args are Borsh (little-endian).
- Account order for every instruction lives in ACCOUNTS below: the ONE place to keep in sync with
  `programs/lifeline/src` (tests/test_codec_chain.py checks it against the IDL when one is present).
- buy_policy / settle_policy are preceded by an Ed25519Program instruction carrying the signed message
  inline (CONTRACTS section 3): num_signatures = 1, all *_instruction_index = u16::MAX.
"""
from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass
from typing import Any

from solders.instruction import AccountMeta, Instruction
from solders.pubkey import Pubkey

from ..codec.messages import Signed, _b16, _b32, _code_num, _verdict_byte, pack_version
from ..codec.pda import (
    ED25519_PROGRAM_ID, SYSTEM_PROGRAM_ID, SYSVAR_INSTRUCTIONS_ID, SYSVAR_RENT_ID, TOKEN_PROGRAM_ID,
    ata, bond_cover_pda, bond_pda, bond_usdc_pda, book_pda, config_pda, exposure_pda, policy_pda, position_pda,
    program_id, to_pubkey, vault_pda, vault_usdc_pda,
)

U16_MAX = 0xFFFF
BPF_LOADER_UPGRADEABLE_ID = Pubkey.from_string("BPFLoaderUpgradeab1e11111111111111111111111")


def program_data_pda(pid: Pubkey | None = None) -> Pubkey:
    """ProgramData account of the program (initialize_config requires its upgrade authority as admin)."""
    return Pubkey.find_program_address([bytes(pid or program_id())], BPF_LOADER_UPGRADEABLE_ID)[0]


def discriminator(ix_name: str) -> bytes:
    return hashlib.sha256(f"global:{ix_name}".encode()).digest()[:8]


def account_discriminator(name: str) -> bytes:
    return hashlib.sha256(f"account:{name}".encode()).digest()[:8]


# (name, writable, signer) in program order. Keep in sync with programs/lifeline/src.
ACCOUNTS: dict[str, list[tuple[str, bool, bool]]] = {
    "initialize_config": [("admin", True, True), ("config", True, False), ("usdc_mint", False, False),
                          ("treasury", False, False), ("program_data", False, False),
                          ("system_program", False, False)],
    "update_config": [("admin", False, True), ("config", True, False)],
    "create_vault": [("admin", True, True), ("config", False, False), ("vault", True, False),
                     ("vault_usdc", True, False), ("usdc_mint", False, False), ("token_program", False, False),
                     ("system_program", False, False)],
    "deposit": [("owner", True, True), ("config", False, False), ("vault", True, False),
                ("vault_usdc", True, False), ("position", True, False), ("owner_usdc", True, False),
                ("token_program", False, False), ("system_program", False, False)],
    "withdraw": [("owner", True, True), ("config", False, False), ("vault", True, False),
                 ("vault_usdc", True, False), ("position", True, False), ("owner_usdc", True, False),
                 ("token_program", False, False)],
    "buy_policy": [("buyer", True, True), ("config", False, False), ("vault", True, False),
                   ("vault_usdc", True, False), ("token_mint", False, False), ("exposure", True, False),
                   ("policy", True, False), ("buyer_usdc", True, False), ("treasury", True, False),
                   ("instructions", False, False), ("token_program", False, False),
                   ("system_program", False, False)],
    "settle_policy": [("relayer", True, True), ("config", False, False), ("policy", True, False),
                      ("vault", True, False), ("exposure", True, False), ("instructions", False, False)],
    "claim": [("buyer", True, True), ("config", False, False), ("policy", True, False), ("vault", True, False),
              ("vault_usdc", True, False), ("exposure", True, False), ("buyer_usdc", True, False),
              ("token_program", False, False)],
    "expire": [("caller", True, True), ("config", False, False), ("policy", True, False), ("vault", True, False),
               ("vault_usdc", True, False), ("exposure", True, False), ("buyer_usdc", True, False),
               ("token_program", False, False)],
    "commit_book": [("committer", True, True), ("config", False, False), ("book", True, False),
                    ("system_program", False, False)],
    # ---- P1 creator bonds (CONTRACTS section 8), appended
    "post_bond": [("poster", True, True), ("config", False, False), ("token_mint", False, False),
                  ("usdc_mint", False, False), ("bond", True, False), ("bond_usdc", True, False),
                  ("poster_usdc", True, False), ("token_program", False, False), ("system_program", False, False)],
    "withdraw_bond": [("owner", True, True), ("config", False, False), ("bond", True, False),
                      ("bond_usdc", True, False), ("owner_usdc", True, False), ("token_program", False, False)],
    "buy_policy_bonded": [("buyer", True, True), ("config", False, False), ("vault", True, False),
                          ("vault_usdc", True, False), ("token_mint", False, False), ("exposure", True, False),
                          ("policy", True, False), ("buyer_usdc", True, False), ("treasury", True, False),
                          ("instructions", False, False), ("token_program", False, False),
                          ("system_program", False, False), ("bond", True, False), ("bond_cover", True, False)],
    "resolve_bond": [("caller", True, True), ("policy", False, False), ("bond_cover", True, False),
                     ("bond", True, False), ("bond_usdc", True, False), ("vault", True, False),
                     ("vault_usdc", True, False), ("token_program", False, False)],
}

FIXED = {"system_program": SYSTEM_PROGRAM_ID, "token_program": TOKEN_PROGRAM_ID, "rent": SYSVAR_RENT_ID,
         "instructions": SYSVAR_INSTRUCTIONS_ID}


def build(ix_name: str, accounts: dict[str, Any], data: bytes, pid: Pubkey | None = None) -> Instruction:
    metas = []
    for name, w, s in ACCOUNTS[ix_name]:
        key = accounts.get(name, FIXED.get(name))
        if key is None:
            raise KeyError(f"{ix_name}: missing account {name!r}")
        metas.append(AccountMeta(to_pubkey(key), is_signer=s, is_writable=w))
    return Instruction(pid or program_id(), discriminator(ix_name) + data, metas)


# ---------------------------------------------------------------------------- Ed25519 precompile ix
def ed25519_instruction(pubkey: bytes, signature: bytes, message: bytes) -> Instruction:
    """Single-signature Ed25519Program ix with pubkey, signature and message inline (indices = u16::MAX)."""
    if len(pubkey) != 32 or len(signature) != 64:
        raise ValueError("bad pubkey/signature length")
    header_len = 2 + 14
    pk_off = header_len
    sig_off = pk_off + 32
    msg_off = sig_off + 64
    data = bytes([1, 0]) + struct.pack("<HHHHHHH", sig_off, U16_MAX, pk_off, U16_MAX, msg_off, len(message),
                                       U16_MAX) + pubkey + signature + message
    return Instruction(ED25519_PROGRAM_ID, data, [])


def parse_ed25519_instruction(data: bytes) -> tuple[bytes, bytes, bytes]:
    """Inverse of ed25519_instruction with the same checks the program makes. Returns (pubkey, sig, msg)."""
    if len(data) < 16 or data[0] != 1:
        raise ValueError("num_signatures != 1")
    sig_off, sig_ix, pk_off, pk_ix, msg_off, msg_len, msg_ix = struct.unpack_from("<HHHHHHH", data, 2)
    if (sig_ix, pk_ix, msg_ix) != (U16_MAX,) * 3:
        raise ValueError("instruction indices must be u16::MAX")
    return data[pk_off:pk_off + 32], data[sig_off:sig_off + 64], data[msg_off:msg_off + msg_len]


# ---------------------------------------------------------------------------- program instructions
@dataclass
class VaultParams:
    max_utilization_bps: int = 8000
    per_token_cap_usdc: int = 5_000_000_000      # 5,000 USDC
    per_policy_max_usdc: int = 1_000_000_000     # 1,000 USDC
    daily_cap_bps_of_assets: int = 2500

    def pack(self) -> bytes:
        return struct.pack("<HQQH", self.max_utilization_bps, self.per_token_cap_usdc, self.per_policy_max_usdc,
                           self.daily_cap_bps_of_assets)


def initialize_config(admin, usdc_mint, treasury, pricing_key, settler_key, protocol_fee_bps: int = 1000,
                      pid: Pubkey | None = None) -> Instruction:
    pid = pid or program_id()
    data = bytes(to_pubkey(pricing_key)) + bytes(to_pubkey(settler_key)) + struct.pack("<H", protocol_fee_bps)
    return build("initialize_config", {"admin": admin, "config": config_pda(pid)[0], "usdc_mint": usdc_mint,
                                       "treasury": treasury, "program_data": program_data_pda(pid)}, data, pid)


def create_vault(admin, usdc_mint, tier: int, params: VaultParams | None = None,
                 pid: Pubkey | None = None) -> Instruction:
    pid = pid or program_id()
    vault = vault_pda(tier, pid)[0]
    data = bytes([tier]) + (params or VaultParams()).pack()
    return build("create_vault", {"admin": admin, "config": config_pda(pid)[0], "vault": vault,
                                  "vault_usdc": vault_usdc_pda(vault, pid)[0], "usdc_mint": usdc_mint}, data, pid)


def _vault_accounts(owner, usdc_mint, tier: int, pid: Pubkey) -> dict[str, Any]:
    vault = vault_pda(tier, pid)[0]
    return {"owner": owner, "config": config_pda(pid)[0], "vault": vault,
            "vault_usdc": vault_usdc_pda(vault, pid)[0], "position": position_pda(vault, owner, pid)[0],
            "owner_usdc": ata(owner, usdc_mint)}


def deposit(owner, usdc_mint, tier: int, amount: int, pid: Pubkey | None = None) -> Instruction:
    pid = pid or program_id()
    return build("deposit", _vault_accounts(owner, usdc_mint, tier, pid), struct.pack("<Q", amount), pid)


def withdraw(owner, usdc_mint, tier: int, shares: int, pid: Pubkey | None = None) -> Instruction:
    pid = pid or program_id()
    return build("withdraw", _vault_accounts(owner, usdc_mint, tier, pid), struct.pack("<Q", shares), pid)


def buy_policy(q, usdc_mint, treasury, pid: Pubkey | None = None) -> Instruction:
    """`q`: QuoteFields (see codec.messages.quote_fields)."""
    pid = pid or program_id()
    qid = _b16(q.quote_id)
    vault = to_pubkey(q.vault)
    data = (qid + struct.pack("<QQIqq", q.cover_usdc, q.premium_usdc, q.window_secs, q.issued_at, q.expires_at)
            + _b32(q.terms_commit) + bytes([q.flags]) + struct.pack("<I", pack_version(q.model_version)))
    return build("buy_policy", {
        "buyer": q.buyer, "config": config_pda(pid)[0], "vault": vault, "vault_usdc": vault_usdc_pda(vault, pid)[0],
        "token_mint": q.token_mint, "exposure": exposure_pda(vault, q.token_mint, pid)[0],
        "policy": policy_pda(qid, pid)[0], "buyer_usdc": ata(q.buyer, usdc_mint), "treasury": treasury,
    }, data, pid)


def settle_policy(relayer, policy_pda_key, vault, token_mint, v, pid: Pubkey | None = None) -> Instruction:
    """`v`: VerdictFields."""
    pid = pid or program_id()
    data = (bytes([_verdict_byte(v.verdict)]) + struct.pack("<HIq", _code_num(v.code), pack_version(v.rule_version),
                                                            int(v.decided_at)) + _b32(v.evidence_commit))
    return build("settle_policy", {"relayer": relayer, "config": config_pda(pid)[0], "policy": policy_pda_key,
                                   "vault": vault, "exposure": exposure_pda(vault, token_mint, pid)[0]}, data, pid)


def claim(buyer, usdc_mint, policy_key, vault, token_mint, pid: Pubkey | None = None) -> Instruction:
    pid = pid or program_id()
    return build("claim", {"buyer": buyer, "config": config_pda(pid)[0], "policy": policy_key, "vault": vault,
                           "vault_usdc": vault_usdc_pda(vault, pid)[0],
                           "exposure": exposure_pda(vault, token_mint, pid)[0],
                           "buyer_usdc": ata(buyer, usdc_mint)}, b"", pid)


def expire(caller, buyer, usdc_mint, policy_key, vault, token_mint, pid: Pubkey | None = None) -> Instruction:
    pid = pid or program_id()
    return build("expire", {"caller": caller, "config": config_pda(pid)[0], "policy": policy_key, "vault": vault,
                            "vault_usdc": vault_usdc_pda(vault, pid)[0],
                            "exposure": exposure_pda(vault, token_mint, pid)[0],
                            "buyer_usdc": ata(buyer, usdc_mint)}, b"", pid)


def commit_book(authority, seq: int, root: bytes, count: int, from_ts: int, to_ts: int, kind: int,
                pid: Pubkey | None = None) -> Instruction:
    pid = pid or program_id()
    data = struct.pack("<Q", seq) + _b32(root) + struct.pack("<Iqq", count, from_ts, to_ts) + bytes([kind])
    return build("commit_book", {"committer": authority, "config": config_pda(pid)[0],
                                 "book": book_pda(seq, pid)[0]}, data, pid)


def with_ed25519(signed: Signed, ix: Instruction) -> list[Instruction]:
    """[Ed25519 ix, program ix] — the Ed25519 ix MUST be immediately before the program ix."""
    return [ed25519_instruction(signed.pubkey, signed.signature, signed.message), ix]


def update_config(admin, *, new_admin=None, pricing_key=None, settler_key=None, protocol_fee_bps: int | None = None,
                  max_quote_ttl_secs: int | None = None, expire_grace_secs: int | None = None,
                  paused: bool | None = None, pid: Pubkey | None = None) -> Instruction:
    """ConfigUpdate: every field Borsh Option<..>; None keeps the current value."""
    pid = pid or program_id()

    def opt(v, enc):
        return b"\x00" if v is None else b"\x01" + enc(v)
    pk = lambda v: bytes(to_pubkey(v))  # noqa: E731
    data = (opt(new_admin, pk) + opt(pricing_key, pk) + opt(settler_key, pk)
            + opt(protocol_fee_bps, lambda v: struct.pack("<H", v))
            + opt(max_quote_ttl_secs, lambda v: struct.pack("<q", v))
            + opt(expire_grace_secs, lambda v: struct.pack("<q", v)) + opt(paused, lambda v: bytes([1 if v else 0])))
    return build("update_config", {"admin": admin, "config": config_pda(pid)[0]}, data, pid)


# ---------------------------------------------------------------------------- P1 creator bonds (CONTRACTS section 8)
def post_bond(poster, usdc_mint, token_mint, amount: int, pid: Pubkey | None = None) -> Instruction:
    pid = pid or program_id()
    bond = bond_pda(token_mint, pid)[0]
    return build("post_bond", {"poster": poster, "config": config_pda(pid)[0], "token_mint": token_mint,
                               "usdc_mint": usdc_mint, "bond": bond, "bond_usdc": bond_usdc_pda(bond, pid)[0],
                               "poster_usdc": ata(poster, usdc_mint)}, struct.pack("<Q", amount), pid)


def withdraw_bond(owner, usdc_mint, token_mint, amount: int, pid: Pubkey | None = None) -> Instruction:
    pid = pid or program_id()
    bond = bond_pda(token_mint, pid)[0]
    return build("withdraw_bond", {"owner": owner, "config": config_pda(pid)[0], "bond": bond,
                                   "bond_usdc": bond_usdc_pda(bond, pid)[0], "owner_usdc": ata(owner, usdc_mint)},
                 struct.pack("<Q", amount), pid)


def buy_policy_bonded(q, usdc_mint, treasury, pid: Pubkey | None = None) -> Instruction:
    """buy_policy for a quote flagged BONDED: same instruction data, plus the token's Bond and a new BondCover."""
    pid = pid or program_id()
    base = buy_policy(q, usdc_mint, treasury, pid)
    qid = _b16(q.quote_id)
    vault = to_pubkey(q.vault)
    policy = policy_pda(qid, pid)[0]
    return build("buy_policy_bonded", {
        "buyer": q.buyer, "config": config_pda(pid)[0], "vault": vault, "vault_usdc": vault_usdc_pda(vault, pid)[0],
        "token_mint": q.token_mint, "exposure": exposure_pda(vault, q.token_mint, pid)[0], "policy": policy,
        "buyer_usdc": ata(q.buyer, usdc_mint), "treasury": treasury, "bond": bond_pda(q.token_mint, pid)[0],
        "bond_cover": bond_cover_pda(policy, pid)[0],
    }, bytes(base.data)[8:], pid)


def resolve_bond(caller, policy_key, vault, token_mint, pid: Pubkey | None = None) -> Instruction:
    """Permissionless: PAYOUT/Claimed moves the bond's share into the vault; NO_EVENT/REFUSE/Expired release it."""
    pid = pid or program_id()
    bond = bond_pda(token_mint, pid)[0]
    vault = to_pubkey(vault)
    return build("resolve_bond", {"caller": caller, "policy": policy_key,
                                  "bond_cover": bond_cover_pda(policy_key, pid)[0], "bond": bond,
                                  "bond_usdc": bond_usdc_pda(bond, pid)[0], "vault": vault,
                                  "vault_usdc": vault_usdc_pda(vault, pid)[0]}, b"", pid)
