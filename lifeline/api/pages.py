"""Web pages served by the ONE backend: /protect, /policy/{id}, /proof (Jinja2 + vanilla JS, no frontend build).

Everything shown comes from data the backend really has: the quote endpoint, the policy view (status, verdicts,
published evidence), and the calibration artifacts written by scripts/calibrate.py (data/calibration.json,
data/model_train.json, data/model.json). Charts are inline SVG built here from that data.

Small JSON helpers for the pages live under /web/api/ (wallet token list from mainnet RPC, balances on the
program cluster, and a relay that forwards a wallet-signed Lifeline transaction to the program cluster's RPC so
the RPC URL, which may carry an API key, never reaches the browser).

Registered from app.py with `register_pages(app, svc)`.
"""
from __future__ import annotations

import base64
import json
import math
import os
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, FastAPI, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape
from pydantic import BaseModel

from .. import codes as C
from .service import ApiFailure

HERE = Path(__file__).parent
ROOT = HERE.parent.parent
STATIC = HERE / "static"
TEMPLATES = Jinja2Templates(directory=str(HERE / "templates"))

TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
MAINNET_EXPLORER = "https://explorer.solana.com"

DISPLAY_STATUS = {"active": "ACTIVE", "payout": "PAYOUT", "no_event": "NO_EVENT", "refused": "REFUSE",
                  "claimed": "CLAIMED", "expired": "EXPIRED"}
STATUS_ORDER = ["ACTIVE", "DELAY", "PAYOUT", "NO_EVENT", "REFUSE", "CLAIMED", "EXPIRED"]

# Plain-language rule of each manipulation check (docs/RESOLVER.md §4, CONTRACTS §5). Text only, no numbers
# that the evidence does not carry: thresholds are read from each check's own metrics.
CHECK_RULES = {
    201: ("dominant_seller", "One wallet (or a linked group) sells more than half of the volume in the crash window."),
    202: ("self_dealing", "A crash seller is the policy buyer, or was funded by the buyer or the creator one hop away."),
    203: ("cross_pool", "The crash must show up in the pools that carry most of the liquidity, not one thin pool."),
    204: ("spike_and_revert", "A low that is back above the revert level within the next traded hours is not a death."),
    205: ("anomalous_only", "The trigger must still hold once trades flagged anomalous are removed."),
}


# ---------------------------------------------------------------------------------------------- formatting
def usd(raw: Any, dp: int = 2) -> str:
    if raw is None:
        return "—"
    return f"${int(raw) / 1e6:,.{dp}f}"


def short(addr: Any, n: int = 4) -> str:
    s = str(addr or "")
    return s if len(s) <= 2 * n + 1 else f"{s[:n]}…{s[-n:]}"


def ts_utc(t: Any, fmt: str = "%d %b %Y %H:%M") -> str:
    if not t:
        return "—"
    return datetime.fromtimestamp(int(t), tz=timezone.utc).strftime(fmt) + " UTC"


def hhmm(t: int) -> str:
    return datetime.fromtimestamp(int(t), tz=timezone.utc).strftime("%H:%M")


def times_x(ppm: Any) -> str:
    """Ratio in ppm of a reference -> '0.86×' (small values keep significant digits)."""
    if ppm is None:
        return "—"
    v = int(ppm) / 1e6
    if v >= 0.1:
        return f"{v:.2f}×"
    if v >= 0.001:
        return f"{v:.3f}×"
    return f"{v:.5f}×"


def pct_ppm(ppm: Any, dp: int = 1) -> str:
    return "—" if ppm is None else f"{int(ppm) / 1e4:.{dp}f}%"


def pct(x: Any, dp: int = 2) -> str:
    return "—" if x is None else f"{float(x) * 100:.{dp}f}%"


def price(s: Any) -> str:
    if s in (None, ""):
        return "—"
    try:
        v = float(s)
    except ValueError:
        return str(s)
    if v == 0:
        return "$0"
    digits = max(2, 3 - int(math.floor(math.log10(abs(v)))))
    return f"${v:,.{min(digits, 12)}f}"


def num(x: Any, dp: int = 0) -> str:
    return "—" if x is None else f"{float(x):,.{dp}f}"


def cell_text(cell: Any) -> str:
    """The model's age x volume cell in plain words: "30-90d | $1k-10k" -> "30–90 days old, trading $1k–10k a day"."""
    if not cell:
        return "—"
    parts = [p.strip() for p in str(cell).split("|")]
    age = parts[0].replace("-", "–")
    if age.endswith("d"):
        age = age[:-1] + " days old"
    if len(parts) > 1:
        return f"{age}, trading {parts[1].replace('-', '–')} a day"
    return age


for _name, _fn in {"usd": usd, "short": short, "ts_utc": ts_utc, "times_x": times_x, "pct_ppm": pct_ppm,
                   "pct": pct, "price": price, "num": num, "cell_text": cell_text}.items():
    TEMPLATES.env.filters[_name] = _fn


# ---------------------------------------------------------------------------------------------- shared context
def _explorer_suffix(s: Any) -> str:
    if getattr(s.chain, "cluster", "") == "fake":
        return "?cluster=devnet"
    from .. import cluster
    return cluster.explorer_suffix()


def _base_ctx(s: Any, active: str) -> dict:
    usdc = getattr(s.chain, "usdc_mint", None)
    return {"active": active, "cluster": getattr(s.chain, "cluster", "?"), "program_id": str(s.pid),
            "pricing_pubkey": s.pricing.pubkey_b58, "settler_pubkey": s.settler.pubkey_b58,
            "explorer_suffix": _explorer_suffix(s), "usdc_mint": str(usdc) if usdc else None,
            "now": int(time.time())}


def _cluster_link(kind: str, value: str, suffix: str) -> str:
    return f"{MAINNET_EXPLORER}/{kind}/{value}{suffix}"


def _mainnet_link(kind: str, value: str) -> str:
    """Evidence wallets and trades are MAINNET objects (the covered token trades on mainnet)."""
    return f"{MAINNET_EXPLORER}/{kind}/{value}"


# ---------------------------------------------------------------------------------------------- svg charts
def _esc(s: Any) -> str:
    return str(escape(str(s)))


