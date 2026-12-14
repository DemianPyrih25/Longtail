"""Regression tests for defects found in review (no network, no real key)."""
import json
import os
import sys
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("COINGECKO_API_KEY", "TEST-KEY-not-real")

from probe import client as client_mod  # noqa: E402
from probe.client import ApiError, CoinGeckoClient, FatalApiError  # noqa: E402
from probe.micro import probe_holders, probe_trades  # noqa: E402
from probe.pools import is_dead_now  # noqa: E402
from probe.shape import clean_candles  # noqa: E402


class Resp:
    def __init__(self, status, body, headers=None):
        self.status_code, self.text, self.headers = status, body, headers or {}

    def json(self):
        return json.loads(self.text)


@pytest.fixture
def cg(tmp_path, monkeypatch):
    monkeypatch.setattr(client_mod, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(client_mod.time, "sleep", lambda s: None)
    c = CoinGeckoClient(rate_per_min=10_000)
    return c


def test_non_json_200_raises_and_is_not_cached(cg, tmp_path):
    with mock.patch.object(cg.session, "get", return_value=Resp(200, "<html>challenge</html>")):
        with pytest.raises(ApiError):
            cg.get("/onchain/pools/megafilter", {"page": 1})
    with mock.patch.object(cg.session, "get", return_value=Resp(200, "null")):
        with pytest.raises(ApiError):
            cg.get("/onchain/pools/megafilter", {"page": 1})
    assert not list(tmp_path.glob("*.json"))


def test_plan_restricted_403_does_not_trip_breaker(cg):
    with mock.patch.object(cg.session, "get", return_value=Resp(403, '{"error_code":10005}')):
        for _ in range(15):
            with pytest.raises(ApiError):
                cg.get("/onchain/networks/solana/tokens/x/top_holders")
    assert cg.consecutive_failures == 0


def test_persistent_500_trips_breaker(cg):
    with mock.patch.object(cg.session, "get", return_value=Resp(500, "boom")):
        with pytest.raises(FatalApiError):
            for _ in range(20):
                try:
                    cg.get("/onchain/pools/megafilter", {"page": _}, max_retries=0)
                except ApiError:
                    pass


def test_key_never_in_error_text(cg):
    with mock.patch.object(cg.session, "get", return_value=Resp(400, "bad key TEST-KEY-not-real")):
        with pytest.raises(ApiError) as ei:
            cg.get("/key")
    assert "TEST-KEY-not-real" not in str(ei.value)


def test_null_close_candles_are_dropped():
    rows = [[1, 1, 1, 1, 1, 100], [2, None, None, None, None, None], [3, "1", "1", "1", "0.5", None]]
    assert clean_candles(rows) == [[1.0, 1.0, 1.0, 1.0, 1.0, 100.0], [3.0, 1.0, 1.0, 1.0, 0.5, 0.0]]


def test_dead_now_unknown_state():
    assert is_dead_now(None, None) is None
    assert is_dead_now(None, 5.0) is True
    assert is_dead_now(50_000.0, None) is False


class Stub:
    def __init__(self, resp):
        self.resp = resp

    def get(self, path, params=None, **kw):
        return self.resp(params) if callable(self.resp) else self.resp


def test_holders_shapes():
    r = probe_holders(Stub({"data": [{"attributes": {"holders": []}}]}), "T")
    assert r["error"]
    r = probe_holders(Stub({"data": {"attributes": {"holders": [{"label": None, "percentage": "1"}]}}}), "T")
    assert r["error"] is None and r["returned"] == 1 and r["has_label_field"]


def test_trades_duplicate_ids_do_not_break_field_check():
    from probe.pools import Pool
    pool = Pool("P", "n", "2026-01-01T00:00:00Z", 1_767_225_600, 1.0, 1.0, "B", "Q", "d", True, "s")
    trade = {"id": "t1", "attributes": {"tx_from_address": "w", "block_timestamp": "x", "is_anomalous": False}}
    pages = iter([{"data": [trade], "meta": {"next_cursor": "c"}}, {"data": [trade]}])
    r = probe_trades(Stub(lambda q: next(pages)), pool, now_ts=1_767_225_600 + 30 * 86400)
    assert r["trades"] == 1 and all(r["fields_present"].values())


def test_fatal_mid_q3_still_writes_partial_report(tmp_path, monkeypatch):
    import run_probe
    from tests.fake_api import FakeClient

    class Dying(FakeClient):
        def get(self, path, params=None, **kw):
            if sum(self.live_calls.values()) > 1500:
                raise FatalApiError("simulated outage")
            return super().get(path, params, **kw)

    monkeypatch.setattr("tests.fake_api.FakeClient", Dying)
    report = tmp_path / "R.md"
    monkeypatch.setattr(sys, "argv", ["run_probe.py", "--fake", "--report", str(report)])
    run_probe.main()
    text = report.read_text(encoding="utf-8")
    res = json.loads((run_probe.DATA / "results.json").read_text(encoding="utf-8"))
    assert "q3" in res and res["q3"]["targets"] > 0            # partial Q3 kept
    assert "stopped early" in text and "VERDICT" in text
