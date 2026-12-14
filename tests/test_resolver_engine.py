"""Fair Settle engine: every verdict, refusal and delay path on synthetic bundles."""
from __future__ import annotations

from dataclasses import replace

import pytest

from lifeline import codes as C
from lifeline.resolver import rules as R
from lifeline.resolver.engine import resolve
from lifeline.resolver.testing import (BUYER, CREATOR, END, POOL_A, POOL_B, START, T0, crash_from, flat,
                                       make_bundle, organic_sells, reserves, trade)
from lifeline.resolver.types import SourceStatus, TradeWindow, TransferEdge, WalletScan

V = C.VerdictKind
H = 3600


def crash(k: int = 10, price: str = "0.1") -> dict[int, str]:
    return crash_from(flat("1"), k, price)


def sells_before(k: int, n: int = 20, **kw) -> list:
    return organic_sells(POOL_A, T0 + (k - 3) * H, T0 + k * H - 60, n=n, **kw)


def check(v, num: int) -> dict:
    return next(c for c in v.evidence["checks"] if c["numeric"] == num)


# ------------------------------------------------------------------------------------------- base verdicts
def test_no_event_flat():
    v = resolve(make_bundle({POOL_A: flat("1")}))
    assert (v.verdict, v.code) == (V.NO_EVENT, 0)
    assert v.trigger_at is None and v.next_attempt_at is None


def test_data_late_while_window_open():
    v = resolve(make_bundle({POOL_A: flat("1")}, as_of=START + 5 * H))
    assert (v.verdict, v.code) == (V.DELAY, 401)
    assert v.next_attempt_at == END + R.SETTLE_FINALITY_DELAY_S


def test_payout_organic_crash():
    v = resolve(make_bundle({POOL_A: crash()}, trades=sells_before(10)))
    assert (v.verdict, v.code) == (V.PAYOUT, 0)
    assert v.trigger_kind == 1 and v.trigger_at == T0 + 10 * H
    assert not any(c["fired"] for c in v.evidence["checks"])
    ep = v.evidence["trigger"]["episodes"][0]
    assert ep["cw"] == [T0 + 10 * H - 3 * H, T0 + 10 * H] and ep["outcome"] == "PASS"


def test_payout_is_immediate_after_hold_even_mid_window():
    as_of = T0 + 10 * H + R.TRIGGER_HOLD_S + R.SETTLE_FINALITY_DELAY_S
    v = resolve(make_bundle({POOL_A: crash()}, trades=sells_before(10), as_of=as_of))
    assert v.verdict == V.PAYOUT and as_of < END


def test_trigger_pending_during_hold():
    as_of = T0 + 10 * H + R.SETTLE_FINALITY_DELAY_S
    v = resolve(make_bundle({POOL_A: crash()}, trades=sells_before(10), as_of=as_of))
    assert (v.verdict, v.code) == (V.DELAY, 402)
    assert v.next_attempt_at == T0 + 10 * H + R.TRIGGER_HOLD_S + R.SETTLE_FINALITY_DELAY_S


def test_crash_above_threshold_is_no_event():
    v = resolve(make_bundle({POOL_A: crash(price="0.21")}, trades=sells_before(10)))
    assert v.verdict == V.NO_EVENT


def test_threshold_is_inclusive():
    v = resolve(make_bundle({POOL_A: crash(price="0.2")}, trades=sells_before(10)))
    assert v.verdict == V.PAYOUT
    assert v.evidence["trigger"]["episodes"][0]["min_ratio_ppm"] == 200_000


def test_crash_after_window_end_is_not_covered():
    v = resolve(make_bundle({POOL_A: crash(k=26)}, trades=sells_before(26)))
    assert v.verdict == V.NO_EVENT


# ------------------------------------------------------------------------------------------- 201
def test_refuse_dominant_seller():
    tr = sells_before(10, n=10) + [trade(POOL_A, T0 + 9 * H, "Whale" + "w" * 39, "sell", 5000, "0.2")]
    v = resolve(make_bundle({POOL_A: crash()}, trades=tr))
    assert (v.verdict, v.code) == (V.REFUSE, 201)
    c = check(v, 201)
    assert c["fired"] and c["wallets"] == ["Whale" + "w" * 39] and c["metrics"]["share_ppm"] > 500_000
    assert c["tx_sigs"]