def price_chart_svg(ev: dict) -> Markup | None:
    """Liquidity-weighted clean hourly close as a multiple of the reference, the trigger line and any episode."""
    s = ev.get("series") or {}
    b, r, traded = s.get("boundaries") or [], s.get("ratio_ppm") or [], s.get("traded") or []
    pts = [(int(t), int(v), bool(traded[i]) if i < len(traded) else True)
           for i, (t, v) in enumerate(zip(b, r)) if v is not None]
    if len(pts) < 2:
        return None
    terms = ev.get("terms") or {}
    trig = int(terms.get("price_ratio_ppm") or 200_000) / 1e6
    ws, we = terms.get("window_start"), terms.get("window_end")
    t0 = min(pts[0][0], int(ws) if ws else pts[0][0])
    t1 = max(pts[-1][0], int(we) if we else pts[-1][0])
    W, H, L, R, T, B = 1100, 330, 56, 22, 26, 38
    ymax = max(1.2, min(4.0, max(v for _, v, _ in pts) / 1e6 * 1.08))
    X = lambda t: L + (t - t0) / max(1, t1 - t0) * (W - L - R)  # noqa: E731
    Y = lambda v: T + (1 - min(v, ymax) / ymax) * (H - T - B)   # noqa: E731
    o: list[str] = [f'<svg class="chart" viewBox="0 0 {W} {H}" role="img" '
                    f'aria-label="Clean hourly close as a multiple of the reference, with the trigger line">',
                    '<defs><linearGradient id="pf" x1="0" y1="0" x2="0" y2="1">'
                    '<stop offset="0" stop-color="#D6A465" stop-opacity=".22"/>'
                    '<stop offset="1" stop-color="#D6A465" stop-opacity="0"/></linearGradient></defs>']
    if ws and we:
        o.append(f'<rect x="{X(int(ws)):.1f}" y="{T}" width="{X(int(we)) - X(int(ws)):.1f}" height="{H - T - B}" '
                 f'fill="#ECEAE4" opacity=".025"/>')
        o.append(f'<text x="{X(int(we)) - 6:.1f}" y="{T + 14}" class="cl" text-anchor="end">cover window</text>')
    ticks = sorted({0.0, trig, 0.5, 1.0} | ({round(ymax, 1)} if ymax >= 1.5 else set()))
    for v in ticks:
        o.append(f'<line x1="{L}" x2="{W - R}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" stroke="#ECEAE4" stroke-opacity=".06"/>')
        o.append(f'<text x="{L - 10}" y="{Y(v) + 4:.1f}" class="ax" text-anchor="end">{v:.2f}×</text>')
    o.append(f'<line x1="{L}" x2="{W - R}" y1="{Y(1.0):.1f}" y2="{Y(1.0):.1f}" stroke="#ECEAE4" '
             f'stroke-opacity=".28" stroke-dasharray="2 4"/>')
    o.append(f'<line x1="{L}" x2="{W - R}" y1="{Y(trig):.1f}" y2="{Y(trig):.1f}" stroke="#C08A82" '
             f'stroke-opacity=".7" stroke-dasharray="5 5"/>')
    ref = terms.get("ref_price") or (ev.get("reference") or {}).get("ref_price")
    o.append(f'<text x="{L + 8}" y="{Y(trig) - 7:.1f}" class="cl">trigger · {int(trig * 100)}% of reference'
             f'{" · " + _esc(price(float(ref) * trig)) if ref else ""}</text>')
    o.append(f'<text x="{W - R - 6}" y="{Y(1.0) - 7:.1f}" class="cl" text-anchor="end">reference {(_esc(price(ref))) if ref else "1.00×"}</text>')
    step = 3600 * max(1, round((t1 - t0) / 3600 / 8))
    t = (t0 // 3600) * 3600
    while t <= t1:
        if t >= t0:
            o.append(f'<text x="{X(t):.1f}" y="{H - 14}" class="ax" text-anchor="middle">{hhmm(t)}</text>')
        t += step
    path = " ".join(f"{'M' if i == 0 else 'L'}{X(t):.1f},{Y(v / 1e6):.1f}" for i, (t, v, _) in enumerate(pts))
    o.append(f'<path d="{path} L{X(pts[-1][0]):.1f},{Y(0):.1f} L{X(pts[0][0]):.1f},{Y(0):.1f} Z" fill="url(#pf)"/>')
    o.append(f'<path d="{path}" fill="none" stroke="#D6A465" stroke-width="1.8" stroke-linejoin="round"/>')
    for t, v, tr in pts:
        if tr:
            o.append(f'<circle cx="{X(t):.1f}" cy="{Y(v / 1e6):.1f}" r="2.3" fill="#D6A465"/>')
        else:
            o.append(f'<circle cx="{X(t):.1f}" cy="{Y(v / 1e6):.1f}" r="2.3" fill="#0B0F25" stroke="#D6A465" '
                     f'stroke-opacity=".6"/>')
    eps = ((ev.get("trigger") or {}).get("episodes")) or []
    for e in eps:
        at = e.get("trigger_at")
        mr = e.get("min_ratio_ppm")
        if not at or mr is None:
            continue
        cx, cy = X(int(at)), Y(int(mr) / 1e6)
        cw = e.get("cw") or []
        if len(cw) == 2:
            o.append(f'<rect x="{X(int(cw[0])):.1f}" y="{T}" width="{max(2, X(int(cw[1])) - X(int(cw[0]))):.1f}" '
                     f'height="{H - T - B}" fill="#D6A465" opacity=".06"/>')
        if len(cw) == 2:
            o.append(f'<text x="{X(int(cw[0])) + 5:.1f}" y="{T + 30}" class="ax">crash window</text>')
        o.append(f'<circle class="ep-mark" cx="{cx:.1f}" cy="{cy:.1f}" r="7" fill="#070A1C" stroke="#ECEAE4" stroke-width="1.6"/>')
        label = f'{hhmm(int(at))} close {times_x(mr)} ≤ {trig:.2f}× · {e.get("outcome", "")}'
        bw = 9 + len(label) * 6.7
        bx = min(max(L, cx + 14), W - R - bw)
        by = max(T + 4, cy - 40)
        o.append(f'<rect class="ep-mark" x="{bx:.1f}" y="{by:.1f}" width="{bw:.1f}" height="24" rx="6" fill="#0B0F25" '
                 f'stroke="#ECEAE4" stroke-opacity=".18"/>')
        o.append(f'<text x="{bx + 9:.1f}" y="{by + 16:.1f}" class="cv">{_esc(label)}</text>')
    o.append("</svg>")
    return Markup("".join(o))


def reserve_chart_svg(liq: dict, drain_trigger_ppm: int) -> Markup | None:
    pts = [(int(t), max(0.0, min(1.5, 1 - int(v) / 1e6))) for t, v in (liq.get("drain_ppm") or [])]
    if len(pts) < 2:
        return None
    W, H, L, R, T, B = 520, 170, 40, 12, 14, 26
    t0, t1 = pts[0][0], pts[-1][0]
    ymax = max(1.05, max(v for _, v in pts) * 1.05)
    X = lambda t: L + (t - t0) / max(1, t1 - t0) * (W - L - R)  # noqa: E731
    Y = lambda v: T + (1 - v / ymax) * (H - T - B)              # noqa: E731
    trig = 1 - drain_trigger_ppm / 1e6
    o = [f'<svg class="chart" viewBox="0 0 {W} {H}" role="img" aria-label="Main-pool reserve vs the 90% drain trigger">']
    for v in (0.0, trig, 0.5, 1.0):
        o.append(f'<line x1="{L}" x2="{W - R}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" stroke="#ECEAE4" stroke-opacity=".06"/>')
        o.append(f'<text x="{L - 6}" y="{Y(v) + 3:.1f}" class="ax" text-anchor="end">{int(round(v * 100))}%</text>')
    o.append(f'<line x1="{L}" x2="{W - R}" y1="{Y(trig):.1f}" y2="{Y(trig):.1f}" stroke="#C08A82" '
             f'stroke-opacity=".7" stroke-dasharray="5 5"/>')
    o.append(f'<text x="{L + 6}" y="{Y(trig) - 5:.1f}" class="cl">trigger · −{drain_trigger_ppm // 10_000}% of reserve</text>')
    path = " ".join(f"{'M' if i == 0 else 'L'}{X(t):.1f},{Y(v):.1f}" for i, (t, v) in enumerate(pts))
    o.append(f'<path d="{path}" fill="none" stroke="#ECEAE4" stroke-opacity=".8" stroke-width="1.5"/>')
    o.append(f'<text x="{L}" y="{H - 8}" class="ax">{hhmm(t0)}</text>'
             f'<text x="{W - R}" y="{H - 8}" class="ax" text-anchor="end">{hhmm(t1)}</text></svg>')
    return Markup("".join(o))


def reliability_svg(rel: list[dict]) -> Markup:
    W, H, L, R, T, B = 700, 400, 58, 20, 26, 44
    xmax = max(max(float(b["pred_max"]) for b in rel), 0.001) * 1.05
    ymax = max(max(float(b["obs_hi"]) for b in rel), xmax) * 1.05
    X = lambda v: L + v / xmax * (W - L - R)    # noqa: E731
    Y = lambda v: T + (1 - v / ymax) * (H - T - B)  # noqa: E731
    o = [f'<svg class="chart" viewBox="0 0 {W} {H}" role="img" aria-label="Reliability diagram of the test set">']
    for i in range(6):
        v = ymax * i / 5
        o.append(f'<line x1="{L}" x2="{W - R}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" stroke="#ECEAE4" stroke-opacity=".06"/>'
                 f'<text x="{L - 8}" y="{Y(v) + 3:.1f}" class="ax" text-anchor="end">{v * 100:.1f}%</text>')
        u = xmax * i / 5
        o.append(f'<text x="{X(u):.1f}" y="{H - 24}" class="ax" text-anchor="middle">{u * 100:.2f}%</text>')
    d = min(xmax, ymax)
    o.append(f'<line x1="{X(0):.1f}" y1="{Y(0):.1f}" x2="{X(d):.1f}" y2="{Y(d):.1f}" stroke="#ECEAE4" '
             f'stroke-opacity=".35" stroke-dasharray="4 5"/>')
    o.append(f'<text x="{X(d) - 4:.1f}" y="{Y(d) + 16:.1f}" class="cl" text-anchor="end">perfect calibration</text>')
    path = " ".join(f"{'M' if i == 0 else 'L'}{X(float(b['pred_mean'])):.1f},{Y(float(b['obs'])):.1f}"
                    for i, b in enumerate(rel))
    o.append(f'<path d="{path}" fill="none" stroke="#D6A465" stroke-opacity=".55" stroke-width="1.2"/>')
    for i, b in enumerate(rel, 1):
        x = X(float(b["pred_mean"]))
        o.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{Y(float(b["obs_lo"])):.1f}" y2="{Y(float(b["obs_hi"])):.1f}" '
                 f'stroke="#D6A465" stroke-opacity=".5"/>')
        for yv in (float(b["obs_lo"]), float(b["obs_hi"])):
            o.append(f'<line x1="{x - 4:.1f}" x2="{x + 4:.1f}" y1="{Y(yv):.1f}" y2="{Y(yv):.1f}" stroke="#D6A465" '
                     f'stroke-opacity=".5"/>')
        o.append(f'<circle cx="{x:.1f}" cy="{Y(float(b["obs"])):.1f}" r="5" fill="#D6A465"/>')
        o.append(f'<text x="{x:.1f}" y="{Y(float(b["obs_hi"])) - 8:.1f}" class="cv" text-anchor="middle">{i}</text>')
    last = rel[-1]
    # the top bin's numbers sit in the empty upper-left of the plot, clear of the y-axis labels and the points
    o.append(f'<text x="{L + 14}" y="{T + 16}" class="cl">bin {len(rel)}: {last["events"]} events · '
             f'{float(last["obs"]) * 100:.2f}% observed vs {float(last["pred_mean"]) * 100:.2f}% predicted</text>')
    o.append(f'<text x="{W - R}" y="{H - 6}" class="cl" text-anchor="end">mean predicted P(event) per pool-day →</text>'
             f'<text x="{L}" y="{T - 10}" class="cl">observed rate per pool-day (Wilson 95%)</text></svg>')
    return Markup("".join(o))


