"""One-hop funding scan: which wallets sent SOL / SPL tokens to a wallet (Solana RPC, jsonParsed).

Bounded and deterministic: the scan reads the `limit` (50) transactions that precede an anchor signature
(the seller's last sell in the crash window) with getSignaturesForAddress(before=anchor), then
getTransaction for each. The same anchor always yields the same pages, so `verify` reproduces it.
"""
from __future__ import annotations

from typing import Any

from ..resolver.types import TransferEdge, WalletScan
from .client import RpcClient, RpcError

SYSTEM_TRANSFERS = {"transfer", "transferWithSeed"}
SPL_TRANSFERS = {"transfer", "transferChecked"}


def _key_list(tx: dict) -> list[str]:
    keys = ((tx.get("transaction") or {}).get("message") or {}).get("accountKeys") or []
    out = []
    for k in keys:
        out.append(k.get("pubkey") if isinstance(k, dict) else str(k))
    meta = tx.get("meta") or {}
    la = meta.get("loadedAddresses") or {}
    out += list(la.get("writable") or []) + list(la.get("readonly") or [])
    return out


def _token_accounts(tx: dict) -> dict[str, tuple[str | None, str | None]]:
    """token account -> (owner, mint), from pre/post token balances."""
    keys = _key_list(tx)
    meta = tx.get("meta") or {}
    out: dict[str, tuple[str | None, str | None]] = {}
    for b in list(meta.get("preTokenBalances") or []) + list(meta.get("postTokenBalances") or []):
        i = b.get("accountIndex")
        if isinstance(i, int) and 0 <= i < len(keys):
            out[keys[i]] = (b.get("owner"), b.get("mint"))
    return out


def _instructions(tx: dict) -> list[dict]:
    msg = (tx.get("transaction") or {}).get("message") or {}
    ixs = list(msg.get("instructions") or [])
    for inner in (tx.get("meta") or {}).get("innerInstructions") or []:
        ixs += list(inner.get("instructions") or [])
    return [ix for ix in ixs if isinstance(ix, dict)]


def transfers_into(tx: dict, wallet: str, signature: str) -> list[TransferEdge]:
    """SOL and SPL transfers whose recipient is `wallet` (or a token account owned by it)."""
    if not tx or (tx.get("meta") or {}).get("err") is not None:
        return []
    ts = int(tx.get("blockTime") or 0)
    slot = int(tx.get("slot") or 0)
    tacc = _token_accounts(tx)
    edges: list[TransferEdge] = []
    for ix in _instructions(tx):
        parsed = ix.get("parsed")
        if not isinstance(parsed, dict):
            continue
        typ, info = parsed.get("type"), parsed.get("info") or {}
        prog = ix.get("program")
        if prog == "system" and typ in SYSTEM_TRANSFERS:
            if info.get("destination") == wallet and info.get("source") and info.get("source") != wallet:
                edges.append(TransferEdge(src=info["source"], dst=wallet, asset="SOL",
                                          amount_raw=int(info.get("lamports") or 0), block_ts=ts, tx_sig=signature,
                                          slot=slot))
        elif prog in ("spl-token", "spl-token-2022") and typ in SPL_TRANSFERS:
            dst = info.get("destination")
            owner, mint = tacc.get(dst, (None, None))
            mint = info.get("mint") or mint
            src_owner = info.get("authority") or info.get("multisigAuthority") or tacc.get(info.get("source"), (None,))[0]
            amount = info.get("amount")
            if amount is None:
                amount = (info.get("tokenAmount") or {}).get("amount")
            if owner == wallet and src_owner and src_owner != wallet and mint:
                edges.append(TransferEdge(src=src_owner, dst=wallet, asset=mint, amount_raw=int(amount or 0),
                                          block_ts=ts, tx_sig=signature, slot=slot))
    return edges


def scan_funding(rpc: RpcClient, wallet: str, *, before_sig: str | None, limit: int = 50) -> tuple[list[TransferEdge], WalletScan]:
    try:
        sigs = rpc.get_signatures_for_address(wallet, before=before_sig, limit=limit)
    except RpcError as e:
        return [], WalletScan(wallet=wallet, before_sig=before_sig, txs_scanned=0, complete=False, error=str(e)[:200])
    edges: list[TransferEdge] = []
    n = 0
    for s in sigs:
        sig = s.get("signature")
        if not sig or s.get("err") is not None:
            n += 1
            continue
        try:
            tx: Any = rpc.get_transaction(sig)
        except RpcError as e:
            return edges, WalletScan(wallet=wallet, before_sig=before_sig, txs_scanned=n, complete=False,
                                     error=str(e)[:200])
        n += 1
        edges += transfers_into(tx or {}, wallet, sig)
    edges.sort(key=lambda e: (e.block_ts, e.tx_sig, e.src, e.asset, e.amount_raw))
    return edges, WalletScan(wallet=wallet, before_sig=before_sig, txs_scanned=n, complete=True)