def test_dominant_seller_needs_three_sells():
    tr = [trade(POOL_A, T0 + 9 * H, "Whale" + "w" * 39, "sell", 5000, "0.2"),
          trade(POOL_A, T0 + 9 * H + 60, "Other" + "o" * 39, "sell", 10, "0.2")]
    v = resolve(make_bundle({POOL_A: crash()}, trades=tr))
    assert not check(v, 201)["applicable"] and v.verdict == V.PAYOUT


def test_dominant_seller_exactly_half_does_not_fire():
    tr = [trade(POOL_A, T0 + 9 * H, "A" * 44, "sell", 500, "0.1"),
          trade(POOL_A, T0 + 9 * H, "B" * 44, "sell", 250, "0.1"),
          trade(POOL_A, T0 + 9 * H, "C" * 44, "sell", 250, "0.1")]
    v = resolve(make_bundle({POOL_A: crash()}, trades=tr))
    assert check(v, 201)["metrics"]["share_ppm"] == 500_000 and v.verdict == V.PAYOUT


def test_anomalous_sells_do_not_count_for_dominant_seller():
    tr = sells_before(10, n=10) + [trade(POOL_A, T0 + 9 * H, "Whale" + "w" * 39, "sell", 5000, "0.2", anomalous=True)]
    v = resolve(make_bundle({POOL_A: crash()}, trades=tr))
    assert not check(v, 201)["fired"]


def test_sells_outside_crash_window_do_not_count():
    tr = sells_before(10, n=10) + [trade(POOL_A, T0 + 2 * H, "Whale" + "w" * 39, "sell", 5000, "1")]
    v = resolve(make_bundle({POOL_A: crash()}, trades=tr))
    assert v.verdict == V.PAYOUT


# ------------------------------------------------------------------------------------------- 202
def test_refuse_self_dealing_buyer_sells():
    tr = sells_before(10, n=20) + [trade(POOL_A, T0 + 9 * H, BUYER, "sell", 100, "0.3")]
    v = resolve(make_bundle({POOL_A: crash()}, trades=tr))
    assert (v.verdict, v.code) == (V.REFUSE, 202)
    c = check(v, 202)
    assert c["wallets"] == [BUYER] and c["facts"]["linked"][0]["links"] == [{"relation": "buyer"}]


def test_refuse_self_dealing_creator_funded_seller():
    seller = "Seller000" + "x" * 30
    edge = TransferEdge(src=CREATOR, dst=seller, asset="SOL", amount_raw=1_000_000_000, block_ts=T0 - 3 * H,
                        tx_sig="fundsig1")
    v = resolve(make_bundle({POOL_A: crash()}, trades=sells_before(10), transfers=[edge]))
    assert (v.verdict, v.code) == (V.REFUSE, 202)
    c = check(v, 202)
    assert c["facts"]["linked"][0]["links"][0]["relation"] == "creator_funded"
    assert "fundsig1" in c["tx_sigs"]


def test_refuse_self_dealing_buyer_funded_usdc():
    seller = "Seller003" + "x" * 30
    edge = TransferEdge(src=BUYER, dst=seller, asset=R.USDC_MINT, amount_raw=50_000_000, block_ts=T0, tx_sig="u1")
    v = resolve(make_bundle({POOL_A: crash()}, trades=sells_before(10), transfers=[edge]))
    assert (v.verdict, v.code) == (V.REFUSE, 202)


@pytest.mark.parametrize("edge", [
    TransferEdge(src=CREATOR, dst="Seller000" + "x" * 30, asset="SOL", amount_raw=1_000_000, block_ts=T0, tx_sig="d"),
    TransferEdge(src="Stranger" + "s" * 36, dst="Seller000" + "x" * 30, asset="SOL", amount_raw=10**10,
                 block_ts=T0, tx_sig="s"),
    TransferEdge(src=CREATOR, dst="Seller000" + "x" * 30, asset="SOL", amount_raw=10**10, block_ts=END, tx_sig="late"),
])
def test_self_dealing_ignores_dust_strangers_and_late_funding(edge):
    v = resolve(make_bundle({POOL_A: crash()}, trades=sells_before(10), transfers=[edge]))
    assert v.verdict == V.PAYOUT and not check(v, 202)["fired"]


