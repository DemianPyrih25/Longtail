"""quote() end to end with fake CoinGecko / RPC (lifeline/model/pricing.py)."""
import numpy as np
import pytest

from lifeline.codec.canonical import terms_commit
from lifeline.model import hazard as Hz
from lifeline.model import pricing as PR
from lifeline.model import premium as P
from lifeline.rpc.reserves import PoolReserves

MINT = "Tok1111111111111111111111111111111111111111"
SOL = "So11111111111111111111111111111111111111112"
BUYER = "Buyer11111111111111111111111111111111111111"
NOW = 1_797_000_000 // 3600 * 3600 + 1800
DAY = 86400


def iso(ts):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeCG:
    def __init__(self, age_d=20.0, hourly_vol=1000.0, symbol="FOO", mint_auth="no", reserve=50_000.0,
                 holders=None, trades=None, price=0.01):
        self.age_d, self.vol, self.symbol, self.mint_auth = age_d, hourly_vol, symbol, mint_auth
        self.reserve, self.price = reserve, price
        self.holders = holders if holders is not None else [
            {"address": f"H{i}", "percentage": "1.0", "amount": "100", "label": None} for i in range(20)]
        self.trades = trades or []
        self.calls = []

    def get(self, path, params=None, cache=None):
        self.calls.append(path)
        if path.endswith("/info"):
            return {"data": {"attributes": {"symbol": self.symbol, "mint_authority": self.mint_auth,
                                            "freeze_authority": "no", "decimals": 6, "developer_address": "DEV"}}}
        if path.endswith("/pools"):
            return {"data": [{"attributes": {"address": "POOL1", "reserve_in_usd": str(self.reserve),
                                             "pool_created_at": iso(NOW - self.age_d * DAY),
                                             "base_token_price_usd": str(self.price)},
                              "relationships": {"base_token": {"data": {"id": f"solana_{MINT}"}},
                                                "quote_token": {"data": {"id": f"solana_{SOL}"}},
                                                "dex": {"data": {"id": "pumpswap"}}}}]}
        if "/ohlcv/hour" in path:
            last = NOW // 3600 * 3600 - 3600
            rows = [[last - k * 3600, self.price, self.price, self.price, self.price, self.vol] for k in range(96)]
            return {"data": {"attributes": {"ohlcv_list": rows}}}
        if path.endswith("/top_holders"):
            return {"data": {"attributes": {"holders": self.holders}}}
        if path.endswith("/trades"):
            return {"data": [{"attributes": t} for t in self.trades]}
        raise AssertionError(path)


class FakeSampler:
    def __init__(self, peak=None):
        self._peak = peak
        self.recorded = []

    def peak(self, pool, a, b):
        return self._peak

    def record(self, mint, rs, ts):
        self.recorded.append((mint, ts))


class FakeRpc:
    def __init__(self, quote_raw=100_000_000_000, holdings=0):
        self.quote_raw, self.holdings = quote_raw, holdings

    def get_multiple_accounts(self, keys, encoding="base64"):
        raise AssertionError("patched read_reserves is used")

    def call(self, method, params):
        assert method == "getTokenAccountsByOwner"
        return {"value": [{"account": {"data": {"parsed": {"info": {"tokenAmount": {"amount": str(self.holdings)}}}}}}]}


def model(mean=0.004, upper=0.008):
    k = np.full((4, 3), 4.0)
    n = np.full((4, 3), 1000.0)
    m = Hz.fit(k, n)
    for c in m.cells:
        c.mean, c.upper = mean, upper
    return m


@pytest.fixture
def setup(monkeypatch):
    def make(cg=None, rpc=None, sampler=None, mdl=None):
        cg = cg or FakeCG()
        rpc = rpc or FakeRpc()
        PR._CACHE._d.clear()
        PR.set_deps(cg=cg, rpc=rpc, sampler=sampler or FakeSampler(), model=mdl or model())

        def fake_read(r, pools, token_mint=None):
            return {p: PoolReserves(pool=p, kind="pumpswap", ok=True, mint0=MINT, mint1=SOL, amount0=10**12,
                                    amount1=rpc.quote_raw) for p in pools}
        monkeypatch.setattr("lifeline.rpc.reserves.read_reserves", fake_read)
        return cg
    yield make
    PR.set_deps(cg=None, rpc=None, sampler=None, model=None)


def test_happy_path_quote(setup):
    setup()
    q = PR.quote(MINT, BUYER, 100 * P.USDC, now=NOW)
    assert isinstance(q, PR.Quote), q
    assert q.ok and q.expires_at - q.issued_at == 90 and q.window_secs == 86_400
    expect = P.compute(100 * P.USDC, 0.004, 0.008, q.signal_multiplier)
    assert q.premium_usdc == expect.premium_raw and q.fee_usdc == expect.fee_raw
    assert q.signal_multiplier >= 1.0
    assert q.terms_commit == terms_commit(q.terms) and len(q.terms["salt"]) == 64
    assert q.terms["pool_set"][0]["weight_ppm"] == 1_000_000
    assert q.terms["reference"]["price_usd"] == "0.01"
    assert q.terms["pool_set"][0]["quote_reserve_raw"] == 100_000_000_000
    assert len(q.quote_id) == 16 and (q.quote_id[6] >> 4) == 7          # UUIDv7
    assert any(f.key == "base" for f in q.factors) and "crashed 80% or more" in q.explanation
    # the codec can build the signed message from the quote (vault derived from the tier)
    from lifeline.codec.messages import quote_message
    from solders.pubkey import Pubkey
    msg = quote_message(q, Pubkey.from_string("11111111111111111111111111111112"))
    assert len(msg) == 266