# ---------------------------------------------------------------------------------------------- policy page
def _metric_text(code: int, m: dict, facts: dict) -> str:
    g = m.get
    if code == 201:
        return (f"top seller {pct_ppm(g('top_wallet_share_ppm'))}, group {pct_ppm(g('share_ppm'))} of "
                f"{num(g('n_sells'))} sells · limit {pct_ppm(g('threshold_ppm'), 0)}")
    if code == 202:
        return (f"linked share {pct_ppm(g('linked_share_ppm'))} · limit {pct_ppm(g('threshold_ppm'), 0)} · "
                f"{len(facts.get('scanned_sellers') or [])} sellers scanned")
    if code == 203:
        return f"{num(g('n_pools'))} priced pool(s) · healthy weight {pct_ppm(g('healthy_weight_ppm'))}"
    if code == 204:
        return (f"best next close {times_x(g('max_next_ratio_ppm'))} vs revert level {times_x(g('threshold_ppm'))} "
                f"over {num(g('traded_hours_seen'))} traded h")
    if code == 205:
        return (f"{num(g('n_anomalous'))} of {num(g('n_trades'))} trades flagged · low without them "
                f"{times_x(g('min_ratio_without_anomalous_ppm'))}")
    return " · ".join(f"{k} {v}" for k, v in sorted(m.items()))[:160]


def _checks(ev: dict) -> list[dict]:
    out = []
    for c in sorted(ev.get("checks") or [], key=lambda c: int(c.get("numeric") or 0)):
        n = int(c.get("numeric") or 0)
        short_name, rule = CHECK_RULES.get(n, (str(c.get("code", "")).lower(), ""))
        if not c.get("applicable", True):
            result, cls = "N/A", "na"
        elif not c.get("established", True):
            result, cls = "NOT ESTABLISHED", "delay"
        elif c.get("fired"):
            result, cls = "FIRED", "bad"
        else:
            result, cls = "PASS", "good"
        facts = c.get("facts") or {}
        # Check 201 names the selling entity (facts.entity.wallets, else the check's wallets); top_sellers is
        # context only, so a top seller is marked `named` only when the verdict names it.
        named = list((facts.get("entity") or {}).get("wallets") or c.get("wallets") or []) if n == 201 else []
        out.append({"num": n, "code": c.get("code"), "short": short_name, "rule": rule, "result": result, "cls": cls,
                    "measured": _metric_text(n, c.get("metrics") or {}, facts),
                    "wallets": [(w, _mainnet_link("address", w)) for w in (c.get("wallets") or [])][:8],
                    "tx_sigs": [(t, _mainnet_link("tx", t)) for t in (c.get("tx_sigs") or [])][:6],
                    "top_sellers": [dict(x, url=_mainnet_link("address", x.get("wallet", "")),
                                         named=x.get("wallet") in named)
                                    for x in (facts.get("top_sellers") or [])[:5]] if n == 201 else [],
                    "named_wallets": [(w, _mainnet_link("address", w)) for w in named],
                    "named_share_ppm": (facts.get("entity") or {}).get("share_ppm")})
    return out


def _latest_evidence(pv: dict) -> tuple[dict | None, dict | None]:
    pol = pv.get("policy") or {}
    if pol.get("evidence"):
        final = [v for v in pv.get("verdicts") or [] if v.get("verdict") != "DELAY"]
        return pol["evidence"], (final[-1] if final else None)
    for v in reversed(pv.get("verdicts") or []):
        if v.get("evidence"):
            return v["evidence"], v
    return None, None