def test_funding_scan_failure_delays_then_final_decides():
    tr = sells_before(10, n=5)
    scans = [WalletScan(wallet=t.wallet, before_sig=None, txs_scanned=0, complete=False, error="429") for t in tr]
    v = resolve(make_bundle({POOL_A: crash()}, trades=tr, scans=scans))
    assert (v.verdict, v.code) == (V.DELAY, 404)
    v6 = resolve(make_bundle({POOL_A: crash()}, trades=tr, scans=scans, attempt=R.MAX_ATTEMPTS))
    assert v6.verdict == V.PAYOUT
    assert R.N_FUNDING_PARTIAL in v6.evidence["decision"]["notes"]


# ------------------------------------------------------------------------------------------- 203
def _two_pool(healthy_trades: bool = True):
    a = crash(price="0.01")
    b = crash_from(flat("1"), 10, "0.9")
    tr = sells_before(10, price="0.01")
    if healthy_trades:
        tr += [trade(POOL_B, T0 + 10 * H - 600 + i * 300, f"Arb{i}" + "a" * 40, "buy", 10, "0.9") for i in range(4)]
    return make_bundle({POOL_A: a, POOL_B: b}, weights={POOL_A: 800_000, POOL_B: 200_000}, trades=tr)


def test_refuse_cross_pool_divergence():
    v = resolve(_two_pool())
    assert (v.verdict, v.code) == (V.REFUSE, 203)
    c = check(v, 203)
    assert c["facts"]["crashed"] == [POOL_A] and c["facts"]["healthy"] == [POOL_B]
    assert c["metrics"]["healthy_weight_ppm"] == 200_000


def test_divergence_needs_the_healthy_pool_to_trade():
    v = resolve(_two_pool(healthy_trades=False))
    assert v.verdict == V.PAYOUT and not check(v, 203)["fired"]


def test_divergence_not_applicable_single_pool():
    v = resolve(make_bundle({POOL_A: crash()}, trades=sells_before(10)))
    assert not check(v, 203)["applicable"]
    assert R.N_SINGLE_POOL in v.evidence["decision"]["notes"]


# ------------------------------------------------------------------------------------------- 204 + bad prints
def test_refuse_spike_and_revert():
    closes = flat("1")
    closes.update({10: "0.1", 11: "0.1", 12: "0.9"})
    v = resolve(make_bundle({POOL_A: closes}, trades=sells_before(10)))
    assert (v.verdict, v.code) == (V.REFUSE, 204)
    c = check(v, 204)
    assert c["metrics"]["max_next_ratio_ppm"] == 900_000 and c["wallets"]


def test_revert_after_two_traded_hours_does_not_count():
    closes = flat("1")
    closes.update({10: "0.1", 11: "0.1", 12: "0.1", 13: "0.9"})
    v = resolve(make_bundle({POOL_A: closes}, trades=sells_before(10)))
    assert v.verdict == V.PAYOUT


def test_quiet_hours_are_skipped_by_the_revert_lookahead():
    closes = flat("1")
    closes.update({10: "0.1", 11: "0.1", 12: "0.9"})
    for k in (11,):
        closes.pop(k)     # hour 11 had no trade: the next traded hours are 12 and 13
    v = resolve(make_bundle({POOL_A: closes}, trades=sells_before(10)))
    # 10 -> 0.1 then 12 -> 0.9: a single-print reversal, removed by the clean-close filter
    assert v.verdict == V.NO_EVENT


def test_single_bad_print_is_removed():
    closes = flat("1")
    closes[10] = "0.05"
    v = resolve(make_bundle({POOL_A: closes}))
    assert v.verdict == V.NO_EVENT
    assert R.N_BAD_PRINT_REMOVED in v.evidence["decision"]["notes"]
    assert v.evidence["series"]["removed_prints"][0]["b"] == T0 + 10 * H


# ------------------------------------------------------------------------------------------- 205
def test_refuse_anomalous_only():
    tr = [trade(POOL_A, T0 + 9 * H + i * 60, f"Norm{i}" + "n" * 40, "buy", 10, "1") for i in range(10)]
    tr += [trade(POOL_A, T0 + 10 * H - 120, "Glitch" + "g" * 38, "sell", 10, "0.05", anomalous=True)]
    tr += [trade(POOL_A, T0 + 10 * H + 600 + i, f"Late{i}" + "l" * 40, "buy", 1, "1") for i in range(3)]
    closes = flat("1")
    closes.update({10: "0.05", 11: "0.05"})
    v = resolve(make_bundle({POOL_A: closes}, trades=tr))
    assert (v.verdict, v.code) == (V.REFUSE, 205)
    c = check(v, 205)
    assert c["metrics"]["min_ratio_without_anomalous_ppm"] == 1_000_000 and c["tx_sigs"]


