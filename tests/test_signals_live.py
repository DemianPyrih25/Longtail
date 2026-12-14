"""Live signals: curves, thresholds, stack (lifeline/signals/live.py) and reserve decoding (lifeline/rpc/reserves.py)."""
import base64
import struct

import base58
import pytest

from lifeline.rpc import reserves as RS
from lifeline.signals import live as S

MINT = "Mint111111111111111111111111111111111111111"
NOW = 1_797_000_000


def iso(ts):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def holders(pcts, labels=None):
    labels = labels or {}
    return [{"address": f"W{i}", "percentage": str(p), "amount": str(p * 1000), "label": labels.get(i)}
            for i, p in enumerate(pcts)]


def trade(wallet, amt, usd, ago, mint=MINT, anomalous=False):
    return {"tx_from_address": wallet, "from_token_address": mint, "from_token_amount": str(amt),
            "volume_in_usd": str(usd), "block_timestamp": iso(NOW - ago), "is_anomalous": anomalous,
            "kind": "sell" if mint == MINT else "buy"}


def test_curves_monotone_and_at_least_one():
    for name in S.CURVES:
        xs = [i / 200 for i in range(201)]
        ms = [S.curve(name, x) for x in xs]
        assert all(m >= 1.0 for m in ms)
        assert all(b >= a - 1e-12 for a, b in zip(ms, ms[1:]))


def test_concentration_excludes_labelled_and_burn():
    hs = holders([40, 5, 5, 5], labels={0: "LP"})       # the LP holds 40%: circulating = 60%
    s = S.concentration(hs)
    assert s.value == pytest.approx(15 / 60)
    assert s.refuse_code is None and s.multiplier > 1.0
    hs = holders([10] * 6)                               # top10 = 60% > 50%
    assert S.concentration(hs).refuse_code == 3001
    assert S.concentration(holders([1] * 15)).multiplier == 1.0
    assert S.concentration([]).computed is False


def test_creator_selling_thresholds():
    hs = holders([5, 5]) + [{"address": "DEV", "percentage": "1", "amount": "1000", "label": None}]
    none = S.creator_selling([trade("X", 10, 5, 100)], MINT, {"DEV"}, hs, 50_000, NOW)
    assert none.multiplier == 1.0 and none.refuse_code is None
    small = S.creator_selling([trade("DEV", 10, 50, 100)], MINT, {"DEV"}, hs, 50_000, NOW)
    assert small.multiplier >= 1.25 and small.refuse_code is None
    big = S.creator_selling([trade("DEV", 900, 900, 100)], MINT, {"DEV"}, hs, 50_000, NOW)
    assert big.refuse_code == 3003                       # sold 900 of 1900 = 47% of position
    old = S.creator_selling([trade("DEV", 900, 900, 7 * 3600)], MINT, {"DEV"}, hs, 50_000, NOW)
    assert old.refuse_code is None                       # outside the 6 h window
    vs_res = S.creator_selling([trade("DEV", 1, 3000, 100)], MINT, {"DEV"}, holders([1]) + [
        {"address": "DEV", "percentage": "50", "amount": "1e9", "label": None}], 50_000, NOW)
    assert vs_res.refuse_code == 3003                    # 3000 USD = 6% of the reserve
    buys = S.creator_selling([trade("DEV", 900, 900, 100, mint="SOL")], MINT, {"DEV"}, hs, 50_000, NOW)
    assert buys.multiplier == 1.0                        # buying the token is not selling
    assert S.creator_selling([], MINT, set(), hs, 1, NOW).computed is False


def test_holder_selling():
    hs = holders([5] * 10)
    t = [trade("W1", 1000, 100, 60), trade("W2", 1000, 100, 60)]   # 2000 of (50000 + 2000)
    s = S.holder_selling(t, MINT, hs, set(), NOW)
    assert s.value == pytest.approx(2000 / 52000) and 1.0 < s.multiplier < 1.5
    t = [trade(f"W{i}", 5000, 100, 60) for i in range(10)]
    assert S.holder_selling(t, MINT, hs, set(), NOW).refuse_code == 3003


def test_anomalous_share():
    t = [trade(f"A{i}", 1, 10, 60, anomalous=(i < 3)) for i in range(30)]
    s = S.anomalous_share(t, NOW)
    assert s.value == pytest.approx(0.1) and s.multiplier > 1.0 and s.refuse_code is None
    t = [trade(f"A{i}", 1, 10, 60, anomalous=(i < 15)) for i in range(30)]
    assert S.anomalous_share(t, NOW).refuse_code == 3005
    thin = S.anomalous_share(t[:5], NOW)
    assert thin.computed is False and thin.multiplier == S.THIN_DATA_MULT


