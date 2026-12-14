"""REPLAY policies: real onchain policies (flag bit0 REPLAY) that replay a historical 24h window of a real token.

Why: a live policy needs a token to die in the next 24h to show a PAYOUT. A REPLAY policy runs the whole onchain
path today (signed quote -> buy_policy -> settler verdict -> settle_policy -> claim) on a past window, so the
PAYOUT and REFUSE paths can be demonstrated and independently checked with `lifeline verify`.

Honesty rules:
- The quote carries flag REPLAY onchain, the TermsDoc says `replay: true` and pins `replay_window`, the book
  page labels it REPLAY, and replays are excluded from the live forward-book statistics.
- The resolver is the same code; only the window comes from the TermsDoc (PolicyView.resolver_view) and the
  decision time is the replay's own deterministic `as_of` (window end + lookahead + finality), so anyone can
  re-run it.
- Issued only through the admin endpoint (token-gated): outcomes of past windows are known, so this is a demo
  of the machinery, never an offer to the public.
- Premium: the fitted model's age x activity cell at the replay time (no live signals: there is no history
  for them), labelled as such.
"""
from __future__ import annotations

import json
import secrets
import uuid
from typing import Any

from ..codec.canonical import dec, terms_commit
from ..codec.messages import FLAG_REPLAY, QUOTE_TTL_S, WINDOW_SECS, QuoteFields, sign_quote, uuid7
from ..codec.pda import policy_pda
from ..resolver import rules as R
from ..resolver.collect import fetch_hourly, parse_ts
from ..resolver.replay import default_as_of, replay_policy

TIER_CORE = 0


def is_replay(q: dict | None) -> bool:
    return bool(q and (int(q.get("flags") or 0) & FLAG_REPLAY))


def replay_window(q: dict) -> tuple[int, int] | None:
    try:
        rw = json.loads(q.get("terms_json") or "{}").get("replay_window")
    except ValueError:
        return None
    return (int(rw["start_ts"]), int(rw["end_ts"])) if rw else None


def replay_as_of(q: dict, now: int) -> int:
    """Deterministic decision time of a replay: its window end + lookahead + finality (never in the future)."""
    rw = replay_window(q)
    if rw is None:
        raise ValueError("not a replay quote")
    return default_as_of(rw[0], now)


def _age_days(cg: Any, mint: str, at_ts: int) -> float | None:
    resp = cg.get(f"/onchain/networks/solana/tokens/{mint}/pools", {"page": 1})
    created = [parse_ts(a["pool_created_at"]) for a in
               (((r or {}).get("attributes") or {}) for r in (resp or {}).get("data") or []) if a.get("pool_created_at")]
    created = [c for c in created if c <= at_ts]
    return (at_ts - min(created)) / 86_400 if created else None


def price_replay(cg: Any, mint: str, at_ts: int, cover: int, pools: list[str] | None = None,
                 sides: dict[str, str] | None = None) -> dict:
    """Model premium at the replay time: age x 24h-activity cell of the fitted model, no signals."""
    from ..model import premium as P
    from ..model.pricing import get_model, model_cell
    model = get_model()
    age = _age_days(cg, mint, at_ts)
    if age is None:
        raise ValueError("token age at the replay time is unknown")
    ref_b = at_ts // R.HOUR * R.HOUR
    act = 0.0
    for pool in pools or []:
        for c in fetch_hourly(cg, pool, (sides or {}).get(pool, "base"), ref_b - R.PRE_REF_S, ref_b + R.WINDOW_S + R.LOOKAHEAD_S):
            if ref_b - R.PRE_REF_S <= c.open_ts < ref_b:
                act += float(c.v)
    cell = model_cell(model, age, act)
    prem = P.compute(cover, cell.mean, cell.upper)
    return {"model_version": model.model_version, "cell": cell.label, "hazard_mean": cell.mean,
            "hazard_upper": cell.upper, "age_days": round(age, 3), "activity_usd_24h": round(act, 2),
            "premium_raw": prem.premium_raw, "fee_raw": prem.fee_raw, "gross_rate": prem.gross_rate,
            "model_refusal": prem.refuse_code}


