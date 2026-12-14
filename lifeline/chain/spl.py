"""Minimal SPL Token / ATA instruction builders (classic Token program) for the test-USDC mint."""
from __future__ import annotations

import struct

from solders.instruction import AccountMeta, Instruction
from solders.pubkey import Pubkey
from solders.system_program import CreateAccountParams, create_account

from ..codec.pda import ASSOCIATED_TOKEN_PROGRAM_ID, SYSTEM_PROGRAM_ID, TOKEN_PROGRAM_ID, ata, to_pubkey

MINT_LEN = 82
TOKEN_ACCOUNT_LEN = 165


def create_mint_account(payer, mint, lamports: int) -> Instruction:
    return create_account(CreateAccountParams(from_pubkey=to_pubkey(payer), to_pubkey=to_pubkey(mint),
                                              lamports=lamports, space=MINT_LEN, owner=TOKEN_PROGRAM_ID))


def initialize_mint2(mint, decimals: int, mint_authority, freeze_authority=None) -> Instruction:
    data = bytes([20, decimals]) + bytes(to_pubkey(mint_authority))
    data += (bytes([1]) + bytes(to_pubkey(freeze_authority))) if freeze_authority else bytes([0]) + bytes(32)
    return Instruction(TOKEN_PROGRAM_ID, data, [AccountMeta(to_pubkey(mint), False, True)])


def create_ata_idempotent(payer, owner, mint) -> Instruction:
    return Instruction(ASSOCIATED_TOKEN_PROGRAM_ID, bytes([1]), [
        AccountMeta(to_pubkey(payer), True, True),
        AccountMeta(ata(owner, mint), False, True),
        AccountMeta(to_pubkey(owner), False, False),
        AccountMeta(to_pubkey(mint), False, False),
        AccountMeta(SYSTEM_PROGRAM_ID, False, False),
        AccountMeta(TOKEN_PROGRAM_ID, False, False),
    ])


def mint_to(mint, dest, authority, amount: int) -> Instruction:
    return Instruction(TOKEN_PROGRAM_ID, bytes([7]) + struct.pack("<Q", amount), [
        AccountMeta(to_pubkey(mint), False, True),
        AccountMeta(to_pubkey(dest), False, True),
        AccountMeta(to_pubkey(authority), True, False),
    ])


def token_account_amount(data: bytes) -> int:
    """SPL token account layout: mint 32 | owner 32 | amount u64 | ..."""
    return struct.unpack_from("<Q", data, 64)[0]


def mint_supply_decimals(data: bytes) -> tuple[int, int]:
    """SPL mint layout: COption<authority> 36 | supply u64 | decimals u8 | ..."""
    return struct.unpack_from("<Q", data, 36)[0], data[44]


__all__ = ["create_mint_account", "initialize_mint2", "create_ata_idempotent", "mint_to", "Pubkey"]
