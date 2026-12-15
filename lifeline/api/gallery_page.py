"""/gallery: real manipulation cases that Fair Settle refused, each backed by verified mainnet transactions (P1).

The cases come from `lifeline/api/gallery_cases.json`, a tracked source file that holds only chain-native facts
(mints, pools, wallets, transaction signatures, block times, slots, onchain balance changes) and Lifeline-computed
figures from our own replay evidence (sell shares, trigger ratio, check code). It holds no CoinGecko rows. Every
transaction in it was fetched from the Solana mainnet public RPC and checked to be what the case says it is (a sell
of the covered token into the named pool's own vault, or a token transfer between two named wallets); the method
is stored in the file and shown on the page. Every case is a REPLAY: a historical window judged with the same rules.

Registered by the integration step with `app.include_router(build_gallery_router(svc))`.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .pages import TEMPLATES, _base_ctx

CASES_PATH = Path(__file__).parent / "gallery_cases.json"
SOLSCAN = "https://solscan.io"
TX_PREVIEW = 6          # transactions shown per case before the rest fold into <details>

CHECK_LABEL = {201: "dominant seller", 202: "self-dealing", 203: "cross-pool divergence", 204: "spike-and-revert",
               205: "anomalous-only"}


# ---------------------------------------------------------------------------------------------- formatting
def solscan(kind: str, value: str) -> str:
    """Mainnet explorer link (the covered tokens and every case transaction live on mainnet)."""
    return f"{SOLSCAN}/{kind}/{value}"


def share_pct(ppm: Any) -> str:
    if ppm is None:
        return "—"
    return f"{int(ppm) / 10_000:.1f}%"


def ratio_pct(ppm: Any) -> str:
    """Trigger close as a share of the reference, with enough digits to stay non-zero (2.64%, 0.10%, 0.004%)."""
    if ppm is None:
        return "—"
    v = int(ppm) / 10_000
    if v >= 0.1:
        return f"{v:.2f}%"
    if v >= 0.01:
        return f"{v:.3f}%"
    return f"{v:.4f}".rstrip("0").rstrip(".") + "%"


def amount(s: Any) -> str:
    """Decimal string from the chain → grouped, at most 2 decimals for large values (exact value kept in title)."""
    if s in (None, ""):
        return "—"
    v = float(s)
    if v >= 1000:
        return f"{v:,.0f}"
    if v >= 1:
        return f"{v:,.2f}"
    return f"{v:.6f}".rstrip("0").rstrip(".")


def utc(t: Any, fmt: str = "%d %b %Y %H:%M:%S") -> str:
    if t is None:
        return "—"
    return datetime.fromtimestamp(int(t), tz=timezone.utc).strftime(fmt) + " UTC"


def short(addr: Any, n: int = 6) -> str:
    s = str(addr or "")
    return s if len(s) <= 2 * n + 1 else f"{s[:n]}…{s[-4:]}"


# ---------------------------------------------------------------------------------------------- data
@lru_cache(maxsize=4)
def _load(path: str, mtime: float) -> dict:  # noqa: ARG001 (mtime keys the cache)
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_cases(path: Path = CASES_PATH) -> dict | None:
    if not path.exists():
        return None
    return _load(str(path), path.stat().st_mtime)


def _wallet_row(w: dict, others_ppm: int | None = None) -> dict:
    return {"wallet": w["wallet"], "short": short(w["wallet"]), "link": solscan("account", w["wallet"]),
            "in_entity": bool(w.get("in_entity")), "share": share_pct(w.get("share_ppm")),
            "share_ppm": int(w.get("share_ppm") or 0), "n_evidence": w.get("n_sells_evidence"),
            "n_verified": int(w.get("n_sells_verified") or 0), "sigs_in_cw": w.get("sigs_in_crash_window")}


def _tx_row(tx: dict, symbol: str) -> dict:
    who = tx.get("wallet") or tx.get("from")
    if tx["kind"] == "sell":
        what = f"sold {amount(tx['token_amount'])} {symbol} into the pool"
        recv = tx.get("received")
        if recv:
            what += f" · seller's {recv['asset']} {'+' if not recv['amount'].startswith('-') else ''}{amount(recv['amount'])}"
    else:
        what = f"sent {amount(tx['token_amount'])} {symbol} to {short(tx['to'])}"
    return {"sig": tx["sig"], "short": short(tx["sig"], 8), "link": solscan("tx", tx["sig"]), "kind": tx["kind"],
            "time": utc(tx["block_time"], "%d %b %H:%M:%S"), "t": int(tx["block_time"]), "slot": tx.get("slot"),
            "who": short(who), "who_full": who, "who_link": solscan("account", who), "what": what,
            "note": tx.get("note"), "checks": tx.get("checks") or [], "exact": tx.get("token_amount")}


def _timeline(c: dict, txs: list[dict]) -> dict:
    """Transactions and the two window markers in time order. The first TX_PREVIEW transactions (and the markers
    among them) are shown; later transactions fold into <details>; markers after the fold stay visible below it."""
    marks = [{"kind": "mark", "t": int(c["crash_window"][0]), "time": utc(c["crash_window"][0], "%d %b %H:%M:%S"),
              "what": "crash window opens (rule 201 counts the sells from here to the trigger close)"},
             {"kind": "mark", "t": int(c["trigger_at"]), "time": utc(c["trigger_at"], "%d %b %H:%M:%S"),
              "what": f"hourly close at {ratio_pct(c.get('trigger_ratio_ppm'))} of the reference: the price trigger "
                      f"fires, naive settlement would pay; the checks refuse with {c['verdict']} {c['check_code']}"}]
    items = sorted(txs + marks, key=lambda x: (x["t"], x["kind"] == "mark"))
    head, rest, tail, n = [], [], [], 0
    for it in items:
        if it["kind"] != "mark":
            n += 1
            (head if n <= TX_PREVIEW else rest).append(it)
        else:
            (head if n <= TX_PREVIEW or not rest else tail).append(it)
    return {"tl_head": head, "txs_rest": rest, "tl_tail": tail}


def case_view(c: dict, *, cluster: str) -> dict:
    sh = c["share"]
    wallets = [_wallet_row(w) for w in c["wallets"]]
    wallets.sort(key=lambda w: (-w["share_ppm"], w["wallet"]))
    named_ppm = sum(w["share_ppm"] for w in wallets)
    segments = [{"label": w["short"], "ppm": w["share_ppm"], "pct": w["share_ppm"] / 10_000, "entity": w["in_entity"]}
                for w in wallets if w["share_ppm"] > 0]
    others = max(0, 1_000_000 - named_ppm)
    txs = [_tx_row(t, c["symbol"]) for t in c["transactions"]]
    sells = [t for t in txs if t["kind"] == "sell"]
    rp = c.get("replay_policy")
    replay_policy = None
    if rp:
        replay_policy = dict(rp)
        replay_policy["short"] = short(rp["policy_pda"])
        # The policy page exists only on the backend of the cluster the REPLAY policy lives on.
        replay_policy["page"] = f"/policy/{rp['policy_pda']}" if rp.get("cluster") == cluster else None
        replay_policy["explorer"] = (f"https://explorer.solana.com/address/{rp['policy_pda']}?cluster={rp['cluster']}"
                                     if rp.get("cluster") in ("devnet", "testnet") else None)
    return {
        **c,
        "verdict_label": f"{c['verdict']} {c['check_code']}",
        "check_label": CHECK_LABEL.get(int(c["check_code"]), c.get("check_name", "")),
        "mint_short": short(c["mint"]), "mint_link": solscan("token", c["mint"]),
        "pool_short": short(c["pool"]), "pool_link": solscan("account", c["pool"]),
        "vault_short": short(c["pool_vault"]), "vault_link": solscan("account", c["pool_vault"]),
        "window_text": f"{utc(c['window'][0], '%d %b %H:%M')} → {utc(c['window'][1], '%d %b %H:%M')}",
        "cw_text": f"{utc(c['crash_window'][0], '%d %b %H:%M')} → {utc(c['crash_window'][1], '%d %b %H:%M')}",
        "trigger_text": ratio_pct(c.get("trigger_ratio_ppm")), "trigger_time": utc(c["trigger_at"], "%d %b %H:%M"),
        "entity_share": share_pct(sh["entity_share_ppm"]), "top_share": share_pct(sh["top_wallet_share_ppm"]),
        "threshold": share_pct(sh["threshold_ppm"]), "threshold_pct": sh["threshold_ppm"] / 10_000,
        "n_sells": sh["n_sells"], "n_sellers": sh["n_sellers"],
        "entity_size": len(c.get("entity") or []),
        **_timeline(c, txs),
        "segments": segments, "others_pct": others / 10_000, "others_share": share_pct(others),
        "wallet_rows": wallets, "txs": txs,
        "n_tx": len(txs), "n_sells_verified": len(sells), "n_links": len(txs) - len(sells),
        "first_sell": sells[0]["time"] if sells else None, "last_sell": sells[-1]["time"] if sells else None,
        "replay_policy_view": replay_policy,
    }


def gallery_context(doc: dict | None, *, cluster: str) -> dict:
    if not doc or not doc.get("cases"):
        return {"available": False, "cases": [], "n_tx": 0}
    cases = [case_view(c, cluster=cluster) for c in doc["cases"]]
    return {"available": True, "cases": cases, "verification": doc.get("verification") or {},
            "verified_at": doc.get("verified_at"), "n_tx": sum(c["n_tx"] for c in cases),
            "n_sells": sum(c["n_sells_verified"] for c in cases), "n_links": sum(c["n_links"] for c in cases),
            "n_wallets": sum(len(c["wallet_rows"]) for c in cases)}


# ---------------------------------------------------------------------------------------------- router
def build_gallery_router(svc: Callable[[], Any]) -> APIRouter:
    router = APIRouter()

    @router.get("/gallery", response_class=HTMLResponse)
    def gallery_page(request: Request):
        ctx = _base_ctx(svc(), "gallery")
        ctx.update(gallery_context(load_cases(), cluster=ctx["cluster"]))
        return TEMPLATES.TemplateResponse(request, "gallery.html", ctx)

    @router.get("/gallery.json")
    def gallery_json():
        doc = load_cases()
        if doc is None:
            return JSONResponse({"error": "no gallery cases on this server"}, status_code=404)
        return JSONResponse(doc)

    return router