def create_replay_quote(svc: Any, mint: str, at_ts: int, buyer: str, cover_usdc: int, *, now: int,
                        pools: list[tuple[str, str]] | None = None, creators: tuple[str, ...] = (),
                        label: str | None = None) -> dict:
    cg = svc.cg()
    pv = replay_policy(cg, mint, at_ts, pools=pools, creators=creators)
    sides = {tp.pool: tp.token_side for tp in pv.terms.pools}
    pr = price_replay(cg, mint, at_ts, int(cover_usdc), [tp.pool for tp in pv.terms.pools], sides)
    qid = uuid7(now * 1000).bytes
    vault = svc.chain.vault_of(TIER_CORE)
    terms = dict(pv.terms.to_dict())
    terms.update({
        "buyer": buyer, "quote_id": qid.hex(), "cover_usdc": int(cover_usdc), "premium_usdc": pr["premium_raw"],
        "replay": True, "quote_flags": FLAG_REPLAY,
        "replay_window": {"start_ts": pv.start_ts, "end_ts": pv.end_ts},
        "replay_label": label or "REPLAY: historical window, demonstration of the onchain path",
        "model_version": pr["model_version"],
        "hazard": {"cell": pr["cell"], "mean_ppm": int(round(pr["hazard_mean"] * 1e6)),
                   "upper_ppm": int(round(pr["hazard_upper"] * 1e6)), "signals": "none (replay)"},
        "salt": secrets.token_bytes(32).hex(),
    })
    issued, expires = now, now + QUOTE_TTL_S
    qf = QuoteFields(quote_id=qid, buyer=buyer, token_mint=mint, vault=vault, cover_usdc=int(cover_usdc),
                     premium_usdc=pr["premium_raw"], issued_at=issued, expires_at=expires,
                     terms_commit=terms_commit(terms), flags=FLAG_REPLAY, model_version=pr["model_version"])
    from .. import cluster
    signed = sign_quote(qf, svc.pricing, svc.pid, cluster.genesis())
    quote_id = str(uuid.UUID(bytes=qid))
    breakdown = {"replay": True, "replay_window": terms["replay_window"], **{k: pr[k] for k in (
        "cell", "age_days", "activity_usd_24h", "gross_rate", "model_refusal")},
        "explanation": "REPLAY premium: fitted model cell at the replay time, no live signals."}
    row = {"quote_id": quote_id, "created_at": now, "mint": mint, "buyer": buyer, "tier": "core", "symbol": None,
           "cover_usdc": int(cover_usdc), "premium_usdc": pr["premium_raw"], "hazard": dec(pr["hazard_mean"], 6),
           "hazard_upper": dec(pr["hazard_upper"], 6), "model_version": pr["model_version"], "flags": FLAG_REPLAY,
           "house": 0, "stub": 0, "status": "quoted", "issued_at": issued, "expires_at": expires,
           "terms_json": json.dumps(terms), "terms_commit": qf.terms_commit.hex(), "message_hex": signed.message.hex(),
           "signature_hex": signed.signature.hex(), "breakdown_json": json.dumps(breakdown, default=str)}
    svc.db.insert("quotes", row)
    svc._add_record(f"q:{quote_id}", 1, now, svc._quote_record(row))
    tx_b64, tx_error = None, None
    try:
        tx_b64 = svc.chain.buy_tx(qf, signed)
    except Exception as e:  # noqa: BLE001
        tx_error = str(e)[:300]
    return {"ok": True, "quote_id": quote_id, "replay": True, "house": False, "stub": False,
            "quote": {"mint": mint, "buyer": buyer, "tier": "core", "vault": str(vault),
                      "cover_usdc": int(cover_usdc), "premium_usdc": pr["premium_raw"], "window_secs": WINDOW_SECS,
                      "issued_at": issued, "expires_at": expires, "hazard": row["hazard"],
                      "model_version": pr["model_version"], "flags": FLAG_REPLAY, "terms_commit": qf.terms_commit.hex(),
                      "replay_window": terms["replay_window"]},
            "breakdown": breakdown,
            "signed": {"message_hex": signed.message.hex(), "signature_hex": signed.signature.hex(),
                       "pricing_pubkey": svc.pricing.pubkey_b58, "program_id": str(svc.pid)},
            "transaction": tx_b64, "transaction_error": tx_error,
            "policy_pda": str(policy_pda(qid, svc.pid)[0])}
