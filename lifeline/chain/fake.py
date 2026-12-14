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
from ..codec.messages import FLAG_REPLAY, QuoteFields, Signed, VerdictFields, quote_message, verdict_message
from .. import cluster as _cluster
from ..codec.pda import policy_pda, vault_pda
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
        ixs = IX.with_ed25519(signed, IX.buy_policy(q, self.usdc_mint, self.treasury, self.pid))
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


def fake_from_signers(pricing: Signer, settler: Signer) -> FakeChain:
    return FakeChain(pricing.public, settler.public)


__all__ = ["FakeChain", "fake_from_signers", "base64"]
