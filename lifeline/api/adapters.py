"""Adapters to the resolver and reserve-reader streams (CONTRACTS section 7), tolerant of small
signature differences. None of these ever invents a number: if a component is missing the backend
simply does not settle / sample (and says so on /v1/health).
"""
from __future__ import annotations

import inspect
import logging
from typing import Any, Callable

log = logging.getLogger("lifeline.adapters")


def _call_flex(fn: Callable, *args: Any, **kwargs: Any) -> Any:
    """Call fn with only the kwargs it accepts."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return fn(*args, **kwargs)
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(*args, **kwargs)
    return fn(*args, **{k: v for k, v in kwargs.items() if k in params})


class Resolver:
    """collect_bundle + resolve from lifeline.resolver.engine (if present)."""

    def __init__(self, collect: Callable | None = None, resolve: Callable | None = None):
        if collect is None or resolve is None:
            try:
                from ..resolver import engine  # type: ignore[attr-defined]
                collect = collect or engine.collect_bundle
                resolve = resolve or engine.resolve
            except Exception as e:  # noqa: BLE001
                log.warning("resolver engine unavailable (%s): settlement loop idle", type(e).__name__)
        self._collect = collect
        self._resolve = resolve

    @property
    def available(self) -> bool:
        return self._collect is not None and self._resolve is not None

    def decide(self, policy_dict: dict, cg: Any, rpc: Any, *, attempt: int, as_of: int,
               reserve_samples: list[dict]) -> Any:
        from ..resolver.types import PolicyView, ReserveSample
        view = PolicyView.from_dict(policy_dict)
        samples = [ReserveSample.from_dict(s) for s in reserve_samples]
        bundle = _call_flex(self._collect, view, cg, rpc, attempt=attempt, as_of=as_of, now=as_of,
                            reserve_samples=samples)
        if hasattr(bundle, "attempt"):
            bundle.attempt = attempt
        if samples and hasattr(bundle, "reserve_samples") and not bundle.reserve_samples:
            bundle.reserve_samples = samples
            bundle.reserve_source = "sampler"
        return self._resolve(bundle)


class ReserveReader:
    """Reads quote-side pool reserves via lifeline.rpc.reserves.read_reserves (if present).

    `read(pools, rpc, now)` takes [{"pool", "mint"}, ...] and returns
    [{"pool", "ts", "token_mint", "quote_mint", "quote_raw", "token_raw"}, ...] for verified pools only.
    """

    def __init__(self, fn: Callable | None = None):
        if fn is None:
            try:
                from ..rpc.reserves import read_reserves as fn  # type: ignore[no-redef]
            except Exception as e:  # noqa: BLE001
                log.warning("reserve reader unavailable (%s): reserve sampler idle", type(e).__name__)
        self._fn = fn

    @property
    def available(self) -> bool:
        return self._fn is not None

    def read(self, pools: list[dict], rpc: Any, now: int) -> list[dict]:
        by_mint: dict[str, list[str]] = {}
        for p in pools:
            by_mint.setdefault(p["mint"], []).append(p["pool"])
        rows = []
        for mint, addrs in by_mint.items():
            res = self._fn(rpc, addrs, mint)
            for addr, r in (res or {}).items():
                if isinstance(r, dict):
                    rows.append({"pool": addr, "ts": int(r.get("ts", now)), "token_mint": mint,
                                 "quote_mint": r.get("quote_mint"), "quote_raw": int(r["quote_raw"]),
                                 "token_raw": r.get("token_raw")})
                    continue
                if not getattr(r, "ok", False):
                    continue
                qm, qa = r.other_side(mint)
                if qa is None:
                    continue
                rows.append({"pool": addr, "ts": now, "token_mint": mint, "quote_mint": qm, "quote_raw": int(qa),
                             "token_raw": r.side_amount(mint)})
        return rows
