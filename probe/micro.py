"""Q4 (trades / manipulation fields) and Q5 (top holders).

Trades (docs.coingecko.com/reference/pool-trades-contract-address-range), Analyst+:
  GET /onchain/networks/solana/pools/{addr}/trades/range
  params: from, to (ISO date or unix ts, inclusive, window <= 30 days, not in the future),
          per_page (1-300, default 100), cursor (meta.next_cursor), include_anomalous (default false),
          token, trade_volume_in_usd_greater_than.
Top holders (docs.coingecko.com/reference/top-token-holders-token-address), Analyst+:
  GET /onchain/networks/solana/tokens/{address}/top_holders
  params: holders (int or 'max'; documented max 40 on Solana), include_pnl_details.
  Docs name the label field `label` (nullable); there is no documented `wallet_tag`.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Any

from .client import ApiError, CoinGeckoClient
from .pools import Pool
from .shape import data_attributes

TRADE_FIELDS_REQUIRED = ("tx_from_address", "block_timestamp", "is_anomalous")


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M")


def probe_trades(client: CoinGeckoClient, pool: Pool, now_ts: float, window_days: int = 7,
                 max_pages: int = 3) -> dict[str, Any]:
    start = pool.created_ts
    end = min(now_ts - 60, start + window_days * 86400)
    path = f"/onchain/networks/solana/pools/{pool.address}/trades/range"
    trades: dict[str, dict] = {}
    keys: Counter[str] = Counter()
    pages, cursor, error = 0, None, None
    for _ in range(max_pages):
        params = {"from": _iso(start), "to": _iso(end), "per_page": 300, "include_anomalous": "true",
                  "token": pool.ohlcv_token_side, "cursor": cursor}
        try:
            resp = client.get(path, params)
        except ApiError as e:
            error = f"HTTP {e.status}: {e.body[:200]}"
            break
        pages += 1
        rows = resp.get("data") if isinstance(resp.get("data"), list) else []
        for t in rows:
            if not isinstance(t, dict):
                continue
            a = t.get("attributes") if isinstance(t.get("attributes"), dict) else {}
            trades[t.get("id") or f"noid-{len(trades)}"] = a
        meta = resp.get("meta") if isinstance(resp.get("meta"), dict) else {}
        cursor = meta.get("next_cursor")
        if not cursor:
            break
    vals = list(trades.values())
    for a in vals:                      # count fields over DE-DUPLICATED trades
        keys.update(a.keys())
    senders = Counter(a.get("tx_from_address") for a in vals if a.get("tx_from_address"))
    top_sender_share = (senders.most_common(1)[0][1] / len(vals)) if vals and senders else None
    return {
        "pool": pool.address, "dead_now": pool.dead_now, "window": [_iso(start), _iso(end)],
        "pages": pages, "trades": len(vals), "more_pages": bool(cursor), "error": error,
        "fields_present": {f: (keys[f] == len(vals) and len(vals) > 0) for f in TRADE_FIELDS_REQUIRED},
        "all_fields": sorted(keys),
        "anomalous": sum(1 for a in vals if a.get("is_anomalous") is True),
        "unique_senders": len(senders),
        "top_sender_trade_share": round(top_sender_share, 3) if top_sender_share is not None else None,
        "sample_trade": _redact_sample(vals[0]) if vals else None,
    }


def _redact_sample(a: dict) -> dict:
    keep = ("block_timestamp", "kind", "volume_in_usd", "is_anomalous", "tx_from_address", "block_number")
    return {k: a.get(k) for k in keep}


def probe_holders(client: CoinGeckoClient, token: str, holders: str = "max") -> dict[str, Any]:
    path = f"/onchain/networks/solana/tokens/{token}/top_holders"
    try:
        resp = client.get(path, {"holders": holders})
    except ApiError as e:
        return {"token": token, "holders_param": holders, "error": f"HTTP {e.status}: {e.body[:200]}"}
    attrs = data_attributes(resp)
    hs = attrs.get("holders")
    if not isinstance(hs, list) or not hs:
        return {"token": token, "holders_param": holders, "error": "200 OK but no holders list in response",
                "response_keys": sorted(attrs.keys())}
    hs = [h for h in hs if isinstance(h, dict)]
    keys: Counter[str] = Counter()
    for h in hs:
        keys.update(h.keys())
    labels = Counter((h.get("label") if h.get("label") is not None else None) for h in hs)
    wallet_tags = Counter(h.get("wallet_tag") for h in hs if "wallet_tag" in h)
    top10 = sum(float(h.get("percentage") or 0) for h in hs[:10])
    return {
        "token": token, "holders_param": holders, "returned": len(hs), "error": None,
        "last_updated_at": attrs.get("last_updated_at"),
        "fields": sorted(keys),
        "has_wallet_tag_field": "wallet_tag" in keys,
        "has_label_field": "label" in keys,
        "labelled_count": sum(1 for h in hs if h.get("label")),
        "label_values": dict(Counter(str(v) for v in labels.elements()).most_common(8)),
        "wallet_tag_values": dict(wallet_tags.most_common(8)),
        "top10_pct_supply": round(top10, 2),
    }