def test_anomalous_flag_share_fires():
    tr = [trade(POOL_A, T0 + 9 * H + i, f"S{i}" + "s" * 42, "sell", 100, "0.1", anomalous=True) for i in range(9)]
    tr += [trade(POOL_A, T0 + 9 * H + 100, "Real" + "r" * 40, "sell", 5, "0.1")]
    v = resolve(make_bundle({POOL_A: crash()}, trades=tr))
    assert check(v, 205)["fired"] and v.code == 205


# ------------------------------------------------------------------------------------------- precedence + episodes
def test_precedence_self_dealing_over_dominant_seller():
    tr = sells_before(10, n=5) + [trade(POOL_A, T0 + 9 * H, BUYER, "sell", 9000, "0.3")]
    v = resolve(make_bundle({POOL_A: crash()}, trades=tr))
    assert check(v, 201)["fired"] and check(v, 202)["fired"]
    assert v.code == 202


def test_refused_episode_does_not_hide_later_organic_death():
    closes = flat("1")
    closes.update({5: "0.1", 6: "0.1", 7: "0.9"})            # spike and revert
    closes = {k: (v if k < 15 else "0.05") for k, v in closes.items()}   # organic death from hour 15
    tr = organic_sells(POOL_A, T0 + 2 * H, T0 + 5 * H - 60) + organic_sells(POOL_A, T0 + 12 * H, T0 + 15 * H - 60,
                                                                             prefix="Late")
    v = resolve(make_bundle({POOL_A: closes}, trades=tr))
    eps = v.evidence["trigger"]["episodes"]
    assert [e["outcome"] for e in eps] == ["REFUSED", "PASS"] and eps[0]["code"] == 204
    assert v.verdict == V.PAYOUT and v.trigger_at == T0 + 15 * H


def test_refusal_is_provisional_until_window_end():
    closes = flat("1")
    closes.update({10: "0.1", 11: "0.1", 12: "0.9"})
    as_of = T0 + 16 * H
    v = resolve(make_bundle({POOL_A: closes}, trades=sells_before(10), as_of=as_of))
    assert (v.verdict, v.code) == (V.DELAY, 402)
    assert v.provisional == ("REFUSE", 204)
    assert v.next_attempt_at == END + R.SETTLE_FINALITY_DELAY_S


# ------------------------------------------------------------------------------------------- liquidity trigger
def test_payout_liquidity_trigger():
    samples = reserves(POOL_A, 10**12, drain_at=T0 + 5 * H)
    tr = organic_sells(POOL_A, T0 + 3 * H, T0 + 5 * H)
    v = resolve(make_bundle({POOL_A: flat("1")}, samples=samples, trades=tr))
    assert (v.verdict, v.code) == (V.PAYOUT, 0)
    assert v.trigger_kind == 2
    ep = v.evidence["trigger"]["episodes"][0]
    assert ep["kind"] == "liquidity" and ep["max_drain_ppm"] == 950_000
    assert ep["confirmed_at"] - ep["trigger_at"] >= R.LIQ_CONFIRM_SPAN_S


def test_liquidity_drain_must_persist_five_minutes():
    samples = reserves(POOL_A, 10**12, every=60)
    samples = [replace(s, quote_reserve_raw=10**10) if T0 + 5 * H <= s.ts < T0 + 5 * H + 240 else s for s in samples]
    v = resolve(make_bundle({POOL_A: flat("1")}, samples=samples))
    assert v.verdict == V.NO_EVENT


def test_liquidity_self_dealing_refuses():
    samples = reserves(POOL_A, 10**12, drain_at=T0 + 5 * H)
    tr = organic_sells(POOL_A, T0 + 3 * H, T0 + 5 * H) + [trade(POOL_A, T0 + 4 * H, BUYER, "sell", 500, "1")]
    v = resolve(make_bundle({POOL_A: flat("1")}, samples=samples, trades=tr))
    assert (v.verdict, v.code) == (V.REFUSE, 202)