def policy_context(pv: dict, *, now: int, suffix: str, cluster_name: str, onchain: dict | None = None) -> dict:
    """`onchain`: the decoded Policy account when it was read (settled policies only); status 5 after a posted
    NO_EVENT / REFUSE verdict means the policy was finalized with `expire` (no funds move, CONTRACTS §4)."""
    q, pol = pv.get("quote") or {}, pv.get("policy")
    ev, ev_verdict = _latest_evidence(pv)
    verdicts = pv.get("verdicts") or []
    last = verdicts[-1] if verdicts else None
    terms_doc = (pv.get("terms") or {}).get("doc") or (pol or {}).get("terms") or {}
    replay = bool((pol or {}).get("replay") or (q.get("flags") or 0) & 1)
    ctx: dict[str, Any] = {"pv": pv, "q": q, "pol": pol, "ev": ev, "ev_verdict": ev_verdict, "replay": replay,
                           "house": bool((pol or q).get("house")), "verdicts": verdicts, "terms_doc": terms_doc}
    if not pol:
        ctx.update(status="QUOTE", headline="This is a quote, not a policy.", chips=[])
        st = q.get("status")
        ctx["sub"] = {"refused": f"The quote was refused with {q.get('refusal_code')}: {q.get('refusal_text') or ''}",
                      "lapsed": "The quote expired without a purchase onchain.",
                      "quoted": "No purchase has been confirmed for this quote yet. Quotes expire after 90 seconds."
                      }.get(st, f"Quote status: {st}.")
        return ctx
    status = DISPLAY_STATUS.get(pol.get("status"), str(pol.get("status")).upper())
    if status == "ACTIVE" and last and last.get("verdict") == "DELAY":
        status = "DELAY"
    ctx["status"] = status
    ctx["chips"] = STATUS_ORDER
    oc_status = int((onchain or {}).get("status") or 0)
    oc_ec = (onchain or {}).get("evidence_commit")
    oc_has_verdict = bool(oc_ec) and any(bytes.fromhex(oc_ec) if isinstance(oc_ec, str) else bytes(oc_ec))
    finalized = status in ("NO_EVENT", "REFUSE") and oc_status == 5
    expired_after_verdict = status == "EXPIRED" and (oc_has_verdict or finalized)
    ctx.update(finalized=finalized, expired_after_verdict=expired_after_verdict)
    # the lifecycle this policy actually went through (not every possible state): ACTIVE -> verdict -> claim / expire
    path = ["ACTIVE"]
    if status == "DELAY":
        path.append("DELAY")
    elif status == "CLAIMED":
        path += ["PAYOUT", "CLAIMED"]
    elif status != "ACTIVE":
        path.append(status)
    if finalized and path[-1] != "EXPIRED":
        path.append("EXPIRED")
    ctx["path"] = path
    fin_note = (" The policy was then finalized onchain with expire (status Expired): no funds moved and nothing "
                "was refunded; the verdict stays readable onchain.") if finalized else ""
    cover = usd(pol.get("cover_usdc"))
    code = pol.get("verdict_code")
    eps = ((ev or {}).get("trigger") or {}).get("episodes") or []
    series = (ev or {}).get("series") or {}
    ratios = [int(x) for x in (series.get("ratio_ppm") or []) if x is not None]
    ctx["low_ppm"] = min(ratios) if ratios else None
    trig_ppm = int(((ev or {}).get("terms") or {}).get("price_ratio_ppm") or
                   (terms_doc.get("triggers") or {}).get("price_ratio_ppm") or 200_000)
    drain_ppm = int(((ev or {}).get("terms") or {}).get("liq_drain_ppm") or
                    (terms_doc.get("triggers") or {}).get("liq_drain_ppm") or 900_000)
    ctx.update(trig_ppm=trig_ppm, drain_ppm=drain_ppm)
    pools = ((ev or {}).get("terms") or {}).get("pools") or terms_doc.get("pools") or []
    n_pools = len(pools)
    if status == "ACTIVE":
        head = "Covered. The window is open."
        sub = (f"Fair Settle reads the liquidity-weighted clean hourly close of the covered pool"
               f"{'s' if n_pools != 1 else ''} and the main-pool reserve. A close at or below "
               f"{trig_ppm / 1e4:.0f}% of the reference, or a reserve drop of {drain_ppm / 1e4:.0f}% or more, "
               f"pays {cover} if the five manipulation checks pass. If nothing fires by {ts_utc(pol.get('end_ts'))}, "
               f"the verdict is NO_EVENT and the premium stays with the vault.")
        if pol.get("verdict"):
            head = f"Decided {pol['verdict']}. Posting onchain."
    elif status == "DELAY":
        head = "Waiting for data. Fair Settle will retry."
        sub = (f"The last check returned DELAY {last.get('code')} ({last.get('code_text') or C.describe(last.get('code'))}) "
               f"at {ts_utc(last.get('decided_at'))}. DELAY is never posted onchain; the settler retries every 30 minutes.")
    elif status == "PAYOUT":
        head = f"It died. The {cover} is yours."
        sub = "The trigger fired and every manipulation check passed. A PAYOUT never expires: claim it with the buyer wallet."
    elif status == "CLAIMED":
        head = f"Paid. {cover} test USDC claimed."
        sub = "The trigger fired, every check passed, and the buyer claimed the cover onchain."
    elif status == "NO_EVENT":
        head = "It survived the window. No payout."
        sub = ("No hourly close reached the trigger and the reserve did not drain past it. The cover is unlocked "
               "and the premium stays with the vault." + fin_note)
    elif status == "REFUSE":
        fired = any(e.get("outcome") == "REFUSED" for e in eps)
        head = ("The price did cross the trigger. The checks refused it." if fired
                else f"Refused: {C.BY_NUM[code].name if code in C.BY_NUM else code}.")
        sub = f"{pol.get('verdict_text') or C.describe(code)} No payout; the cover is unlocked. Every piece of evidence is published below." + fin_note
    elif status == "EXPIRED" and expired_after_verdict:
        head = "Finalized after the verdict. Nothing was refunded."
        sub = ("The settler posted its verdict onchain first; expire then closed the policy out (status Expired). "
               "No funds moved: the cover was already unlocked and the premium stays with the vault.")
    elif status == "EXPIRED":
        head = "Expired. The net premium was refunded."
        sub = "The settler did not post a verdict in time, so anyone could expire the policy; the buyer got the net premium back."
    else:
        head, sub = f"Status {status}.", ""
    ctx.update(headline=head, sub=sub)
    cobj = C.BY_NUM.get(int(code)) if code else None
    ctx.update(verdict_plain=cobj.text if cobj else None, verdict_name=cobj.name if cobj else None)
    ctx["price_svg"] = price_chart_svg(ev) if ev else None
    liq = (ev or {}).get("liquidity") or {}
    ctx["liq"] = liq
    ctx["reserve_svg"] = reserve_chart_svg(liq, drain_ppm) if liq else None
    pts = liq.get("drain_ppm") or []
    ctx["reserve_now_ppm"] = (1_000_000 - int(pts[-1][1])) if pts else None
    ctx["checks"] = _checks(ev) if ev else []
    ctx["notes"] = ((ev or {}).get("decision") or {}).get("note_text") or []
    ctx["episodes"] = eps
    ctx["ref_price"] = ((ev or {}).get("reference") or {}).get("ref_price") or terms_doc.get("ref_price")
    rw = terms_doc.get("replay_window") or {}
    ctx["window"] = ((ev or {}).get("terms") or {}).get("window_start") or rw.get("start_ts"), \
        ((ev or {}).get("terms") or {}).get("window_end") or rw.get("end_ts")
    ident = pol.get("policy_pda") or pol.get("quote_id")
    ctx["verify_command"] = pv.get("verify_command") or f"lifeline verify {ident}"
    env = "" if cluster_name in ("devnet", "fake") else f"LIFELINE_CLUSTER={cluster_name} "
    ctx["verify_full"] = f"{env}uv run {ctx['verify_command']}"
    # The TermsDoc is revealed only at settlement, so `verify` on an unsettled policy exits 3 (not settled yet).
    ctx["verify_ready"] = status not in ("ACTIVE", "DELAY") or bool(pv.get("terms"))
    ctx["links"] = {
        "policy": _cluster_link("address", pol["policy_pda"], suffix) if pol.get("policy_pda") else None,
        "buy": _cluster_link("tx", pol["buy_tx"], suffix) if pol.get("buy_tx") else None,
        "settle": _cluster_link("tx", pol["settle_tx"], suffix) if pol.get("settle_tx") else None,
        "vault": _cluster_link("address", pol["vault"], suffix) if pol.get("vault") else None,
        "mint": _mainnet_link("address", pol["mint"]),
        "buyer": _cluster_link("address", pol["buyer"], suffix),
    }
    ctx["countdown_to"] = pol.get("end_ts") if status in ("ACTIVE", "DELAY") and not replay else None
    ctx["claimable"] = status == "PAYOUT" and not ctx["house"] and bool(pol.get("policy_pda"))
    ctx["next_text"] = _next_text(status, pol, ctx, cover)
    return ctx


def _next_text(status: str, pol: dict, ctx: dict, cover: str) -> str:
    """One plain sentence for the policy page: what happens next and what (if anything) the holder should do."""
    if status == "ACTIVE":
        if pol.get("verdict"):
            return "The settler has decided and is posting the signed verdict onchain. This page reloads when it lands."
        return (f"Nothing to do. Fair Settle checks the policy every 30 minutes until {ts_utc(pol.get('end_ts'))} UTC. "
                f"If a trigger fires and the checks pass, {cover} becomes claimable here.")
    if status == "DELAY":
        return "Nothing to do. DELAY is never posted onchain; the settler retries every 30 minutes and this page reloads on a verdict."
    if status == "PAYOUT":
        if ctx["house"]:
            return "A HOUSE shadow policy is settled offchain only: there is nothing to claim."
        return f"Claim {cover} with the buyer wallet {short(pol.get('buyer'))}. One signature; a PAYOUT never expires."
    if status == "CLAIMED":
        return "Nothing left to do. The cover was paid onchain; anyone can re-run the verdict with the command below."
    if status in ("NO_EVENT", "REFUSE") or ctx.get("expired_after_verdict"):
        return "Nothing to claim. The verdict is final; anyone can re-run it with the command below and get the same answer."
    if status == "EXPIRED":
        return "Nothing to claim. The net premium went back to the buyer wallet when the policy was expired."
    return ""


