"""Public resolver API (P2): anyone can read every Fair Settle verdict and check it without the web UI.

Routes (all GET, JSON, no key; CORS open for GET):
  /v1/resolver/rules                    rule set 1.0.0: triggers, manipulation checks and their REFUSE codes,
                                        verdict / delay codes, settler key, program id, cluster
  /v1/resolver/verdicts                 settled policies with their verdicts, newest decision first (keyset cursor)
  /v1/resolver/policies/{id}            one policy: verdict, code, the signed LIFELINE_VERDICT_V1 fields, settler
                                        signature (checked here), evidence commit + URL, the wallets the evidence
                                        names, chain links, REPLAY label
  /v1/resolver/policies/{id}/verify     the same check as `lifeline verify`, run on this server (cached);
                                        an Active policy answers 409 "not settled yet" (the CLI's exit 3)

Everything comes from this backend's own book (SQLite) and its chain mirror. The evidence is Lifeline-computed
(PublicEvidence, docs/RESOLVER.md section 6); where it carries figures derived from market data the response says
"Data by CoinGecko API" in `data_attribution`. Nothing here is computed by an LLM.

Operational limits: an in-memory token bucket per client IP (no Redis): 429 with Retry-After. Server-side verify has
its own, much smaller bucket, one verify runs at a time, and results are cached per (policy, evidence_commit,
status); failed verifies are cached too (10 min) and a server-wide verify bucket caps the market-data spend.
Behind a tunnel set LIFELINE_TRUST_PROXY=1 so the client is the LAST X-Forwarded-For address (the one the proxy
appended; earlier entries are whatever the client sent).
The public base URL used in links is LIFELINE_PUBLIC_URL when set, else the request's own base URL.

Registered from app.py with `register_resolver_api(app, svc)`; `build_router(svc)` is the APIRouter factory.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import threading
import time
from typing import Any, Callable

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from .. import codes as C
from ..codec.canonical import evidence_commit as evidence_commit_of
from ..codec.keys import verify as ed25519_verify
from ..codec.messages import VERDICT_LEN, parse_verdict_message
from ..resolver import rules as R
from ..resolver.checks import CODE_NAMES
from .service import ApiFailure

log = logging.getLogger("lifeline.resolver_api")

TAG = "Public resolver API"
TAG_DESCRIPTION = (
    "Read every Fair Settle verdict and check it yourself. Rule set, settled verdicts, one policy with its signed "
    "verdict message and evidence, and a server-side re-run of `lifeline verify`. Reads need no key; GET is open to "
    "any origin. Devnet program, test USDC. Data by CoinGecko API.")
PREFIX = "/v1/resolver"
ATTRIBUTION = dict(R.ATTRIBUTION)
FAIL_TTL_S = 600                     # a failed server verify is answered from memory for 10 min
FINAL_STATUSES = ("payout", "no_event", "refused", "claimed", "expired")
KINDS = ("onchain", "live", "replay", "house", "all")

# What each manipulation check measures and when it fires: docs/RESOLVER.md section 4, verbatim in substance.
# Thresholds are not typed here: they are read from lifeline/resolver/rules.py below.
CHECK_RULES: dict[int, dict[str, Any]] = {
    201: {"measures": "one seller entity's share of the non-anomalous crash-window sell quantity (wallets linked by "
                      "transfers among themselves count as one entity)",
          "fires_when": "share > 50% (needs >= 3 sells)",
          "thresholds": {"share_ppm_gt": R.DS_SHARE_PPM, "min_sells": R.DS_MIN_SELLS},
          "note": "Rule set 1.0.0 takes the concept rule literally: a creator or whale dumping alone is refused too "
                  "(single-wallet dumps are not covered)."},
    202: {"measures": "crash-window sellers that are the buyer, or received >= 0.05 SOL or >= 10 USDC/USDT from the "
                      "buyer or a creator (one hop, at or before the crash-window end)",
          "fires_when": "their combined share >= 1% of crash-window sells",
          "thresholds": {"linked_share_ppm_gte": R.SD_OWN_MIN_PPM, "min_lamports": R.FUND_MIN_LAMPORTS,
                         "min_stable_raw": R.FUND_MIN_STABLE_RAW},
          "funding_scan": {
              "v1": f"getSignaturesForAddress(seller, before=<its last crash-window sell>, limit={R.FUND_SCAN_TXS}) "
                    f"for the top {R.FUND_SCAN_MAX_SELLERS} sellers with >= 1% of the crash-window quantity each",
              "v2": "opt-in per policy (TermsDoc \"funding_scan\": 2, pinned by terms_commit): v1's recent slice plus "
                    "the seller's first transactions (up to 5,000 signatures back, the 10 oldest read); the sender "
                    "must have signed; links buyer, buyer_funded, creator_funded, funded_buyer; covered-token "
                    "transfers count at any amount"}},
    203: {"measures": "priced pools (>= 2): crashed = own ratio <= 20% at the trigger close; healthy = own ratio > 50% "
                      "at the trigger close and one hour later and >= 3 non-anomalous trades within one hour of it",
          "fires_when": "a crashed pool exists and the healthy pools' weight >= 20%",
          "thresholds": {"healthy_weight_ppm_gte": R.DIV_MIN_WEIGHT_PPM, "healthy_ratio_ppm_gt": R.DIV_HEALTHY_RATIO_PPM,
                         "active_min_trades": R.DIV_ACTIVE_MIN_TRADES}},
    204: {"measures": "the liquidity-weighted clean close at the next 2 traded hours after the trigger close",
          "fires_when": "any of them >= 50% of the reference",
          "thresholds": {"revert_ratio_ppm_gte": R.SR_REVERT_RATIO_PPM,
                         "lookahead_traded_hours": R.SR_LOOKAHEAD_TRADED_HOURS}},
    205: {"measures": "the weighted close rebuilt with crashed pools priced by their last non-anomalous trade",
          "fires_when": "it never reaches <= 20% over the crash window, or >= 90% of the crash-window sell quantity "
                        "is flagged anomalous",
          "thresholds": {"flagged_share_ppm_gte": R.AO_FLAGGED_SHARE_PPM}},
}

VERDICT_LAYOUT = [
    {"offset": 0, "size": 19, "field": "domain", "value": "LIFELINE_VERDICT_V1"},
    {"offset": 19, "size": 32, "field": "program_id"},
    {"offset": 51, "size": 32, "field": "genesis_hash"},
    {"offset": 83, "size": 32, "field": "policy", "note": "Policy PDA"},
    {"offset": 115, "size": 1, "field": "verdict", "note": "1 PAYOUT, 2 NO_EVENT, 3 REFUSE, 4 DELAY (never posted)"},
    {"offset": 116, "size": 2, "field": "code", "note": "u16 LE: 0 for PAYOUT/NO_EVENT, 200..=399 REFUSE"},
    {"offset": 118, "size": 4, "field": "rule_version", "note": "u32 LE, MAJOR<<16 | MINOR<<8 | PATCH"},
    {"offset": 122, "size": 8, "field": "decided_at", "note": "i64 LE unix seconds"},
    {"offset": 130, "size": 32, "field": "evidence_commit",
     "note": "SHA-256(\"LIFELINE_EVIDENCE_V1\" || 0x00 || canonical JSON of PublicEvidence)"},
]


# ============================================================================================ rate limiting
class RateLimiter:
    """Token buckets per (bucket name, client key), in memory. `rate` tokens per second, `burst` capacity."""

    def __init__(self, buckets: dict[str, tuple[float, float]], clock: Callable[[], float] = time.monotonic,
                 max_keys: int = 20_000):
        self.buckets = dict(buckets)
        self.clock = clock
        self.max_keys = max_keys
        self._state: dict[tuple[str, str], tuple[float, float]] = {}
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls) -> "RateLimiter":
        per_min = float(os.environ.get("LIFELINE_RESOLVER_RATE_PER_MIN", "60") or 60)
        burst = float(os.environ.get("LIFELINE_RESOLVER_BURST", "30") or 30)
        v_per_hour = float(os.environ.get("LIFELINE_RESOLVER_VERIFY_PER_HOUR", "12") or 12)
        v_burst = float(os.environ.get("LIFELINE_RESOLVER_VERIFY_BURST", "2") or 2)
        g_per_hour = float(os.environ.get("LIFELINE_RESOLVER_VERIFY_GLOBAL_PER_HOUR", "30") or 30)
        return cls({"read": (per_min / 60.0, burst), "verify": (v_per_hour / 3600.0, v_burst),
                    # server-wide (one key for everyone): verify runs that miss the cache, i.e. spend market data
                    "verify_all": (g_per_hour / 3600.0, max(1.0, min(5.0, g_per_hour)))})

    def take(self, bucket: str, key: str, cost: float = 1.0) -> float:
        """0 when allowed, else the seconds until `cost` tokens are available (the Retry-After)."""
        rate, burst = self.buckets[bucket]
        now = self.clock()
        with self._lock:
            tokens, last = self._state.get((bucket, key), (burst, now))
            tokens = min(burst, tokens + (now - last) * rate)
            allowed = tokens >= cost
            self._state[(bucket, key)] = (tokens - cost if allowed else tokens, now)
            if len(self._state) > self.max_keys:
                self._prune()
            if allowed:
                return 0.0
            return (cost - tokens) / rate if rate > 0 else 3600.0

    def _prune(self) -> None:
        """Bound memory on every call, allowed or not: drop the idlest half of the keys. A dropped key comes back
        with a full bucket, so this only ever forgives the clients that have been quiet the longest."""
        for k in sorted(self._state, key=lambda k: self._state[k][1])[: len(self._state) // 2 + 1]:
            del self._state[k]

    def has(self, bucket: str) -> bool:
        return bucket in self.buckets


def client_key(request: Request) -> str:
    """The client a rate-limit bucket belongs to. Behind a trusted proxy (LIFELINE_TRUST_PROXY=1) that is the LAST
    X-Forwarded-For entry: proxies (ngrok, Cloudflare, nginx) append the address they saw, while every earlier entry
    is whatever the client chose to send, so taking the first one would let a client pick its own bucket."""
    if os.environ.get("LIFELINE_TRUST_PROXY", "").strip() == "1":
        fwd = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
        if fwd:
            return fwd[:64]
    return request.client.host if request.client else "unknown"


def public_base(request: Request) -> str:
    """LIFELINE_PUBLIC_URL (set once a public tunnel exists), else the base URL this request came in on."""
    env = os.environ.get("LIFELINE_PUBLIC_URL", "").strip()
    return (env or str(request.base_url)).rstrip("/")


# ============================================================================================ responses
CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Expose-Headers": "ETag, Retry-After, Cache-Control"}


class Fail(Exception):
    def __init__(self, status: int, message: str, headers: dict | None = None, **extra: Any):
        super().__init__(message)
        self.status, self.message, self.headers, self.extra = status, message, headers or {}, extra


def _error(status: int, message: str, headers: dict | None = None, **extra: Any) -> JSONResponse:
    """Same shape as the rest of /v1: one `error` string, sometimes extra fields."""
    return JSONResponse({"error": message, **extra}, status_code=status,
                        headers={**CORS, "Cache-Control": "no-store", **(headers or {})})


def _etag(body: bytes) -> str:
    return '"' + hashlib.sha256(body).hexdigest()[:32] + '"'


def _json(request: Request, data: Any, *, cache: str, status: int = 200) -> Response:
    body = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str).encode()
    tag = _etag(body)
    headers = {**CORS, "Cache-Control": cache, "ETag": tag}
    inm = request.headers.get("if-none-match", "")
    if status == 200 and inm and tag in [t.strip() for t in inm.split(",")]:
        return Response(status_code=304, headers=headers)
    return Response(body, status_code=status, media_type="application/json", headers=headers)


# ============================================================================================ data helpers
def _kind_label(row: dict) -> str:
    if row.get("house"):
        return "HOUSE"
    return "REPLAY" if int(row.get("flags") or 0) & 1 else "LIVE"


def _encode_cursor(decided_at: int, quote_id: str) -> str:
    return base64.urlsafe_b64encode(f"{int(decided_at)}:{quote_id}".encode()).decode().rstrip("=")


def _decode_cursor(cur: str) -> tuple[int, str]:
    try:
        raw = base64.urlsafe_b64decode(cur + "=" * (-len(cur) % 4)).decode()
        ts, qid = raw.split(":", 1)
        return int(ts), qid
    except Exception:  # noqa: BLE001
        raise Fail(400, "cursor is not a value returned as next_cursor") from None


def _int_param(raw: str | None, name: str, default: int, lo: int, hi: int) -> int:
    if raw in (None, ""):
        return default
    try:
        v = int(raw)
    except ValueError:
        raise Fail(400, f"{name} must be an integer") from None
    if not lo <= v <= hi:
        raise Fail(400, f"{name} must be between {lo} and {hi}")
    return v


def _checks_public(evidence: dict | None) -> list[dict]:
    out = []
    for c in (evidence or {}).get("checks") or []:
        m = c.get("metrics") or {}
        facts = c.get("facts") or {}
        d = {"code": c.get("numeric"), "name": c.get("code"), "episode": c.get("episode"),
             "applicable": c.get("applicable"), "fired": c.get("fired"), "established": c.get("established"),
             "metrics": {k: v for k, v in m.items() if v is not None}, "wallets": c.get("wallets") or [],
             "tx_sigs": c.get("tx_sigs") or []}
        if c.get("numeric") == 201 and facts:
            d["top_sellers"] = facts.get("top_sellers") or []
            d["entity"] = facts.get("entity")
        if c.get("numeric") == 202 and facts:
            d["links"] = facts.get("links") or facts.get("funding_links") or []
        out.append(d)
    return out


def _named_wallets(evidence: dict | None) -> list[dict]:
    """Wallets named by the checks that fired (the reason a REFUSE names someone), with their share when known."""
    out, seen = [], set()
    for c in (evidence or {}).get("checks") or []:
        if not c.get("fired"):
            continue
        shares = {s.get("wallet"): s.get("share_ppm") for s in ((c.get("facts") or {}).get("top_sellers") or [])}
        for w in c.get("wallets") or []:
            if (c.get("numeric"), w) in seen:
                continue
            seen.add((c.get("numeric"), w))
            out.append({"wallet": w, "check": c.get("numeric"), "check_name": c.get("code"),
                        "share_ppm": shares.get(w), "explorer": f"https://solscan.io/account/{w}"})
    return out


# ============================================================================================ verify plumbing
def default_verify_deps(s: Any) -> dict:
    """The CLI's own data access: the verifier's CoinGecko cache (data/cache-verify, never the settler's cache),
    mainnet RPC for funding scans, and the program cluster's RPC for the Policy account (skipped on the fake chain,
    which makes the result UNANCHORED and therefore labelled so)."""
    from .. import cli
    fake = getattr(s.chain, "cluster", "") == "fake"
    return {"cg": cli._cg_verify(False), "rpc_mainnet": cli._rpc("mainnet"),
            "rpc_devnet": None if fake else cli._rpc("devnet"), "collect_kw": {}}


def _inproc_get(svc: Callable[[], Any]) -> Callable[[str], Any]:
    """`lifeline verify` reads /v1/policies/<id>[/terms|/evidence|/reserve-samples]; serve those from the service
    directly (the same functions the HTTP routes call), so the server never calls itself over HTTP."""
    def get(url: str) -> Any:
        path = "/" + url.split("://", 1)[-1].split("/", 1)[-1]
        parts = path.strip("/").split("/")
        if len(parts) < 3 or parts[:2] != ["v1", "policies"]:
            return None
        try:
            pv = svc().policy_view(parts[2])
        except ApiFailure:
            return None
        if len(parts) == 3:
            return pv
        pol = pv.get("policy") or {}
        key = {"terms": "terms", "evidence": "evidence", "reserve-samples": "reserve_samples"}.get(parts[3])
        if key is None or key not in pol:
            return None
        return {{"reserve_samples": "samples"}.get(key, key): pol[key]}
    return get


# ============================================================================================ router
def build_router(svc: Callable[[], Any], *, limiter: RateLimiter | None = None,
                 verify_deps: Callable[[Any], dict] | None = None, clock: Callable[[], float] = time.time
                 ) -> APIRouter:
    lim: dict[str, RateLimiter] = {}

    def get_limiter() -> RateLimiter:
        # read on first use, not at import: the app builds its routers before the lifespan loads .env
        if "l" not in lim:
            lim["l"] = limiter or RateLimiter.from_env()
        return lim["l"]
    verify_deps = verify_deps or default_verify_deps
    verify_lock = threading.Lock()
    verify_cache: dict[tuple, dict] = {}
    verify_failed: dict[tuple, tuple[float, Fail]] = {}     # key -> (expires_at, failure): a retry costs nothing
    router = APIRouter(tags=[TAG])

    def guarded(bucket: str, fn: Callable[..., Response]) -> Callable[..., Response]:
        def run(request: Request, *a: Any, **kw: Any) -> Response:
            wait = get_limiter().take("read", client_key(request))
            if not wait and bucket != "read":
                wait = get_limiter().take(bucket, client_key(request))
            if wait:
                secs = max(1, int(wait + 0.999))
                return _error(429, "rate limit: too many requests to the resolver API", {"Retry-After": str(secs)},
                              retry_after_s=secs)
            try:
                return fn(request, *a, **kw)
            except Fail as e:
                return _error(e.status, e.message, e.headers, **e.extra)
            except ApiFailure as e:
                return _error(e.status, e.message, **e.extra)
        return run

    # ------------------------------------------------------------------------------------------ rules
    def rules_doc(base: str) -> dict:
        s = svc()
        from .. import cluster as CL
        try:
            genesis = CL.genesis_b58()
        except Exception:  # noqa: BLE001
            genesis = None
        verdicts = [{"num": int(v), "name": v.name, "posted_onchain": v.name != "DELAY"} for v in C.VerdictKind]
        settle_codes = [{"num": c.num, "name": c.name, "kind": c.kind, "text": c.text}
                        for c in C.BY_NUM.values() if c.kind in ("refuse", "delay")]
        checks = []
        for num in sorted(CODE_NAMES):
            checks.append({"code": num, "name": CODE_NAMES[num], "text": C.code(num).text, **CHECK_RULES[num],
                           "precedence": R.REFUSE_PRECEDENCE.index(num) + 1})
        return {
            "rule_version": R.RULE_VERSION, "supported_rule_versions": list(R.SUPPORTED_RULE_VERSIONS),
            "cluster": getattr(s.chain, "cluster", None), "program_id": str(s.pid),
            "settler_pubkey": s.settler.pubkey_b58, "pricing_pubkey": s.pricing.pubkey_b58, "genesis_hash": genesis,
            "currency": "test USDC (devnet), 6 decimals", "window_secs": R.WINDOW_S,
            "triggers": [
                {"kind": "price", "rule": "liquidity-weighted clean hourly close <= 20% of the committed reference "
                                          "price, at any evaluated close in the window",
                 "threshold_ppm": R.PRICE_TRIGGER_RATIO_PPM,
                 "details": {"clean_close": "a real close < 50% of the previous real close whose next real close is "
                                            "back >= 50% of it is replaced by the previous close (bad-print filter)",
                             "weights": "pool weights fixed at purchase (quote-side reserve USD), committed in "
                                        "terms_commit", "no_trade": "no candle = no trade: the price is carried forward",
                             "price_at_quote": "when the TermsDoc pins price_at_quote, the threshold is 20% x "
                                               "min(1, price_at_quote / reference)"}},
                {"kind": "liquidity", "rule": "main-pool quote-side reserves, read over Solana RPC, down >= 90% vs "
                                              "purchase, held by two samples >= 5 min apart with every sample "
                                              "between them also >= 90%",
                 "threshold_ppm": R.LIQ_TRIGGER_DRAIN_PPM, "confirm_span_s": R.LIQ_CONFIRM_SPAN_S,
                 "max_sample_gap_s": R.RESERVE_GAP_MAX_S},
            ],
            "trigger_hold_s": R.TRIGGER_HOLD_S, "finality_delay_s": R.SETTLE_FINALITY_DELAY_S,
            "manipulation_checks": checks, "refuse_precedence": list(R.REFUSE_PRECEDENCE),
            "verdicts": verdicts, "settlement_codes": settle_codes,
            "delay_policy": {"posted_onchain": False, "retry_interval_s": R.RETRY_INTERVAL_S,
                             "max_attempts": R.MAX_ATTEMPTS,
                             "final_attempt": "decides PAYOUT / NO_EVENT / REFUSE with the data available"},
            "notes": {str(k): v for k, v in sorted(R.NOTE_TEXT.items())},
            "constants": R.rules_table(),
            "signed_verdict": {"domain": "LIFELINE_VERDICT_V1", "length": VERDICT_LEN, "signer": "settler key",
                               "signature": "ed25519", "layout": VERDICT_LAYOUT},
            "verify": {"command": f"uv run lifeline verify <policy> --api {base}",
                       "endpoint": f"{base}{PREFIX}/policies/{{id}}/verify",
                       "exit_codes": {"0": "match", "1": "mismatch", "2": "error", "3": "not settled yet"}},
            "sources": {"market_data": "CoinGecko API (hourly OHLCV, trades); never onchain",
                        "reserves": "Solana RPC", "funding": "Solana mainnet RPC"},
            "doc": "docs/RESOLVER.md",
        }

    @router.get(PREFIX + "/rules", summary="Rule set 1.0.0",
                description="Triggers, manipulation checks with their REFUSE codes, verdict and delay codes, every "
                            "constant of the rule set, the settler public key, program id and cluster. The same "
                            "values the resolver compares against (lifeline/resolver/rules.py).")
    def get_rules(request: Request):
        return guarded("read", lambda r: _json(r, rules_doc(public_base(r)), cache="public, max-age=3600"))(request)

    # ------------------------------------------------------------------------------------------ verdict list
    def verdicts_data(base: str, qp: Any) -> dict:
        limit = _int_param(qp.get("limit"), "limit", 50, 1, 200)
        kind = (qp.get("kind") or "onchain").lower()
        if kind not in KINDS:
            raise Fail(400, f"kind must be one of {', '.join(KINDS)}")
        where = ["p.verdict IS NOT NULL", "p.verdict != 'DELAY'", "p.decided_at IS NOT NULL",
                 "(p.house = 1 OR p.status != 'active')"]
        params: list[Any] = []
        if kind in ("onchain", "live", "replay"):
            where.append("p.house = 0")
        if kind == "live":
            where.append("(COALESCE(q.flags,0) & 1) = 0")
        elif kind == "replay":
            where.append("(COALESCE(q.flags,0) & 1) = 1")
        elif kind == "house":
            where.append("p.house = 1")
        status = (qp.get("status") or "").lower()
        if status:
            if status not in FINAL_STATUSES:
                raise Fail(400, f"status must be one of {', '.join(FINAL_STATUSES)}")
            where.append("p.status = ?")
            params.append(status)
        verdict = (qp.get("verdict") or "").upper()
        if verdict:
            if verdict not in ("PAYOUT", "NO_EVENT", "REFUSE"):
                raise Fail(400, "verdict must be PAYOUT, NO_EVENT or REFUSE")
            where.append("p.verdict = ?")
            params.append(verdict)
        if qp.get("code") not in (None, ""):
            where.append("p.verdict_code = ?")
            params.append(_int_param(qp.get("code"), "code", 0, 0, 65535))
        if qp.get("mint"):
            where.append("p.mint = ?")
            params.append(qp["mint"])
        if qp.get("cursor"):
            ts, qid = _decode_cursor(qp["cursor"])
            where.append("(p.decided_at < ? OR (p.decided_at = ? AND p.quote_id < ?))")
            params += [ts, ts, qid]
        rows = svc().db.all(f"""
            SELECT p.quote_id, p.policy_pda, p.mint, q.symbol, p.buyer, p.tier, p.cover_usdc, p.premium_usdc,
                   p.start_ts, p.end_ts, p.house, COALESCE(q.flags,0) AS flags, p.status, p.verdict, p.verdict_code,
                   p.rule_version, p.decided_at, p.evidence_commit, p.settle_tx
            FROM policies p LEFT JOIN quotes q ON q.quote_id = p.quote_id
            WHERE {' AND '.join(where)}
            ORDER BY p.decided_at DESC, p.quote_id DESC LIMIT ?""", [*params, limit + 1])
        more = len(rows) > limit
        rows = rows[:limit]
        s = svc()
        items = []
        for r in rows:
            ident = r["policy_pda"] or r["quote_id"]
            label = _kind_label(r)
            cn = C.BY_NUM.get(r["verdict_code"] or 0)
            items.append({
                "policy": r["policy_pda"], "quote_id": r["quote_id"], "label": label, "replay": label == "REPLAY",
                "house": label == "HOUSE", "onchain": label != "HOUSE", "mint": r["mint"], "symbol": r["symbol"],
                "tier": r["tier"], "cover_usdc": r["cover_usdc"], "premium_usdc": r["premium_usdc"],
                "start_ts": r["start_ts"], "end_ts": r["end_ts"], "status": r["status"], "verdict": r["verdict"],
                "code": r["verdict_code"] or 0, "code_name": cn.name if cn else None,
                "rule_version": r["rule_version"], "decided_at": r["decided_at"],
                "evidence_commit": r["evidence_commit"], "settle_tx": r["settle_tx"],
                "settle_tx_url": s.chain.explorer_tx(r["settle_tx"]) if r["settle_tx"] else None,
                "links": {"self": f"{base}{PREFIX}/policies/{ident}",
                          "verify": f"{base}{PREFIX}/policies/{ident}/verify",
                          "evidence": f"{base}/v1/policies/{ident}/evidence",
                          "page": f"{base}/policy/{ident}"}})
        nxt = _encode_cursor(rows[-1]["decided_at"], rows[-1]["quote_id"]) if more and rows else None
        filters = {k: v for k, v in {"kind": kind, "status": status or None, "verdict": verdict or None,
                                     "code": qp.get("code") or None, "mint": qp.get("mint") or None}.items() if v}
        return {"items": items, "count": len(items), "limit": limit, "next_cursor": nxt,
                "next": f"{base}{PREFIX}/verdicts?" + "&".join(
                    [f"{k}={v}" for k, v in filters.items()] + [f"limit={limit}", f"cursor={nxt}"]) if nxt else None,
                "filters": filters, "order": "decided_at desc, quote_id desc",
                "cluster": getattr(s.chain, "cluster", None)}

    @router.get(PREFIX + "/verdicts", summary="Settled verdicts",
                description="Settled policies with their verdicts, newest decision first. Filters: `kind` "
                            "(onchain = LIVE + REPLAY, the default; live; replay; house = shadow quotes settled "
                            "offchain; all), `status` (payout, no_event, refused, claimed, expired), `verdict` "
                            "(PAYOUT, NO_EVENT, REFUSE), `code` (e.g. 201), `mint`. Pagination: `limit` 1-200 "
                            "(default 50) and the opaque `cursor` from `next_cursor`. A real policy is listed once its "
                            "verdict is posted onchain; DELAY is never a settled verdict.")
    def get_verdicts(request: Request, kind: str | None = None, status: str | None = None,
                     verdict: str | None = None, code: str | None = None, mint: str | None = None,
                     limit: str | None = None, cursor: str | None = None):
        return guarded("read", lambda r: _json(r, verdicts_data(public_base(r), r.query_params),
                                               cache="public, max-age=30"))(request)

    # ------------------------------------------------------------------------------------------ one policy
    def policy_doc(base: str, ident: str) -> tuple[dict, bool]:
        s = svc()
        pv = s.policy_view(ident)
        pol = pv.get("policy")
        q = pv.get("quote") or {}
        if not pol:
            raise Fail(404, "no policy for this id: the quote was not bought (or was refused)",
                       quote_status=q.get("status"))
        idn = pol.get("policy_pda") or pol["quote_id"]
        label = "HOUSE" if pol.get("house") else ("REPLAY" if pol.get("replay") else "LIVE")
        final = [v for v in pv.get("verdicts") or [] if v.get("verdict") != "DELAY"]
        fv = final[-1] if final else None
        settled = bool(pol.get("verdict")) and (pol.get("house") or pol.get("status") != "active")
        evidence = pol.get("evidence") if isinstance(pol.get("evidence"), dict) else None
        signed = None
        if fv and fv.get("message_hex") and fv.get("signature_hex"):
            msg, sig = bytes.fromhex(fv["message_hex"]), bytes.fromhex(fv["signature_hex"])
            try:
                fields = parse_verdict_message(msg)
            except ValueError:
                fields = None
            settler = s.settler.public
            ok = ed25519_verify(settler, msg, sig)
            matches = bool(fields) and (fields["policy"] == pol.get("policy")
                                        and fields["verdict"] == fv["verdict"] and fields["code"] == int(fv["code"] or 0)
                                        and fields["decided_at"] == fv["decided_at"]
                                        and fields["evidence_commit"] == fv["evidence_commit"]
                                        and fields["program_id"] == str(s.pid))
            signed = {"domain": "LIFELINE_VERDICT_V1", "message_hex": fv["message_hex"],
                      "signature_hex": fv["signature_hex"], "settler_pubkey": s.settler.pubkey_b58,
                      "signature_valid": ok, "fields": fields, "fields_match_record": matches,
                      "posted_onchain": bool(fv.get("posted")), "settle_tx": fv.get("tx_sig"),
                      "check_it": "ed25519 verify(settler_pubkey, message, signature); the program checked the same "
                                  "bytes in settle_policy (Ed25519 instruction before it)"}
        ev_block = None
        if evidence is not None:
            dec = evidence.get("decision") or {}
            ev_block = {
                "url": f"{base}/v1/policies/{idn}/evidence", "commit": pol.get("evidence_commit"),
                "commit_matches": evidence_commit_of(evidence).hex() == pol.get("evidence_commit"),
                "schema": evidence.get("schema"),
                "decision": {k: dec.get(k) for k in ("verdict", "code", "code_name", "trigger_kind", "trigger_at",
                                                     "decided_at", "notes", "note_text", "provisional")},
                "trigger_episodes": (evidence.get("trigger") or {}).get("episodes") or [],
                "checks": _checks_public(evidence),
                "completeness": {k: (evidence.get("completeness") or {}).get(k)
                                 for k in ("ohlcv_weight_ppm", "trades_complete", "attempt", "final_attempt")},
            }
        code = int(pol.get("verdict_code") or 0)
        cn = C.BY_NUM.get(code)
        chain = s.chain
        doc = {
            "policy": pol.get("policy_pda"), "quote_id": pol["quote_id"], "label": label,
            "replay": label == "REPLAY", "house": label == "HOUSE",
            "replay_note": "REPLAY: a real onchain policy judged on a historical window; excluded from live statistics"
                           if label == "REPLAY" else None,
            "house_note": "HOUSE: shadow quote, never bought; settled offchain by the same resolver, never posted"
                          if label == "HOUSE" else None,
            "status": pol.get("status"), "settled": settled,
            "mint": pol.get("mint"), "symbol": q.get("symbol"), "buyer": pol.get("buyer"), "tier": pol.get("tier"),
            "cover_usdc": pol.get("cover_usdc"), "premium_usdc": pol.get("premium_usdc"),
            "start_ts": pol.get("start_ts"), "end_ts": pol.get("end_ts"), "flags": pol.get("flags"),
            "verdict": pol.get("verdict") if settled else None, "code": code if settled else None,
            "code_name": (cn.name if cn else None) if settled and code else None,
            "code_text": (cn.text if cn else None) if settled and code else None,
            "rule_version": pol.get("rule_version"), "decided_at": pol.get("decided_at"),
            "evidence_commit": pol.get("evidence_commit"), "terms_commit": pol.get("terms_commit"),
            "terms_revealed": bool(pv.get("terms")),
            "terms_match_commit": (pv.get("terms") or {}).get("matches_commit"),
            "signed_verdict": signed, "evidence": ev_block, "named_wallets": _named_wallets(evidence),
            "attempts": [{"attempt": v.get("attempt"), "verdict": v.get("verdict"), "code": v.get("code"),
                          "decided_at": v.get("decided_at"), "posted": bool(v.get("posted"))}
                         for v in pv.get("verdicts") or []],
            "chain": {"cluster": getattr(chain, "cluster", None), "program_id": str(s.pid),
                      "policy_account_url": chain.explorer_address(pol["policy_pda"]) if pol.get("policy_pda") else None,
                      "buy_tx": pol.get("buy_tx"), "buy_tx_url": pol.get("buy_tx_url"),
                      "settle_tx": pol.get("settle_tx"), "settle_tx_url": pol.get("settle_tx_url")},
            "verify": {"url": f"{base}{PREFIX}/policies/{idn}/verify",
                       "command": f"uv run lifeline verify {idn} --api {base}"},
            "links": {"page": f"{base}/policy/{idn}", "record": f"{base}/v1/policies/{idn}",
                      "terms": f"{base}/v1/policies/{idn}/terms", "evidence": f"{base}/v1/policies/{idn}/evidence",
                      "reserve_samples": f"{base}/v1/policies/{idn}/reserve-samples"},
        }
        if evidence is not None:
            doc["data_attribution"] = ATTRIBUTION
        if not settled:
            doc["pending"] = ("decided, waiting for the verdict transaction" if pol.get("verdict")
                              else "not settled yet: the verdict, evidence and terms are published at settlement")
        return doc, settled

    @router.get(PREFIX + "/policies/{ident}", summary="One policy and its verdict",
                description="Verdict, code, the signed LIFELINE_VERDICT_V1 message (parsed fields, settler signature "
                            "checked here), evidence commit and URL, the wallets the fired checks name, chain links "
                            "and the REPLAY / HOUSE label. `ident` is the Policy PDA or the quote id.")
    def get_policy(request: Request, ident: str):
        def run(r: Request) -> Response:
            doc, settled = policy_doc(public_base(r), ident)
            return _json(r, doc, cache="public, max-age=60" if settled else "no-cache")
        return guarded("read", run)(request)

    # ------------------------------------------------------------------------------------------ verify
    def run_verify(request: Request, ident: str) -> Response:
        s = svc()
        pv = s.policy_view(ident)
        pol = pv.get("policy")
        if not pol:
            raise Fail(404, "no policy for this id", exit_code=2)
        if pol.get("house"):
            raise Fail(422, "HOUSE shadow policies are never posted onchain; there is no Policy account to verify",
                       exit_code=2)
        if pol.get("status") == "active":
            raise Fail(409, f"not settled yet: policy {pol.get('policy_pda') or ident} is Active; its TermsDoc is "
                            "revealed with the verdict, so verify becomes available after settlement", exit_code=3)
        key = (pol.get("policy_pda") or pol["quote_id"], pol.get("evidence_commit"), pol.get("status"))
        hit = verify_cache.get(key)
        if hit is None:
            _raise_cached_failure(key)
            # one verify at a time: it re-fetches market data and may scan wallets over RPC
            if not verify_lock.acquire(timeout=0.5):
                raise Fail(503, "a verify is already running on this server; retry shortly", {"Retry-After": "15"},
                           retry_after_s=15)
            try:
                hit = verify_cache.get(key)
                if hit is None:
                    _raise_cached_failure(key)
                    lim_ = get_limiter()
                    if lim_.has("verify_all"):              # server-wide cap on verifies that spend market data
                        wait = lim_.take("verify_all", "*")
                        if wait:
                            secs = max(1, int(wait + 0.999))
                            raise Fail(429, "rate limit: the server-wide verify budget is used up; retry later or run "
                                            "`lifeline verify` yourself", {"Retry-After": str(secs)},
                                       retry_after_s=secs)
                    try:
                        hit = _do_verify(s, key[0])
                    except Fail as e:
                        if e.status != 503:                 # 503 = not configured here; nothing was spent
                            if len(verify_failed) > 1024:
                                verify_failed.clear()
                            verify_failed[key] = (time.monotonic() + (60 if e.status == 409 else FAIL_TTL_S), e)
                        raise
                    if len(verify_cache) > 4096:
                        verify_cache.clear()
                    verify_cache[key] = hit
            finally:
                verify_lock.release()
            out = dict(hit, cached=False)
        else:
            out = dict(hit, cached=True)
        return _json(request, out, cache="public, max-age=300")

    def _raise_cached_failure(key: tuple) -> None:
        f = verify_failed.get(key)
        if f is None:
            return
        expires, e = f
        left = expires - time.monotonic()
        if left <= 0:
            verify_failed.pop(key, None)
            return
        secs = max(1, int(left + 0.999))
        raise Fail(e.status, e.message, {**e.headers, "Retry-After": str(secs)}, **{**e.extra, "cached": True,
                                                                                    "retry_after_s": secs})

    def _do_verify(s: Any, ident: str) -> dict:
        from ..resolver.verify import NotSettledError, VerifyError, verify_policy
        try:
            deps = verify_deps(s)
        except BaseException as e:  # noqa: BLE001  (the CLI helpers exit with SystemExit when a key is missing)
            if isinstance(e, (KeyboardInterrupt, GeneratorExit)):
                raise
            log.warning("server verify is not configured: %s", type(e).__name__)
            raise Fail(503, "server-side verify is not configured on this server; run `lifeline verify` yourself",
                       exit_code=2) from None
        t0 = clock()
        try:
            res = verify_policy(ident, cg=deps.get("cg"), rpc_mainnet=deps.get("rpc_mainnet"),
                                rpc_devnet=deps.get("rpc_devnet"), api_base="inproc://lifeline",
                                get=_inproc_get(svc), collect_kw=deps.get("collect_kw") or {})
        except NotSettledError as e:
            raise Fail(409, f"not settled yet: {e}", exit_code=3) from None
        except VerifyError as e:
            raise Fail(404 if "not found" in str(e) else 422, str(e)[:300], exit_code=2) from None
        except Exception as e:  # noqa: BLE001
            log.warning("server verify %s failed: %s", ident, str(e)[:200])
            raise Fail(502, f"verify failed: {type(e).__name__}: {str(e)[:200]}", exit_code=2) from None
        rc = res.recomputed
        if (not res.match and rc is not None and getattr(rc.verdict, "name", "") == "DELAY"
                and str((res.published or {}).get("verdict") or "") != "DELAY"):
            # the re-run could not collect complete data (a source failed or is rate-limited): inconclusive, which is
            # not the same as a mismatch, so it is reported as an error (exit 2) and not as MISMATCH
            cn = C.BY_NUM.get(int(rc.code or 0))
            raise Fail(502, "verify inconclusive: the re-run could not collect complete market data (recomputed "
                            f"DELAY {rc.code} {cn.name if cn else ''}); this is not a mismatch, retry later or run "
                            "`lifeline verify` yourself", exit_code=2, recomputed=rc.summary(),
                       data_attribution=ATTRIBUTION)
        checks = [{"name": n, "result": "N/A" if ok is None else ("MATCH" if ok else "MISMATCH"), "detail": d}
                  for n, ok, d in res.checks]
        decisive = any(ok is not None for _, ok, _ in res.checks)
        result = "MATCH" if res.match else "MISMATCH"
        label = result if (not res.match or res.anchored) else \
            "MATCH (UNANCHORED: the Policy account was not read; published values come from the API only)"
        return {"policy": res.policy, "result": result if decisive else "ERROR", "label": label,
                "anchored": res.anchored, "exit_code": (0 if res.match else 1) if decisive else 2,
                "checks": checks, "published": res.published,
                "recomputed": res.recomputed.summary() if res.recomputed else None,
                "evidence_diff": res.diff, "verified_at": int(clock()), "elapsed_s": round(clock() - t0, 2),
                "rule_version": R.RULE_VERSION,
                "independence": "Run on the Lifeline server with its own CoinGecko key and RPC. For a check that "
                                "does not trust this server, run `uv run lifeline verify <policy> --api <base>` "
                                "with your own COINGECKO_API_KEY and SOLANA_MAINNET_RPC.",
                "data_attribution": ATTRIBUTION}

    @router.get(PREFIX + "/policies/{ident}/verify", summary="Re-run Fair Settle for a policy (server-side)",
                description="Runs the same check as `lifeline verify` (lifeline/resolver/verify.py) on this server: "
                            "reads the Policy account on the program cluster, re-hashes the revealed TermsDoc and the "
                            "published evidence, re-collects market data as of `decided_at`, re-runs the resolver and "
                            "returns MATCH / MISMATCH per check with the recomputed values. Results are cached per "
                            "(policy, evidence_commit, status). An Active policy answers 409 `not settled yet` "
                            "(the CLI's exit code 3). Rate-limited more tightly than the reads.")
    def get_verify(request: Request, ident: str):
        return guarded("verify", lambda r: run_verify(r, ident))(request)

    @router.options(PREFIX + "/{rest:path}", include_in_schema=False)
    def preflight(rest: str):
        return Response(status_code=204, headers={**CORS, "Access-Control-Allow-Methods": "GET, OPTIONS",
                                                  "Access-Control-Allow-Headers": "If-None-Match, Accept, Content-Type",
                                                  "Access-Control-Max-Age": "86400"})

    # ------------------------------------------------------------------------------------------ /api page
    @router.get("/api", response_class=HTMLResponse, include_in_schema=False)
    def api_page(request: Request):
        from .pages import TEMPLATES, _base_ctx
        s = svc()
        ctx = _base_ctx(s, "api")
        ctx.update(api_page_context(s, public_base(request), rules_doc, verdicts_data, policy_doc))
        ctx["paths"] = sorted(set(route_paths(request.app.routes)))
        ctx["blink_routes"] = sorted({(m, p) for m, p in route_paths(request.app.routes, methods=True)
                                      if p == "/actions.json" or p.startswith("/api/actions")}, key=lambda x: (x[1], x[0]))
        rate, burst = get_limiter().buckets["read"]
        vrate, vburst = get_limiter().buckets["verify"]
        num = lambda x: int(x) if float(x).is_integer() else round(x, 2)  # noqa: E731
        ctx["limits"] = {"read_per_min": num(round(rate * 60, 2)), "read_burst": int(burst),
                         "verify_per_hour": num(round(vrate * 3600, 2)), "verify_burst": int(vburst)}
        return TEMPLATES.TemplateResponse(request, "api.html", ctx)

    router.rules_doc = rules_doc            # type: ignore[attr-defined]  (used by tests and the page)
    return router


# ============================================================================================ /api page data
def route_paths(routes: list, prefix: str = "", *, methods: bool = False) -> list:
    """Every path the app serves. FastAPI >= 0.16x keeps included routers as lazy `_IncludedRouter` nodes, so walk
    them (with their include prefix) instead of reading `app.routes` flat."""
    out: list[str] = []
    for r in routes:
        orig = getattr(r, "original_router", None)
        if orig is not None:
            ctx = getattr(r, "include_context", None)
            out += route_paths(orig.routes, prefix + (getattr(ctx, "prefix", "") or ""), methods=methods)
        elif getattr(r, "path", None) is not None:
            if not methods:
                out.append(prefix + r.path)
                continue
            for m in sorted(set(getattr(r, "methods", None) or ()) - {"HEAD", "OPTIONS"}):
                out.append((m, prefix + r.path))
    return out


def _pretty(data: Any, limit: int = 60) -> str:
    lines = json.dumps(data, indent=2, sort_keys=False, default=str).splitlines()
    if len(lines) > limit:
        lines = lines[:limit] + ["  …"]
    return "\n".join(lines)


def api_page_context(s: Any, base: str, rules_doc: Callable, verdicts_data: Callable,
                     policy_doc: Callable) -> dict:
    """Live example responses for the /api page, from this backend's own data at request time."""
    rules = rules_doc(base)
    rules_example = {k: rules[k] for k in ("rule_version", "cluster", "program_id", "settler_pubkey")}
    rules_example["triggers"] = [{k: t[k] for k in ("kind", "threshold_ppm")} for t in rules["triggers"]]
    rules_example["manipulation_checks"] = [{"code": c["code"], "name": c["name"], "fires_when": c["fires_when"]}
                                            for c in rules["manipulation_checks"]]
    rules_example["refuse_precedence"] = rules["refuse_precedence"]
    rows = s.db.all("""SELECT p.quote_id, p.policy_pda, p.verdict, p.verdict_code, p.status, COALESCE(q.flags,0) flags
                       FROM policies p LEFT JOIN quotes q ON q.quote_id=p.quote_id
                       WHERE p.house=0 AND p.verdict IS NOT NULL AND p.verdict!='DELAY' AND p.status!='active'
                       ORDER BY (p.verdict='REFUSE') DESC, p.decided_at DESC LIMIT 1""")
    example_policy, policy_example = None, None
    if rows:
        example_policy = rows[0]["policy_pda"] or rows[0]["quote_id"]
        try:
            doc, _ = policy_doc(base, example_policy)
            keep = ("policy", "label", "status", "verdict", "code", "code_name", "rule_version", "decided_at",
                    "evidence_commit", "named_wallets")
            policy_example = {k: doc.get(k) for k in keep}
            if doc.get("signed_verdict"):
                sv = doc["signed_verdict"]
                policy_example["signed_verdict"] = {"signature_valid": sv["signature_valid"],
                                                    "fields_match_record": sv["fields_match_record"],
                                                    "posted_onchain": sv["posted_onchain"]}
            policy_example["named_wallets"] = (policy_example.get("named_wallets") or [])[:3]
            if doc.get("data_attribution"):
                policy_example["data_attribution"] = doc["data_attribution"]["text"]
        except Exception:  # noqa: BLE001
            policy_example = None
    verdicts_example = None
    try:
        data = verdicts_data(base, {"limit": "3"})
        verdicts_example = {"count": data["count"], "next_cursor": data["next_cursor"],
                            "items": [{k: it[k] for k in ("policy", "label", "verdict", "code", "code_name",
                                                          "decided_at")} for it in data["items"]]}
    except Exception:  # noqa: BLE001
        verdicts_example = None
    stats = s.db.one("""SELECT COUNT(*) n, SUM(COALESCE(q.flags,0) & 1) replay FROM policies p
                        LEFT JOIN quotes q ON q.quote_id=p.quote_id
                        WHERE p.house=0 AND p.verdict IS NOT NULL AND p.verdict!='DELAY' AND p.status!='active'""")
    return {"base": base, "public_url_set": bool(os.environ.get("LIFELINE_PUBLIC_URL", "").strip()),
            "rules_json": _pretty(rules_example, 80), "verdicts_json": _pretty(verdicts_example, 60)
            if verdicts_example else None, "policy_json": _pretty(policy_example, 70) if policy_example else None,
            "example_policy": example_policy, "settled_onchain": int(stats["n"] or 0),
            "settled_replay": int(stats["replay"] or 0), "rules": rules, "as_of": int(time.time()),
            "attribution": ATTRIBUTION}


# ============================================================================================ registration
def register_resolver_api(app: FastAPI, svc: Callable[[], Any], **kw: Any) -> APIRouter:
    router = build_router(svc, **kw)
    app.include_router(router)
    tags = [t for t in (app.openapi_tags or []) if t.get("name") != TAG]
    app.openapi_tags = tags + [{"name": TAG, "description": TAG_DESCRIPTION}]
    app.openapi_schema = None           # regenerate /openapi.json with the tag text
    return router
