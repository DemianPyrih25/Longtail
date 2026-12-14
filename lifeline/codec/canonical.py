"""Canonical JSON (RFC 8785 style subset) and the commit hashes built on it.

Rules (docs/CONTRACTS.md section 3):
- UTF-8, object keys sorted (by UTF-16 code units, as RFC 8785), no insignificant whitespace.
- Integers as JSON integers. Floats are REJECTED: decimals must be passed as strings with a fixed
  precision (use `dec()`; prices use 12 significant digits).
- Strings are NFC-normalized. bytes are rejected (encode them as hex strings first).
"""
from __future__ import annotations

import hashlib
import json
import unicodedata
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

PRICE_SIG_DIGITS = 12


def _norm(obj: Any) -> Any:
    if obj is None or isinstance(obj, bool):
        return obj
    if isinstance(obj, int):
        return obj
    if isinstance(obj, float):
        raise TypeError("floats are not allowed in canonical JSON; use dec() to make a fixed-precision string")
    if isinstance(obj, str):
        return unicodedata.normalize("NFC", obj)
    if isinstance(obj, Decimal):
        raise TypeError("Decimal is not allowed in canonical JSON; use dec()")
    if isinstance(obj, (bytes, bytearray)):
        raise TypeError("bytes are not allowed in canonical JSON; hex-encode them")
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if not isinstance(k, str):
                raise TypeError("object keys must be strings")
            out[unicodedata.normalize("NFC", k)] = _norm(v)
        return out
    if isinstance(obj, (list, tuple)):
        return [_norm(v) for v in obj]
    raise TypeError(f"unsupported type in canonical JSON: {type(obj).__name__}")


def _utf16_key(s: str) -> list[int]:
    b = s.encode("utf-16-be")
    return [int.from_bytes(b[i:i + 2], "big") for i in range(0, len(b), 2)]


def _dump(obj: Any) -> str:
    if isinstance(obj, dict):
        items = sorted(obj.items(), key=lambda kv: _utf16_key(kv[0]))
        return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + _dump(v) for k, v in items) + "}"
    if isinstance(obj, list):
        return "[" + ",".join(_dump(v) for v in obj) + "]"
    return json.dumps(obj, ensure_ascii=False)


def canonical_json(obj: Any) -> bytes:
    """Canonical UTF-8 bytes of `obj`."""
    return _dump(_norm(obj)).encode("utf-8")


def dec(x: float | int | str | Decimal, sig: int = PRICE_SIG_DIGITS) -> str:
    """Fixed-precision decimal string with `sig` significant digits (no exponent notation).

    >>> dec(0.000123456789012345)
    '0.000123456789012'
    """
    d = Decimal(str(x)) if not isinstance(x, Decimal) else x
    if d.is_nan() or d.is_infinite():
        raise ValueError("non-finite decimal")
    if d == 0:
        return "0"
    exp = d.adjusted() - sig + 1                     # exponent of the last kept digit
    q = d.quantize(Decimal(1).scaleb(exp), rounding=ROUND_HALF_EVEN)
    if exp > 0:
        q = q.quantize(Decimal(1))                   # integer form, no exponent notation
    s = format(q, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s


def fixed(x: float | int | str | Decimal, places: int) -> str:
    """Decimal string with exactly `places` fractional digits (round half even)."""
    d = Decimal(str(x)) if not isinstance(x, Decimal) else x
    return format(d.quantize(Decimal(1).scaleb(-places)), "f")


def sha256(b: bytes) -> bytes:
    return hashlib.sha256(b).digest()


def domain_commit(domain: str, doc: Any) -> bytes:
    """SHA-256(domain ‖ 0x00 ‖ canonical JSON(doc)) — used for terms and evidence commits."""
    return sha256(domain.encode("ascii") + b"\x00" + canonical_json(doc))


def terms_commit(terms_doc: dict) -> bytes:
    return domain_commit("LIFELINE_TERMS_V1", terms_doc)


def evidence_commit(public_evidence: dict) -> bytes:
    return domain_commit("LIFELINE_EVIDENCE_V1", public_evidence)
