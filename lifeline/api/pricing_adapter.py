"""Adapter between the backend and the pricing model (CONTRACTS section 7).

`price(mint, buyer, cover_usdc, now=..)` returns a normalized `Priced` (quote or refusal) from
`lifeline.model.pricing.quote` and the fitted model in data/model.json. There is no fallback pricer:
if the fitted model cannot be loaded every quote is refused with 5002 Q_DATA_UNAVAILABLE.
"""
from __future__ import annotations

import dataclasses
import logging
import uuid
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .. import codes as C
from ..codec.canonical import dec, terms_commit
from ..codec.messages import QUOTE_TTL_S, uuid7

log = logging.getLogger("lifeline.pricing")

@dataclass
class Priced:
    ok: bool
    mint: str
    buyer: str
    cover_usdc: int
    quote_id: bytes = b""
    tier: str = "core"
    premium_usdc: int = 0
    hazard: str | None = None            # predicted P(event within 24h), decimal string
    hazard_upper: str | None = None
    model_version: str = "0.0.0"
    flags: int = 0
    issued_at: int = 0
    expires_at: int = 0
    terms_doc: dict | None = None
    terms_commit: bytes = b""
    symbol: str | None = None
    breakdown: dict = field(default_factory=dict)
    stub: bool = False
    refusal_code: int | None = None
    refusal_text: str | None = None


def _get(o: Any, *names: str, default: Any = None) -> Any:
    for n in names:
        if isinstance(o, dict) and n in o and o[n] is not None:
            return o[n]
        v = getattr(o, n, None)
        if v is not None:
            return v
    return default


def _as_dict(o: Any) -> dict:
    if o is None:
        return {}
    if isinstance(o, dict):
        return o
    if hasattr(o, "to_dict"):
        return o.to_dict()
    if dataclasses.is_dataclass(o):
        return dataclasses.asdict(o)
    if hasattr(o, "model_dump"):
        return o.model_dump()
    return {}


def _qid(x: Any) -> bytes:
    import uuid
    if x is None:
        return uuid7().bytes
    if isinstance(x, uuid.UUID):
        return x.bytes
    if isinstance(x, str):
        return uuid.UUID(x).bytes
    return bytes(x)


def normalize(result: Any, mint: str, buyer: str, cover_usdc: int, now: int) -> Priced:
    """Map the model's Quote | Refusal onto Priced (tolerant of attribute naming)."""
    code = _get(result, "refusal_code", "code")
    is_refusal = type(result).__name__.lower().startswith("refus") or (
        _get(result, "premium_usdc", "premium") is None and code is not None)
    if is_refusal:
        num = C.code(code).num if isinstance(code, str) else int(code)
        text = _get(result, "text", "reason", "message", "explanation") or C.describe(num)
        return Priced(ok=False, mint=mint, buyer=buyer, cover_usdc=cover_usdc, refusal_code=num,
                      refusal_text=str(text), issued_at=now, model_version=str(_get(result, "model_version",
                                                                                         default="1.0.0")),
                      hazard=_hz(_get(result, "hazard", "hazard_mean", "p_event")),
                      breakdown={"facts": _jsonable(_get(result, "facts", default={}))})
    terms = _as_dict(_get(result, "terms_doc", "terms"))
    issued = int(_get(result, "issued_at", default=now))
    p = Priced(
        ok=True, mint=mint, buyer=buyer,
        cover_usdc=int(_get(result, "cover_usdc", "cover_usdc_raw", "cover", default=cover_usdc)),
        quote_id=_qid(_get(result, "quote_id")),
        tier=str(_get(result, "tier", default="core")).lower(),
        premium_usdc=int(_get(result, "premium_usdc", "premium_usdc_raw", "premium")),
        hazard=_hz(_get(result, "hazard", "hazard_mean", "p_event", "base_hazard")),
        hazard_upper=_hz(_get(result, "hazard_upper", "hazard_ub", "upper")),
        model_version=str(_get(result, "model_version", "pricing_model_version", default="1.0.0")),
        flags=int(_get(result, "flags", default=0)),
        issued_at=issued, expires_at=int(_get(result, "expires_at", default=issued + QUOTE_TTL_S)),
        terms_doc=terms or None, symbol=_get(result, "symbol"),
        breakdown=_as_dict(_get(result, "breakdown")),
    )
    if p.terms_doc is not None:
        tc = _get(result, "terms_commit")
        if tc is None:
            p.terms_doc.setdefault("quote_id", str(uuid.UUID(bytes=p.quote_id)))
        p.terms_commit = terms_commit(p.terms_doc)
        if tc is not None:
            tcb = bytes.fromhex(tc) if isinstance(tc, str) else bytes(tc)
            if tcb != p.terms_commit:
                raise ValueError("model terms_commit does not match its terms document")
    if not p.breakdown:
        p.breakdown = {k: _jsonable(v) for k in ("cell", "signal_multiplier", "fee_usdc", "explanation", "factors",
                                                 "signals") if (v := _get(result, k)) is not None}
    if p.symbol is None and p.terms_doc:
        p.symbol = p.terms_doc.get("symbol")
    return p


def _jsonable(v: Any) -> Any:
    if isinstance(v, list):
        return [_jsonable(x) for x in v]
    if dataclasses.is_dataclass(v) and not isinstance(v, type):
        return dataclasses.asdict(v)
    if isinstance(v, float):
        return dec(v, 6)
    return v


def _hz(x: Any) -> str | None:
    if x is None:
        return None
    return dec(x, 6) if not isinstance(x, str) else x


def make_pricer(cg_factory: Callable[[], Any]) -> Callable[..., Priced]:
    """Return price(mint, buyer, cover_usdc, now=) backed by the fitted model (no stub fallback)."""
    from ..model.pricing import get_model, quote as model_quote

    def price(mint: str, buyer: str, cover_usdc: int, *, now: int | None = None) -> Priced:
        now = int(time.time()) if now is None else now
        try:
            model = get_model()              # fitted artifact (data/model.json) must exist
        except Exception as e:  # noqa: BLE001
            log.warning("fitted model not loadable (%s): refusing quotes", type(e).__name__)
            return Priced(ok=False, mint=mint, buyer=buyer, cover_usdc=int(cover_usdc), refusal_code=5002,
                          refusal_text="The pricing model is not available right now.",
                          breakdown={"reason": "model_unavailable"})
        p = normalize(model_quote(mint, buyer, cover_usdc, now=now), mint, buyer, cover_usdc, now)
        if not p.ok and getattr(model, "model_version", None):
            p.model_version = str(model.model_version)   # refusals carry no version; label them with the live model
        return p

    price.is_stub = False  # type: ignore[attr-defined]
    return price
