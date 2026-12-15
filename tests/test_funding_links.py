"""202 R_SELF_DEALING funding-link scan v2 (TermsDoc `"funding_scan": 2`): first funding, seller -> buyer links,
bounds, DELAY on RPC errors, determinism, and v1 staying unchanged for policies settled before v2."""
from __future__ import annotations

from dataclasses import replace
from functools import partial

from lifeline import codes as C
from lifeline.resolver import rules as R
from lifeline.resolver.checks import funding_version
from lifeline.resolver.collect import add_funding
from lifeline.resolver.engine import resolve
from lifeline.resolver.testing import (BUYER, CREATOR, MINT, POOL_A, T0, crash_from, flat, make_bundle,
                                       organic_sells)
from lifeline.rpc.client import RpcError
from lifeline.rpc.funding import (FundingScan, oldest_signatures, scan_from_dict, scan_funding_v2,
                                  transfers_touching)
from lifeline.resolver.types import TransferEdge, WalletScan

V = C.VerdictKind
H = 3600
SOL = 1_000_000_000
STRANGER = "Stranger" + "s" * 36
SEED = "Exchange" + "e" * 36


# ----------------------------------------------------------------------------------------------- fixtures
def sol_tx(src: str, dst: str, lamports: int, ts: int, slot: int) -> dict:
    return {"blockTime": ts, "slot": slot,
            "transaction": {"message": {"accountKeys": [{"pubkey": src, "signer": True},
                                                        {"pubkey": dst, "signer": False}], "instructions": [
                {"program": "system", "parsed": {"type": "transfer",
                                                 "info": {"source": src, "destination": dst, "lamports": lamports}}}]}},
            "meta": {"err": None, "innerInstructions": [], "preTokenBalances": [], "postTokenBalances": []}}


def noop_tx(ts: int, slot: int) -> dict:
    return {"blockTime": ts, "slot": slot, "transaction": {"message": {"accountKeys": [], "instructions": []}},
            "meta": {"err": None}}


class HistRpc:
    """Per-address signature histories (newest first) and their transactions, served like Solana RPC."""

    def __init__(self, hist: dict[str, list[tuple[str, dict]]], fail_tx: set[str] | None = None):
        self.hist = hist
        self.txs = {sig: tx for rows in hist.values() for sig, tx in rows}
        self.fail_tx = fail_tx or set()
        self.sig_calls: list[tuple[str, str | None, int]] = []
        self.tx_calls: list[str] = []

    def get_signatures_for_address(self, address, *, before=None, limit=50, until=None):
        self.sig_calls.append((address, before, limit))
        rows = self.hist.get(address, [])
        sigs = [s for s, _ in rows]
        i = sigs.index(before) + 1 if before in sigs else 0
        return [{"signature": s, "err": None, "slot": tx["slot"]} for s, tx in rows[i:i + limit]]

    def get_transaction(self, sig):
        self.tx_calls.append(sig)
        if sig in self.fail_tx:
            raise RpcError("getTransaction", "HTTP 429", 429)
        return self.txs[sig]


def sig(wallet: str, k: int) -> str:
    return f"{wallet[:9]}_sig{k:05d}"


def history(wallet: str, anchor: str, n: int, *, oldest: dict | None = None, extra: dict[int, dict] | None = None):
    """`wallet`'s history, newest first: the anchor sig, then n older txs; `oldest` is the very first tx, `extra`
    puts a given tx at position k (1 = just before the anchor)."""
    rows = [(anchor, noop_tx(T0 + 9 * H, 10_000_000))]
    for k in range(1, n + 1):
        ts, slot = T0 - k * 60, 10_000_000 - k
        tx = (extra or {}).get(k) or noop_tx(ts, slot)
        if k == n and oldest is not None:
            tx = oldest
        rows.append((sig(wallet, k), tx))
    return rows


def crash() -> dict[int, str]:
    return crash_from(flat("1"), 10, "0.1")


def v2(b):
    """Pin funding-scan v2 in the bundle's TermsDoc (as the pricer would at purchase)."""
    terms = b.policy.terms
    b.policy = replace(b.policy, terms=replace(terms, raw={**terms.to_dict(), "funding_scan": 2}))
    return b


