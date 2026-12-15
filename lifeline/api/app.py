"""Lifeline backend: the ONE service (FastAPI, port 8787).

Run:  uv run uvicorn lifeline.api.app:app --port 8787
      (or `uv run python -m lifeline.api.app`)
Env:  LIFELINE_LOOPS=0 disables the background loops; LIFELINE_CHAIN=fake uses the in-memory chain
      (local UI work only: the page then says "cluster: fake").
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from ..codec.keys import load_env, load_role
from .db import DB
from .service import ApiFailure, Service

log = logging.getLogger("lifeline.api")
TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

LOOPS = {  # name -> (interval seconds, Service method)
    "reserve_sampler": (300, "sample_reserves_once"),
    "settler": (300, "settle_once"),
    "book_committer": (600, "commit_book_once"),
    "house_book": (3600, "house_book_once"),
}


class QuoteIn(BaseModel):
    mint: str
    buyer: str
    cover_usdc: int = Field(gt=0, description="raw USDC units (6 decimals)")


class ConfirmIn(BaseModel):
    quote_id: str
    signature: str


class FaucetIn(BaseModel):
    wallet: str


class ReplayIn(BaseModel):
    mint: str
    at: int = Field(description="unix start of the historical 24h window")
    buyer: str
    cover_usdc: int = Field(gt=0, le=1_000_000_000)
    pools: list[str] | None = Field(default=None, description="optional 'pool' or 'pool:side' list")
    creators: list[str] = Field(default_factory=list)
    label: str | None = None


def _admin_ok(request: Request) -> bool:
    """Admin endpoints exist only when LIFELINE_ADMIN_TOKEN is set; the header must match it."""
    import hmac
    tok = os.environ.get("LIFELINE_ADMIN_TOKEN", "").strip()
    got = request.headers.get("x-admin-token", "")
    return bool(tok) and hmac.compare_digest(tok.encode(), got.encode())


def _explorer_suffix(s: Service) -> str:
    if getattr(s.chain, "cluster", "") == "fake":
        return "?cluster=devnet"
    from .. import cluster
    return cluster.explorer_suffix()


def build_service(db_path: str | None = None) -> Service:
    """Production wiring from .env / keys/ (never prints secrets)."""
    load_env()
    from ..cg.client import CoinGeckoClient
    from .house import megafilter_candidates
    from .pricing_adapter import make_pricer

    pricing, settler = load_role("pricing"), load_role("settler")
    cg_holder: dict[str, Any] = {}

    def cg() -> Any:
        if "c" not in cg_holder:
            cg_holder["c"] = CoinGeckoClient(rate_per_min=int(os.environ.get("LIFELINE_CG_RATE", "120")))
        return cg_holder["c"]

    def mainnet_rpc() -> Any:
        try:
            from ..rpc.client import RpcClient as MainnetRpc  # type: ignore[import-not-found]
            return MainnetRpc()
        except Exception:  # noqa: BLE001
            from ..chain.client import RpcClient
            return RpcClient(os.environ.get("SOLANA_MAINNET_RPC", "").strip() or "https://api.mainnet-beta.solana.com")

    if os.environ.get("LIFELINE_CHAIN", "").strip() == "fake":
        from ..chain.fake import fake_from_signers
        chain: Any = fake_from_signers(pricing, settler)
    else:
        from ..chain.client import LifelineChain
        try:
            admin = load_role("admin")
        except Exception:  # noqa: BLE001
            admin = None
        chain = LifelineChain(relayer=settler, book_signer=pricing, faucet_authority=admin)
    from .. import cluster
    return Service(DB(db_path or cluster.db_path()), chain, make_pricer(cg), pricing, settler, cg_factory=cg,
                   rpc_factory=mainnet_rpc, house_candidates=megafilter_candidates(cg))


async def _loop(service: Service, name: str, every: int, method: str, status: dict) -> None:
    await asyncio.sleep(5)
    while True:
        t0 = time.time()
        try:
            res = await asyncio.to_thread(getattr(service, method), now=int(time.time()))
            status[name] = {"ok": True, "at": int(t0), "secs": round(time.time() - t0, 2),
                            "result": res if isinstance(res, int) else len(res or [])}
        except Exception as e:  # noqa: BLE001
            log.exception("loop %s failed", name)
            status[name] = {"ok": False, "at": int(t0), "error": f"{type(e).__name__}: {str(e)[:200]}"}
        await asyncio.sleep(max(5.0, every - (time.time() - t0)))


def create_app(service: Service | None = None, *, loops: bool | None = None) -> FastAPI:
    state: dict[str, Any] = {"service": service, "loops": {}}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if state["service"] is None:
            trace = os.environ.get("LIFELINE_STARTUP_TRACE") == "1"   # host debugging: stacks if startup stalls
            if trace:
                import faulthandler
                import sys
                faulthandler.dump_traceback_later(30, repeat=True, file=sys.stderr)
            state["service"] = build_service()
            if trace:
                faulthandler.cancel_dump_traceback_later()
            state["service"].house_disabled = os.environ.get("LIFELINE_HOUSE", "1") == "0"
        run_loops = loops if loops is not None else os.environ.get("LIFELINE_LOOPS", "1") != "0"
        tasks = []
        if run_loops:
            for name, (every, method) in LOOPS.items():
                tasks.append(asyncio.create_task(_loop(state["service"], name, every, method, state["loops"])))
        yield
        for t in tasks:
            t.cancel()

    app = FastAPI(title="Lifeline", version="0.1.0", lifespan=lifespan)

    def svc() -> Service:
        return state["service"]

    @app.exception_handler(ApiFailure)
    async def _fail(_: Request, e: ApiFailure):
        return JSONResponse({"error": e.message, **e.extra}, status_code=e.status)

    # ---------------------------------------------------------------- API
    @app.post("/v1/quotes")
    def post_quote(body: QuoteIn):
        return svc().create_quote(body.mint, body.buyer, body.cover_usdc, now=int(time.time()))

    @app.post("/v1/policies/confirm")
    def confirm(body: ConfirmIn):
        return svc().confirm_policy(body.quote_id, body.signature, now=int(time.time()))

    @app.get("/v1/policies/{ident}")
    def get_policy(ident: str):
        return svc().policy_view(ident)

    def _revealed(ident: str, key: str):
        pv = svc().policy_view(ident)
        pol = pv.get("policy") or {}
        if key not in pol:
            raise ApiFailure(404, f"{key} is revealed only after the policy is decided")
        return pol[key]

    @app.get("/v1/policies/{ident}/terms")
    def get_terms(ident: str):
        return {"terms": _revealed(ident, "terms")}

    @app.get("/v1/policies/{ident}/evidence")
    def get_evidence(ident: str):
        return {"evidence": _revealed(ident, "evidence")}

    @app.get("/v1/policies/{ident}/reserve-samples")
    def get_samples(ident: str):
        return {"samples": _revealed(ident, "reserve_samples")}

    @app.get("/v1/policies/{ident}/claim-tx")
    def get_claim_tx(ident: str):
        return svc().claim_tx(ident)

    # ---------------------------------------------------------------- admin (token-gated, demo only)
    @app.post("/v1/admin/replay-quotes")
    def post_replay(body: ReplayIn, request: Request):
        if not _admin_ok(request):
            return JSONResponse({"error": "not found"}, status_code=404)
        from .replay import create_replay_quote
        pools = None
        if body.pools:
            pools = [(x.split(":")[0], x.split(":")[1] if ":" in x else "base") for x in body.pools]
        try:
            return create_replay_quote(svc(), body.mint, body.at, body.buyer, body.cover_usdc, now=int(time.time()),
                                       pools=pools, creators=tuple(body.creators), label=body.label)
        except ValueError as e:
            raise ApiFailure(422, f"replay not possible: {str(e)[:200]}") from None

    @app.post("/v1/admin/settle-now")
    def post_settle_now(request: Request):
        if not _admin_ok(request):
            return JSONResponse({"error": "not found"}, status_code=404)
        now = int(time.time())
        return {"settled": svc().settle_once(now=now), "commits": svc().commit_book_once(now=now)}

    @app.get("/v1/book")
    def get_book(limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0), house: bool | None = None):
        return svc().book(limit=limit, offset=offset, house=house)

    @app.get("/v1/book/stats")
    def get_stats():
        return svc().stats()

    @app.get("/v1/book/commits")
    def get_commits(limit: int = Query(20, ge=1, le=200)):
        return svc().commits(limit)

    @app.get("/v1/book/proof/{record_id}")
    def get_proof(record_id: str):
        return svc().proof(record_id)

    @app.get("/v1/vaults")
    def get_vaults():
        try:
            vaults = svc().chain.vaults()
            err = None
        except Exception as e:  # noqa: BLE001
            vaults, err = [], str(e)[:200]
        s = svc().stats()
        return {"cluster": svc().chain.cluster, "vaults": vaults, "error": err,
                "book": {"live_premium_usdc": s["live"]["premium_usdc"], "live_payouts_usdc": s["live"]["payouts_usdc"],
                         "active_cover_usdc": s["live"]["active_cover_usdc"]}}

    @app.post("/v1/faucet")
    def faucet(body: FaucetIn):
        return svc().faucet(body.wallet, now=int(time.time()))

    @app.get("/v1/health")
    def health():
        s = svc()
        return {"ok": True, "cluster": s.chain.cluster, "program_id": str(s.pid),
                "pricing_pubkey": s.pricing.pubkey_b58, "settler_pubkey": s.settler.pubkey_b58,
                "pricing_stub": bool(getattr(s.price, "is_stub", False)), "resolver": s.resolver.available,
                "reserve_reader": s.reserves.available, "loops": state["loops"]}

    # ---------------------------------------------------------------- public page
    @app.get("/book", response_class=HTMLResponse)   # "/" is the landing page (pages.py)
    def book_page(request: Request):
        s = svc()
        return TEMPLATES.TemplateResponse(request, "book.html", {
            "stats": s.stats(), "book": s.book(limit=50), "commits": s.commits(10), "cluster": s.chain.cluster,
            "program_id": str(s.pid), "pricing_pubkey": s.pricing.pubkey_b58, "settler_pubkey": s.settler.pubkey_b58,
            "pricing_stub": bool(getattr(s.price, "is_stub", False)), "now": int(time.time()),
            "explorer_suffix": _explorer_suffix(s)})

    from .pages import register_pages   # web pages: /protect, /policy/{id}, /proof
    register_pages(app, svc)             # also mounts /static, used by the P1 pages below
    # P1 pages (user-approved, added after the P0 gate passed on devnet)
    from .bonds_page import register_bonds                       # /bonds, /web/api/bonds/*
    from .gallery_page import build_gallery_router               # /gallery, /gallery.json
    from .vaults_page import build_router as build_vaults_router  # /vaults, /web/api/vaults/*
    app.include_router(build_vaults_router(svc))
    register_bonds(app, svc)
    app.include_router(build_gallery_router(svc))
    from .blink import build_router as build_blink_router  # P2: /actions.json, /api/actions/insure (Solana Action)
    app.include_router(build_blink_router(svc))
    from .resolver_api import register_resolver_api  # P2: /v1/resolver/* (public resolver API), /api reference page
    register_resolver_api(app, svc)
    return app


app = create_app()


def main() -> None:
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    uvicorn.run("lifeline.api.app:app", host=os.environ.get("LIFELINE_HOST", "127.0.0.1"),
                port=int(os.environ.get("LIFELINE_PORT", "8787")))


if __name__ == "__main__":
    main()