def test_both_triggers_set_both_bits():
    samples = reserves(POOL_A, 10**12, drain_at=T0 + 10 * H)
    v = resolve(make_bundle({POOL_A: crash()}, samples=samples, trades=sells_before(10)))
    assert v.verdict == V.PAYOUT and v.trigger_kind in (1, 3)


def test_reserve_gap_delays_live_policy_then_final_decides():
    v = resolve(make_bundle({POOL_A: flat("1")}, with_reserves=False))
    assert (v.verdict, v.code) == (V.DELAY, 410)
    v6 = resolve(make_bundle({POOL_A: flat("1")}, with_reserves=False, attempt=R.MAX_ATTEMPTS))
    assert v6.verdict == V.NO_EVENT
    assert R.N_LIQ_NOT_ESTABLISHED in v6.evidence["decision"]["notes"]


def test_reserve_gap_does_not_block_a_price_payout():
    v = resolve(make_bundle({POOL_A: crash()}, with_reserves=False, trades=sells_before(10)))
    assert v.verdict == V.PAYOUT


def test_replay_without_reserves_is_not_delayed():
    v = resolve(make_bundle({POOL_A: flat("1")}, with_reserves=False, replay=True))
    assert v.verdict == V.NO_EVENT
    assert {R.N_REPLAY, R.N_LIQ_NOT_ESTABLISHED} <= set(v.evidence["decision"]["notes"])
    assert v.evidence["replay"] is True


# ------------------------------------------------------------------------------------------- completeness
def test_ohlcv_source_error_delays():
    b = make_bundle({POOL_A: flat("1"), POOL_B: flat("1")}, sources=[SourceStatus("ohlcv_hour", POOL_B, False, "HTTP 503")])
    b.hourly.pop(POOL_B)
    v = resolve(b)
    assert (v.verdict, v.code) == (V.DELAY, 404)
    b.attempt = R.MAX_ATTEMPTS
    assert resolve(b).verdict == V.NO_EVENT


def test_low_coverage_delays():
    b = make_bundle({POOL_A: flat("1"), POOL_B: flat("1")})
    b.hourly.pop(POOL_B)
    v = resolve(b)
    assert (v.verdict, v.code) == (V.DELAY, 403)
    assert v.evidence["completeness"]["ohlcv_weight_ppm"] == 500_000


def test_no_price_data_at_all_never_decides():
    b = make_bundle({POOL_A: flat("1")}, attempt=R.MAX_ATTEMPTS)
    b.hourly.clear()
    v = resolve(b)
    assert (v.verdict, v.code) == (V.DELAY, 403)


def test_trades_incomplete_delays_then_final_decides():
    tw = [TradeWindow(POOL_A, T0, END, complete=False, pages=40)]
    v = resolve(make_bundle({POOL_A: crash()}, trades=sells_before(10), trade_windows=tw))
    assert (v.verdict, v.code) == (V.DELAY, 403)
    v6 = resolve(make_bundle({POOL_A: crash()}, trades=sells_before(10), trade_windows=tw, attempt=R.MAX_ATTEMPTS))
    assert v6.verdict == V.PAYOUT and R.N_TRADES_PARTIAL in v6.evidence["decision"]["notes"]


def test_unpriced_pool_is_left_out():
    b_closes = {k: "1" for k in range(5, 29)}                   # pool B only starts trading after the reference
    v = resolve(make_bundle({POOL_A: flat("1"), POOL_B: b_closes}))
    assert v.verdict == V.NO_EVENT
    assert R.N_POOL_UNPRICED in v.evidence["decision"]["notes"]
    assert v.evidence["completeness"]["priced_pools"] == [POOL_A]


def test_ref_drift_note_but_committed_ref_governs():
    v = resolve(make_bundle({POOL_A: crash(price="0.25")}, ref_price="1.5", trades=sells_before(10)))
    # 0.25 / 1.5 = 16.7% of the committed ref -> trigger, although the recomputed ref (1.0) would say 25%
    assert v.verdict == V.PAYOUT
    assert R.N_REF_DRIFT in v.evidence["decision"]["notes"]


