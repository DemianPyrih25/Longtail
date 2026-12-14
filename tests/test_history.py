"""OHLCV paging must reach creation under either reading of `limit` (docs are ambiguous)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from probe import history  # noqa: E402
from probe.pools import parse_pool  # noqa: E402
from tests.fake_api import FakeClient  # noqa: E402


def _pool(client, idx):
    p = client.pools[idx]
    item = client._megafilter({"page": 1, "sort": "pool_created_at_desc"})  # shape only
    raw = item["data"][0]
    raw["attributes"]["address"] = p["addr"]
    from datetime import datetime, timezone
    raw["attributes"]["pool_created_at"] = datetime.fromtimestamp(p["created"], tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return parse_pool(raw, "test")


def _check(semantics):
    c = FakeClient(seed=3, n_pools=200, limit_semantics=semantics)
    reached = 0
    for i in range(0, 200, 10):
        pool = _pool(c, i)
        truth = c._series(c.pools[i], 3600)
        f = history.fetch_ohlcv(c, pool, "hour", max_calls=10, now_ts=c.now_ts)
        assert len(f["candles"]) == len(truth), (semantics, i, len(f["candles"]), len(truth))
        reached += 1
    assert reached == 20


def test_hourly_paging_window_semantics():
    _check("window")


def test_hourly_paging_count_semantics():
    _check("count")
