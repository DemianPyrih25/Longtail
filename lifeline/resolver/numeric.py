"""Numeric policy of the resolver: Decimal everywhere, integer ppm for every comparison.

- Inputs are parsed with `D()` from strings (or from a float's shortest repr), never from binary floats.
- One fixed Decimal context (prec 50, ROUND_HALF_EVEN) is applied in every public entry point.
- Ratios are `floor(num * 1e6 / den)` as Python ints; thresholds are compared as ints.
- Prices in evidence are strings with 12 significant digits (docs/CONTRACTS.md section 3).
"""
from __future__ import annotations

import math
from contextlib import contextmanager
from decimal import (ROUND_FLOOR, ROUND_HALF_EVEN, Context, Decimal, DivisionByZero, InvalidOperation, Overflow,
                     localcontext)
from typing import Any, Iterator

from ..codec.canonical import dec as _dec

RESOLVER_CTX = Context(prec=50, rounding=ROUND_HALF_EVEN, Emin=-999999, Emax=999999,
                       traps=[InvalidOperation, DivisionByZero, Overflow])
PRICE_Q = Decimal("1e-30")


@contextmanager
def ctx() -> Iterator[None]:
    with localcontext(RESOLVER_CTX):
        yield


def D(x: Any) -> Decimal:
    """Strict Decimal parse. Floats go through repr (shortest round-trip), so the result is deterministic."""
    if isinstance(x, Decimal):
        return x
    if isinstance(x, bool):
        raise TypeError("bool is not a number")
    if isinstance(x, int):
        return Decimal(x)
    if isinstance(x, float):
        if not math.isfinite(x):
            raise ValueError("non-finite number")
        return Decimal(repr(x))
    if isinstance(x, str):
        d = Decimal(x.strip())
        if not d.is_finite():
            raise ValueError("non-finite number")
        return d
    raise TypeError(f"cannot parse {type(x).__name__} as a number")


def D_or_none(x: Any) -> Decimal | None:
    try:
        return D(x) if x is not None else None
    except (TypeError, ValueError, ArithmeticError):
        return None


def qprice(x: Decimal) -> Decimal:
    """Quantize a price to 30 fractional digits (long-tail prices go down to ~1e-12 USD)."""
    with ctx():
        return x.quantize(PRICE_Q, rounding=ROUND_HALF_EVEN)


def ppm(num: Decimal | int, den: Decimal | int) -> int | None:
    """floor(num * 1e6 / den) as int; None when the denominator is zero (the check is N/A)."""
    num, den = D(num), D(den)
    if den == 0:
        return None
    with ctx():
        return int((num * 1_000_000 / den).to_integral_value(rounding=ROUND_FLOOR))


def pstr(x: Decimal | None) -> str | None:
    """Price as a 12-significant-digit string (canonical JSON form)."""
    if x is None:
        return None
    return _dec(x)


def qstr(x: Decimal) -> str:
    """Token / USD quantity as a plain decimal string (normalized, no exponent)."""
    if x == 0:
        return "0"
    with ctx():
        return format(x.normalize(), "f")
