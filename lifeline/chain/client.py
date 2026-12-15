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
from ..codec.messages import FLAG_BONDED, QuoteFields, Signed, VerdictFields
from ..codec.pda import (
    ata, bond_cover_pda, bond_pda, book_pda, config_pda, policy_pda, program_id, to_pubkey, vault_pda,
)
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

    def account_datas(self, pubkeys: list) -> list[bytes | None]:
        """getMultipleAccounts in chunks of 100 (same order as `pubkeys`)."""
        out: list[bytes | None] = []
        keys = [str(to_pubkey(k)) for k in pubkeys]
        for i in range(0, len(keys), 100):
            res = self.call("getMultipleAccounts", [keys[i:i + 100], {"encoding": "base64", "commitment": "confirmed"}])
            for v in (res or {}).get("value") or []:
                out.append(base64.b64decode(v["data"][0]) if v else None)
        return out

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
        if q.flags & FLAG_BONDED:
            # P1: a BONDED quote must go through buy_policy_bonded (buy_policy rejects the flag). The buyer pays
            # the premium from their USDC account, so it already exists; the ATA step is left out to keep the
            # transaction under the size limit with the two bond accounts.
            ixs = IX.with_ed25519(signed, IX.buy_policy_bonded(q, self.usdc_mint, self.treasury, self.pid))
        else:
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
        """Unsigned claim transaction for the buyer's wallet (creates the buyer's USDC ATA if missing).

        P1: it never carries resolve_bond. claim pays the full cover from vault_usdc either way, and a pending
        bond share is resolved by the settler (in the verdict transaction, else by the service's bond sweeper).
        Adding it here would race that sweeper: if the bond were resolved between build and signature, the whole
        claim would fail with BondAlreadyResolved (6031)."""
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
        kp = self.relayer.solders()
        ix = IX.settle_policy(kp.pubkey(), policy_key, vault, token_mint, v, self.pid)
        # P1: a bonded policy's bond share is resolved in the same transaction as the verdict, so the vault
        # never shows the full cover lost when the bond pays first (no-op for policies without a BondCover).
        return self.rpc.send([*IX.with_ed25519(signed, ix), *self._resolve_bond_ixs(kp.pubkey(), policy_key, vault,
                                                                                    token_mint)], [kp])

    def expire(self, policy_key: str, buyer: str, vault: str, token_mint: str) -> str:
        kp = self.relayer.solders()
        return self.rpc.send([IX.expire(kp.pubkey(), buyer, self.usdc_mint, policy_key, vault, token_mint, self.pid),
                              *self._resolve_bond_ixs(kp.pubkey(), policy_key, vault, token_mint)], [kp])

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

    # ---- P1 creator bonds (docs/CONTRACTS.md section 8)
    def _resolve_bond_ixs(self, caller, policy_key, vault, token_mint) -> list:
        """[resolve_bond] when the policy has a BondCover still Reserved, else []. Read errors fall back to []:
        resolve_bond never blocks a verdict or an expire. The service's bond sweeper
        (Service._resolve_pending_bonds) then sends it on its own with `resolve_bond` below."""
        try:
            bc = self.bond_cover(policy_key)
        except Exception:  # noqa: BLE001
            return []
        if not bc or bc.get("status") != 0:
            return []
        return [IX.resolve_bond(caller, policy_key, vault, token_mint, self.pid)]

    def resolve_bond(self, policy_key: str, vault: str, token_mint: str) -> str:
        """Relayer-sent resolve_bond for a settled, claimed or expired policy whose BondCover is still Reserved."""
        if not self.relayer:
            raise RuntimeError("no relayer key")
        kp = self.relayer.solders()
        return self.rpc.send([IX.resolve_bond(kp.pubkey(), policy_key, vault, token_mint, self.pid)], [kp])

    def bond_cover(self, policy_key) -> dict | None:
        key = bond_cover_pda(policy_key, self.pid)[0]
        bc = self.fetch("BondCover", key)
        if bc:
            bc["pubkey"] = str(key)
        return bc

    def bond(self, token_mint) -> dict | None:
        key = bond_pda(token_mint, self.pid)[0]
        b = self.fetch("Bond", key)
        if b:
            b["pubkey"] = str(key)
            b["free"] = b["amount"] - b["reserved"]
        return b

    def bonds_many(self, mints: list[str]) -> dict[str, dict]:
        """{mint: Bond} for the mints that have a Bond account (one getMultipleAccounts per 100 mints)."""
        mints = list(dict.fromkeys(mints))
        keys = [bond_pda(m, self.pid)[0] for m in mints]
        out: dict[str, dict] = {}
        for m, k, data in zip(mints, keys, self.rpc.account_datas(keys)):
            if data:
                b = A.decode("Bond", data)
                b["pubkey"] = str(k)
                b["free"] = b["amount"] - b["reserved"]
                out[m] = b
        return out

    def bond_covers_many(self, policy_keys: list[str]) -> dict[str, dict]:
        """{policy: BondCover} for the policies bought through buy_policy_bonded."""
        policy_keys = list(dict.fromkeys(policy_keys))
        keys = [bond_cover_pda(p, self.pid)[0] for p in policy_keys]
        out: dict[str, dict] = {}
        for p, k, data in zip(policy_keys, keys, self.rpc.account_datas(keys)):
            if data:
                bc = A.decode("BondCover", data)
                bc["pubkey"] = str(k)
                out[p] = bc
        return out

    def all_bonds(self) -> list[dict]:
        """Every Bond account of the program (getProgramAccounts filtered by the account discriminator)."""
        import base58
        disc = base58.b58encode(IX.account_discriminator("Bond")).decode()
        res = self.rpc.call("getProgramAccounts", [str(self.pid), {
            "encoding": "base64", "commitment": "confirmed",
            "filters": [{"memcmp": {"offset": 0, "bytes": disc, "encoding": "base58"}}]}])
        out = []
        for item in res or []:
            b = A.decode("Bond", base64.b64decode(item["account"]["data"][0]))
            b["pubkey"] = item["pubkey"]
            b["free"] = b["amount"] - b["reserved"]
            out.append(b)
        return out

    def post_bond_tx(self, owner: str, token_mint: str, amount: int) -> str:
        """Unsigned post_bond transaction for the owner's wallet (creates the owner's USDC ATA if missing)."""
        if not self.usdc_mint:
            raise RuntimeError("cluster not deployed (no usdc_mint)")
        ixs = [spl.create_ata_idempotent(owner, owner, self.usdc_mint),
               IX.post_bond(owner, self.usdc_mint, token_mint, amount, self.pid)]
        return unsigned_tx_b64(ixs, owner, self.rpc.blockhash())

    def withdraw_bond_tx(self, owner: str, token_mint: str, amount: int) -> str:
        if not self.usdc_mint:
            raise RuntimeError("cluster not deployed (no usdc_mint)")
        ixs = [spl.create_ata_idempotent(owner, owner, self.usdc_mint),
               IX.withdraw_bond(owner, self.usdc_mint, token_mint, amount, self.pid)]
        return unsigned_tx_b64(ixs, owner, self.rpc.blockhash())

    def resolve_bond_tx(self, caller: str, policy_key: str, vault: str, token_mint: str) -> str:
        return unsigned_tx_b64([IX.resolve_bond(caller, policy_key, vault, token_mint, self.pid)], caller,
                               self.rpc.blockhash())
