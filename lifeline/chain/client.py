"""Devnet JSON-RPC client and the high-level `LifelineChain` used by the backend service.

The backend talks to the chain ONLY through `LifelineChain` (a fake with the same methods lives in
lifeline/chain/fake.py for tests and offline mode).
"""
from __future__ import annotations

import base64
import json
import time
from typing import Any

import httpx
from solders.hash import Hash
from solders.instruction import Instruction
from solders.keypair import Keypair
from solders.message import Message
from solders.pubkey import Pubkey
from solders.transaction import Transaction

from .. import cluster
from ..codec.keys import ROOT, Signer, load_env
from ..codec.messages import QuoteFields, Signed, VerdictFields
from ..codec.pda import ata, book_pda, config_pda, policy_pda, program_id, to_pubkey, vault_pda
from . import accounts as A
from . import ix as IX
from . import spl

DEVNET_RPC = "https://api.devnet.solana.com"
DEVNET_JSON = ROOT / "data" / "devnet.json"   # devnet state; the active cluster's file is cluster.state_path()


class RpcError(RuntimeError):
    pass


class RpcClient:
    def __init__(self, url: str | None = None, timeout: float = 30.0):
        load_env()
        self.url = url or cluster.rpc_url()
        self._http = httpx.Client(timeout=timeout)
        self._id = 0

    def call(self, method: str, params: list | None = None, retries: int = 3) -> Any:
        for attempt in range(retries + 1):
            self._id += 1
            try:
                r = self._http.post(self.url, json={"jsonrpc": "2.0", "id": self._id, "method": method,
                                                    "params": params or []})
            except httpx.HTTPError as e:
                if attempt == retries:
                    raise RpcError(f"{method}: network error {type(e).__name__}") from None
                time.sleep(1.5 * (attempt + 1))
                continue
            if r.status_code == 429 or r.status_code >= 500:
                if attempt == retries:
                    raise RpcError(f"{method}: HTTP {r.status_code}")
                time.sleep(2.0 * (attempt + 1))
                continue
            body = r.json()
            if "error" in body:
                raise RpcError(f"{method}: {json.dumps(body['error'])[:600]}")
            return body.get("result")
        raise RpcError(f"{method}: exhausted retries")

    # ---- reads
    def blockhash(self) -> Hash:
        res = self.call("getLatestBlockhash", [{"commitment": "confirmed"}])
        return Hash.from_string(res["value"]["blockhash"])

    def account_data(self, pubkey) -> bytes | None:
        res = self.call("getAccountInfo", [str(to_pubkey(pubkey)), {"encoding": "base64", "commitment": "confirmed"}])
        v = res and res.get("value")
        return base64.b64decode(v["data"][0]) if v else None

    def rent_exempt(self, size: int) -> int:
        return int(self.call("getMinimumBalanceForRentExemption", [size]))

    def balance(self, pubkey) -> int:
        return int(self.call("getBalance", [str(to_pubkey(pubkey)), {"commitment": "confirmed"}])["value"])

    def transaction(self, sig: str) -> dict | None:
        return self.call("getTransaction", [sig, {"encoding": "json", "commitment": "confirmed",
                                                  "maxSupportedTransactionVersion": 0}])

    def genesis_hash(self) -> str:
        return self.call("getGenesisHash")

    # ---- writes
    def send(self, ixs: list[Instruction], signers: list[Keypair], payer: Keypair | None = None,
             confirm: bool = True, timeout_s: float = 60.0) -> str:
        payer = payer or signers[0]
        bh = self.blockhash()
        msg = Message.new_with_blockhash(ixs, payer.pubkey(), bh)
        uniq = {str(s.pubkey()): s for s in [payer, *signers]}
        tx = Transaction(list(uniq.values()), msg, bh)
        sig = self.call("sendTransaction", [base64.b64encode(bytes(tx)).decode(),
                                            {"encoding": "base64", "preflightCommitment": "confirmed"}])
        if confirm:
            self.confirm(sig, timeout_s)
        return sig

    def confirm(self, sig: str, timeout_s: float = 60.0) -> dict:
        t0 = time.time()
        while time.time() - t0 < timeout_s:
            st = self.call("getSignatureStatuses", [[sig], {"searchTransactionHistory": True}])["value"][0]
            if st and st.get("err"):
                raise RpcError(f"transaction {sig} failed: {json.dumps(st['err'])}")
            if st and st.get("confirmationStatus") in ("confirmed", "finalized"):
                return st
            time.sleep(1.0)
        raise RpcError(f"transaction {sig} not confirmed in {timeout_s}s")

    def airdrop(self, pubkey, lamports: int) -> str:
        sig = self.call("requestAirdrop", [str(to_pubkey(pubkey)), lamports])
        self.confirm(sig, 60)
        return sig


def unsigned_tx_b64(ixs: list[Instruction], payer, blockhash: Hash) -> str:
    """Legacy transaction with empty signatures, for a wallet to sign (Transaction.from in web3.js)."""
    msg = Message.new_with_blockhash(ixs, to_pubkey(payer), blockhash)
    return base64.b64encode(bytes(Transaction.new_unsigned(msg))).decode()


def load_devnet_json() -> dict:
    """State written by scripts/deploy_devnet.py for the active cluster (data/devnet.json | data/localnet.json)."""
    return cluster.load_state()


