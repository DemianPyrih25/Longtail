"""Synthetic bundle builders for resolver tests (and for other streams' tests that need a verdict).

Times: T0 is an hour boundary. The reference boundary is T0, the policy window is (T0 + 600, T0 + 600 + 24h].
Closes are given per pool as {hour_index: close}, where hour_index k means the close at boundary T0 + k*3600
(so k = 1..24 are the evaluated closes; negative k are pre-reference context). Missing k = no trade.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Iterable

from ..codec.canonical import terms_commit
from . import rules as R
from .types import (Candle, EvidenceBundle, PolicyView, ReserveSample, SourceStatus, TermsDoc, TermsPool, Trade,
                    TradeWindow, TransferEdge, WalletScan)

T0 = 1_795_000_000 // 3600 * 3600
START = T0 + 600
END = START + R.WINDOW_S
MINT = "Mint1111111111111111111111111111111111111111"
BUYER = "Buyer11111111111111111111111111111111111111"
CREATOR = "Creator111111111111111111111111111111111111"
POOL_A = "PoolA111111111111111111111111111111111111111"
POOL_B = "PoolB111111111111111111111111111111111111111"


def flat(price: str | float = "1", hours: Iterable[int] = range(-24, 29)) -> dict[int, str]:
    return {k: str(price) for k in hours}


def crash_from(base: dict[int, str], k: int, price: str) -> dict[int, str]:
    """Every close from hour k on is `price`."""
    return {h: (price if h >= k else v) for h, v in base.items()}


def candles(closes: dict[int, str]) -> list[Candle]:
    out = []
    for k in sorted(closes):
        c = Decimal(str(closes[k]))
        out.append(Candle(open_ts=T0 + (k - 1) * 3600, o=c, h=c, l=c, c=c, v=Decimal("1000")))
    return out


_n = [0]


def trade(pool: str, ts: int, wallet: str, side: str, qty: str | int, price: str | float = "1",
          anomalous: bool = False) -> Trade:
    _n[0] += 1
    q, p = Decimal(str(qty)), Decimal(str(price))
    h = f"tx{_n[0]:06d}{wallet[:6]}"
    return Trade(id=f"{h}_0", tx_hash=h, block_ts=ts, pool=pool, wallet=wallet, side=side, token_qty=q,
                 price_usd=p, volume_usd=q * p, is_anomalous=anomalous, block_number=ts)


def organic_sells(pool: str, t_from: int, t_to: int, n: int = 20, qty: str = "100", price: str = "0.1",
                  prefix: str = "Seller") -> list[Trade]:
    """n sells from n distinct wallets spread over [t_from, t_to]."""
    step = max(1, (t_to - t_from) // max(1, n))
    return [trade(pool, t_from + i * step, f"{prefix}{i:03d}" + "x" * 30, "sell", qty, price) for i in range(n)]


def reserves(pool: str, base_raw: int, *, drain_at: int | None = None, drained_frac: str = "0.05",
             every: int = 300, t_from: int = START - 600, t_to: int = END) -> list[ReserveSample]:
    out = []
    t = t_from
    while t <= t_to:
        r = base_raw
        if drain_at is not None and t >= drain_at:
            r = int(Decimal(base_raw) * Decimal(drained_frac))
        out.append(ReserveSample(pool=pool, ts=t, quote_reserve_raw=r, slot=t))
        t += every
    return out


def make_bundle(closes: dict[str, dict[int, str]], *, weights: dict[str, int] | None = None,
                ref_price: str | None = None, as_of: int | None = None, attempt: int = 1,
                trades: list[Trade] | None = None, samples: list[ReserveSample] | None = None,
                with_reserves: bool = True, replay: bool = False, creators: tuple[str, ...] = (CREATOR,),
                transfers: list[TransferEdge] | None = None, scans: list[WalletScan] | None = None,
                trade_windows: list[TradeWindow] | None = None, sources: list[SourceStatus] | None = None,
                buyer: str = BUYER) -> EvidenceBundle:
    pools = sorted(closes)
    weights = weights or {p: R.PPM // len(pools) for p in pools}
    tps = tuple(TermsPool(pool=p, weight_ppm=weights[p], is_main=(i == 0 or weights[p] >= 200_000),
                          quote_reserve_raw_at_quote=None) for i, p in enumerate(pools))
    if ref_price is None:
        # LW mean of closes at k=0
        num = sum(Decimal(weights[p]) * Decimal(closes[p][0]) for p in pools if 0 in closes[p])
        den = sum(weights[p] for p in pools if 0 in closes[p])
        ref_price = str(num / den)
    terms = TermsDoc(mint=MINT, buyer=buyer, ref_boundary=T0, ref_price=Decimal(ref_price), pools=tps,
                     quote_id="0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b", issued_at=T0 + 300, creators=creators,
                     replay=replay)
    pol = PolicyView(policy="Policy1111111111111111111111111111111111111", buyer=buyer, mint=MINT,
                     start_ts=START, end_ts=END, terms=terms, quote_id=terms.quote_id, cover=100_000_000,
                     flags=1 if replay else 0, terms_commit=terms_commit(terms.to_dict()).hex())
    if samples is None:
        samples = []
        if with_reserves:
            for tp in tps:
                if tp.is_main:
                    samples += reserves(tp.pool, 1_000_000_000_000)
    lo = T0 - R.PRE_REF_S
    hi = END + R.LOOKAHEAD_S
    if trade_windows is None:
        trade_windows = [TradeWindow(pool=p, from_ts=lo, to_ts=hi, complete=True, pages=1) for p in pools]
    tr = sorted(trades or [], key=lambda t: t.sort_key())
    if scans is None:   # default: every seller was scanned successfully (no links unless `transfers` says so)
        scans = [WalletScan(wallet=w, before_sig=None, txs_scanned=50, complete=True)
                 for w in sorted({t.wallet for t in tr if t.side == "sell"})]
    return EvidenceBundle(policy=pol, as_of=as_of if as_of is not None else END + 6 * 3600, attempt=attempt,
                          hourly={p: candles(closes[p]) for p in pools}, trades=tr, trade_windows=trade_windows,
                          reserve_samples=samples, reserve_source="sampler" if samples else "none",
                          transfers=transfers or [], scans=scans, sources=sources or [])


class FakeCG:
    """Serves a synthetic bundle's candles and trades in CoinGecko response shapes (for collect/verify tests)."""

    def __init__(self, bundle: EvidenceBundle, fail_pools: Iterable[str] = ()):
        self.bundle = bundle
        self.fail = set(fail_pools)
        self.calls: list[tuple[str, dict]] = []

    def get(self, path: str, params: dict | None = None):
        from datetime import datetime, timezone
        params = dict(params or {})
        self.calls.append((path, params))
        parts = path.strip("/").split("/")
        pool = parts[4] if len(parts) > 4 else ""
        if pool in self.fail:
            raise RuntimeError("synthetic outage")
        if "/ohlcv/" in path:
            before = int(params.get("before_timestamp") or 10**12)
            rows = [[c.open_ts, float(c.o), float(c.h), float(c.l), float(c.c), float(c.v)]
                    for c in self.bundle.hourly.get(pool, []) if c.open_ts <= before]
            rows.sort(reverse=True)
            return {"data": {"attributes": {"ohlcv_list": rows[: int(params.get("limit", 1000))]}}}
        if path.endswith("/trades/range"):
            def ts(s: str) -> int:
                return int(datetime.strptime(s, "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc).timestamp())
            lo, hi = ts(params["from"]), ts(params["to"])
            mint = self.bundle.policy.mint
            data = []
            for t in self.bundle.trades:
                if t.pool != pool or not lo <= t.block_ts <= hi:
                    continue
                other = "So11111111111111111111111111111111111111112"
                a = {"block_number": t.block_number, "tx_hash": t.tx_hash, "tx_from_address": t.wallet,
                     "block_timestamp": datetime.fromtimestamp(t.block_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                     "volume_in_usd": str(t.volume_usd), "is_anomalous": t.is_anomalous, "kind": t.side}
                if t.side == "sell":
                    a.update(from_token_address=mint, to_token_address=other, from_token_amount=str(t.token_qty),
                             to_token_amount="1", price_from_in_usd=str(t.price_usd), price_to_in_usd="150")
                else:
                    a.update(from_token_address=other, to_token_address=mint, from_token_amount="1",
                             to_token_amount=str(t.token_qty), price_from_in_usd="150", price_to_in_usd=str(t.price_usd))
                data.append({"id": t.id, "type": "trade", "attributes": a})
            return {"data": data, "meta": {"next_cursor": None}}
        raise KeyError(path)


def fake_scanner(transfers: list[TransferEdge] | None = None, fail: Iterable[str] = ()):
    """A funding_scanner for collect_bundle that returns the given edges instead of calling RPC."""
    fail = set(fail)

    def scan(rpc, wallet, *, before_sig=None, limit=50):  # noqa: ANN001
        if wallet in fail:
            return [], WalletScan(wallet=wallet, before_sig=before_sig, txs_scanned=0, complete=False, error="boom")
        edges = [e for e in (transfers or []) if e.dst == wallet]
        return edges, WalletScan(wallet=wallet, before_sig=before_sig, txs_scanned=limit, complete=True)
    return scan
