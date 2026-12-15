"""One-hop funding scan: which wallets sent SOL / SPL tokens to a wallet (Solana RPC, jsonParsed).

Bounded and deterministic: the scan reads the `limit` (50) transactions that precede an anchor signature
(the seller's last sell in the crash window) with getSignaturesForAddress(before=anchor), then
getTransaction for each. The same anchor always yields the same pages, so `verify` reproduces it.

Two versions: `scan_funding` (v1, rule set 1.0.0 as settled on devnet; kept unchanged so those policies re-verify)
and `scan_funding_v2` (v1's recent slice + the wallet's first transactions + transfers to the buyer), opt-in per
TermsDoc `"funding_scan": 2`. See the v2 section below and docs/RESOLVER.md section 10.
"""
from __future__ import annotations

from dataclasses import dataclass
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


# ================================================================================================ scan v2
# Funding-link scan version 2 (opt-in per TermsDoc: `"funding_scan": 2`; see checks.funding_version).
# Version 1 above is kept byte-for-byte: policies settled with it re-verify with it.
#
# v2 reads, for each scanned seller, two bounded and anchored slices of its history:
#   recent: the FUND_SCAN_TXS (50) transactions before the anchor (the seller's last crash-window sell), as v1;
#   first:  its FIRST_TXS (10) oldest transactions, found by paging getSignaturesForAddress back from the anchor
#           (FIRST_PAGE = 1000 per page, at most FIRST_MAX_PAGES = 5 pages = 5,000 signatures). If the history is
#           longer than that, the origin is not reached: recorded as `origin_reached: false` (a stated bound, not
#           an error), and no first-funding transaction is read.
# From both slices it keeps SOL / SPL transfers INTO the seller (who funded it) and transfers FROM the seller TO
# the policy buyer (the seller funded the buyer). One hop only. Every page is anchored on a signature, so the
# same anchor always gives the same pages (cached under data/cache/rpc); a failed RPC call marks the scan
# incomplete (-> DELAY 404 before the final attempt, note 523 on it), never a guess.
FUNDING_SCAN_V2 = 2
FIRST_PAGE = 1000
FIRST_MAX_PAGES = 5
FIRST_TXS = 10
MAX_HOPS = 1
NULL_BUYERS = frozenset({"11111111111111111111111111111111"})      # REPLAY placeholder buyer: nobody signs as it


@dataclass(frozen=True)
class FundingScan(WalletScan):
    """A v2 scan record (a WalletScan, so the engine's completeness logic is unchanged)."""
    scan_version: int = FUNDING_SCAN_V2
    origin_reached: bool = False         # the wallet's oldest signature was found within the page bound
    history_pages: int = 0               # signature pages read back from the anchor (beyond the recent slice)
    first_sig: str | None = None         # the wallet's oldest signature (when origin_reached)
    first_txs_scanned: int = 0           # oldest transactions read (not already in the recent slice)
    counterparties: tuple[str, ...] = ()  # outbound transfers to these wallets were also recorded (the buyer)

    def to_dict(self) -> dict:
        d = WalletScan.to_dict(self)
        d.update(scan_version=self.scan_version, origin_reached=self.origin_reached,
                 history_pages=self.history_pages, first_sig=self.first_sig,
                 first_txs_scanned=self.first_txs_scanned, counterparties=list(self.counterparties))
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "FundingScan":
        return cls(d["wallet"], d.get("before_sig"), int(d["txs_scanned"]), bool(d["complete"]), d.get("error"),
                   int(d.get("scan_version", FUNDING_SCAN_V2)), bool(d.get("origin_reached", False)),
                   int(d.get("history_pages", 0)), d.get("first_sig"), int(d.get("first_txs_scanned", 0)),
                   tuple(d.get("counterparties") or ()))


def scan_from_dict(d: dict) -> WalletScan:
    """WalletScan or FundingScan, by the presence of `scan_version` (bundle JSON round trip)."""
    return FundingScan.from_dict(d) if "scan_version" in d else WalletScan.from_dict(d)