# ---------------------------------------------------------------------------------------------- proof page
def poisson_interval(lam: float, lo_q: float = 0.025, hi_q: float = 0.975) -> tuple[int, int]:
    """Central 95% interval of Poisson(lam): smallest k with CDF(k) >= q (same convention as scripts/calibrate.py)."""
    cdf, k, p = 0.0, 0, math.exp(-lam)
    lo = hi = None
    while hi is None and k < 10_000:
        cdf += p
        if lo is None and cdf >= lo_q:
            lo = k
        if cdf >= hi_q:
            hi = k
        k += 1
        p *= lam / k
    return int(lo or 0), int(hi or k)


_PROOF_CACHE: dict[str, Any] = {}


def _read_json(p: Path) -> dict | None:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _store_meta() -> dict:
    """Cohort counts written by scripts/build_cohort.py into the cohort store (read-only; optional)."""
    p = ROOT / "data" / "lifeline.db"
    if not p.exists():
        return {}
    try:
        con = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True, timeout=2)
        try:
            out = {}
            for k in ("events_summary", "data_end_ts", "live_calls_total"):
                r = con.execute("SELECT value FROM meta WHERE key=?", [k]).fetchone()
                if r:
                    out[k] = json.loads(r[0])
            return out
        finally:
            con.close()
    except sqlite3.Error:
        return {}


def proof_context(data_dir: Path | None = None) -> dict:
    d = data_dir or (ROOT / "data")
    files = [d / "calibration.json", d / "model_train.json", d / "model.json"]
    key = "|".join(f"{f}:{f.stat().st_mtime if f.exists() else 0}" for f in files)
    if _PROOF_CACHE.get("key") == key:
        return _PROOF_CACHE["ctx"]
    cal, mt, mf = (_read_json(f) for f in files)
    ctx: dict[str, Any] = {"available": bool(cal and mt), "cal": cal, "mt": mt, "mf": mf}
    if cal and mt:
        from ..model.dataset import SPLIT_TS, TEST_END_TS
        meta = _store_meta() if data_dir is None else {}
        tr_rate = mt["totals"]["events"] / mt["totals"]["pool_days"]
        te_rate = cal["events"] / cal["pool_days"]
        lo, hi = poisson_interval(cal["pred_events"])
        verdict = "under-predicted" if cal["events"] > hi else ("over-predicted" if cal["events"] < lo else "inside")
        cells = cal.get("cells") or []
        smax = max([max(c["pred_hi"], c["events"]) for c in cells] + [1]) + 1
        for c in cells:
            c["bar"] = {"lo": c["pred_lo"] / smax * 100, "hi": c["pred_hi"] / smax * 100,
                        "pred": c["pred_events"] / smax * 100, "real": c["events"] / smax * 100}
        consts = (mf or mt).get("constants") or {}
        try:
            from ..signals.live import CURVES, M_MAX, THIN_DATA_MULT, MIN_TRADES_ANOMALOUS
            curves = [{"name": k, **v} for k, v in CURVES.items()]
            sig_extra = {"M_MAX": M_MAX, "THIN_DATA_MULT": THIN_DATA_MULT, "MIN_TRADES_ANOMALOUS": MIN_TRADES_ANOMALOUS}
        except Exception:  # noqa: BLE001
            curves, sig_extra = [], {}
        ctx.update(
            split=ts_utc(SPLIT_TS, "%d %b %Y"), test_end=ts_utc(TEST_END_TS - 86400, "%d %b %Y"),
            tr_rate=tr_rate, te_rate=te_rate, rate_ratio=te_rate / tr_rate if tr_rate else None,
            pred_lo=lo, pred_hi=hi, calib_verdict=verdict, cells=cells, scale_max=smax,
            n_rel_above=sum(1 for b in cal.get("reliability") or [] if b["obs"] > b["pred_mean"]),
            n_inside=sum(1 for c in cells if c.get("inside")), n_above=sum(1 for c in cells if c["events"] > c["pred_events"]),
            reliability_svg=reliability_svg(cal["reliability"]) if cal.get("reliability") else None,
            consts=consts, curves=curves, sig_extra=sig_extra,
            summary=(meta.get("events_summary") or {}), data_end=meta.get("data_end_ts"),
            cg_calls=meta.get("live_calls_total"),
            generated=ts_utc(files[0].stat().st_mtime) if files[0].exists() else None,
            band_max=max(hi, cal["events"]) * 1.25,
        )
    _PROOF_CACHE.update(key=key, ctx=ctx)
    return ctx


def _cover_bounds() -> tuple[float, float]:
    mf = _read_json(ROOT / "data" / "model.json") or {}
    c = mf.get("constants") or {}
    return float(c.get("MIN_COVER_USDC", 25.0)), float(c.get("MAX_COVER_USDC", 1000.0))


def _recent_policies(s: Any, n: int = 25) -> list[dict]:
    rows = s.book(limit=200).get("rows") or []
    live = [r for r in rows if r.get("policy_status") and not r.get("house")]
    house = [r for r in rows if r.get("policy_status") and r.get("house")]
    return (live + house)[:n]


# ---------------------------------------------------------------------------------------------- landing "/"
# The two devnet REPLAY policies of the P0 acceptance run (docs/P0_STATUS.md, flows B and C). When they are not in
# this backend's database (another cluster, tests) the latest REPLAY policy with the same verdict is used instead,
# and a scene with no such policy says so ("—") rather than showing a sample.
LANDING_PAYOUT_PDA = "DwEWN6BokXLQBkUudDCxaZYEbkp8R23wau2TtdiX77Aw"
LANDING_REFUSE_PDA = "DAYsrjWim3UouiMf7gmpAafW9yMoQ6Ybnm1AoWBTC5jS"


def _view(s: Any, ident: str | None) -> dict | None:
    if not ident:
        return None
    try:
        return s.policy_view(ident)
    except Exception:  # noqa: BLE001
        return None


def _replay_policy(s: Any, preferred: str, verdict: str, code: int | None = None) -> dict | None:
    def fits(pv: dict | None) -> bool:
        pol = (pv or {}).get("policy") or {}
        return bool(pol.get("replay") and pol.get("verdict") == verdict and pol.get("evidence")
                    and (code is None or pol.get("verdict_code") == code))
    pv = _view(s, preferred)
    if fits(pv):
        return pv
    rows = s.db.all("""SELECT p.quote_id FROM policies p JOIN quotes q ON q.quote_id = p.quote_id
                       WHERE p.verdict = ? AND (COALESCE(q.flags, 0) & 1) = 1 ORDER BY p.decided_at DESC LIMIT 10""",
                    [verdict])
    for r in rows:
        pv = _view(s, r["quote_id"])
        if fits(pv):
            return pv
    return None


def _series_geom(ev: dict, W: int = 640, H: int = 300) -> dict | None:
    """Coordinates for the landing's animated price chart: hourly clean close as a ratio of the reference."""
    L, R, T, B = 6, 6, 16, 28
    s = ev.get("series") or {}
    pts = [(int(t), int(v)) for t, v in zip(s.get("boundaries") or [], s.get("ratio_ppm") or []) if v is not None]
    if len(pts) < 2:
        return None
    terms = ev.get("terms") or {}
    trig = int(terms.get("price_ratio_ppm") or 200_000)
    t0, t1 = pts[0][0], pts[-1][0]
    ymax = max(1_100_000, int(max(v for _, v in pts) * 1.06))
    X = lambda t: L + (t - t0) / max(1, t1 - t0) * (W - L - R)  # noqa: E731
    Y = lambda v: T + (1 - v / ymax) * (H - T - B)              # noqa: E731
    d = " ".join(f"{'M' if i == 0 else 'L'}{X(t):.1f},{Y(v):.1f}" for i, (t, v) in enumerate(pts))
    ep = (((ev.get("trigger") or {}).get("episodes")) or [None])[0] or {}
    hit = None
    if ep.get("trigger_at") and ep.get("min_ratio_ppm") is not None:
        at = int(ep["trigger_at"])
        hit = {"x": round(X(at), 1), "y": round(Y(int(ep["min_ratio_ppm"])), 1), "at": at,
               "ratio_ppm": int(ep["min_ratio_ppm"]), "frac": round((at - t0) / max(1, t1 - t0), 4),
               "outcome": ep.get("outcome"), "code": ep.get("code")}
    cw = ep.get("cw") or []
    ticks = [(round(X(t), 1), hhmm(t)) for t in range(t0, t1 + 1, 6 * 3600)]
    return {"w": W, "h": H, "d": d, "area": f"{d} L{X(t1):.1f},{Y(0):.1f} L{X(t0):.1f},{Y(0):.1f} Z",
            "trig_y": round(Y(trig), 1), "ref_y": round(Y(1_000_000), 1), "base_y": round(Y(0), 1), "trig_ppm": trig,
            "hit": hit, "cw": [round(X(int(cw[0])), 1), round(X(int(cw[1])), 1)] if len(cw) == 2 else None,
            "ticks": ticks, "n": len(pts), "low_ppm": min(v for _, v in pts), "t0": t0, "t1": t1}


