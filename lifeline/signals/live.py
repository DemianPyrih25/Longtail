"""Minimal live risk signals. Each signal only RAISES the price (multiplier >= 1) or refuses.

S1 concentration   top-10 holder share of circulating supply (CoinGecko top_holders, holders=40; labelled
                   holders = pools / exchanges / programs and burn addresses are excluded)
S2 creator selling creator wallet sells in the last 6 h (pool trades, tx_from_address), as a share of
                   (sold + current balance) and as USD over the main pools' reserve
S3 holder selling  top-40 remaining holders' sells in the last 6 h as a share of (sold + balance)
S4 anomalous share USD share of trades flagged is_anomalous among the window's trades (>= 20 trades)
S5 reserve drain   drop of the main pools' quote-side vault balances (Solana RPC) from the highest sample
                   of the last 24 h

Curves are monotone piecewise-linear (knots below, from IMPLEMENTATION_PLAN 04.7 seed curves). The stack
is M_sig = prod(m_i); above M_MAX the quote is refused with the code of the strongest signal.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Iterable, Sequence

from .. import codes as C

BURN_ADDRESSES = {"1nc1nerator11111111111111111111111111111111", "11111111111111111111111111111111"}
WINDOW_SELL_S = 6 * 3600
MIN_TRADES_ANOMALOUS = 20
THIN_DATA_MULT = 1.10
M_MAX = 3.0

# (knots x, multipliers m); flat after the last knot; `refuse_above` triggers the code.
CURVES: dict[str, dict[str, Any]] = {
    "concentration": {"x": [0.0, 0.20, 0.35, 0.50], "m": [1.0, 1.0, 1.25, 1.75], "refuse_above": 0.50,
                      "code": 3001},
    "creator_selling": {"x": [0.0, 1e-12, 0.05, 0.25], "m": [1.0, 1.25, 1.25, 2.0], "refuse_above": 0.25,
                        "code": 3003},
    "creator_sold_vs_reserve": {"x": [0.0, 0.01, 0.05], "m": [1.0, 1.5, 1.5], "refuse_above": 0.05, "code": 3003,
                                "step": True},
    "holder_selling": {"x": [0.0, 0.02, 0.10, 0.20], "m": [1.0, 1.0, 1.5, 2.5], "refuse_above": 0.20, "code": 3003},
    "anomalous_share": {"x": [0.0, 0.05, 0.20, 0.40], "m": [1.0, 1.0, 1.4, 2.0], "refuse_above": 0.40, "code": 3005},
    "reserve_drain": {"x": [0.0, 0.15, 0.40], "m": [1.0, 1.0, 2.0], "refuse_above": 0.40, "code": 3006},
}


def curve(name: str, x: float) -> float:
    c = CURVES[name]
    xs, ms = c["x"], c["m"]
    if c.get("step"):
        m = 1.0
        for xi, mi in zip(xs, ms):
            if x >= xi:
                m = mi
        return m
    if x <= xs[0]:
        return ms[0]
    for i in range(1, len(xs)):
        if x <= xs[i]:
            f = (x - xs[i - 1]) / (xs[i] - xs[i - 1]) if xs[i] > xs[i - 1] else 1.0
            return ms[i - 1] + f * (ms[i] - ms[i - 1])
    return ms[-1]


@dataclass
class Signal:
    key: str
    value: float | None
    multiplier: float
    refuse_code: int | None = None
    computed: bool = True
    text: str = ""
    inputs: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _apply(name: str, key: str, value: float | None, text: str, inputs: dict[str, Any]) -> Signal:
    if value is None:
        return Signal(key, None, 1.0, None, False, text, inputs)
    c = CURVES[name]
    refuse = c["code"] if value > c["refuse_above"] else None
    return Signal(key, float(value), max(1.0, curve(name, value)), refuse, True, text, inputs)


def _f(x: Any) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def _ts(s: Any) -> float | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def pct(x: float) -> str:
    return f"{100 * x:.1f}%"


# ---------------------------------------------------------------------------------------------
# S1 concentration
# ---------------------------------------------------------------------------------------------
def holder_rows(top_holders_resp: dict | None) -> list[dict[str, Any]]:
    attrs = ((top_holders_resp or {}).get("data") or {}).get("attributes") or {}
    rows = attrs.get("holders") if isinstance(attrs, dict) else None
    return rows if isinstance(rows, list) else []


def is_excluded_holder(h: dict[str, Any], exclude: set[str]) -> bool:
    return bool(h.get("label")) or h.get("address") in BURN_ADDRESSES or h.get("address") in exclude


def concentration(holders: Sequence[dict[str, Any]], exclude: Iterable[str] = ()) -> Signal:
    """C10 = top-10 remaining holders' share of circulating supply (supply minus excluded holders)."""
    ex = set(exclude)
    if not holders:
        return _apply("concentration", "concentration", None, "Holder data unavailable; no adjustment.", {})
    excluded = [h for h in holders if is_excluded_holder(h, ex)]
    remaining = sorted((h for h in holders if not is_excluded_holder(h, ex)), key=lambda h: -_f(h.get("percentage")))
    excl_pct = sum(_f(h.get("percentage")) for h in excluded) / 100
    circ = max(1e-9, 1.0 - min(excl_pct, 0.999))
    c10 = sum(_f(h.get("percentage")) for h in remaining[:10]) / 100 / circ
    c10 = min(1.0, c10)
    return _apply("concentration", "concentration", c10,
                  f"The 10 largest holders (excluding pools, exchanges and burn addresses) own {pct(c10)} of the "
                  f"circulating supply.",
                  {"c10": round(c10, 6), "holders_returned": len(holders), "excluded": len(excluded),
                   "excluded_share": round(excl_pct, 6)})


