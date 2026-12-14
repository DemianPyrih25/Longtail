"""Synthetic stand-in for the CoinGecko API, so the whole probe can run offline (--fake).

It mimics response shapes from the docs (megafilter, pool OHLCV, trades/range, top_holders, /key).
The numbers are made up. It exists only to smoke-test the pipeline.
"""
from __future__ import annotations

import math
import random
from collections import Counter
from datetime import datetime, timezone

from probe.client import ApiError, endpoint_family

DAY = 86400
WSOL = "So11111111111111111111111111111111111111112"


class FakeClient:
    def __init__(self, seed: int = 7, n_pools: int = 4000, page_cap: int = 100, limit_semantics: str = "window"):
        # "window": limit = number of intervals BEFORE empty ones are skipped (pages can be short/empty)
        # "count":  limit = number of non-empty candles returned
        self.limit_semantics = limit_semantics
        self.rng = random.Random(seed)
        self.now_ts = 1_765_600_000.0
        self.page_cap = page_cap
        self.rate_per_min = 500
        self.live_calls: Counter[str] = Counter()
        self.pools = []
        for i in range(n_pools):
            age_h = self.rng.uniform(300, 4400)
            created = self.now_ts - age_h * 3600
            dies = self.rng.random() < 0.7
            death_after = int(self.rng.expovariate(1 / 6)) + 1 if dies else None
            peak_vol = 10 ** self.rng.uniform(2, 6.5)
            addr = f"Pool{i:05d}" + "x" * 30
            alive_now = not dies or (death_after is not None and created + death_after * DAY > self.now_ts)
            self.pools.append({
                "addr": addr, "created": created, "death_after": death_after, "peak_vol": peak_vol,
                "base": f"Mint{i:05d}" + "y" * 30 if i % 7 else WSOL,
                "quote": WSOL if i % 7 else f"Mint{i:05d}" + "y" * 30,
                "reserve": peak_vol * 2 if alive_now else self.rng.uniform(0, 900),
                "vol24": peak_vol * self.rng.uniform(0.3, 1) if alive_now else self.rng.choice([0, 0, 12.0, 150.0]),
                "dex": self.rng.choice(["pump-fun", "raydium", "meteora", "pumpswap"]),
            })
        self.by_addr = {p["addr"]: p for p in self.pools}

    # same surface as CoinGeckoClient -------------------------------------------
    def set_rate_limit(self, per_min: int, safety: float = 0.85) -> None:
        self.rate_per_min = int(per_min * safety)

    def stats(self):
        return {"live_calls_total": sum(self.live_calls.values()), "live_calls_by_endpoint": dict(self.live_calls),
                "cache_hits_total": 0, "cache_hits_by_endpoint": {}, "errors": {}, "retries": 0,
                "throttle_wait_seconds": 0.0, "rate_per_min_used": self.rate_per_min}

    def get(self, path, params=None, *, cache=None, max_retries=5):
        params = {k: v for k, v in (params or {}).items() if v is not None}
        self.live_calls[endpoint_family(path)] += 1
        if path == "/key":
            return {"plan": "FakeAnalyst", "rate_limit_request_per_minute": 500, "monthly_call_credit": 500_000,
                    "current_total_monthly_calls": 10, "current_remaining_monthly_calls": 499_990,
                    "api_key_rate_limit_request_per_minute": 500, "api_key_monthly_call_credit": 500_000}
        if path == "/onchain/pools/megafilter":
            return self._megafilter(params)
        if "/ohlcv/" in path:
            return self._ohlcv(path.split("/pools/")[1].split("/")[0], path.rsplit("/", 1)[1], params)
        if path.endswith("/trades/range"):
            return self._trades(path.split("/pools/")[1].split("/")[0], params)
        if path.endswith("/top_holders"):
            n = 40 if params.get("holders") in ("max", "40", "50") else int(params.get("holders", 10))
            return {"data": {"id": "x", "type": "top_holder", "attributes": {
                "last_updated_at": "2026-12-01T00:00:00Z",
                "holders": [{"rank": i + 1, "address": f"W{i}", "label": "Raydium Authority" if i == 0 else None,
                             "amount": "1", "percentage": str(round(30 / (i + 1), 3)), "value": "1"} for i in range(n)]}}}
        raise ApiError(404, path, "not found")

    # ---------------------------------------------------------------------------
    def _megafilter(self, q):
        page = int(q.get("page", 1))
        if page > self.page_cap:
            raise ApiError(422, "/onchain/pools/megafilter", '{"error":"page exceeds max"}')
        lo, hi = float(q.get("pool_created_hour_min", 0)), float(q.get("pool_created_hour_max", 1e9))
        rows = [p for p in self.pools if lo <= (self.now_ts - p["created"]) / 3600 <= hi]
        if "h24_volume_usd_max" in q:
            rows = [p for p in rows if p["vol24"] <= float(q["h24_volume_usd_max"])]
        if "h24_volume_usd_min" in q:
            rows = [p for p in rows if p["vol24"] >= float(q["h24_volume_usd_min"])]
        if "reserve_in_usd_max" in q:
            rows = [p for p in rows if p["reserve"] <= float(q["reserve_in_usd_max"])]
        sort = q.get("sort", "h6_trending")
        key = {"pool_created_at_desc": lambda p: -p["created"], "h24_volume_usd_asc": lambda p: p["vol24"],
               "reserve_in_usd_asc": lambda p: p["reserve"], "h24_volume_usd_desc": lambda p: -p["vol24"]}.get(
            sort, lambda p: -p["vol24"])
        rows = sorted(rows, key=key)[(page - 1) * 20: page * 20]
        return {"data": [{
            "id": f"solana_{p['addr']}", "type": "pool",
            "attributes": {"address": p["addr"], "name": "FAKE / SOL",
                           "pool_created_at": datetime.fromtimestamp(p["created"], tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                           "reserve_in_usd": str(p["reserve"]), "volume_usd": {"h24": str(p["vol24"])}},
            "relationships": {"base_token": {"data": {"id": f"solana_{p['base']}", "type": "token"}},
                              "quote_token": {"data": {"id": f"solana_{p['quote']}", "type": "token"}},
                              "dex": {"data": {"id": p["dex"], "type": "dex"}}}} for p in rows]}

    def _series(self, p, step):
        rng = random.Random(p["addr"])
        out = []
        t = int(p["created"] // step * step)
        price, peak = 1.0, 1.0
        while t < self.now_ts:
            age_d = (t - p["created"]) / DAY
            dead = p["death_after"] is not None and age_d >= p["death_after"]
            if dead:
                price = min(price, 0.02)
                vol = 0 if rng.random() < 0.8 else rng.uniform(1, 200) * step / DAY
            else:
                price *= math.exp(rng.gauss(0, 0.15 * math.sqrt(step / DAY)))
                vol = p["peak_vol"] * rng.uniform(0.2, 1.2) * step / DAY
            if vol > 0:
                out.append([t, price, price * 1.05, price * 0.95, price, vol])
            t += step
        return out

    def _ohlcv(self, addr, tf, q):
        p = self.by_addr.get(addr)
        if not p:
            raise ApiError(404, addr, "pool not found")
        step = DAY if tf == "day" else 3600
        rows = self._series(p, step)
        before = int(q.get("before_timestamp", self.now_ts))
        limit = int(q.get("limit", 100))
        rows = [r for r in rows if r[0] <= before]
        if self.limit_semantics == "window":
            rows = [r for r in rows if r[0] > before - limit * step]
        else:
            rows = rows[-limit:]
        rows = rows[::-1]   # newest first, like the docs example
        return {"data": {"id": "req", "type": "ohlcv_request_response", "attributes": {"ohlcv_list": rows}},
                "meta": {"base": {}, "quote": {}}}

    def _trades(self, addr, q):
        n = 0 if q.get("cursor") == "end" else 300
        data = [{"id": f"t{addr}{i}{q.get('cursor', '')}", "type": "trade", "attributes": {
            "block_number": 1, "tx_hash": "h", "tx_from_address": f"W{i % 13}", "from_token_amount": "1",
            "to_token_amount": "1", "price_from_in_currency_token": "1", "price_to_in_currency_token": "1",
            "price_from_in_usd": "1", "price_to_in_usd": "1", "block_timestamp": "2026-09-07T23:50:47Z",
            "kind": "buy", "volume_in_usd": "10", "from_token_address": "a", "to_token_address": "b",
            "is_anomalous": i % 50 == 0}} for i in range(n)]
        return {"data": data, "meta": {"next_cursor": "end" if not q.get("cursor") else None}}