def _case(pv: dict, suffix: str, chart_h: int = 300) -> dict:
    """One REPLAY policy as the landing shows it: terms, chart, checks, named wallets, links (all from the record)."""
    q, pol = pv.get("quote") or {}, pv.get("policy") or {}
    ev = pol.get("evidence") or {}
    terms = ev.get("terms") or {}
    bd = q.get("breakdown") or {}
    checks = _checks(ev)
    c201 = next((c for c in ev.get("checks") or [] if int(c.get("numeric") or 0) == 201), None) or {}
    m201, f201 = c201.get("metrics") or {}, c201.get("facts") or {}
    named = set((f201.get("entity") or {}).get("wallets") or [])
    sellers = [{"wallet": x.get("wallet"), "short": short(x.get("wallet")), "share_ppm": int(x.get("share_ppm") or 0),
                "pct": pct_ppm(x.get("share_ppm")), "named": x.get("wallet") in named,
                "url": _mainnet_link("address", x.get("wallet", ""))} for x in (f201.get("top_sellers") or [])[:5]]
    pda = pol.get("policy_pda") or pol.get("quote_id")
    cobj = C.BY_NUM.get(int(pol.get("verdict_code") or 0))
    return {
        "pda": pda, "pda_short": short(pda, 6), "mint": pol.get("mint"), "mint_short": short(pol.get("mint")),
        "mint_url": _mainnet_link("address", pol.get("mint", "")), "status": DISPLAY_STATUS.get(pol.get("status"), "—"),
        "verdict": pol.get("verdict"), "code": pol.get("verdict_code"),
        "code_name": cobj.name if cobj else None, "code_text": cobj.text if cobj else None,
        "cover_usdc": pol.get("cover_usdc"), "premium_usdc": pol.get("premium_usdc"), "hazard": q.get("hazard"),
        "cell": bd.get("cell"), "age_days": bd.get("age_days"),
        "window_start": terms.get("window_start"), "window_end": terms.get("window_end"),
        "ref_price": terms.get("ref_price") or (ev.get("reference") or {}).get("ref_price"),
        "geom": _series_geom(ev, H=chart_h), "checks": checks,
        "sellers": sellers, "group_share_ppm": (f201.get("entity") or {}).get("share_ppm"),
        "named_wallets": [{"wallet": w, "short": short(w), "url": _mainnet_link("address", w)}
                          for w in (f201.get("entity") or {}).get("wallets") or []],
        "limit_ppm": m201.get("threshold_ppm"), "n_sells": m201.get("n_sells"), "n_sellers": m201.get("n_sellers"),
        "top_share_ppm": m201.get("top_wallet_share_ppm"),
        "evidence_commit": pol.get("evidence_commit"), "decided_at": pol.get("decided_at"),
        "settle_url": _cluster_link("tx", pol["settle_tx"], suffix) if pol.get("settle_tx") else None,
        "buy_url": _cluster_link("tx", pol["buy_tx"], suffix) if pol.get("buy_tx") else None,
        "verify_command": pv.get("verify_command") or f"lifeline verify {pda}",
        "attribution": (ev.get("attribution") or {}).get("text"),
    }


def _quote_example(s: Any) -> tuple[dict | None, dict | None]:
    """The latest priced quote and the latest Q_TOO_YOUNG refusal on the book (live quotes first, HOUSE otherwise).
    A quote priced above the minimum premium is preferred, so the price build on the landing shows the model at work."""
    from ..model.premium import MIN_PREMIUM_RAW

    def latest(cond: str) -> dict | None:
        for house in (0, 1):
            r = s.db.one(f"""SELECT quote_id FROM quotes WHERE house = ? AND (COALESCE(flags, 0) & 1) = 0
                             AND COALESCE(stub, 0) = 0 AND {cond} ORDER BY created_at DESC LIMIT 1""", [house])
            if r:
                return (_view(s, r["quote_id"]) or {}).get("quote")
        return None
    priced = latest(f"premium_usdc > {int(MIN_PREMIUM_RAW)}") or latest("premium_usdc IS NOT NULL")
    young = latest("refusal_code = 1001")
    return priced, young


SIGNAL_NAMES = {"reserve_drain": "Pool reserve drop", "concentration": "Holder concentration",
                "creator_selling": "Creator selling", "holder_selling": "Large holders selling",
                "anomalous_share": "Anomalous trades"}


def price_build(q: dict | None) -> dict | None:
    """How a signed premium is built, in test USDC, from the quote's own terms and the published premium formula
    (lifeline/model/premium.py): base risk, the two loads, the live-signal multiplier, the fee, then the minimum and
    the rounding to whole cents. The parts add up exactly to the signed premium."""
    if not q or q.get("premium_usdc") is None or q.get("hazard") is None:
        return None
    from ..model import premium as PM
    bd = q.get("breakdown") or {}
    try:
        cover = int(q["cover_usdc"])
        h, hu = float(q["hazard"]), float(q.get("hazard_upper") or q["hazard"])
        m = float(bd.get("signal_multiplier") or 1.0)
        p = PM.compute(cover, h, hu, max(1.0, m))
    except (KeyError, TypeError, ValueError):
        return None
    usdc = PM.USDC
    base = cover * h
    adverse = cover * h * PM.ADVERSE_LOAD
    capital = cover * p.capital_rate
    signals = cover * (p.net_rate - p.risk_rate - p.capital_rate)
    gross = cover * p.net_rate / (1 - PM.PROTOCOL_FEE_BPS / 10_000)
    fee = gross - cover * p.net_rate
    prem = int(q["premium_usdc"])
    floor_add = max(0.0, prem - gross) if p.floor_binds else 0.0
    rounding = prem - gross - floor_add
    fired, neutral = [], 0
    for f in bd.get("factors") or []:
        k = str(f.get("key") or "")
        if not k.startswith("signal."):
            continue
        eff = str(f.get("effect") or "")
        if eff in ("x1.00", "×1.00", ""):
            neutral += 1
        else:
            fired.append({"name": SIGNAL_NAMES.get(k[7:], f.get("label") or k[7:]), "value": f.get("value"),
                          "effect": eff.replace("x", "×", 1)})
    parts = [("base", "Base risk", base), ("adverse", "Adverse-selection load", adverse),
             ("capital", "Uncertainty charge", capital), ("signals", "Live signals", signals),
             ("fee", "Protocol fee", fee)]
    if floor_add > 0:   # shown as the rest once the other parts are rounded to the cent, so the rows add up exactly
        shown = sum(round(v / usdc, 2) for _, _, v in parts) * usdc
        parts.append(("floor", "Raised to the minimum", max(0.0, prem - shown)))
    elif rounding > 0.5:
        parts.append(("round", "Rounded up to the cent", rounding))
    total = sum(v for _, _, v in parts) or 1
    segs = [{"key": k, "label": lab, "usdc": v / usdc, "w": round(v / total * 100, 2)} for k, lab, v in parts if v > 0]
    return {"segments": segs, "model_usdc": gross / usdc, "premium_usdc": prem / usdc, "floor_binds": p.floor_binds,
            "min_usdc": PM.MIN_PREMIUM_RAW / usdc, "multiplier": m, "fired": fired, "neutral": neutral,
            "fee_pct": PM.PROTOCOL_FEE_BPS / 100}