# ---------------------------------------------------------------------------------------------
# trades-based signals (S2, S3, S4)
# ---------------------------------------------------------------------------------------------
def trade_rows(resp: dict | None) -> list[dict[str, Any]]:
    data = (resp or {}).get("data")
    return [d.get("attributes") or {} for d in data if isinstance(d, dict)] if isinstance(data, list) else []


def _sold(trades: Sequence[dict[str, Any]], mint: str, wallets: set[str], since: float) -> tuple[float, float]:
    """(token amount, USD) sold by `wallets` since `since`."""
    amt = usd = 0.0
    for t in trades:
        ts = _ts(t.get("block_timestamp"))
        if ts is None or ts < since or t.get("tx_from_address") not in wallets:
            continue
        if t.get("from_token_address") == mint:          # the wallet gave the covered token away = a sell
            amt += _f(t.get("from_token_amount"))
            usd += _f(t.get("volume_in_usd"))
    return amt, usd


def creator_selling(trades: Sequence[dict[str, Any]], mint: str, creators: Iterable[str],
                    holders: Sequence[dict[str, Any]], reserve_usd: float, now: float,
                    window_s: int = WINDOW_SELL_S) -> Signal:
    k = {c for c in creators if c}
    if not k:
        return _apply("creator_selling", "creator_selling", None, "Creator wallet unknown; no adjustment.", {})
    amt, usd = _sold(trades, mint, k, now - window_s)
    bal = sum(_f(h.get("amount")) for h in holders if h.get("address") in k)
    f = amt / (amt + bal) if (amt + bal) > 0 else 0.0
    u = usd / reserve_usd if reserve_usd > 0 else 0.0
    s1 = _apply("creator_selling", "creator_selling", f, "", {})
    s2 = _apply("creator_sold_vs_reserve", "creator_selling", u, "", {})
    m = max(s1.multiplier, s2.multiplier)
    refuse = s1.refuse_code or s2.refuse_code
    hours = window_s // 3600
    text = (f"The creator wallet sold ${usd:,.0f} of the token in the last {hours} h "
            f"({pct(f)} of its position, {pct(u)} of the main pools' reserve)." if usd > 0 or amt > 0 else
            f"The creator wallet has not sold in the last {hours} h.")
    return Signal("creator_selling", f, m, refuse, True, text,
                  {"creators": sorted(k), "sold_token": amt, "sold_usd": round(usd, 2), "balance_token": bal,
                   "share_of_position": round(f, 6), "share_of_reserve": round(u, 6), "window_s": window_s})