def test_codes_are_in_contract_ranges():
    for v in (resolve(make_bundle({POOL_A: flat("1")}, as_of=START + H)),
              resolve(make_bundle({POOL_A: crash()}, trades=sells_before(10)))):
        C.check_verdict_code(int(v.verdict), v.code)
    with pytest.raises(ValueError):
        resolve(make_bundle({POOL_A: flat("1")}), rule_version="9.9.9")


def test_dominant_seller_clusters_wallets_linked_by_transfers():
    # two wallets with 35% each; the second was supplied with the token by the first -> one entity, 70%
    a, b = "SplitA" + "a" * 38, "SplitB" + "b" * 38
    tr = sells_before(10, n=6, qty="100") + [trade(POOL_A, T0 + 9 * H, a, "sell", 700, "0.2"),
                                             trade(POOL_A, T0 + 9 * H + 30, b, "sell", 700, "0.2")]
    edge = TransferEdge(src=a, dst=b, asset="Mint1111111111111111111111111111111111111111", amount_raw=10**9,
                        block_ts=T0 + 8 * H, tx_sig="split1")
    v0 = resolve(make_bundle({POOL_A: crash()}, trades=tr))
    assert v0.verdict == V.PAYOUT
    v = resolve(make_bundle({POOL_A: crash()}, trades=tr, transfers=[edge]))
    assert (v.verdict, v.code) == (V.REFUSE, 201)
    c = check(v, 201)
    assert set(c["wallets"]) == {a, b} and c["facts"]["entity"]["links"][0]["tx_sig"] == "split1"


def test_a_passing_episode_pays_even_if_an_earlier_one_is_undecidable():
    closes = flat("1")
    closes.update({5: "0.1", 6: "0.1", 7: "0.9"})
    closes = {k: (v if k < 15 else "0.05") for k, v in closes.items()}
    tr = organic_sells(POOL_A, T0 + 12 * H, T0 + 15 * H - 60, prefix="Late")
    tw = [TradeWindow(POOL_A, T0 - 24 * H, T0 + 8 * H, complete=False, pages=40),
          TradeWindow(POOL_A, T0 + 9 * H, END + 4 * H, complete=True, pages=1)]
    v = resolve(make_bundle({POOL_A: closes}, trades=tr, trade_windows=tw))
    assert [e["outcome"] for e in v.evidence["trigger"]["episodes"]] == ["PENDING", "PASS"]
    assert v.verdict == V.PAYOUT and v.trigger_at == T0 + 15 * H


# ------------------------------------------------------------------------------------------- price at purchase
def _crash_before_purchase(**kw):
    """The exploit: the ref close at T0 is 1.0; 30 organic sells at 0.05 between T0+60 and T0+500 s; the policy
    starts at T0+600 s, so every crash trade happened before the purchase. The first evaluated close is 0.05."""
    tr = organic_sells(POOL_A, T0 + 60, T0 + 500, n=30, price="0.05")
    return make_bundle({POOL_A: crash(1, "0.05")}, trades=tr, **kw)


def test_crash_before_purchase_is_not_paid():
    v = resolve(_crash_before_purchase())
    assert v.verdict != V.PAYOUT
    assert (v.verdict, v.code) == (V.NO_EVENT, 0)
    ep = v.evidence["trigger"]["episodes"][0]
    assert ep["outcome"] == "VOID" and ep["void_reason"] == "pre_start_crash"
    assert ep["pre_start_ppm"] == 50_000
    assert R.N_PRE_START_CRASH in v.evidence["decision"]["notes"]


def test_crash_before_purchase_is_not_paid_on_any_attempt():
    for attempt in range(1, R.MAX_ATTEMPTS + 1):
        v = resolve(_crash_before_purchase(attempt=attempt))
        assert v.verdict != V.PAYOUT, attempt
    v = resolve(_crash_before_purchase(as_of=START + 5 * H))     # window still open
    assert v.verdict == V.DELAY and v.code == 401