def tx_signers(tx: dict) -> set[str]:
    """Wallets that signed the transaction (jsonParsed accountKeys carry a `signer` flag; otherwise the header's
    numRequiredSignatures leading keys)."""
    msg = (tx.get("transaction") or {}).get("message") or {}
    keys = msg.get("accountKeys") or []
    if keys and all(isinstance(k, dict) and "signer" in k for k in keys):
        return {k["pubkey"] for k in keys if k.get("signer")}
    n = int(((msg.get("header") or {}).get("numRequiredSignatures")) or 1)
    return {k.get("pubkey") if isinstance(k, dict) else str(k) for k in keys[:n]}


def transfers_touching(tx: dict, wallet: str, signature: str, out_to: frozenset[str] = frozenset()) -> list[TransferEdge]:
    """v2 edges of one transaction: SOL / SPL transfers into `wallet` (any sender, including system
    createAccount funding) and transfers from `wallet` to one of `out_to`.

    The sender must have SIGNED the transaction. A program moving lamports or tokens out of its own PDA (fee
    distributions, rewards, vaults) is not a funding by whoever that PDA is attributed to: in the real REPLAY
    run the pump.fun program paid hundreds of wallets from a token's `creator` account in one transaction
    signed by a third party, which an unsigned-source edge would have read as "creator funded the seller"."""
    if not tx or (tx.get("meta") or {}).get("err") is not None:
        return []
    ts = int(tx.get("blockTime") or 0)
    slot = int(tx.get("slot") or 0)
    tacc = _token_accounts(tx)
    signers = tx_signers(tx)
    edges: list[TransferEdge] = []

    def add(src: str, dst: str, asset: str, amount: Any) -> None:
        try:
            amt = int(amount or 0)
        except (TypeError, ValueError):
            return
        if amt > 0 and src != dst and src in signers:
            edges.append(TransferEdge(src=src, dst=dst, asset=asset, amount_raw=amt, block_ts=ts, tx_sig=signature,
                                      slot=slot))
    for ix in _instructions(tx):
        parsed = ix.get("parsed")
        if not isinstance(parsed, dict):
            continue
        typ, info = parsed.get("type"), parsed.get("info") or {}
        prog = ix.get("program")
        if prog == "system" and typ in SYSTEM_TRANSFERS | {"createAccount", "createAccountWithSeed"}:
            src = info.get("source")
            dst = info.get("destination") if typ in SYSTEM_TRANSFERS else info.get("newAccount")
            if not src or not dst:
                continue
            if dst == wallet or (src == wallet and dst in out_to):
                add(src, dst, "SOL", info.get("lamports"))
        elif prog in ("spl-token", "spl-token-2022") and typ in SPL_TRANSFERS:
            dst_owner, mint = tacc.get(info.get("destination"), (None, None))
            mint = info.get("mint") or mint
            src_owner = info.get("authority") or info.get("multisigAuthority") or tacc.get(info.get("source"), (None,))[0]
            amount = info.get("amount")
            if amount is None:
                amount = (info.get("tokenAmount") or {}).get("amount")
            if not src_owner or not dst_owner or not mint:
                continue
            if dst_owner == wallet or (src_owner == wallet and dst_owner in out_to):
                add(src_owner, dst_owner, mint, amount)
    return edges


def oldest_signatures(rpc: RpcClient, address: str, before_sig: str, *, page: int = FIRST_PAGE,
                      max_pages: int = FIRST_MAX_PAGES, keep: int = FIRST_TXS) -> tuple[list[dict], int, bool]:
    """Page back from `before_sig` (exclusive). Returns (the `keep` oldest signature rows seen, oldest last,
    pages read, origin reached). Raises RpcError."""
    tail: list[dict] = []
    before, pages = before_sig, 0
    while pages < max_pages:
        sigs = rpc.get_signatures_for_address(address, before=before, limit=page)
        pages += 1
        rows = [s for s in sigs or [] if s.get("signature")]
        if rows:
            tail = (tail + rows)[-keep:]
        if len(sigs or []) < page:
            return tail, pages, True
        before = rows[-1]["signature"]
    return tail, pages, False