def bundle(n: int = 5, version: int = 2, **kw):
    tr = organic_sells(POOL_A, T0 + 7 * H, T0 + 10 * H - 60, n=n)
    b = make_bundle({POOL_A: crash()}, trades=tr, scans=[], **kw)
    return (v2(b) if version == 2 else b), tr


def seller_hist(tr, *, n: int = 3, oldest_of: dict[str, dict] | None = None, extra_of=None):
    """History for every seller in `tr` (anchor = its sell tx); by default 3 noop txs before the anchor."""
    out = {}
    for t in tr:
        out[t.wallet] = history(t.wallet, t.tx_hash, n, oldest=(oldest_of or {}).get(t.wallet),
                                extra=(extra_of or {}).get(t.wallet))
    return out


def check(v, num: int = 202) -> dict:
    return next(c for c in v.evidence["checks"] if c["numeric"] == num)


# ----------------------------------------------------------------------------------------------- versioning
def test_version_defaults_to_1_and_is_pinned_by_terms():
    b, _ = bundle(version=1)
    assert funding_version(b.policy) == 1
    assert funding_version(v2(b).policy) == 2
    bad = replace(b.policy, terms=replace(b.policy.terms, raw={**b.policy.terms.to_dict(), "funding_scan": "x"}))
    assert funding_version(bad) == 1


def test_v1_policy_keeps_the_v1_scan_and_evidence_shape():
    """A creator funded the top seller as its very first tx, 120 txs before its sell: v1 does not look there."""
    b, tr = bundle(version=1)
    top = tr[0].wallet
    hist = seller_hist(tr, n=120, oldest_of={top: sol_tx(CREATOR, top, 2 * SOL, T0 - 200 * 60, 9_000_000)})
    rpc = HistRpc(hist)
    add_funding(b, rpc)
    v = resolve(b)
    assert v.verdict == V.PAYOUT
    c = check(v)
    assert "scan_version" not in c["facts"] and "scan_version" not in c["metrics"]
    assert all(type(s) is WalletScan for s in b.scans)
    assert all(limit == R.FUND_SCAN_TXS for _, _, limit in rpc.sig_calls)          # one 50-tx page per seller
    assert all("scan_version" not in s for s in v.evidence["completeness"]["scans"])


# ----------------------------------------------------------------------------------------------- v2 links
def test_v2_first_funding_by_creator_refuses_202_with_evidence():
    b, tr = bundle()
    top = tr[0].wallet
    first = sol_tx(CREATOR, top, 2 * SOL, T0 - 200 * 60, 9_000_123)
    hist = seller_hist(tr, n=120, oldest_of={top: first})
    add_funding(b, HistRpc(hist))
    v = resolve(b)
    assert (v.verdict, v.code) == (V.REFUSE, 202)
    c = check(v)
    assert c["fired"] and c["wallets"] == [top] and c["metrics"]["scan_version"] == 2
    link = c["facts"]["linked"][0]["links"][0]
    s0 = sig(top, 120)
    assert link == {"relation": "creator_funded", "src": CREATOR, "dst": top, "asset": "SOL",
                    "amount_raw": str(2 * SOL), "block_ts": T0 - 200 * 60, "slot": 9_000_123, "tx_sig": s0}
    assert s0 in c["tx_sigs"]
    f = next(x for x in c["facts"]["funding"] if x["wallet"] == top)
    assert f["origin_reached"] and f["first_sig"] == s0
    assert f["first_funder"] == {"funder": CREATOR, "asset": "SOL", "amount_raw": str(2 * SOL),
                                 "block_ts": T0 - 200 * 60, "slot": 9_000_123, "tx_sig": s0}
    scan = next(s for s in v.evidence["completeness"]["scans"] if s["wallet"] == top)
    assert scan["scan_version"] == 2 and scan["origin_reached"] and scan["history_pages"] == 1