def test_two_quotes_have_different_salt_and_id(setup):
    setup()
    a = PR.quote(MINT, BUYER, 100 * P.USDC, now=NOW)
    b = PR.quote(MINT, BUYER, 100 * P.USDC, now=NOW)
    assert a.quote_id != b.quote_id and a.terms_commit != b.terms_commit


@pytest.mark.parametrize("cover,code", [(10 * P.USDC, 4011), (5000 * P.USDC, 4002)])
def test_cover_caps(setup, cover, code):
    setup()
    r = PR.quote(MINT, BUYER, cover, now=NOW)
    assert isinstance(r, PR.Refusal) and r.code == code


@pytest.mark.parametrize("kw,code", [
    ({"symbol": "USDC"}, 1003), ({"symbol": "NVDAx"}, 1003), ({"mint_auth": "yes"}, 1004),
    ({"reserve": 500.0}, 1008), ({"age_d": 3.0}, 1001), ({"hourly_vol": 10.0}, 1002),
])
def test_token_refusals(setup, kw, code):
    setup(cg=FakeCG(**kw))
    r = PR.quote(MINT, BUYER, 100 * P.USDC, now=NOW)
    assert isinstance(r, PR.Refusal) and r.code == code, r


def test_model_refusals(setup):
    setup(mdl=model(0.02, 0.06))
    assert PR.quote(MINT, BUYER, 100 * P.USDC, now=NOW).code == 2001
    setup(mdl=model(0.03, 0.045))
    assert PR.quote(MINT, BUYER, 100 * P.USDC, now=NOW).code == 2002


def test_signal_refusals(setup):
    conc = [{"address": f"H{i}", "percentage": "8", "amount": "1", "label": None} for i in range(10)]
    setup(cg=FakeCG(holders=conc))
    assert PR.quote(MINT, BUYER, 100 * P.USDC, now=NOW).code == 3001
    setup(sampler=FakeSampler(peak=400_000_000_000))                    # reserves at 25% of the 24 h peak
    assert PR.quote(MINT, BUYER, 100 * P.USDC, now=NOW).code == 3006


def test_signals_raise_price(setup):
    setup()
    base = PR.quote(MINT, BUYER, 500 * P.USDC, now=NOW, holdings_mode="off")
    setup(sampler=FakeSampler(peak=125_000_000_000))                    # 20% drain -> multiplier > 1
    hi = PR.quote(MINT, BUYER, 500 * P.USDC, now=NOW, holdings_mode="off")
    assert hi.signal_multiplier > base.signal_multiplier and hi.premium_usdc > base.premium_usdc


def test_holdings_cap(setup):
    setup(rpc=FakeRpc(holdings=1_000_000))                              # 1 token x $0.01
    r = PR.quote(MINT, BUYER, 100 * P.USDC, now=NOW)
    assert isinstance(r, PR.Refusal) and r.code == 4001
    setup(rpc=FakeRpc(holdings=0))                                      # demo allowance for empty wallets
    q = PR.quote(MINT, BUYER, 100 * P.USDC, now=NOW)
    assert isinstance(q, PR.Quote) and any(f.key == "holdings" for f in q.factors)
    setup(rpc=FakeRpc(holdings=0))
    assert PR.quote(MINT, BUYER, 300 * P.USDC, now=NOW).code == 4001   # above the demo maximum
    setup(rpc=FakeRpc(holdings=0))
    assert isinstance(PR.quote(MINT, BUYER, 300 * P.USDC, now=NOW, holdings_mode="off"), PR.Quote)


def test_vault_caps(setup):
    setup()
    r = PR.quote(MINT, BUYER, 100 * P.USDC, now=NOW, vault_state={"per_token_cap": 150 * P.USDC,
                                                                  "token_open_cover": 100 * P.USDC})
    assert r.code == 4006


def test_terms_parse_with_resolver_terms_doc(setup):
    setup()
    q = PR.quote(MINT, BUYER, 100 * P.USDC, now=NOW)
    try:
        from lifeline.resolver.types import TermsDoc
    except ImportError:
        pytest.skip("resolver not built")
    t = TermsDoc.from_dict(q.terms)
    assert t.mint == MINT and t.buyer == BUYER and str(t.ref_price) == "0.01"
    assert t.ref_boundary == NOW // 3600 * 3600
    assert t.price_ratio_ppm == 200_000 and t.liq_drain_ppm == 900_000
    assert t.pools[0].weight_ppm == 1_000_000 and t.pools[0].quote_reserve_raw_at_quote == 100_000_000_000
    assert "DEV" in t.creators


def test_creator_cannot_buy(setup):
    setup()
    assert PR.quote(MINT, "DEV", 100 * P.USDC, now=NOW).code == 1101
