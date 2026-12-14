"""Defensive accessors for API responses whose shape may differ from the docs."""
from __future__ import annotations

from typing import Any


def data_attributes(resp: Any) -> dict:
    """resp['data']['attributes'], tolerating data being a list, null, or missing."""
    if not isinstance(resp, dict):
        return {}
    data = resp.get("data")
    if isinstance(data, list):
        data = data[0] if data else {}
    if not isinstance(data, dict):
        return {}
    attrs = data.get("attributes")
    return attrs if isinstance(attrs, dict) else {}


def to_float(x: Any) -> float | None:
    try:
        return float(x) if x is not None else None
    except (TypeError, ValueError):
        return None


def clean_candles(rows: Any) -> list[list[float]]:
    """Drop candles with a missing timestamp or close (a null close is NOT a 100% crash).

    Null open/high/low fall back to close; null volume counts as 0.
    """
    out = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, (list, tuple)) or len(r) < 6:
            continue
        ts, close = to_float(r[0]), to_float(r[4])
        if ts is None or close is None:
            continue
        o, h, l_, v = (to_float(r[i]) for i in (1, 2, 3, 5))
        out.append([ts, o if o is not None else close, h if h is not None else close,
                    l_ if l_ is not None else close, close, v if v is not None else 0.0])
    return out