def test_reserve_drain_and_stack():
    assert RS.drain({"a": 50, "b": 100}, {"a": 100, "b": 100}) == pytest.approx(0.25)
    assert RS.drain({"a": 50, "b": 100}, {"a": 100, "b": 100}, {"a": 3, "b": 1}) == pytest.approx(0.375)
    assert RS.drain({"a": 150}, {"a": 100}) == 0.0
    assert RS.drain({}, {}) is None
    assert S.reserve_drain_signal(0.5, {}).refuse_code == 3006
    assert S.reserve_drain_signal(0.1, {}).multiplier == 1.0
    assert S.reserve_drain_signal(None, {}).multiplier == 1.0
    m, code = S.stack([S.Signal("a", 0, 1.5), S.Signal("b", 0, 1.5)])
    assert m == pytest.approx(2.25) and code is None
    m, code = S.stack([S.Signal("anomalous_share", 0, 2.0), S.Signal("reserve_drain", 0, 1.8)])
    assert code == 3005                                    # 3.6 > M_MAX, strongest signal's code
    m, code = S.stack([S.Signal("x", 0, 1.0, refuse_code=3006)])
    assert code == 3006


# ---------------------------------------------------------------------------------------------- reserves
def pk(i):
    return bytes([i]) * 32


def b58(b):
    return base58.b58encode(b).decode()


def token_account(mint: bytes, amount: int) -> bytes:
    return mint + b"\x00" * 32 + struct.pack("<Q", amount) + b"\x00" * (165 - 72)


class FakeRpc:
    def __init__(self, accounts):
        self.accounts = accounts

    def get_multiple_accounts(self, keys, encoding="base64"):
        return [self.accounts.get(k) for k in keys]


def acc(owner, data):
    return {"owner": owner, "data": [base64.b64encode(data).decode(), "base64"]}


def test_pumpswap_decode_and_verify():
    data = bytearray(300)
    data[43:75], data[75:107], data[139:171], data[171:203] = pk(1), pk(2), pk(3), pk(4)
    data[211:243] = pk(9)
    rpc = FakeRpc({"POOL": acc(RS.PUMPSWAP, bytes(data)),
                   b58(pk(3)): acc(RS.TOKEN_PROGRAM, token_account(pk(1), 1000)),
                   b58(pk(4)): acc(RS.TOKEN_PROGRAM, token_account(pk(2), 77))})
    r = RS.read_reserves(rpc, ["POOL"])["POOL"]
    assert r.ok and r.kind == "pumpswap" and r.amount0 == 1000 and r.amount1 == 77
    assert r.coin_creator == b58(pk(9))
    assert r.other_side(b58(pk(1))) == (b58(pk(2)), 77)
    assert RS.quote_side_total({"POOL": r}, b58(pk(1))) == 77


def test_vault_mint_mismatch_is_unobservable():
    data = bytearray(400)
    data[168:200], data[200:232], data[232:264], data[264:296] = pk(1), pk(2), pk(3), pk(4)
    rpc = FakeRpc({"P": acc(RS.METEORA_DAMM_V2, bytes(data)),
                   b58(pk(3)): acc(RS.TOKEN_PROGRAM, token_account(pk(5), 1)),     # wrong mint
                   b58(pk(4)): acc(RS.TOKEN_PROGRAM, token_account(pk(2), 1))})
    r = RS.read_reserves(rpc, ["P"])["P"]
    assert not r.ok and r.error == "vault verification failed" and r.amount0 is None


def test_unknown_program_and_missing_account():
    rpc = FakeRpc({"P": acc("Unknown1111", b"\x00" * 500)})
    out = RS.read_reserves(rpc, ["P", "Q"])
    assert out["P"].error == "unsupported pool program" and out["Q"].error == "pool account not found"


def test_pumpfun_curve():
    data = b"\x00" * 24 + struct.pack("<QQ", 5000, 123) + b"\x00" * 8 + b"\x00" + pk(7)
    r = RS.read_reserves(FakeRpc({"C": acc(RS.PUMPFUN, data)}), ["C"], token_mint="TOK")["C"]
    assert r.ok and r.amount0 == 5000 and r.amount1 == 123 and r.mint1 == RS.WSOL and r.creator == b58(pk(7))


def test_sampler_peak(tmp_path):
    s = RS.ReserveSampler(tmp_path / "s.db")
    r = RS.PoolReserves(pool="P", kind="pumpswap", ok=True, mint0="TOK", mint1="SOL", amount0=1, amount1=100)
    s.record("TOK", {"P": r}, ts=1000)
    r.amount1 = 40
    s.record("TOK", {"P": r}, ts=2000)
    assert s.peak("P", 0, 3000) == 100
    assert s.peak("P", 1500, 3000) == 40
    assert s.samples("P", 0, 3000) == [(1000, 100), (2000, 40)]