def scan_funding_v2(rpc: RpcClient, wallet: str, *, before_sig: str | None, limit: int = 50,
                    counterparties: tuple[str, ...] = (), first_page: int = FIRST_PAGE,
                    first_max_pages: int = FIRST_MAX_PAGES, first_txs: int = FIRST_TXS
                    ) -> tuple[list[TransferEdge], FundingScan]:
    out_to = frozenset(c for c in counterparties if c and c != wallet and c not in NULL_BUYERS)
    cps = tuple(sorted(out_to))
    read: dict[str, list[TransferEdge]] = {}
    n = 0
    pages, origin, first_sig, n_first = 0, False, None, 0

    def fail(e: Exception) -> tuple[list[TransferEdge], FundingScan]:
        return _sorted_edges(read), FundingScan(wallet=wallet, before_sig=before_sig, txs_scanned=n, complete=False,
                                                error=str(e)[:200], origin_reached=False, history_pages=pages,
                                                first_sig=None, first_txs_scanned=n_first, counterparties=cps)

    def fetch(rows: list[dict]) -> int:
        k = 0
        for s in rows:
            sig = s.get("signature")
            if not sig or sig in read:
                continue
            k += 1
            if s.get("err") is not None:
                read[sig] = []
                continue
            tx: Any = rpc.get_transaction(sig)
            if not tx:          # listed by getSignaturesForAddress but not served: pruned node -> error, no guess
                raise RpcError("getTransaction", "transaction not available on this RPC (history pruned?)")
            read[sig] = transfers_touching(tx, wallet, sig, out_to)
        return k
    try:
        recent = rpc.get_signatures_for_address(wallet, before=before_sig, limit=limit) or []
        recent = [s for s in recent if s.get("signature")]
        n += fetch(recent)
        if len(recent) < limit:                       # the whole history fits in the recent slice
            origin = True
            first_sig = recent[-1]["signature"] if recent else None
        else:
            tail, pages, origin = oldest_signatures(rpc, wallet, recent[-1]["signature"], page=first_page,
                                                    max_pages=first_max_pages, keep=first_txs)
            if origin:
                rows = tail or recent[-first_txs:]
                first_sig = rows[-1]["signature"] if rows else None
                n_first = fetch(rows)
                n += n_first
    except RpcError as e:
        return fail(e)
    return _sorted_edges(read), FundingScan(wallet=wallet, before_sig=before_sig, txs_scanned=n, complete=True,
                                            origin_reached=origin, history_pages=pages, first_sig=first_sig,
                                            first_txs_scanned=n_first, counterparties=cps)


def _sorted_edges(read: dict[str, list[TransferEdge]]) -> list[TransferEdge]:
    edges = [e for es in read.values() for e in es]
    edges.sort(key=lambda e: (e.block_ts, e.tx_sig, e.src, e.dst, e.asset, e.amount_raw))
    return edges


def first_signer(rpc: RpcClient, address: str, before_sig: str, *, max_pages: int = 20,
                 page: int = FIRST_PAGE) -> tuple[str | None, str | None, bool]:
    """Fee payer of the oldest transaction touching `address` (e.g. a mint's deployer), paging back from an
    anchor signature. Returns (fee payer, its signature, origin reached). Research helper: a policy's creators
    come from its TermsDoc, never from this function at settlement time. Raises RpcError."""
    tail, _, origin = oldest_signatures(rpc, address, before_sig, page=page, max_pages=max_pages, keep=1)
    if not origin or not tail:
        return None, None, origin
    sig = tail[-1]["signature"]
    tx = rpc.get_transaction(sig)
    if not tx:
        raise RpcError("getTransaction", "transaction not available on this RPC (history pruned?)")
    keys = _key_list(tx)
    return (keys[0] if keys else None), sig, True
