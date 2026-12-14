"""One-hop funding scan (Solana RPC jsonParsed) and the RPC client's error handling."""
from __future__ import annotations

from lifeline.resolver import rules as R
from lifeline.rpc.client import RpcError
from lifeline.rpc.funding import scan_funding, transfers_into

SELLER = "Se11er1111111111111111111111111111111111111"
FUNDER = "Funder111111111111111111111111111111111111"
SELLER_ATA = "SATA111111111111111111111111111111111111111"
FUNDER_ATA = "FATA111111111111111111111111111111111111111"


def _tx(ixs, inner=(), err=None, token_balances=()):
    return {"blockTime": 1_795_000_000, "slot": 42,
            "transaction": {"message": {"accountKeys": [{"pubkey": FUNDER}, {"pubkey": SELLER},
                                                        {"pubkey": FUNDER_ATA}, {"pubkey": SELLER_ATA}],
                                        "instructions": list(ixs)}},
            "meta": {"err": err, "innerInstructions": [{"index": 0, "instructions": list(inner)}],
                     "preTokenBalances": [], "postTokenBalances": list(token_balances)}}


SOL_IX = {"program": "system", "parsed": {"type": "transfer",
                                          "info": {"source": FUNDER, "destination": SELLER, "lamports": 2_000_000_000}}}
USDC_IX = {"program": "spl-token", "parsed": {"type": "transferChecked", "info": {
    "source": FUNDER_ATA, "destination": SELLER_ATA, "authority": FUNDER, "mint": R.USDC_MINT,
    "tokenAmount": {"amount": "25000000"}}}}
BAL = [{"accountIndex": 3, "owner": SELLER, "mint": R.USDC_MINT}, {"accountIndex": 2, "owner": FUNDER, "mint": R.USDC_MINT}]


def test_parses_sol_and_inner_spl_transfers():
    edges = transfers_into(_tx([SOL_IX], inner=[USDC_IX], token_balances=BAL), SELLER, "sig1")
    assert [(e.src, e.asset, e.amount_raw) for e in edges] == [(FUNDER, "SOL", 2_000_000_000),
                                                                (FUNDER, R.USDC_MINT, 25_000_000)]
    assert all(e.tx_sig == "sig1" and e.block_ts == 1_795_000_000 for e in edges)


def test_ignores_failed_and_outgoing_transfers():
    assert transfers_into(_tx([SOL_IX], err={"InstructionError": [0, "x"]}), SELLER, "s") == []
    out = {"program": "system", "parsed": {"type": "transfer",
                                           "info": {"source": SELLER, "destination": FUNDER, "lamports": 5}}}
    assert transfers_into(_tx([out]), SELLER, "s") == []


class FakeRpc:
    def __init__(self, txs, fail_tx=False):
        self.txs, self.fail_tx = txs, fail_tx
        self.asked = []

    def get_signatures_for_address(self, address, *, before=None, limit=50):
        self.asked.append((address, before, limit))
        return [{"signature": s, "err": None} for s in self.txs][:limit]

    def get_transaction(self, sig):
        if self.fail_tx:
            raise RpcError("getTransaction", "HTTP 429", 429)
        return self.txs[sig]


def test_scan_is_anchored_and_bounded():
    rpc = FakeRpc({"a": _tx([SOL_IX]), "b": _tx([USDC_IX], token_balances=BAL)})
    edges, scan = scan_funding(rpc, SELLER, before_sig="anchor", limit=R.FUND_SCAN_TXS)
    assert rpc.asked == [(SELLER, "anchor", 50)]
    assert scan.complete and scan.txs_scanned == 2 and len(edges) == 2


def test_scan_failure_is_recorded_not_raised():
    edges, scan = scan_funding(FakeRpc({"a": _tx([SOL_IX])}, fail_tx=True), SELLER, before_sig="x")
    assert not scan.complete and "429" in (scan.error or "") and edges == []