def test_v2_seller_that_funded_the_buyer_is_linked():
    b, tr = bundle()
    s = tr[2].wallet
    hist = seller_hist(tr, n=5, extra_of={s: {2: sol_tx(s, BUYER, SOL // 2, T0 - 120, 9_500_000)}})
    add_funding(b, HistRpc(hist))
    v = resolve(b)
    assert (v.verdict, v.code) == (V.REFUSE, 202)
    lk = check(v)["facts"]["linked"][0]["links"][0]
    assert (lk["relation"], lk["src"], lk["dst"], lk["slot"]) == ("funded_buyer", s, BUYER, 9_500_000)


def test_v2_ignores_strangers_dust_and_late_funding_but_reports_first_funder():
    b, tr = bundle()
    a, d, late = tr[0].wallet, tr[1].wallet, tr[2].wallet
    hist = seller_hist(tr, n=4, oldest_of={
        a: sol_tx(STRANGER, a, 5 * SOL, T0 - 400, 9_000_001),            # a stranger funds it: no link
        d: sol_tx(CREATOR, d, R.FUND_MIN_LAMPORTS - 1, T0 - 400, 9_000_002),   # creator dust: no link
    })
    hist[late] = [(tr[2].tx_hash, noop_tx(T0 + 9 * H, 10_000_000))]
    add_funding(b, HistRpc(hist))
    b.transfers.append(TransferEdge(src=CREATOR, dst=late, asset="SOL", amount_raw=10 * SOL,
                                    block_ts=b.policy.end_ts, tx_sig="latefund", slot=11_000_000))
    v = resolve(b)
    assert v.verdict == V.PAYOUT
    c = check(v)
    assert not c["fired"] and c["facts"]["linked"] == []
    ff = {x["wallet"]: x["first_funder"] for x in c["facts"]["funding"]}
    assert ff[a]["funder"] == STRANGER and ff[d]["funder"] == CREATOR and ff[d]["amount_raw"] == str(R.FUND_MIN_LAMPORTS - 1)


def test_v2_covered_token_from_creator_is_a_link():
    b, tr = bundle()
    s = tr[1].wallet
    ata_c, ata_s = "AtaC" + "c" * 40, "AtaS" + "s" * 40
    tx = {"blockTime": T0 - 300, "slot": 9_100_000,
          "transaction": {"message": {"accountKeys": [{"pubkey": CREATOR}, {"pubkey": ata_c}, {"pubkey": ata_s}],
                                      "instructions": [{"program": "spl-token", "parsed": {"type": "transfer", "info": {
                                          "source": ata_c, "destination": ata_s, "authority": CREATOR,
                                          "amount": "1000"}}}]}},
          "meta": {"err": None, "innerInstructions": [], "preTokenBalances": [],
                   "postTokenBalances": [{"accountIndex": 1, "owner": CREATOR, "mint": MINT},
                                         {"accountIndex": 2, "owner": s, "mint": MINT}]}}
    add_funding(b, HistRpc(seller_hist(tr, n=3, extra_of={s: {1: tx}})))
    v = resolve(b)
    assert (v.verdict, v.code) == (V.REFUSE, 202)
    lk = check(v)["facts"]["linked"][0]["links"][0]
    assert (lk["relation"], lk["asset"], lk["amount_raw"]) == ("creator_funded", MINT, "1000")


def test_v2_replay_placeholder_buyer_is_never_a_counterparty():
    from lifeline.resolver.replay import REPLAY_BUYER
    b, tr = bundle(buyer=REPLAY_BUYER, creators=())
    s = tr[0].wallet
    add_funding(b, HistRpc(seller_hist(tr, n=3, extra_of={s: {1: sol_tx(s, REPLAY_BUYER, SOL, T0, 9_000_000)}})))
    v = resolve(b)
    assert v.verdict == V.PAYOUT
    c = check(v)
    assert c["facts"]["buyer_checked"] is False and c["facts"]["creators_known"] is False
    assert all(sc.counterparties == () for sc in b.scans)


# ----------------------------------------------------------------------------------------------- bounds, errors
def test_v2_origin_beyond_the_bound_is_recorded_not_guessed():
    b, tr = bundle()
    top = tr[0].wallet
    hist = seller_hist(tr, n=3)
    hist[top] = history(top, tr[0].tx_hash, 200, oldest=sol_tx(CREATOR, top, 3 * SOL, T0 - 999_999, 1))
    rpc = HistRpc(hist)
    add_funding(b, rpc, funding_scanner=partial(scan_funding_v2, first_page=20, first_max_pages=3))
    v = resolve(b)
    assert v.verdict == V.PAYOUT                         # the creator tx is beyond 50 + 3 x 20 signatures
    c = check(v)
    f = next(x for x in c["facts"]["funding"] if x["wallet"] == top)
    assert f["complete"] and not f["origin_reached"] and f["first_funder"] is None and f["first_sig"] is None
    assert c["established"]
    assert [x for x in rpc.sig_calls if x[0] == top] == [
        (top, tr[0].tx_hash, 50), (top, sig(top, 50), 20), (top, sig(top, 70), 20),
        (top, sig(top, 90), 20)]
    assert sig(top, 200) not in rpc.tx_calls


def test_v2_rpc_error_is_delay_404_then_final_attempt_decides():
    b, tr = bundle()
    top = tr[0].wallet
    hist = seller_hist(tr, n=3)
    rpc = HistRpc(hist, fail_tx={sig(top, 2)})
    add_funding(b, rpc)
    scan = next(s for s in b.scans if s.wallet == top)
    assert isinstance(scan, FundingScan) and not scan.complete and "429" in scan.error
    v = resolve(b)
    assert (v.verdict, v.code) == (V.DELAY, 404)
    assert check(v)["facts"]["unscanned_sellers"] == [top] and not check(v)["established"]
    b.attempt = R.MAX_ATTEMPTS
    v6 = resolve(b)
    assert v6.verdict == V.PAYOUT and R.N_FUNDING_PARTIAL in v6.evidence["decision"]["notes"]


def test_v2_policy_with_v1_scan_records_is_not_established():
    """A v2 policy must be judged on v2 scans: v1 records (e.g. a stale bundle) count as unscanned -> DELAY 404."""
    tr = organic_sells(POOL_A, T0 + 7 * H, T0 + 10 * H - 60, n=5)
    b = v2(make_bundle({POOL_A: crash()}, trades=tr))           # default scans are v1 WalletScan records
    assert (resolve(b).verdict, resolve(b).code) == (V.DELAY, 404)


def test_v2_rescan_after_failure_and_determinism():
    """Same anchors -> same pages -> same evidence bytes (what `lifeline verify` re-derives)."""
    tr = organic_sells(POOL_A, T0 + 7 * H, T0 + 10 * H - 60, n=5)

    def run():
        b = v2(make_bundle({POOL_A: crash()}, trades=tr, scans=[]))
        top = tr[0].wallet
        hist = seller_hist(tr, n=60, oldest_of={top: sol_tx(CREATOR, top, 2 * SOL, T0 - 99_000, 8_000_000)})
        rpc = HistRpc(hist, fail_tx={sig(top, 60)})
        add_funding(b, rpc)
        assert resolve(b).code == 404
        rpc.fail_tx = set()
        add_funding(b, rpc)                                        # the settler's next attempt re-scans `top`
        return resolve(b), b
    v1, b1 = run()
    v2_, b2 = run()
    assert (v1.verdict, v1.code) == (V.REFUSE, 202)
    assert v1.evidence_bytes == v2_.evidence_bytes and v1.evidence_commit == v2_.evidence_commit
    b1.transfers.reverse()
    b1.scans.reverse()
    assert resolve(b1).evidence_bytes == v1.evidence_bytes        # input order never matters


# ----------------------------------------------------------------------------------------------- parsing
def test_transfers_touching_parses_create_account_and_outbound_spl():
    w = "Wallet" + "w" * 38
    ata_w, ata_b = "AtaW" + "w" * 40, "AtaB" + "b" * 40
    tx = {"blockTime": 100, "slot": 7,
          "transaction": {"message": {"accountKeys": [{"pubkey": SEED, "signer": True}, {"pubkey": w, "signer": True},
                                                      {"pubkey": ata_w, "signer": False},
                                                      {"pubkey": ata_b, "signer": False}],
                                      "instructions": [{"program": "system", "parsed": {"type": "createAccount", "info": {
                                          "source": SEED, "newAccount": w, "lamports": 3_000_000}}}]}},
          "meta": {"err": None, "innerInstructions": [{"index": 0, "instructions": [
              {"program": "spl-token", "parsed": {"type": "transferChecked", "info": {
                  "source": ata_w, "destination": ata_b, "authority": w, "mint": R.USDC_MINT,
                  "tokenAmount": {"amount": "20000000"}}}},
              {"program": "system", "parsed": {"type": "transfer", "info": {
                  "source": w, "destination": STRANGER, "lamports": 9}}}]}],
              "preTokenBalances": [], "postTokenBalances": [{"accountIndex": 2, "owner": w, "mint": R.USDC_MINT},
                                                           {"accountIndex": 3, "owner": BUYER, "mint": R.USDC_MINT}]}}
    edges = transfers_touching(tx, w, "sigX", frozenset({BUYER}))
    assert [(e.src, e.dst, e.asset, e.amount_raw, e.slot) for e in edges] == [
        (SEED, w, "SOL", 3_000_000, 7), (w, BUYER, R.USDC_MINT, 20_000_000, 7)]
    assert transfers_touching({**tx, "meta": {**tx["meta"], "err": {"x": 1}}}, w, "s") == []


def test_oldest_signatures_keeps_the_oldest_across_pages():
    w = "Wallet" + "w" * 38
    rpc = HistRpc({w: history(w, "anchor", 25)})
    tail, pages, origin = oldest_signatures(rpc, w, "anchor", page=10, max_pages=5, keep=4)
    assert origin and pages == 3
    assert [r["signature"] for r in tail] == [sig(w, k) for k in (22, 23, 24, 25)]


def test_funding_scan_round_trips_through_json():
    s = FundingScan(wallet="W", before_sig="a", txs_scanned=60, complete=True, origin_reached=True,
                    history_pages=1, first_sig="f", first_txs_scanned=10, counterparties=(BUYER,))
    assert scan_from_dict(s.to_dict()) == s
    old = WalletScan(wallet="W", before_sig="a", txs_scanned=50, complete=True)
    assert type(scan_from_dict(old.to_dict())) is WalletScan and "scan_version" not in old.to_dict()


def test_v2_unserved_transaction_is_an_error_not_an_empty_tx():
    """A signature listed by getSignaturesForAddress whose getTransaction returns null (a pruned node) must not
    read as 'no transfers': the scan is incomplete and the policy waits (DELAY 404)."""
    b, tr = bundle()
    hist = seller_hist(tr, n=3)
    rpc = HistRpc(hist)
    rpc.txs[sig(tr[0].wallet, 1)] = None
    add_funding(b, rpc)
    scan = next(s for s in b.scans if s.wallet == tr[0].wallet)
    assert not scan.complete and "not available" in scan.error
    assert (resolve(b).verdict, resolve(b).code) == (V.DELAY, 404)


def test_v2_program_paid_transfers_from_an_unsigned_account_are_not_funding():
    """The real pump.fun case: a third party signs, the program pays many wallets out of the token's `creator`
    account (a PDA). That is not the creator funding the seller."""
    signer, w = "Relayer" + "r" * 37, "Wallet" + "w" * 38
    tx = {"blockTime": 100, "slot": 7,
          "transaction": {"message": {"accountKeys": [{"pubkey": signer, "signer": True},
                                                      {"pubkey": CREATOR, "signer": False},
                                                      {"pubkey": w, "signer": False}],
                                      "instructions": [{"programId": "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"}]}},
          "meta": {"err": None, "innerInstructions": [{"index": 0, "instructions": [
              {"program": "system", "parsed": {"type": "transfer", "info": {
                  "source": CREATOR, "destination": w, "lamports": 2 * SOL}}}]}],
              "preTokenBalances": [], "postTokenBalances": []}}
    assert transfers_touching(tx, w, "s") == []
    signed = {**tx, "transaction": {"message": {**tx["transaction"]["message"], "accountKeys": [
        {"pubkey": signer, "signer": True}, {"pubkey": CREATOR, "signer": True}, {"pubkey": w, "signer": False}]}}}
    assert [(e.src, e.amount_raw) for e in transfers_touching(signed, w, "s")] == [(CREATOR, 2 * SOL)]
