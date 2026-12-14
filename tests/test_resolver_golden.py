"""Golden real-data replays: real historical episodes from the cached CoinGecko / RPC responses.

The raw responses live in data/cache (gitignored; CoinGecko rows are never committed). When the cache is
present, each episode is rebuilt from it and must give exactly the recorded verdict, code and evidence_commit.
Without the cache the tests skip.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from lifeline.cg.client import CoinGeckoClient
from lifeline.resolver import rules as R
from lifeline.resolver.collect import collect_bundle
from lifeline.resolver.engine import resolve
from lifeline.resolver.replay import replay_policy
from lifeline.rpc.client import RpcClient

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "golden" / "resolver_episodes.json"
CASES = json.loads(GOLDEN.read_text(encoding="utf-8")) if GOLDEN.exists() else []


class _Miss(Exception):
    pass


class CacheOnlyCG:
    def get(self, path, params=None, **_):
        params = {k: v for k, v in (params or {}).items() if v is not None}
        cp = CoinGeckoClient._cache_path(path, params)
        if not cp.exists():
            raise _Miss(path)
        return json.loads(cp.read_text(encoding="utf-8"))


class CacheOnlyRpc(RpcClient):
    def __init__(self):
        super().__init__(url="http://127.0.0.1:9", cluster="mainnet")

    def call(self, method, params=None, *, cache=False):
        cp = self._cache_path(method, params or [])
        if not cp.exists():
            raise _Miss(method)
        return json.loads(cp.read_text(encoding="utf-8"))["result"]


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_golden_episode(case):
    cg = CacheOnlyCG()
    try:
        pv = replay_policy(cg, case["mint"], case["at"], pools=[tuple(p) for p in case["pools"]],
                           as_of=case["as_of"], creators=tuple(case.get("creators") or ()))
        b = collect_bundle(pv, cg, CacheOnlyRpc() if case.get("funding") else None, as_of=case["as_of"],
                           attempt=R.MAX_ATTEMPTS, reserve_samples=[], reserve_source="none")
    except _Miss as e:
        pytest.skip(f"raw response not in data/cache: {e}")
    v = resolve(b)
    assert (v.verdict.name, v.code) == (case["verdict"], case["code"])
    assert v.evidence_commit.hex() == case["evidence_commit"]
    # the documented facts of the episode
    for num, wallet in (case.get("fired_wallets") or {}).items():
        c = next(c for c in v.evidence["checks"] if c["numeric"] == int(num))
        assert c["fired"] and wallet in c["wallets"]
    # determinism on real data: a second run gives the same bytes
    assert resolve(b).evidence_bytes == v.evidence_bytes
