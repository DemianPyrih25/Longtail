"""In-memory stand-in for LifelineChain (tests and `LIFELINE_CHAIN=fake` offline mode).

It enforces the same signature rules as the program for buy/settle (Ed25519 ix by the right key,
message bytes equal to the reconstruction) so API tests exercise real codec paths. It is NOT a
program simulator: caps and share math are only approximated.
"""
from __future__ import annotations

import base64
import hashlib
import time
from typing import Any

from solders.hash import Hash
from solders.pubkey import Pubkey

from ..codec.keys import Signer, verify
from ..codec.messages import FLAG_BONDED, FLAG_REPLAY, QuoteFields, Signed, VerdictFields, quote_message, verdict_message
from .. import cluster as _cluster
from ..codec.pda import bond_cover_pda, bond_pda, policy_pda, vault_pda
from . import ix as IX
from .client import unsigned_tx_b64

FAKE_PID = Pubkey.from_string("LiFe1ine11111111111111111111111111111111111")


class FakeChain:
    cluster = "fake"

    def __init__(self, pricing_pub: bytes, settler_pub: bytes, pid: Pubkey = FAKE_PID):
        self.pid = pid
        self.pricing_pub = pricing_pub
        self.settler_pub = settler_pub
        self.usdc_mint = Pubkey.from_bytes(hashlib.sha256(b"fake-usdc").digest())
        self.treasury = Pubkey.from_bytes(hashlib.sha256(b"fake-treasury").digest())
        self.policies: dict[str, dict] = {}
        self.pending_buys: dict[str, tuple[QuoteFields, Signed]] = {}
        self.commits: dict[int, dict] = {}
        self.sent: list[tuple[str, Any]] = []
        self.vault_state = {t: {"tier": t, "total_assets": 10_000_000_000, "total_shares": 10_000_000_000,
                                "locked": 0, "max_utilization_bps": 8000, "per_token_cap_usdc": 5_000_000_000,
                                "per_policy_max_usdc": 1_000_000_000, "daily_cap_bps_of_assets": 2500,
                                "day_index": 0, "day_sold": 0} for t in (0, 1)}
        self.now = lambda: int(time.time())
        self.fail_next: str | None = None
        self.expire_grace_secs = 21_600
        self.bonds: dict[str, dict] = {}          # P1: mint -> decoded Bond
        self.bond_covers: dict[str, dict] = {}    # P1: policy pda -> decoded BondCover

    def _sig(self, *parts: Any) -> str:
        import base58
        return base58.b58encode(hashlib.sha512(repr(parts).encode() + str(len(self.sent)).encode()).digest()).decode()

    def explorer_tx(self, sig: str) -> str:
        return f"https://explorer.solana.com/tx/{sig}?cluster=devnet"

    def explorer_address(self, addr: str) -> str:
        return f"https://explorer.solana.com/address/{addr}?cluster=devnet"

    def vault_of(self, tier: int) -> Pubkey:
        return vault_pda(tier, self.pid)[0]

    # ---- user path
    def buy_tx(self, q: QuoteFields, signed: Signed) -> str:
        build = IX.buy_policy_bonded if q.flags & FLAG_BONDED else IX.buy_policy
        ixs = IX.with_ed25519(signed, build(q, self.usdc_mint, self.treasury, self.pid))
        b64 = unsigned_tx_b64(ixs, q.buyer, Hash.default())
        self.pending_buys[q.quote_id.hex()] = (q, signed)
        return b64

    def simulate_wallet_submit(self, quote_id: bytes, at: int | None = None) -> str:
        """What a wallet + the program would do with the tx from buy_tx: check, then create the Policy."""
        q, signed = self.pending_buys[quote_id.hex()]
        now = self.now() if at is None else at
        if signed.pubkey != self.pricing_pub or not verify(signed.pubkey, signed.message, signed.signature):
            raise RuntimeError("BadEd25519Ix / SignerMismatch")
        if signed.message != quote_message(q, self.pid, _cluster.genesis()):
            raise RuntimeError("MessageMismatch")
        if now > q.expires_at:
            raise RuntimeError("QuoteExpired")
        key = str(policy_pda(q.quote_id, self.pid)[0])
        if key in self.policies:
            raise RuntimeError("policy already exists (replay)")
        if q.flags & FLAG_BONDED:   # buy_policy_bonded: reserve min(cover, free) of the token's bond
            if q.flags & FLAG_REPLAY:
                raise RuntimeError("BadParam (6022): REPLAY | BONDED")
            b = self.bonds.get(str(q.token_mint))
            if not b:
                raise RuntimeError("AccountNotInitialized (bond)")
            part = min(q.cover_usdc, b["amount"] - b["reserved"])
            b["reserved"] += part
            b["free"] = b["amount"] - b["reserved"]
            self.bond_covers[key] = {"policy": key, "bond": b["pubkey"], "vault": str(q.vault), "amount": part,
                                     "status": 0, "resolved_at": 0, "bump": 255,
                                     "pubkey": str(bond_cover_pda(key, self.pid)[0])}
        sig = self._sig("buy", key)
        self.policies[key] = {
            "pubkey": key, "quote_id": q.quote_id.hex(), "buyer": str(q.buyer), "token_mint": str(q.token_mint),
            "vault": str(q.vault), "cover": q.cover_usdc, "premium": q.premium_usdc, "start_ts": now,
            "end_ts": now + q.window_secs, "terms_commit": q.terms_commit.hex(), "model_version": 0,
            "flags": q.flags, "status": 0, "verdict_code": 0, "rule_version": 0, "evidence_commit": "00" * 32,
            "decided_at": 0, "_sig": sig, "block_time": now,
        }
        self.sent.append(("buy", key))
        return sig

    def verify_purchase(self, sig: str, quote_id: bytes) -> dict:
        key = str(policy_pda(quote_id, self.pid)[0])
        pol = self.policies.get(key)
        if not pol or pol["_sig"] != sig:
            raise RuntimeError("transaction does not create this policy")
        return {k: v for k, v in pol.items() if not k.startswith("_")}

    def claim_tx(self, buyer: str, policy_key: str, vault: str, token_mint: str) -> str:
        return unsigned_tx_b64([IX.claim(buyer, self.usdc_mint, policy_key, vault, token_mint, self.pid)], buyer,
                               Hash.default())

    def policy(self, quote_id: bytes) -> dict | None:
        return self.policies.get(str(policy_pda(quote_id, self.pid)[0]))

    # ---- settler
    def settle(self, policy_key: str, vault: str, token_mint: str, v: VerdictFields, signed: Signed) -> str:
        if self.fail_next:
            msg, self.fail_next = self.fail_next, None
            raise RuntimeError(msg)
        pol = self.policies.get(policy_key)
        if signed.pubkey != self.settler_pub or not verify(signed.pubkey, signed.message, signed.signature):
            raise RuntimeError("BadEd25519Ix / SignerMismatch")
        if signed.message != verdict_message(v, policy_key, self.pid, _cluster.genesis()):
            raise RuntimeError("MessageMismatch")
        if not pol or pol["status"] != 0:
            raise RuntimeError("PolicyNotActive")
        vb = signed.message[115]
        code = int.from_bytes(signed.message[116:118], "little")
        decided_at = int.from_bytes(signed.message[122:130], "little", signed=True)
        now = self.now()
        if vb not in (1, 2, 3):
            raise RuntimeError("BadVerdict")
        if (vb in (1, 2) and code != 0) or (vb == 3 and not 200 <= code <= 399):
            raise RuntimeError("BadCode")
        if vb == 1 and now < pol["start_ts"]:
            raise RuntimeError("TooEarly")
        # program: NO_EVENT needs now > end_ts and decided_at >= end_ts, except for REPLAY policies
        # (a closed historical window, decided as of that window's own time)
        if vb == 2 and not (pol["flags"] & FLAG_REPLAY) and not (now > pol["end_ts"] and decided_at >= pol["end_ts"]):
            raise RuntimeError("TooEarly (6016)")
        pol["status"] = {1: 1, 2: 2, 3: 3}[vb]
        pol["verdict_code"] = int.from_bytes(signed.message[116:118], "little")
        pol["evidence_commit"] = signed.message[130:162].hex()
        pol["decided_at"] = v.decided_at
        sig = self._sig("settle", policy_key)
        self.sent.append(("settle", policy_key))
        return sig

    def expire(self, policy_key: str, buyer: str, vault: str, token_mint: str) -> str:
        # program: Active -> refund after end_ts + grace; settled NO_EVENT (2) / REFUSE (3) -> finalized to
        # Expired at any time, no funds move, verdict fields kept. Stricter than the program on Payout,
        # Claimed and Expired (the program no-ops) so tests catch a wrong expire call.
        pol = self.policies.get(policy_key)
        if pol and pol["status"] in (2, 3):
            pol["status"] = 5
            self.sent.append(("expire", policy_key))
            return self._sig("expire", policy_key)
        if not pol or pol["status"] != 0:
            raise RuntimeError("PolicyNotActive")
        if self.now() <= pol["end_ts"] + self.expire_grace_secs:
            raise RuntimeError("TooEarly (6016)")
        pol["status"] = 5
        self.sent.append(("expire", policy_key))
        return self._sig("expire", policy_key)

    # ---- book
    def commit_book(self, seq: int, root: bytes, count: int, from_ts: int, to_ts: int, kind: int) -> str:
        if self.fail_next:
            msg, self.fail_next = self.fail_next, None
            raise RuntimeError(msg)
        if seq in self.commits:
            raise RuntimeError("book commit seq already used")
        self.commits[seq] = {"seq": seq, "root": root.hex(), "count": count, "from_ts": from_ts, "to_ts": to_ts,
                             "kind": kind, "committed_at": self.now()}
        sig = self._sig("book", seq)
        self.sent.append(("book", seq))
        return sig

    def book_commit(self, seq: int) -> dict | None:
        return self.commits.get(seq)

    # ---- vaults & faucet
    def vaults(self) -> list[dict]:
        return [dict(v, pubkey=str(self.vault_of(t)), name=("core", "frontier")[t]) for t, v in self.vault_state.items()]

    def config(self) -> dict:
        import base58
        return {"pricing_key": base58.b58encode(self.pricing_pub).decode(),
                "settler_key": base58.b58encode(self.settler_pub).decode(), "paused": False}

    def faucet(self, wallet: str, amount: int) -> str:
        self.sent.append(("faucet", wallet))
        return self._sig("faucet", wallet, amount)

    # ---- P1 creator bonds
    def simulate_post_bond(self, owner: str, token_mint: str, amount: int, at: int | None = None) -> None:
        now = self.now() if at is None else at
        b = self.bonds.get(token_mint)
        if b is None:
            b = self.bonds[token_mint] = {
                "token_mint": token_mint, "owner": owner, "bond_usdc": "", "amount": 0, "reserved": 0, "paid_total": 0,
                "posted_total": 0, "last_post_ts": 0, "bump": 255, "bond_usdc_bump": 255,
                "pubkey": str(bond_pda(token_mint, self.pid)[0])}
        b.update(owner=owner, amount=b["amount"] + amount, posted_total=b["posted_total"] + amount, last_post_ts=now)
        b["free"] = b["amount"] - b["reserved"]

    def bond(self, token_mint) -> dict | None:
        b = self.bonds.get(str(token_mint))
        return dict(b) if b else None

    def bonds_many(self, mints: list[str]) -> dict[str, dict]:
        return {m: dict(self.bonds[m]) for m in mints if m in self.bonds}

    def bond_cover(self, policy_key) -> dict | None:
        bc = self.bond_covers.get(str(policy_key))
        return dict(bc) if bc else None

    def bond_covers_many(self, policy_keys: list[str]) -> dict[str, dict]:
        return {p: dict(self.bond_covers[p]) for p in policy_keys if p in self.bond_covers}

    def all_bonds(self) -> list[dict]:
        return [dict(b) for b in self.bonds.values()]

    def resolve_bond(self, policy_key: str, vault: str, token_mint: str) -> str:
        """Program rule (CONTRACTS 8.3): Payout/Claimed -> the bond pays its share (Paid); NoEvent, Refused or
        Expired -> released; Active -> BondPolicyOpen; already resolved -> BondAlreadyResolved.
        Note: this fake's settle/expire never resolve the bond themselves, so the service's bond sweeper does."""
        bc = self.bond_covers.get(str(policy_key))
        pol = self.policies.get(str(policy_key))
        if not bc or not pol:
            raise RuntimeError("AccountNotInitialized (bond_cover)")
        if bc["status"] != 0:
            raise RuntimeError("BondAlreadyResolved (6031)")
        b = self.bonds[str(token_mint)]
        part = bc["amount"]
        if pol["status"] in (1, 4):
            b.update(amount=b["amount"] - part, reserved=b["reserved"] - part, paid_total=b["paid_total"] + part)
            bc["status"] = 1
        elif pol["status"] in (2, 3, 5):
            b["reserved"] -= part
            bc["status"] = 2
        else:
            raise RuntimeError("BondPolicyOpen (6030)")
        b["free"] = b["amount"] - b["reserved"]
        bc["resolved_at"] = self.now()
        self.sent.append(("resolve_bond", str(policy_key)))
        return self._sig("resolve_bond", policy_key)

    def post_bond_tx(self, owner: str, token_mint: str, amount: int) -> str:
        return unsigned_tx_b64([IX.post_bond(owner, self.usdc_mint, token_mint, amount, self.pid)], owner,
                               Hash.default())

    def withdraw_bond_tx(self, owner: str, token_mint: str, amount: int) -> str:
        return unsigned_tx_b64([IX.withdraw_bond(owner, self.usdc_mint, token_mint, amount, self.pid)], owner,
                               Hash.default())


def fake_from_signers(pricing: Signer, settler: Signer) -> FakeChain:
    return FakeChain(pricing.public, settler.public)


__all__ = ["FakeChain", "fake_from_signers", "base64"]