def holder_selling(trades: Sequence[dict[str, Any]], mint: str, holders: Sequence[dict[str, Any]],
                   exclude: Iterable[str], now: float, window_s: int = WINDOW_SELL_S) -> Signal:
    ex = set(exclude)
    top = [h for h in holders if not is_excluded_holder(h, ex)][:40]
    wallets = {h.get("address") for h in top if h.get("address")}
    if not wallets:
        return _apply("holder_selling", "holder_selling", None, "Holder data unavailable; no adjustment.", {})
    amt, usd = _sold(trades, mint, wallets, now - window_s)
    bal = sum(_f(h.get("amount")) for h in top)
    f = amt / (amt + bal) if (amt + bal) > 0 else 0.0
    sellers = {t.get("tx_from_address") for t in trades
               if t.get("tx_from_address") in wallets and t.get("from_token_address") == mint
               and (_ts(t.get("block_timestamp")) or 0) >= now - window_s}
    sig = _apply("holder_selling", "holder_selling", f,
                 f"{len(sellers)} of the top {len(top)} holders sold {pct(f)} of their combined position in the last "
                 f"{window_s // 3600} h.",
                 {"sold_token": amt, "sold_usd": round(usd, 2), "balance_token": bal, "sellers": len(sellers),
                  "holders": len(top), "window_s": window_s})
    if len(sellers) >= 8:
        sig.multiplier = max(sig.multiplier, 1.3)
    return sig


def anomalous_share(trades: Sequence[dict[str, Any]], now: float, window_s: int = WINDOW_SELL_S) -> Signal:
    rows = [t for t in trades if (_ts(t.get("block_timestamp")) or 0) >= now - window_s]
    if len(rows) < MIN_TRADES_ANOMALOUS:
        return Signal("anomalous_share", None, THIN_DATA_MULT, None, False,
                      f"Only {len(rows)} trades in the last {window_s // 3600} h: thin data adds 10%.",
                      {"trades": len(rows)})
    tot = sum(_f(t.get("volume_in_usd")) for t in rows)
    bad = sum(_f(t.get("volume_in_usd")) for t in rows if t.get("is_anomalous") is True)
    a = bad / tot if tot > 0 else 0.0
    return _apply("anomalous_share", "anomalous_share", a,
                  f"{pct(a)} of the last {window_s // 3600} h trading volume is flagged as anomalous.",
                  {"trades": len(rows), "anomalous_trades": sum(1 for t in rows if t.get("is_anomalous") is True),
                   "volume_usd": round(tot, 2), "anomalous_usd": round(bad, 2)})


# ---------------------------------------------------------------------------------------------
# S5 reserve drain
# ---------------------------------------------------------------------------------------------
def reserve_drain_signal(d: float | None, inputs: dict[str, Any]) -> Signal:
    if d is None:
        return _apply("reserve_drain", "reserve_drain", None,
                      "No earlier reserve sample in the last 24 h yet; sampling started now.", inputs)
    return _apply("reserve_drain", "reserve_drain", d,
                  f"The main pools' quote reserves are {pct(d)} below their 24 h high.", inputs)


# ---------------------------------------------------------------------------------------------
# stack
# ---------------------------------------------------------------------------------------------
def stack(signals: Sequence[Signal], m_max: float = M_MAX) -> tuple[float, int | None]:
    """(M_sig, refuse code or None). Hard thresholds first, then the stack cap."""
    for s in signals:
        if s.refuse_code:
            return 1.0, s.refuse_code
    m = 1.0
    for s in signals:
        m *= max(1.0, s.multiplier)
    if m > m_max:
        worst = max(signals, key=lambda s: s.multiplier)
        return m, CURVES.get(worst.key, {}).get("code", 3001)
    return m, None


assert all(c.get("code") in C.BY_NUM for c in CURVES.values())
