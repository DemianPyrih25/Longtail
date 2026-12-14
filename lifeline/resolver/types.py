"""Resolver data types: TermsDoc, PolicyView, EvidenceBundle (inputs) and Verdict (output).

Every input type round-trips through plain JSON (`to_dict` / `from_dict`) with Decimals as strings, so a
bundle can be stored, replayed and diffed byte-for-byte.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from .. import codes as C
from . import rules as R
from .numeric import D


# ============================================================================== terms
@dataclass(frozen=True)
class TermsPool:
    pool: str
    weight_ppm: int
    token_side: str = "base"                 # side of the covered mint in the pool ("base" | "quote")
    is_main: bool = False
    dex: str | None = None
    quote_mint: str | None = None
    quote_vault: str | None = None
    quote_reserve_raw_at_quote: int | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "TermsPool":
        rr = d.get("quote_reserve_raw_at_quote", d.get("quote_reserve_raw"))
        return cls(pool=str(d.get("pool") or d.get("address")), weight_ppm=int(d.get("weight_ppm", 0)),
                   token_side=str(d.get("token_side") or d.get("side") or "base"),
                   is_main=bool(d.get("is_main", False)), dex=d.get("dex"), quote_mint=d.get("quote_mint"),
                   quote_vault=d.get("quote_vault"), quote_reserve_raw_at_quote=int(rr) if rr not in (None, "") else None)

    def to_dict(self) -> dict:
        return {"pool": self.pool, "weight_ppm": self.weight_ppm, "token_side": self.token_side,
                "is_main": self.is_main, "dex": self.dex, "quote_mint": self.quote_mint,
                "quote_vault": self.quote_vault,
                "quote_reserve_raw_at_quote": None if self.quote_reserve_raw_at_quote is None
                else str(self.quote_reserve_raw_at_quote)}


@dataclass(frozen=True)
class TermsDoc:
    """Our own per-quote terms (committed in the quote as `terms_commit`, revealed at settlement).

    The pricer writes it; the resolver reads it. Parsing is tolerant of extra fields and a few aliases
    (`ref_price` | `ref_price_usd` | `ref_e30`, `creator` | `eligibility.creator`), and keeps the raw document
    so `terms_commit` can be re-checked over the exact revealed object.
    """
    mint: str
    buyer: str
    ref_boundary: int
    ref_price: Decimal
    pools: tuple[TermsPool, ...]
    quote_id: str | None = None
    issued_at: int | None = None
    creators: tuple[str, ...] = ()
    price_ratio_ppm: int = R.PRICE_TRIGGER_RATIO_PPM
    liq_drain_ppm: int = R.LIQ_TRIGGER_DRAIN_PPM
    window_secs: int = R.WINDOW_S
    rule_version: str = R.RULE_VERSION
    model_version: str | None = None
    replay: bool = False
    weights_source: str = "reserves_at_purchase"     # or "replay_volume_24h"
    price_at_quote: Decimal | None = None             # live LW pool price when the quote was issued (if pinned)
    raw: dict | None = field(default=None, compare=False, hash=False)

    @classmethod
    def from_dict(cls, d: dict) -> "TermsDoc":
        ref = d.get("ref_price", d.get("ref_price_usd", d.get("ref_e30")))
        if ref is None:
            raise ValueError("TermsDoc has no reference price (ref_price / ref_e30)")
        creators: list[str] = []
        for c in (d.get("creator"), (d.get("eligibility") or {}).get("creator")):
            if c and c not in creators:
                creators.append(str(c))
        for c in list(d.get("creators") or []) + list((d.get("eligibility") or {}).get("creator_cluster") or []):
            if c and c not in creators:
                creators.append(str(c))
        trig = d.get("triggers") or {}
        flags = int(d.get("quote_flags", d.get("flags", 0)) or 0)
        paq = d.get("price_at_quote", d.get("price_at_quote_usd"))
        ib = d.get("ref_boundary")
        if ib is None and d.get("issued_at") is not None:
            ib = int(d["issued_at"]) // R.HOUR * R.HOUR
        if ib is None:
            raise ValueError("TermsDoc has no ref_boundary")
        return cls(mint=str(d.get("mint") or d.get("token_mint")), buyer=str(d.get("buyer")),
                   ref_boundary=int(ib), ref_price=D(str(ref)),
                   pools=tuple(TermsPool.from_dict(p) for p in (d.get("pools") or d.get("pool_set") or [])),
                   quote_id=d.get("quote_id"), issued_at=int(d["issued_at"]) if d.get("issued_at") is not None else None,
                   creators=tuple(creators),
                   price_ratio_ppm=int(trig.get("price_ratio_ppm", R.PRICE_TRIGGER_RATIO_PPM)),
                   liq_drain_ppm=int(trig.get("liq_drain_ppm", R.LIQ_TRIGGER_DRAIN_PPM)),
                   window_secs=int(d.get("window_secs", d.get("term_secs", R.WINDOW_S))),
                   rule_version=str(d.get("rule_version", R.RULE_VERSION)),
                   model_version=None if d.get("model_version") is None else str(d.get("model_version")),
                   replay=bool(d.get("replay", False)) or bool(flags & 1),
                   weights_source=str(d.get("weights_source", "reserves_at_purchase")),
                   price_at_quote=None if paq in (None, "") else D(str(paq)), raw=d)

    def to_dict(self) -> dict:
        if self.raw is not None:
            return self.raw
        out = {"schema": "lifeline.terms/1", "mint": self.mint, "buyer": self.buyer, "quote_id": self.quote_id,
                "issued_at": self.issued_at, "ref_boundary": self.ref_boundary, "ref_price": str(self.ref_price),
                "pools": [p.to_dict() for p in self.pools], "creators": list(self.creators),
                "triggers": {"price_ratio_ppm": self.price_ratio_ppm, "liq_drain_ppm": self.liq_drain_ppm},
                "window_secs": self.window_secs, "rule_version": self.rule_version,
                "model_version": self.model_version, "replay": self.replay, "weights_source": self.weights_source}
        if self.price_at_quote is not None:
            out["price_at_quote"] = str(self.price_at_quote)
        return out


@dataclass(frozen=True)
class PolicyView:
    """What the resolver needs to know about a policy (from the Policy account or the backend API)."""
    policy: str                       # Policy PDA (base58) or a backend id for replays
    buyer: str
    mint: str
    start_ts: int
    end_ts: int
    terms: TermsDoc
    quote_id: str | None = None
    cover: int = 0
    flags: int = 0
    terms_commit: str | None = None   # hex, from the Policy account
    status: int | None = None
    verdict_code: int | None = None
    rule_version: str | None = None
    evidence_commit: str | None = None
    decided_at: int | None = None

    @property
    def replay(self) -> bool:
        return bool(self.flags & 1) or self.terms.replay

    def resolver_view(self) -> "PolicyView":
        """The window the resolver judges. An onchain REPLAY policy (flag bit0) is bought now, but its TermsDoc
        pins the historical 24h window it replays (`replay_window`); every other policy is judged on its own
        start_ts..end_ts."""
        rw = (self.terms.raw or {}).get("replay_window") if self.replay else None
        if not rw:
            return self
        from dataclasses import replace as _replace
        return _replace(self, start_ts=int(rw["start_ts"]), end_ts=int(rw["end_ts"]))

    @classmethod
    def from_dict(cls, d: dict) -> "PolicyView":
        return cls(policy=d["policy"], buyer=d["buyer"], mint=d["mint"], start_ts=int(d["start_ts"]),
                   end_ts=int(d["end_ts"]), terms=TermsDoc.from_dict(d["terms"]), quote_id=d.get("quote_id"),
                   cover=int(d.get("cover", 0)), flags=int(d.get("flags", 0)), terms_commit=d.get("terms_commit"),
                   status=d.get("status"), verdict_code=d.get("verdict_code"), rule_version=d.get("rule_version"),
                   evidence_commit=d.get("evidence_commit"), decided_at=d.get("decided_at"))

    def to_dict(self) -> dict:
        return {"policy": self.policy, "buyer": self.buyer, "mint": self.mint, "start_ts": self.start_ts,
                "end_ts": self.end_ts, "terms": self.terms.to_dict(), "quote_id": self.quote_id, "cover": self.cover,
                "flags": self.flags, "terms_commit": self.terms_commit, "status": self.status,
                "verdict_code": self.verdict_code, "rule_version": self.rule_version,
                "evidence_commit": self.evidence_commit, "decided_at": self.decided_at}


# ============================================================================== market + chain inputs
@dataclass(frozen=True)
class Candle:
    open_ts: int
    o: Decimal
    h: Decimal
    l: Decimal  # noqa: E741
    c: Decimal
    v: Decimal

    @classmethod
    def from_row(cls, r: list | tuple) -> "Candle | None":
        """From a CoinGecko ohlcv_list row [ts, o, h, l, c, v]; None if malformed (a null close is not a crash)."""
        if not isinstance(r, (list, tuple)) or len(r) < 6 or r[0] is None or r[4] is None:
            return None
        try:
            ts = int(D(r[0]))
            c = D(r[4])
        except (TypeError, ValueError, ArithmeticError):
            return None
        if c < 0:
            return None

        def f(x: Any) -> Decimal:
            try:
                return D(x) if x is not None else c
            except (TypeError, ValueError, ArithmeticError):
                return c
        v = f(r[5]) if r[5] is not None else Decimal(0)
        return cls(ts, f(r[1]), f(r[2]), f(r[3]), c, v if v >= 0 else Decimal(0))

    def to_list(self) -> list:
        return [self.open_ts, str(self.o), str(self.h), str(self.l), str(self.c), str(self.v)]

    @classmethod
    def from_list(cls, r: list) -> "Candle":
        return cls(int(r[0]), D(r[1]), D(r[2]), D(r[3]), D(r[4]), D(r[5]))


@dataclass(frozen=True)
class Trade:
    id: str
    tx_hash: str
    block_ts: int
    pool: str
    wallet: str                      # tx_from_address
    side: str                        # "sell" | "buy", relative to the covered mint (by token address, not `kind`)
    token_qty: Decimal               # covered-token quantity
    price_usd: Decimal               # USD price of the covered token in this trade
    volume_usd: Decimal
    is_anomalous: bool
    block_number: int = 0

    def sort_key(self) -> tuple:
        return (self.block_ts, self.block_number, self.tx_hash, self.id)

    def to_dict(self) -> dict:
        return {"id": self.id, "tx_hash": self.tx_hash, "block_ts": self.block_ts, "pool": self.pool,
                "wallet": self.wallet, "side": self.side, "token_qty": str(self.token_qty),
                "price_usd": str(self.price_usd), "volume_usd": str(self.volume_usd),
                "is_anomalous": self.is_anomalous, "block_number": self.block_number}

    @classmethod
    def from_dict(cls, d: dict) -> "Trade":
        return cls(id=d["id"], tx_hash=d["tx_hash"], block_ts=int(d["block_ts"]), pool=d["pool"], wallet=d["wallet"],
                   side=d["side"], token_qty=D(d["token_qty"]), price_usd=D(d["price_usd"]),
                   volume_usd=D(d["volume_usd"]), is_anomalous=bool(d["is_anomalous"]),
                   block_number=int(d.get("block_number", 0)))


@dataclass(frozen=True)
class TradeWindow:
    pool: str
    from_ts: int
    to_ts: int
    complete: bool
    pages: int = 0
    error: str | None = None

    def to_dict(self) -> dict:
        return {"pool": self.pool, "from_ts": self.from_ts, "to_ts": self.to_ts, "complete": self.complete,
                "pages": self.pages, "error": self.error}

    @classmethod
    def from_dict(cls, d: dict) -> "TradeWindow":
        return cls(d["pool"], int(d["from_ts"]), int(d["to_ts"]), bool(d["complete"]), int(d.get("pages", 0)),
                   d.get("error"))


@dataclass(frozen=True)
class ReserveSample:
    pool: str
    ts: int                          # block time (or sampler wall time) in unix seconds
    quote_reserve_raw: int           # gross quote-side reserve, raw units (lamports / USDC raw)
    slot: int = 0

    def to_dict(self) -> dict:
        return {"pool": self.pool, "ts": self.ts, "quote_reserve_raw": str(self.quote_reserve_raw), "slot": self.slot}

    @classmethod
    def from_dict(cls, d: dict) -> "ReserveSample":
        return cls(d["pool"], int(d["ts"]), int(d["quote_reserve_raw"]), int(d.get("slot", 0)))


@dataclass(frozen=True)
class TransferEdge:
    src: str
    dst: str
    asset: str                       # "SOL" or an SPL mint
    amount_raw: int
    block_ts: int
    tx_sig: str
    slot: int = 0

    def to_dict(self) -> dict:
        return {"src": self.src, "dst": self.dst, "asset": self.asset, "amount_raw": str(self.amount_raw),
                "block_ts": self.block_ts, "tx_sig": self.tx_sig, "slot": self.slot}

    @classmethod
    def from_dict(cls, d: dict) -> "TransferEdge":
        return cls(d["src"], d["dst"], d["asset"], int(d["amount_raw"]), int(d["block_ts"]), d["tx_sig"],
                   int(d.get("slot", 0)))


@dataclass(frozen=True)
class WalletScan:
    wallet: str
    before_sig: str | None
    txs_scanned: int
    complete: bool
    error: str | None = None

    def to_dict(self) -> dict:
        return {"wallet": self.wallet, "before_sig": self.before_sig, "txs_scanned": self.txs_scanned,
                "complete": self.complete, "error": self.error}

    @classmethod
    def from_dict(cls, d: dict) -> "WalletScan":
        return cls(d["wallet"], d.get("before_sig"), int(d["txs_scanned"]), bool(d["complete"]), d.get("error"))


@dataclass(frozen=True)
class SourceStatus:
    family: str                      # "ohlcv_hour" | "trades" | "reserves" | "rpc_funding" | ...
    key: str                         # pool / wallet
    ok: bool
    error: str | None = None

    def to_dict(self) -> dict:
        return {"family": self.family, "key": self.key, "ok": self.ok, "error": self.error}

    @classmethod
    def from_dict(cls, d: dict) -> "SourceStatus":
        return cls(d["family"], d["key"], bool(d["ok"]), d.get("error"))


@dataclass
class EvidenceBundle:
    """Everything resolve() reads. Collected by collect_bundle(); pure data, no I/O."""
    policy: PolicyView
    as_of: int                                       # decision time; becomes decided_at (never the wall clock)
    attempt: int = 1                                 # settler attempt number, 1-based
    hourly: dict[str, list[Candle]] = field(default_factory=dict)
    trades: list[Trade] = field(default_factory=list)
    trade_windows: list[TradeWindow] = field(default_factory=list)
    reserve_samples: list[ReserveSample] = field(default_factory=list)
    reserve_source: str = "none"                     # "sampler" | "api" | "rpc" | "none"
    transfers: list[TransferEdge] = field(default_factory=list)
    scans: list[WalletScan] = field(default_factory=list)
    sources: list[SourceStatus] = field(default_factory=list)

    @property
    def final_attempt(self) -> bool:
        return self.attempt >= R.MAX_ATTEMPTS

    def to_dict(self) -> dict:
        return {"schema": "lifeline.bundle/1", "policy": self.policy.to_dict(), "as_of": self.as_of,
                "attempt": self.attempt,
                "hourly": {p: [c.to_list() for c in cs] for p, cs in sorted(self.hourly.items())},
                "trades": [t.to_dict() for t in self.trades],
                "trade_windows": [w.to_dict() for w in self.trade_windows],
                "reserve_samples": [s.to_dict() for s in self.reserve_samples],
                "reserve_source": self.reserve_source,
                "transfers": [e.to_dict() for e in self.transfers],
                "scans": [s.to_dict() for s in self.scans],
                "sources": [s.to_dict() for s in self.sources]}

    @classmethod
    def from_dict(cls, d: dict) -> "EvidenceBundle":
        return cls(policy=PolicyView.from_dict(d["policy"]), as_of=int(d["as_of"]), attempt=int(d.get("attempt", 1)),
                   hourly={p: [Candle.from_list(r) for r in rows] for p, rows in (d.get("hourly") or {}).items()},
                   trades=[Trade.from_dict(t) for t in d.get("trades") or []],
                   trade_windows=[TradeWindow.from_dict(w) for w in d.get("trade_windows") or []],
                   reserve_samples=[ReserveSample.from_dict(s) for s in d.get("reserve_samples") or []],
                   reserve_source=d.get("reserve_source", "none"),
                   transfers=[TransferEdge.from_dict(e) for e in d.get("transfers") or []],
                   scans=[WalletScan.from_dict(s) for s in d.get("scans") or []],
                   sources=[SourceStatus.from_dict(s) for s in d.get("sources") or []])

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_json(cls, s: str) -> "EvidenceBundle":
        return cls.from_dict(json.loads(s))


# ============================================================================== output
@dataclass
class Verdict:
    """Resolver output. Attribute names match lifeline.codec.messages.verdict_message (duck typing)."""
    verdict: C.VerdictKind
    code: int
    rule_version: str
    decided_at: int
    evidence: dict
    evidence_bytes: bytes
    evidence_commit: bytes
    trigger_kind: int = 0             # bit0 price, bit1 liquidity
    trigger_at: int | None = None
    next_attempt_at: int | None = None  # DELAY only
    provisional: tuple[str, int] | None = None

    @property
    def name(self) -> str:
        return self.verdict.name

    @property
    def code_name(self) -> str | None:
        if not self.code:
            return None
        try:
            return C.code(self.code).name
        except (KeyError, ValueError):
            return None

    @property
    def is_final(self) -> bool:
        return self.verdict != C.VerdictKind.DELAY

    def summary(self) -> dict:
        return {"verdict": self.verdict.name, "code": self.code, "code_name": self.code_name,
                "rule_version": self.rule_version, "decided_at": self.decided_at,
                "evidence_commit": self.evidence_commit.hex(), "trigger_kind": self.trigger_kind,
                "trigger_at": self.trigger_at, "next_attempt_at": self.next_attempt_at,
                "provisional": list(self.provisional) if self.provisional else None}
