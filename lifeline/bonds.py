"""P1 creator bonds: the numbers shown for a bond and the creator-proof rule (docs/CONTRACTS.md section 8).

Pure functions over decoded onchain accounts (lifeline/chain/accounts.py `Bond`, `BondCover`, `Vault`) plus one
reader of MAINNET mint data for the creator proof. Every number here comes from Lifeline's own program accounts;
no CoinGecko data is used.
"""
from __future__ import annotations

import base64
from typing import Any

from solders.pubkey import Pubkey

from .codec.pda import pk_bytes

BOND_MIN_POST_USDC = 10_000_000          # programs/lifeline/src/constants.rs BOND_MIN_POST_USDC
BOND_WITHDRAW_COOLDOWN_SECS = 86_400     # programs/lifeline/src/constants.rs BOND_WITHDRAW_COOLDOWN_SECS
BOND_COVER_STATUS = {0: "reserved", 1: "paid", 2: "released"}

METADATA_PROGRAM_ID = Pubkey.from_string("metaqbxxUerdq28cj1RbAWkYQm3ybzjb6a8bt518x1s")


def bonded_bps(free: int, per_token_cap: int) -> int:
    """"Bonded X%" in basis points: min(10_000, floor(free * 10_000 / per_token_cap)); 0 without a cap."""
    if per_token_cap <= 0 or free <= 0:
        return 0
    return min(10_000, (int(free) * 10_000) // int(per_token_cap))


def badge_label(bps: int) -> str:
    """"Bonded X%" with X = floor(bps / 100); a bond under 1% of the cap reads "Bonded <1%"."""
    if 0 < bps < 100:
        return "Bonded <1%"
    return f"Bonded {bps // 100}%"


def bond_part(cover: int, free: int) -> int:
    """What a bonded purchase of `cover` would reserve from a bond with `free` capital (min(cover, free))."""
    return max(0, min(int(cover), int(free)))


def bond_summary(bond: dict | None, per_token_cap: int, cover: int | None = None) -> dict:
    """Public view of one token's bond: amounts, the Bonded X% badge and, for a cover, the first-loss split."""
    if not bond:
        return {"exists": False, "bonded_bps": 0, "label": None}
    free = int(bond["amount"]) - int(bond["reserved"])
    bps = bonded_bps(free, per_token_cap)
    out = {"exists": True, "pubkey": bond.get("pubkey"), "owner": bond["owner"], "token_mint": bond["token_mint"],
           "amount": int(bond["amount"]), "reserved": int(bond["reserved"]), "free": free,
           "paid_total": int(bond["paid_total"]), "posted_total": int(bond["posted_total"]),
           "last_post_ts": int(bond["last_post_ts"]),
           "withdraw_after": int(bond["last_post_ts"]) + BOND_WITHDRAW_COOLDOWN_SECS,
           "per_token_cap": int(per_token_cap), "bonded_bps": bps,
           "label": badge_label(bps)}
    if cover is not None:
        part = bond_part(cover, free)
        out["for_cover"] = {"cover": int(cover), "from_bond": part, "from_vault": int(cover) - part,
                            "policy_bonded_bps": (part * 10_000) // int(cover) if cover else 0}
    return out


def cover_view(bc: dict | None) -> dict | None:
    """Public view of a policy's BondCover (the bond share fixed at purchase)."""
    if not bc:
        return None
    return {"amount": int(bc["amount"]), "status": BOND_COVER_STATUS.get(int(bc["status"]), "?"),
            "resolved_at": int(bc["resolved_at"]) or None, "pubkey": bc.get("pubkey"), "bond": bc["bond"]}


# ---------------------------------------------------------------------------------------------- creator proof
def metadata_pda(mint: str) -> Pubkey:
    return Pubkey.find_program_address([b"metadata", bytes(METADATA_PROGRAM_ID), pk_bytes(mint)],
                                       METADATA_PROGRAM_ID)[0]


def _mint_authority(data: bytes) -> str | None:
    """SPL mint layout: COption<Pubkey> mint_authority (u32 tag + 32 bytes) first. Token-2022 shares it."""
    if len(data) < 36 or int.from_bytes(data[0:4], "little") != 1:
        return None
    return str(Pubkey.from_bytes(data[4:36]))


def _update_authority(data: bytes) -> str | None:
    """Metaplex Metadata v1 layout: key u8 (4 = MetadataV1) | update_authority 32 | mint 32 | ..."""
    if len(data) < 65 or data[0] != 4:
        return None
    return str(Pubkey.from_bytes(data[1:33]))


def _account_bytes(rpc: Any, pubkey: str) -> bytes | None:
    res = rpc.call("getAccountInfo", [str(pubkey), {"encoding": "base64"}])
    v = (res or {}).get("value")
    return base64.b64decode(v["data"][0]) if v else None


def creator_proof(mint: str, poster: str, rpc: Any) -> dict:
    """Is the bond poster provably the token's creator? Rule (CONTRACTS section 8): the poster is the token's
    current MAINNET mint authority, or the update authority of its Metaplex metadata account. Anything else
    (including pump.fun tokens, whose mint authority is revoked and whose metadata update authority is the
    launchpad's) is shown only as "posted by <wallet>". Read at display time from mainnet RPC, never onchain."""
    out = {"verified": False, "role": None, "mint_authority": None, "update_authority": None, "checked": False}
    if rpc is None:
        return out
    try:
        mint_data = _account_bytes(rpc, mint)
        meta_data = _account_bytes(rpc, str(metadata_pda(mint)))
    except Exception as e:  # noqa: BLE001
        out["error"] = f"mainnet RPC: {str(e)[:120]}"
        return out
    out["checked"] = True
    out["mint_authority"] = _mint_authority(mint_data) if mint_data else None
    out["update_authority"] = _update_authority(meta_data) if meta_data else None
    if out["mint_authority"] == poster:
        out.update(verified=True, role="mint authority")
    elif out["update_authority"] == poster:
        out.update(verified=True, role="metadata update authority")
    return out


# ---------------------------------------------------------------------------- does the deployed program have bonds?
ANCHOR_FALLBACK_NOT_FOUND = 101   # anchor_lang ErrorCode::InstructionFallbackNotFound


def program_supports_bonds(chain: Any) -> bool | None:
    """True when the program deployed on the chain's cluster has the P1 bond instructions, False when it is the
    P0 build (an upgrade is pending), None when it could not be checked.

    Simulates `resolve_bond` for a policy that does not exist (no signature check, nothing is sent): a program
    without the instruction fails Anchor dispatch with InstructionFallbackNotFound (101); one with it gets past
    dispatch and fails on the missing Policy account. The fake chain always has bonds."""
    if getattr(chain, "cluster", "") == "fake" or getattr(chain, "rpc", None) is None:
        return True
    relayer = getattr(chain, "relayer", None)
    if relayer is None:
        return None
    try:
        from solders.hash import Hash

        from .chain import ix as IX
        from .chain.client import unsigned_tx_b64
        from .codec.pda import vault_pda

        payer = relayer.solders().pubkey()
        probe = Pubkey.from_bytes(bytes(32))            # never a Policy account
        tx = unsigned_tx_b64([IX.resolve_bond(payer, probe, vault_pda(0, chain.pid)[0], probe, chain.pid)], payer,
                             Hash.default())
        res = chain.rpc.call("simulateTransaction", [tx, {"encoding": "base64", "sigVerify": False,
                                                          "replaceRecentBlockhash": True, "commitment": "confirmed"}])
        err = ((res or {}).get("value") or {}).get("err")
    except Exception:  # noqa: BLE001
        return None
    if isinstance(err, dict) and "InstructionError" in err:
        detail = err["InstructionError"][1]
        if isinstance(detail, dict) and detail.get("Custom") == ANCHOR_FALLBACK_NOT_FOUND:
            return False
        return True
    return None if err else True