def _group_feed(rows: list[dict], n: int = 8) -> list[dict]:
    """Collapse identical consecutive book rows (same token, book, cover, premium and state) into one row with a count,
    so repeated test quotes read as one line "×N" instead of filling the feed."""
    out: list[dict] = []
    for r in rows:
        f = _feed_row(r)
        sig = (f["token"], f["kind"], f["cover"], f["premium"], f["state"])
        if out and out[-1]["_sig"] == sig:
            out[-1]["count"] += 1
            continue
        f.update(_sig=sig, count=1)
        out.append(f)
        if len(out) > n:
            break
    return out[:n]


def _recorded_verify(cluster_name: str, pda: str | None) -> dict | None:
    """The `lifeline verify` output recorded by scripts/e2e_acceptance.py for this policy on this cluster, if any."""
    if not pda:
        return None
    rec = _read_json(ROOT / "data" / f"e2e_acceptance_{cluster_name}.json") or {}
    steps = rec.get("steps") or {}
    step = next((v for v in steps.values() if isinstance(v, dict) and v.get("policy_pda") == pda), None)
    ver = next((v for v in (steps.get("verify") or {}).values() if isinstance(v, dict) and v.get("policy") == pda), None)
    if not step or not ver:
        return None
    text = step.get("verify_text_tail") or ""
    lines = text.split("--- checks ---", 1)[1].strip("\r\n").splitlines() if "--- checks ---" in text else \
        [f"  [{'OK' if ok else 'MISMATCH'}] {k}" for k, ok in (ver.get("checks") or {}).items()] + \
        ["MATCH" if ver.get("match") else "MISMATCH"]
    return {"lines": [ln.rstrip() for ln in lines if ln.strip()], "match": bool(ver.get("match")),
            "exit_code": ver.get("exit_code"), "recorded_at": rec.get("finished_at"),
            "claim_url": (steps.get("payout") or {}).get("claim_tx_url")}


def _feed_row(r: dict) -> dict:
    kind = "HOUSE" if r.get("house") else "REPLAY" if r.get("replay") else "LIVE"
    if r.get("quote_status") == "refused":
        state, cls = f"refused {r.get('refusal_code')}", "refuse"
    elif r.get("verdict"):
        state = f"{r['verdict']}{' ' + str(r['verdict_code']) if r.get('verdict_code') else ''}"
        cls = {"PAYOUT": "payout", "REFUSE": "refuse", "NO_EVENT": "noevent"}.get(r["verdict"], "delay")
    elif r.get("policy_status"):
        state, cls = str(r["policy_status"]), "delay"
    else:
        state, cls = str(r.get("quote_status") or "—"), "na"
    return {"id": r.get("policy_pda") or r.get("quote_id"), "t": hhmm(r["created_at"]) if r.get("created_at") else "—",
            "token": r.get("symbol") or short(r.get("mint")), "kind": kind, "stub": bool(r.get("stub")),
            "cover": usd(r.get("cover_usdc")), "premium": usd(r.get("premium_usdc")),
            "hazard": pct(r.get("hazard")) if r.get("hazard") else "—", "state": state, "cls": cls}


def _min_age_d() -> float | None:
    try:
        from ..model.pricing import MIN_AGE_D
        return float(MIN_AGE_D)
    except Exception:  # noqa: BLE001
        return None


def _landing_reliability(rel: list[dict] | None) -> dict | None:
    """The landing's small reliability chart: one scale for both axes (so the diagonal is the real 45° line), tick
    labels, and the top bucket's counts (crashes seen vs expected) taken from the calibration artifact."""
    if not rel:
        return None
    W, H, L, R, T, B = 320, 236, 40, 14, 14, 34
    top = max(max(float(b["obs_hi"]) for b in rel), max(float(b["pred_max"]) for b in rel)) * 1.06
    step = next(s for s in (0.0025, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0) if top / s <= 5)
    top = math.ceil(top / step - 1e-9) * step
    X = lambda v: L + v / top * (W - L - R)    # noqa: E731
    Y = lambda v: T + (1 - v / top) * (H - T - B)  # noqa: E731
    ticks = [round(i * step, 6) for i in range(int(round(top / step)) + 1)]
    pts = [{"x": round(X(float(b["pred_mean"])), 1), "y": round(Y(float(b["obs"])), 1),
            "lo": round(Y(float(b["obs_lo"])), 1), "hi": round(Y(float(b["obs_hi"])), 1),
            "pred": float(b["pred_mean"]), "obs": float(b["obs"]), "events": int(b.get("events") or 0),
            "expected": float(b["pred_mean"]) * int(b.get("units") or 0)} for b in rel]
    last = pts[-1]
    return {"w": W, "h": H, "l": L, "r": W - R, "t": T, "b": round(Y(0), 1), "pts": pts, "top_pt": last,
            "diag": (round(X(0), 1), round(Y(0), 1), round(X(top), 1), round(Y(top), 1)),
            "xt": [(round(X(v), 1), f"{v * 100:g}%") for v in ticks], "yt": [(round(Y(v), 1), f"{v * 100:g}%") for v in ticks]}


def landing_context(s: Any) -> dict:
    """Everything the landing page shows, read from the running system (book DB, calibration artifacts, the recorded
    devnet acceptance run). Missing pieces stay None and render as "—"; nothing here is a sample."""
    base = _base_ctx(s, "landing")
    stats = s.stats()
    rows = (s.book(limit=60).get("rows") or [])
    payout_pv = _replay_policy(s, LANDING_PAYOUT_PDA, "PAYOUT")
    refuse_pv = _replay_policy(s, LANDING_REFUSE_PDA, "REFUSE", 201) or _replay_policy(s, LANDING_REFUSE_PDA, "REFUSE")
    payout = _case(payout_pv, base["explorer_suffix"]) if payout_pv else None
    refuse = _case(refuse_pv, base["explorer_suffix"], chart_h=200) if refuse_pv else None
    priced, young = _quote_example(s)
    proof = proof_context()
    cal = proof.get("cal") if proof.get("available") else None
    rel_chart = _landing_reliability(cal.get("reliability") if cal else None)
    base.update(
        stats=stats, signed=max(0, int(stats.get("quotes") or 0) - int(stats.get("refusals") or 0)),
        feed=_group_feed(rows), build=price_build(priced),
        payout=payout, refuse=refuse, quote=priced, young=young, min_age_d=_min_age_d(),
        verify=_recorded_verify(base["cluster"], (refuse or {}).get("pda")),
        payout_record=_recorded_verify(base["cluster"], (payout or {}).get("pda")),
        cal=cal, proof=proof, relc=rel_chart,
        pricing_stub=bool(getattr(s.price, "is_stub", False)),
        check_rules=sorted(CHECK_RULES.items()), codes_1001=C.BY_NUM[1001].text,
    )
    return base


# ---------------------------------------------------------------------------------------------- router
class SendTxIn(BaseModel):
    transaction: str