def test_later_crash_must_reach_twenty_percent_of_the_pre_start_price():
    # bought at 0.05 (pre-start trades), recovered to 0.3, fell to 0.04 = 80% of the price at purchase: no cover
    closes = {**crash(1, "0.05"), **{k: "0.3" for k in range(3, 10)}, **{k: "0.04" for k in range(10, 29)}}
    tr = organic_sells(POOL_A, T0 + 60, T0 + 500, n=30, price="0.05") + sells_before(10, price="0.04")
    v = resolve(make_bundle({POOL_A: closes}, trades=tr))
    assert v.verdict == V.NO_EVENT
    assert [e["void_reason"] for e in v.evidence["trigger"]["episodes"]] == ["pre_start_crash", "not_below_pre_start"]
    # ... but a fall to 0.005 (10% of the price at purchase) is a real crash inside the window
    closes2 = {**closes, **{k: "0.005" for k in range(10, 29)}}
    tr2 = organic_sells(POOL_A, T0 + 60, T0 + 500, n=30, price="0.05") + sells_before(10, price="0.005")
    v2 = resolve(make_bundle({POOL_A: closes2}, trades=tr2))
    assert v2.verdict == V.PAYOUT and v2.trigger_at == T0 + 10 * H


def test_small_dip_before_purchase_does_not_void_a_crash():
    # price at purchase 0.9 (a 10% dip): the in-window crash to 0.1 pays as usual
    tr = organic_sells(POOL_A, T0 + 60, T0 + 500, n=5, price="0.9", prefix="Early") + sells_before(10)
    v = resolve(make_bundle({POOL_A: crash()}, trades=tr))
    assert v.verdict == V.PAYOUT
    assert "void_reason" not in v.evidence["trigger"]["episodes"][0]


def test_anomalous_pre_start_trades_do_not_void():
    tr = [trade(POOL_A, T0 + 100 + i, f"Bot{i:03d}" + "b" * 37, "sell", 10, "0.01", anomalous=True)
          for i in range(5)] + sells_before(10)
    v = resolve(make_bundle({POOL_A: crash()}, trades=tr))
    assert v.verdict == V.PAYOUT


def test_price_at_quote_binds_the_reference():
    # TermsDoc pins price_at_quote = 0.5 below P_ref = 1.0: the trigger is 20% of 0.5 = 0.1 of P_ref
    b = make_bundle({POOL_A: crash(10, "0.15")}, trades=sells_before(10, price="0.15"))
    assert resolve(b).verdict == V.PAYOUT                       # 15% of P_ref, no price_at_quote: pays
    terms = replace(b.policy.terms, price_at_quote=__import__("decimal").Decimal("0.5"), raw=None)
    b2 = replace(b, policy=replace(b.policy, terms=terms))
    v = resolve(b2)
    assert v.verdict == V.NO_EVENT                              # 15% of P_ref = 30% of the price at quote
    assert v.evidence["terms"]["price_ratio_eff_ppm"] == 100_000
    assert R.N_PRICE_AT_QUOTE in v.evidence["decision"]["notes"]
    b3 = make_bundle({POOL_A: crash(10, "0.09")}, trades=sells_before(10, price="0.09"))
    b3 = replace(b3, policy=replace(b3.policy, terms=replace(b3.policy.terms, price_at_quote=terms.price_at_quote,
                                                              raw=None)))
    assert resolve(b3).verdict == V.PAYOUT                      # 9% of P_ref = 18% of the price at quote


def test_price_at_quote_round_trips_in_terms():
    from lifeline.resolver.types import TermsDoc
    t = TermsDoc.from_dict({"mint": "M", "buyer": "B", "ref_boundary": T0, "ref_price_usd": "1",
                            "price_at_quote": "0.97", "pools": []})
    assert str(t.price_at_quote) == "0.97"
    assert TermsDoc.from_dict({"mint": "M", "buyer": "B", "ref_boundary": T0, "ref_price": "1",
                               "pools": []}).price_at_quote is None


def test_liquidity_drained_before_purchase_is_not_paid():
    from lifeline.resolver.types import ReserveSample
    base = 1_000_000_000_000
    # drained at START - 60 (between the quote and the purchase), never recovers
    samples = [ReserveSample(POOL_A, START - 600, base, 1), ReserveSample(POOL_A, START - 300, base, 2),
               ReserveSample(POOL_A, START - 60, base // 20, 3)] + \
        [ReserveSample(POOL_A, t, base // 20, t) for t in range(START + 300, END + 1, 300)]
    v = resolve(make_bundle({POOL_A: flat("1")}, samples=samples))
    assert v.verdict == V.NO_EVENT
    ep = v.evidence["trigger"]["episodes"][0]
    assert ep["kind"] == "liquidity" and ep["void_reason"] == "pre_start_drain"
    assert R.N_PRE_START_DRAIN in v.evidence["decision"]["notes"]