class LifelineChain:
    """High-level operations against the deployed program (devnet, or a local validator)."""

    def __init__(self, rpc: RpcClient | None = None, relayer: Signer | None = None, book_signer: Signer | None = None,
                 faucet_authority: Signer | None = None, config: dict | None = None):
        self.cluster = cluster.name()
        self.rpc = rpc or RpcClient()
        cfg = config or load_devnet_json()
        self.pid = Pubkey.from_string(cfg["program_id"]) if cfg.get("program_id") else program_id()
        self.usdc_mint = Pubkey.from_string(cfg["usdc_mint"]) if cfg.get("usdc_mint") else None
        self.treasury = Pubkey.from_string(cfg["treasury"]) if cfg.get("treasury") else None
        self.relayer = relayer            # pays settle/commit tx fees (settler key)
        self.book_signer = book_signer    # pricing or settler key (commit_book authority)
        self.faucet_authority = faucet_authority  # admin = test-USDC mint authority

    # ---- helpers
    def explorer_tx(self, sig: str) -> str:
        return cluster.explorer_tx(sig)

    def explorer_address(self, addr: str) -> str:
        return cluster.explorer_address(addr)

    def vault_of(self, tier: int) -> Pubkey:
        return vault_pda(tier, self.pid)[0]

    def fetch(self, name: str, pubkey) -> dict | None:
        data = self.rpc.account_data(pubkey)
        return A.decode(name, data) if data else None

    # ---- user path
    def buy_tx(self, q: QuoteFields, signed: Signed) -> str:
        if not self.usdc_mint or not self.treasury:
            raise RuntimeError("devnet not deployed (data/devnet.json missing usdc_mint/treasury)")
        ixs = [spl.create_ata_idempotent(q.buyer, q.buyer, self.usdc_mint),
               *IX.with_ed25519(signed, IX.buy_policy(q, self.usdc_mint, self.treasury, self.pid))]
        return unsigned_tx_b64(ixs, q.buyer, self.rpc.blockhash())

    def verify_purchase(self, sig: str, quote_id: bytes) -> dict:
        """Check the tx succeeded and the Policy PDA exists with our quote id. Returns decoded Policy."""
        tx = self.rpc.transaction(sig)
        if not tx:
            raise RpcError("transaction not found (yet)")
        if tx.get("meta", {}).get("err"):
            raise RpcError("transaction failed onchain")
        pol_key = policy_pda(quote_id, self.pid)[0]
        keys = tx["transaction"]["message"]["accountKeys"]
        if str(pol_key) not in keys or str(self.pid) not in keys:
            raise RpcError("transaction does not create this policy")
        pol = self.fetch("Policy", pol_key)
        if not pol or pol["quote_id"] != quote_id.hex():
            raise RpcError("policy account not found")
        pol["pubkey"] = str(pol_key)
        pol["block_time"] = tx.get("blockTime")
        return pol

    def claim_tx(self, buyer: str, policy_key: str, vault: str, token_mint: str) -> str:
        """Unsigned claim transaction for the buyer's wallet (creates the buyer's USDC ATA if missing)."""
        ixs = [spl.create_ata_idempotent(buyer, buyer, self.usdc_mint),
               IX.claim(buyer, self.usdc_mint, policy_key, vault, token_mint, self.pid)]
        return unsigned_tx_b64(ixs, buyer, self.rpc.blockhash())

    def policy(self, quote_id: bytes) -> dict | None:
        key = policy_pda(quote_id, self.pid)[0]
        pol = self.fetch("Policy", key)
        if pol:
            pol["pubkey"] = str(key)
        return pol

    # ---- settler
    def settle(self, policy_key: str, vault: str, token_mint: str, v: VerdictFields, signed: Signed) -> str:
        if not self.relayer:
            raise RuntimeError("no relayer key")
        ix = IX.settle_policy(self.relayer.solders().pubkey(), policy_key, vault, token_mint, v, self.pid)
        return self.rpc.send(IX.with_ed25519(signed, ix), [self.relayer.solders()])

    def expire(self, policy_key: str, buyer: str, vault: str, token_mint: str) -> str:
        kp = self.relayer.solders()
        return self.rpc.send([IX.expire(kp.pubkey(), buyer, self.usdc_mint, policy_key, vault, token_mint, self.pid)],
                             [kp])

    # ---- book
    def commit_book(self, seq: int, root: bytes, count: int, from_ts: int, to_ts: int, kind: int) -> str:
        if not self.book_signer:
            raise RuntimeError("no book signer")
        kp = self.book_signer.solders()
        return self.rpc.send([IX.commit_book(kp.pubkey(), seq, root, count, from_ts, to_ts, kind, self.pid)], [kp])

    def book_commit(self, seq: int) -> dict | None:
        return self.fetch("BookCommit", book_pda(seq, self.pid)[0])

    # ---- vaults & faucet
    def vaults(self) -> list[dict]:
        out = []
        for tier, name in ((0, "core"), (1, "frontier")):
            key = self.vault_of(tier)
            v = self.fetch("Vault", key)
            if v:
                v.update(pubkey=str(key), name=name)
                out.append(v)
        return out

    def config(self) -> dict | None:
        return self.fetch("Config", config_pda(self.pid)[0])

    def faucet(self, wallet: str, amount: int) -> str:
        if not self.faucet_authority or not self.usdc_mint:
            raise RuntimeError("faucet not configured")
        kp = self.faucet_authority.solders()
        return self.rpc.send([spl.create_ata_idempotent(kp.pubkey(), wallet, self.usdc_mint),
                              spl.mint_to(self.usdc_mint, ata(wallet, self.usdc_mint), kp.pubkey(), amount)], [kp])