def build_router(svc: Callable[[], Any]) -> APIRouter:
    router = APIRouter()

    def _pubkey(s: str) -> str:
        from ..codec.pda import to_pubkey
        try:
            return str(to_pubkey(s))
        except Exception:  # noqa: BLE001
            raise ApiFailure(400, "not a base58 public key") from None

    @router.get("/", response_class=HTMLResponse)
    def landing_page(request: Request):
        return TEMPLATES.TemplateResponse(request, "landing.html", landing_context(svc()))

    @router.get("/protect", response_class=HTMLResponse)
    def protect_page(request: Request, mint: str | None = None):
        s = svc()
        lo, hi = _cover_bounds()
        codes = {c.num: {"name": c.name, "text": c.text, "kind": c.kind} for c in C.BY_NUM.values()}
        ctx = _base_ctx(s, "protect")
        from ..model.premium import CONSTANTS as PREMIUM_CONSTANTS
        ctx.update(prefill_mint=mint or "", cover_min=lo, cover_max=hi, codes=codes,
                   quote_codes=[c for c in C.BY_NUM.values() if c.kind == "quote"],
                   pricing_consts=dict(PREMIUM_CONSTANTS, MIN_AGE_D=_min_age_d()))
        return TEMPLATES.TemplateResponse(request, "protect.html", ctx)

    @router.get("/policy", response_class=HTMLResponse)
    def policy_lookup(request: Request, id: str | None = None):  # noqa: A002
        if id:
            from fastapi.responses import RedirectResponse
            return RedirectResponse(f"/policy/{id.strip()}", status_code=303)
        s = svc()
        ctx = _base_ctx(s, "policy")
        ctx.update(not_found=None, recent=_recent_policies(s))
        return TEMPLATES.TemplateResponse(request, "policy_lookup.html", ctx)

    @router.get("/policy/{ident}", response_class=HTMLResponse)
    def policy_page(request: Request, ident: str):
        s = svc()
        base = _base_ctx(s, "policy")
        try:
            pv = s.policy_view(ident)
        except ApiFailure as e:
            base.update(not_found=ident, error=e.message, recent=_recent_policies(s))
            return TEMPLATES.TemplateResponse(request, "policy_lookup.html", base, status_code=404)
        pol = pv.get("policy") or {}
        onchain = None
        if pol.get("policy_pda") and not pol.get("house") and pol.get("status") in ("no_event", "refused", "expired"):
            try:   # one account read: shows whether a settled policy was finalized with expire
                onchain = s.chain.policy(uuid.UUID(pol["quote_id"]).bytes)
            except Exception:  # noqa: BLE001
                onchain = None
        ctx = policy_context(pv, now=int(time.time()), suffix=base["explorer_suffix"], cluster_name=base["cluster"],
                             onchain=onchain)
        ctx.update(base, ident=ident, api_base=str(request.base_url).rstrip("/"))
        return TEMPLATES.TemplateResponse(request, "policy.html", ctx)

    @router.get("/proof", response_class=HTMLResponse)
    def proof_page(request: Request):
        s = svc()
        ctx = _base_ctx(s, "proof")
        ctx.update(proof_context())
        return TEMPLATES.TemplateResponse(request, "proof.html", ctx)

    @router.get("/proof.md", response_class=PlainTextResponse)
    def proof_md():
        p = ROOT / "docs" / "PROOF.md"
        if not p.exists():
            raise ApiFailure(404, "docs/PROOF.md not generated yet (uv run python scripts/calibrate.py)")
        return PlainTextResponse(p.read_text(encoding="utf-8"), media_type="text/markdown; charset=utf-8")

    # ------------------------------------------------------------------ JSON helpers for the pages
    @router.get("/web/api/wallet-tokens")
    def wallet_tokens(owner: str = Query(...)):
        """SPL + Token-2022 balances of `owner` on MAINNET (the covered tokens trade on mainnet)."""
        owner = _pubkey(owner)
        s = svc()
        rpc = s.mainnet_rpc()
        if rpc is None:
            raise ApiFailure(503, "mainnet RPC is not configured: paste a mint instead")
        agg: dict[str, dict] = {}
        try:
            for prog in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM):
                res = rpc.call("getTokenAccountsByOwner", [owner, {"programId": prog}, {"encoding": "jsonParsed"}])
                for acc in (res or {}).get("value") or []:
                    info = (((acc.get("account") or {}).get("data") or {}).get("parsed") or {}).get("info") or {}
                    ta = info.get("tokenAmount") or {}
                    raw, dec = int(ta.get("amount") or 0), int(ta.get("decimals") or 0)
                    mint = info.get("mint")
                    if not mint or raw == 0 or (dec == 0 and raw == 1):   # empty accounts and NFTs
                        continue
                    a = agg.setdefault(mint, {"mint": mint, "raw": 0, "decimals": dec, "program": prog})
                    a["raw"] += raw
        except Exception as e:  # noqa: BLE001
            raise ApiFailure(502, f"mainnet RPC failed: {str(e)[:160]}") from None
        rows = list(agg.values())
        for r in rows:
            r["amount"] = r["raw"] / (10 ** r["decimals"]) if r["decimals"] else float(r["raw"])
            r["raw"] = str(r["raw"])
            known = s.db.one("""SELECT symbol, status, refusal_code, created_at FROM quotes WHERE mint=? AND house=0
                                ORDER BY (symbol IS NULL), created_at DESC LIMIT 1""", [r["mint"]]) or \
                s.db.one("SELECT symbol, status, refusal_code, created_at FROM quotes WHERE mint=? "
                         "ORDER BY created_at DESC LIMIT 1", [r["mint"]])
            r["symbol"] = (known or {}).get("symbol")
            r["last_quote"] = ({"status": known["status"], "refusal_code": known["refusal_code"],
                                "at": known["created_at"]} if known else None)
        rows.sort(key=lambda r: (r["symbol"] is None, -r["amount"]))
        return {"owner": owner, "count": len(rows), "tokens": rows[:60], "source": "mainnet RPC getTokenAccountsByOwner"}

    @router.get("/web/api/balances")
    def balances(owner: str = Query(...)):
        """SOL and test-USDC balance of `owner` on the program cluster (devnet or localnet)."""
        owner = _pubkey(owner)
        s = svc()
        rpc = getattr(s.chain, "rpc", None)
        usdc = getattr(s.chain, "usdc_mint", None)
        if rpc is None or usdc is None:
            return {"available": False, "cluster": getattr(s.chain, "cluster", "?")}
        from ..codec.pda import ata
        try:
            sol = rpc.balance(owner)
            res = rpc.call("getTokenAccountBalance", [str(ata(owner, usdc)), {"commitment": "confirmed"}])
            usdc_raw = int(((res or {}).get("value") or {}).get("amount") or 0)
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            if "could not find account" in msg or "Invalid param" in msg:
                usdc_raw = 0
                try:
                    sol = rpc.balance(owner)
                except Exception:  # noqa: BLE001
                    return {"available": False, "cluster": s.chain.cluster, "error": "RPC unavailable"}
            else:
                return {"available": False, "cluster": s.chain.cluster, "error": "RPC unavailable"}
        return {"available": True, "cluster": s.chain.cluster, "sol_lamports": sol, "usdc_raw": usdc_raw}

    @router.post("/web/api/send-tx")
    def send_tx(body: SendTxIn):
        """Forward a wallet-signed Lifeline transaction to the program cluster and wait for confirmation.
        Only fully signed transactions that call the Lifeline program are relayed."""
        s = svc()
        rpc = getattr(s.chain, "rpc", None)
        if rpc is None:
            raise ApiFailure(501, f"cluster {getattr(s.chain, 'cluster', '?')}: no RPC to relay to")
        from solders.signature import Signature
        from solders.transaction import Transaction
        try:
            raw = base64.b64decode(body.transaction, validate=True)
            tx = Transaction.from_bytes(raw)
        except Exception:  # noqa: BLE001
            raise ApiFailure(400, "not a base64 legacy transaction") from None
        keys = [str(k) for k in tx.message.account_keys]
        progs = {keys[ix.program_id_index] for ix in tx.message.instructions}
        if str(s.pid) not in progs:
            raise ApiFailure(400, "only transactions that call the Lifeline program are relayed")
        if any(sig == Signature.default() for sig in tx.signatures):
            raise ApiFailure(400, "transaction is not fully signed")
        try:
            sig = rpc.call("sendTransaction", [base64.b64encode(raw).decode(),
                                               {"encoding": "base64", "preflightCommitment": "confirmed"}], retries=0)
            rpc.confirm(sig, 60)
        except Exception as e:  # noqa: BLE001
            raise ApiFailure(502, f"transaction rejected: {str(e)[:400]}") from None
        return {"signature": sig, "explorer": _cluster_link("tx", sig, _explorer_suffix(s))}

    return router


def register_pages(app: FastAPI, svc: Callable[[], Any]) -> None:
    app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")
    app.include_router(build_router(svc))
