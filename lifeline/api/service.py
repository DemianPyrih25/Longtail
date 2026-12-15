"""The backend service logic (no HTTP here): quotes, policies, settlement, book commits, house book.

Every public step is a plain method taking `now`, so tests drive it deterministically and the
FastAPI app (app.py) only wraps it with routes and background loops.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from decimal import Decimal
from typing import Any, Callable

from solders.pubkey import Pubkey

from .. import codes as C
from ..codec.canonical import canonical_json, dec, sha256, terms_commit
from ..codec.keys import Signer
from ..codec.merkle import leaf_hash, merkle_proof, merkle_root, verify_proof
from ..codec.messages import FLAG_BONDED, QuoteFields, Signed, VerdictFields, sign_quote, sign_verdict, uuid7
from .. import cluster
from ..codec.pda import book_pda, policy_pda, to_pubkey
from .adapters import ReserveReader, Resolver
from .db import DB
from .pricing_adapter import Priced
from .replay import is_replay, replay_as_of

log = logging.getLogger("lifeline.service")

KIND_QUOTE, KIND_POLICY, KIND_VERDICT = 1, 2, 3
KIND_NAMES = {1: "quotes", 2: "policies", 3: "verdicts"}
TIER_NUM = {"core": 0, "frontier": 1}

SETTLE_LAG_S = 15 * 60            # wait after end_ts before the final decision (hourly candles settle)
IN_WINDOW_CHECK_S = 30 * 60       # real policies: trigger check cadence inside the window
DELAY_RETRY_S = 30 * 60           # CONTRACTS 3.2: DELAY retried offchain, 30 min apart, max 6 attempts
POST_RETRY_S = 5 * 60
EXPIRE_GRACE_S = 21_600
FAUCET_AMOUNT = 1_000 * 1_000_000
FAUCET_COOLDOWN_S = 24 * 3600
FAUCET_GLOBAL_PER_HOUR = 60
HOUSE_BUYER = "11111111111111111111111111111111"   # house quotes are for nobody: the system program id
HOUSE_COVER = 100 * 1_000_000                       # $100 notional per house quote
SAMPLE_REAL_S = 5 * 60
SAMPLE_HOUSE_S = 30 * 60
WINDOW_S = 86_400
DISCOVER_AFTER_S = 30             # an unconfirmed quote is looked up onchain once it has expired + this
DISCOVER_GIVEUP_S = 120           # no Policy account by expires_at + this: the quote lapsed unbought
ONCHAIN_STATUS = {1: "payout", 2: "no_event", 3: "refused", 4: "claimed", 5: "expired"}

IN_WINDOW_REFUSALS = {301, 302}   # R_INELIGIBLE_BUYER, R_POSITION_EXITED
STATUS_BY_VERDICT = {"PAYOUT": "payout", "NO_EVENT": "no_event", "REFUSE": "refused"}


class ApiFailure(Exception):
    def __init__(self, status: int, message: str, **extra: Any):
        super().__init__(message)
        self.status = status
        self.message = message
        self.extra = extra


def house_policy_key(quote_id: str) -> Pubkey:
    """Stand-in 'policy' key signed into shadow (HOUSE) verdict messages. It is a hash, not a PDA, so a
    house verdict can never be posted against a real Policy account. Never sent onchain."""
    return Pubkey.from_bytes(sha256(b"LIFELINE_HOUSE_POLICY" + uuid.UUID(quote_id).bytes))


class Service:
    def __init__(self, db: DB, chain: Any, price: Callable[..., Priced], pricing: Signer, settler: Signer, *,
                 resolver: Resolver | None = None, reserves: ReserveReader | None = None,
                 cg_factory: Callable[[], Any] | None = None, rpc_factory: Callable[[], Any] | None = None,
                 house_candidates: Callable[[int], list[str]] | None = None):
        self.db = db
        self.chain = chain
        self.price = price
        self.pricing = pricing
        self.settler = settler
        self.resolver = resolver if resolver is not None else Resolver()
        self.reserves = reserves if reserves is not None else ReserveReader()
        self._cg_factory = cg_factory
        self._rpc_factory = rpc_factory
        self._cg = None
        self._rpc = None
        self.house_candidates = house_candidates
        self.house_disabled = False
        self._settle_lock = threading.Lock()     # the loop and /v1/admin/settle-now never decide concurrently
        self._commit_lock = threading.Lock()

    # ------------------------------------------------------------------ lazy clients
    def cg(self) -> Any:
        if self._cg is None and self._cg_factory:
            self._cg = self._cg_factory()
        return self._cg

    def mainnet_rpc(self) -> Any:
        if self._rpc is None and self._rpc_factory:
            self._rpc = self._rpc_factory()
        return self._rpc

    @property
    def pid(self):
        return self.chain.pid

    # ------------------------------------------------------------------ book records
    def _add_record(self, rid: str, kind: int, created_at: int, record: dict) -> None:
        self.db.insert("book_records", {"id": rid, "kind": kind, "created_at": created_at,
                                        "record_json": canonical_json(record).decode("utf-8"),
                                        "leaf_hex": leaf_hash(record).hex()}, or_ignore=True)

    # ------------------------------------------------------------------ quotes
    def create_quote(self, mint: str, buyer: str, cover_usdc: int, *, now: int, house: bool = False) -> dict:
        try:
            to_pubkey(mint)
            to_pubkey(buyer)
        except Exception:  # noqa: BLE001
            raise ApiFailure(400, "mint and buyer must be base58 public keys") from None
        if not 0 < int(cover_usdc) <= 10**15:
            raise ApiFailure(400, "cover_usdc must be a positive raw USDC amount (6 decimals)")
        p = self.price(mint, buyer, int(cover_usdc), now=now)
        stub = bool(getattr(p, "stub", False))
        if not p.ok:
            qid = str(uuid7(now * 1000))
            row = {"quote_id": qid, "created_at": now, "mint": mint, "buyer": buyer, "tier": None,
                   "cover_usdc": int(cover_usdc), "premium_usdc": None, "hazard": p.hazard, "hazard_upper": None,
                   "model_version": p.model_version, "flags": 0, "house": int(house), "stub": int(stub),
                   "status": "refused", "refusal_code": p.refusal_code, "refusal_text": p.refusal_text,
                   "issued_at": now, "expires_at": None, "breakdown_json": json.dumps(p.breakdown, default=str)}
            self.db.insert("quotes", row)
            self._add_record(f"q:{qid}", KIND_QUOTE, now, self._quote_record(row))
            c = C.BY_NUM.get(p.refusal_code or 0)
            return {"ok": False, "quote_id": qid, "house": house, "stub": stub,
                    "refusal": {"code": p.refusal_code, "name": c.name if c else None,
                                "text": p.refusal_text or C.describe(p.refusal_code)}, "breakdown": p.breakdown}
        if p.terms_doc is None:
            raise ApiFailure(500, "pricing returned no terms document")
        tier = p.tier if p.tier in TIER_NUM else "core"
        vault = self.chain.vault_of(TIER_NUM[tier])
        # P1 creator bonds: a token with free bond capital is sold only through buy_policy_bonded (flag BONDED,
        # signed). House quotes are never bought, so they are not flagged.
        bond = None if house else self._bond_for_quote(mint, TIER_NUM[tier], p.cover_usdc)
        flags = p.flags | (FLAG_BONDED if bond and bond["for_cover"]["from_bond"] > 0 else 0)
        qf = QuoteFields(quote_id=p.quote_id, buyer=buyer, token_mint=mint, vault=vault, cover_usdc=p.cover_usdc,
                         premium_usdc=p.premium_usdc, issued_at=p.issued_at, expires_at=p.expires_at,
                         terms_commit=p.terms_commit or terms_commit(p.terms_doc), flags=flags,
                         model_version=p.model_version)
        signed = sign_quote(qf, self.pricing, self.pid, cluster.genesis())
        qid = str(uuid.UUID(bytes=p.quote_id))
        row = {"quote_id": qid, "created_at": now, "mint": mint, "buyer": buyer, "tier": tier, "symbol": p.symbol,
               "cover_usdc": p.cover_usdc, "premium_usdc": p.premium_usdc, "hazard": p.hazard,
               "hazard_upper": p.hazard_upper, "model_version": p.model_version, "flags": flags,
               "house": int(house), "stub": int(stub), "status": "quoted", "issued_at": p.issued_at,
               "expires_at": p.expires_at, "terms_json": json.dumps(p.terms_doc),
               "terms_commit": qf.terms_commit.hex(), "message_hex": signed.message.hex(),
               "signature_hex": signed.signature.hex(), "breakdown_json": json.dumps(p.breakdown, default=str)}
        self.db.insert("quotes", row)
        self._add_record(f"q:{qid}", KIND_QUOTE, now, self._quote_record(row))
        tx_b64, tx_error = None, None
        if house:
            self._open_shadow_policy(row, vault)
        else:
            try:
                tx_b64 = self.chain.buy_tx(qf, signed)
            except Exception as e:  # noqa: BLE001
                tx_error = str(e)[:300]
        return {
            "ok": True, "quote_id": qid, "house": house, "stub": stub,
            "quote": {"mint": mint, "buyer": buyer, "tier": tier, "vault": str(vault), "symbol": p.symbol,
                      "cover_usdc": p.cover_usdc, "premium_usdc": p.premium_usdc, "window_secs": 86_400,
                      "issued_at": p.issued_at, "expires_at": p.expires_at, "hazard": p.hazard,
                      "hazard_upper": p.hazard_upper, "model_version": p.model_version, "flags": flags,
                      "terms_commit": qf.terms_commit.hex(), "bond": bond},
            "breakdown": p.breakdown,
            "signed": {"message_hex": signed.message.hex(), "signature_hex": signed.signature.hex(),
                       "pricing_pubkey": self.pricing.pubkey_b58, "program_id": str(self.pid)},
            "transaction": tx_b64, "transaction_error": tx_error,
            "policy_pda": None if house else str(policy_pda(p.quote_id, self.pid)[0]),
        }

    def _bond_for_quote(self, mint: str, tier: int, cover: int) -> dict | None:
        """The token's bond as the quote will use it (docs/CONTRACTS.md section 8), or None when the token has
        no bond or the chain cannot be read (then the quote is not flagged BONDED and buy_policy is used)."""
        read = getattr(self.chain, "bond", None)
        if read is None:
            return None
        try:
            b = read(mint)
            if not b:
                return None
            cap = next((int(v["per_token_cap_usdc"]) for v in self.chain.vaults() if int(v["tier"]) == tier), 0)
        except Exception as e:  # noqa: BLE001
            log.warning("bond read failed for %s: %s", mint, str(e)[:160])
            return None
        from ..bonds import bond_summary
        return bond_summary(b, cap, cover)

    @staticmethod
    def _quote_record(row: dict) -> dict:
        return {"type": "quote", "quote_id": row["quote_id"], "issued_at": row.get("issued_at") or row["created_at"],
                "mint": row["mint"], "buyer": row["buyer"], "tier": row.get("tier"),
                "cover_usdc": row.get("cover_usdc"), "premium_usdc": row.get("premium_usdc"),
                "hazard": row.get("hazard"), "hazard_upper": row.get("hazard_upper"),
                "model_version": row.get("model_version"), "flags": row.get("flags") or 0,
                "house": bool(row.get("house")), "stub": bool(row.get("stub")), "status": row["status"],
                "refusal_code": row.get("refusal_code"), "terms_commit": row.get("terms_commit"),
                "pricing_signature": row.get("signature_hex")}

    def _open_shadow_policy(self, q: dict, vault: Any) -> None:
        start = int(q["issued_at"])
        row = {"quote_id": q["quote_id"], "policy_pda": None, "buyer": q["buyer"], "mint": q["mint"],
               "vault": str(vault), "tier": q["tier"], "cover_usdc": q["cover_usdc"],
               "premium_usdc": q["premium_usdc"], "start_ts": start, "end_ts": start + 86_400, "house": 1,
               "status": "active", "confirmed_at": start, "next_attempt_at": start + 86_400 + SETTLE_LAG_S}
        self.db.insert("policies", row)
        self._add_record(f"p:{q['quote_id']}", KIND_POLICY, start, self._policy_record(row))

    @staticmethod
    def _policy_record(row: dict) -> dict:
        return {"type": "policy", "quote_id": row["quote_id"], "policy": row.get("policy_pda"),
                "buyer": row["buyer"], "mint": row["mint"], "vault": row["vault"], "tier": row.get("tier"),
                "cover_usdc": row["cover_usdc"], "premium_usdc": row["premium_usdc"], "start_ts": row["start_ts"],
                "end_ts": row["end_ts"], "house": bool(row.get("house")), "buy_tx": row.get("buy_tx"),
                **({"replay": True} if row.get("replay") else {})}

    # ------------------------------------------------------------------ purchase confirmation
    def confirm_policy(self, quote_id: str, tx_sig: str, *, now: int) -> dict:
        q = self.db.one("SELECT * FROM quotes WHERE quote_id=?", [quote_id])
        if not q or q["status"] not in ("quoted", "bought"):
            raise ApiFailure(404, "unknown or refused quote")
        if q["house"]:
            raise ApiFailure(400, "house quotes cannot be bought")
        existing = self.db.one("SELECT buy_tx FROM policies WHERE quote_id=?", [quote_id])
        if existing and existing["buy_tx"]:
            return self.policy_view(quote_id)
        try:
            pol = self.chain.verify_purchase(tx_sig, uuid.UUID(quote_id).bytes)
        except Exception as e:  # noqa: BLE001
            if existing:   # already discovered onchain by the settler; the tx just could not be checked
                return self.policy_view(quote_id)
            raise ApiFailure(409, f"purchase not verified onchain: {str(e)[:200]}") from None
        if not self._policy_matches_quote(pol, q):
            raise ApiFailure(409, "onchain policy does not match the quote")
        if existing:       # discovered earlier without a tx: attach the verified buy tx
            self.db.update("policies", "quote_id", quote_id, {"buy_tx": tx_sig})
            return self.policy_view(quote_id)
        self._insert_policy(q, pol, tx_sig, now)
        return self.policy_view(quote_id)

    @staticmethod
    def _policy_matches_quote(pol: dict, q: dict) -> bool:
        return (pol["buyer"] == q["buyer"] and pol["token_mint"] == q["mint"] and int(pol["cover"]) == q["cover_usdc"]
                and int(pol["premium"]) == q["premium_usdc"] and pol["terms_commit"] == q["terms_commit"])

    def _insert_policy(self, q: dict, pol: dict, tx_sig: str | None, now: int) -> dict:
        quote_id = q["quote_id"]
        start = int(pol["start_ts"])
        row = {"quote_id": quote_id, "policy_pda": pol["pubkey"], "buyer": pol["buyer"], "mint": pol["token_mint"],
               "vault": pol["vault"], "tier": q["tier"], "cover_usdc": int(pol["cover"]),
               "premium_usdc": int(pol["premium"]), "start_ts": start, "end_ts": int(pol["end_ts"]),
               "house": 0, "buy_tx": tx_sig, "confirmed_at": now, "status": "active",
               "next_attempt_at": now if is_replay(q) else start + IN_WINDOW_CHECK_S}
        self.db.insert("policies", row, or_ignore=True)
        self.db.update("quotes", "quote_id", quote_id, {"status": "bought"})
        self._add_record(f"p:{quote_id}", KIND_POLICY, now, self._policy_record(dict(row, replay=is_replay(q))))
        return row

    def _discover_unconfirmed(self, now: int, limit: int = 50) -> list[dict]:
        """Policies bought onchain whose buyer never called /v1/policies/confirm: the Policy PDA is derived
        from the quote id, so one getAccountInfo per expired, unconfirmed quote finds them."""
        out = []
        rows = self.db.all("""SELECT * FROM quotes WHERE house=0 AND status='quoted' AND expires_at IS NOT NULL
                              AND expires_at < ? AND quote_id NOT IN (SELECT quote_id FROM policies)
                              ORDER BY expires_at LIMIT ?""", [now - DISCOVER_AFTER_S, limit])
        for q in rows:
            try:
                pol = self.chain.policy(uuid.UUID(q["quote_id"]).bytes)
            except Exception as e:  # noqa: BLE001
                log.warning("policy lookup %s failed: %s", q["quote_id"], str(e)[:200])
                continue
            if pol is None:
                if now > int(q["expires_at"]) + DISCOVER_GIVEUP_S:
                    self.db.update("quotes", "quote_id", q["quote_id"], {"status": "lapsed"})
                continue
            if not self._policy_matches_quote(pol, q):   # cannot happen with a valid signed quote; never settle it
                log.error("onchain policy for quote %s does not match the quote", q["quote_id"])
                self.db.update("quotes", "quote_id", q["quote_id"], {"status": "mismatch"})
                continue
            self._insert_policy(q, pol, None, now)
            out.append({"quote_id": q["quote_id"], "discovered": True, "policy": pol["pubkey"]})
        return out

    # ------------------------------------------------------------------ views
    def policy_view(self, ident: str) -> dict:
        p = self.db.one("SELECT * FROM policies WHERE quote_id=? OR policy_pda=?", [ident, ident])
        q = self.db.one("SELECT * FROM quotes WHERE quote_id=?", [p["quote_id"] if p else ident])
        if not p and not q:
            raise ApiFailure(404, "unknown policy or quote")
        out: dict[str, Any] = {"quote": self._public_quote(q) if q else None, "policy": None, "verdicts": [],
                               "terms": None}
        if p:
            pol = {k: p[k] for k in ("quote_id", "policy_pda", "buyer", "mint", "vault", "tier", "cover_usdc",
                                     "premium_usdc", "start_ts", "end_ts", "status", "verdict", "verdict_code",
                                     "rule_version", "decided_at", "evidence_commit", "buy_tx", "settle_tx",
                                     "delay_count", "last_error")}
            pol["house"] = bool(p["house"])
            pol["verdict_text"] = C.describe(p["verdict_code"]) if p["verdict_code"] else None
            pol["buy_tx_url"] = self.chain.explorer_tx(p["buy_tx"]) if p["buy_tx"] else None
            pol["settle_tx_url"] = self.chain.explorer_tx(p["settle_tx"]) if p["settle_tx"] else None
            pol["policy"] = p["policy_pda"] or str(house_policy_key(p["quote_id"]))   # key the verdict signs
            pol["terms_commit"] = q["terms_commit"] if q else None
            pol["flags"] = (q["flags"] or 0) if q else 0
            pol["replay"] = is_replay(q)
            out["policy"] = pol
            vrows = self.db.all("SELECT * FROM verdicts WHERE quote_id=? ORDER BY id", [p["quote_id"]])
            out["verdicts"] = [self._public_verdict(v) for v in vrows]
            # TermsDoc is revealed only once the policy is decided (it holds the salt behind terms_commit)
            if (p["status"] != "active" or p["verdict"]) and q and q.get("terms_json"):
                terms = json.loads(q["terms_json"])
                tc = terms_commit(terms).hex()
                out["terms"] = {"doc": terms, "terms_commit": tc, "matches_commit": tc == q["terms_commit"]}
                pol["terms"] = terms
                final = [v for v in vrows if v["verdict"] != "DELAY"]
                if final:   # inputs `lifeline verify` needs to recompute the same verdict
                    pol["evidence"] = json.loads(final[-1]["evidence_json"]) if final[-1]["evidence_json"] else None
                    pol["reserve_samples"] = json.loads(final[-1]["samples_json"] or "[]")
            out["verify_command"] = f"lifeline verify {p['policy_pda'] or p['quote_id']}"
        return out

    @staticmethod
    def _public_quote(q: dict) -> dict:
        d = {k: q[k] for k in ("quote_id", "created_at", "mint", "buyer", "tier", "symbol", "cover_usdc",
                               "premium_usdc", "hazard", "hazard_upper", "model_version", "flags", "status",
                               "refusal_code", "refusal_text", "issued_at", "expires_at", "terms_commit",
                               "message_hex", "signature_hex")}
        d["house"] = bool(q["house"])
        d["stub"] = bool(q["stub"])
        try:
            d["breakdown"] = json.loads(q["breakdown_json"] or "{}")
        except ValueError:
            d["breakdown"] = {}
        return d

    @staticmethod
    def _public_verdict(v: dict) -> dict:
        d = {k: v[k] for k in ("attempt", "verdict", "code", "rule_version", "decided_at", "evidence_commit",
                               "message_hex", "signature_hex", "tx_sig", "posted")}
        d["code_text"] = C.describe(v["code"]) if v["code"] else None
        try:
            d["evidence"] = json.loads(v["evidence_json"]) if v["evidence_json"] else None
        except ValueError:
            d["evidence"] = None
        return d

    # ------------------------------------------------------------------ book
    def book(self, *, limit: int = 100, offset: int = 0, house: bool | None = None) -> dict:
        where, params = "", []
        if house is not None:
            where, params = "WHERE q.house=?", [int(house)]
        rows = self.db.all(f"""
            SELECT q.quote_id, q.created_at, q.mint, q.symbol, q.buyer, q.tier, q.cover_usdc, q.premium_usdc,
                   q.hazard, q.model_version, q.house, q.stub, q.flags, q.status AS quote_status, q.refusal_code,
                   p.policy_pda, p.status AS policy_status, p.start_ts, p.end_ts, p.verdict, p.verdict_code,
                   p.settle_tx, p.buy_tx
            FROM quotes q LEFT JOIN policies p ON p.quote_id = q.quote_id {where}
            ORDER BY q.created_at DESC, q.quote_id DESC LIMIT ? OFFSET ?""", [*params, limit, offset])
        for r in rows:
            r["house"] = bool(r["house"])
            r["stub"] = bool(r["stub"])
            r["replay"] = bool((r.pop("flags") or 0) & 1)
            c = C.BY_NUM.get(r["refusal_code"] or 0)
            r["refusal_name"] = c.name if c else None
            vc = C.BY_NUM.get(r["verdict_code"] or 0)
            r["verdict_code_name"] = vc.name if vc else None
        total = self.db.one(f"SELECT COUNT(*) n FROM quotes q {where}", params)["n"]
        return {"total": total, "rows": rows}

    def _stats_block(self, house: int, replay: bool = False) -> dict:
        rp = 1 if replay else 0
        settled = self.db.all("""SELECT p.status, p.cover_usdc, p.premium_usdc, q.hazard FROM policies p
                                 JOIN quotes q ON q.quote_id=p.quote_id
                                 WHERE p.house=? AND (COALESCE(q.flags,0) & 1)=? AND COALESCE(q.stub,0)=0
                                 AND p.status IN ('payout','no_event','refused','claimed')""", [house, rp])
        active = self.db.one("""SELECT COUNT(*) n, COALESCE(SUM(p.cover_usdc),0) c FROM policies p
                                JOIN quotes q ON q.quote_id=p.quote_id
                                WHERE p.house=? AND (COALESCE(q.flags,0) & 1)=? AND COALESCE(q.stub,0)=0
                                AND p.status='active'""",
                             [house, rp])
        hz = [Decimal(r["hazard"] or "0") for r in settled]
        is_event = [r["status"] in ("payout", "claimed") for r in settled]
        premium = sum(r["premium_usdc"] or 0 for r in settled)
        paid = sum(r["cover_usdc"] or 0 for r, e in zip(settled, is_event) if e)
        buckets = []
        edges = [Decimal("0"), Decimal("0.005"), Decimal("0.01"), Decimal("0.02"), Decimal("1.000001")]
        for lo, hi in zip(edges, edges[1:]):
            idx = [i for i, h in enumerate(hz) if lo <= h < hi]
            n, k = len(idx), sum(1 for i in idx if is_event[i])
            buckets.append({"lo": str(lo), "hi": str(min(hi, Decimal(1))), "n": n, "events": k,
                            "predicted_mean": dec(sum(hz[i] for i in idx) / n, 6) if n else None,
                            "observed_rate": dec(Decimal(k) / n, 6) if n else None})
        return {"settled": len(settled), "active": active["n"], "active_cover_usdc": active["c"],
                "expected_events": dec(sum(hz, Decimal(0)), 6), "observed_payouts": sum(is_event),
                "refused": sum(1 for r in settled if r["status"] == "refused"),
                "premium_usdc": premium, "payouts_usdc": paid, "underwriter_pnl_usdc": premium - paid,
                "loss_ratio": dec(Decimal(paid) / premium, 6) if premium else None, "calibration": buckets}

    def stats(self) -> dict:
        counts = self.db.one("""SELECT COUNT(*) quotes, SUM(status='refused') refused, SUM(house=1) house,
                                SUM(stub=1) stub FROM quotes""")
        commits = self.db.one("SELECT COUNT(*) n, SUM(status='onchain') onchain FROM book_commits")
        uncommitted = self.db.one("SELECT COUNT(*) n FROM book_records WHERE commit_seq IS NULL")["n"]
        return {"quotes": counts["quotes"] or 0, "refusals": counts["refused"] or 0,
                "house_quotes": counts["house"] or 0, "stub_quotes": counts["stub"] or 0,
                "policies": self.db.one("SELECT COUNT(*) n FROM policies p JOIN quotes q ON q.quote_id=p.quote_id "
                                        "WHERE p.house=0 AND (COALESCE(q.flags,0) & 1)=0")["n"],
                "live": self._stats_block(0), "house": self._stats_block(1),
                "replay": self._stats_block(0, replay=True),
                "stub": self._stub_block(),
                "book": {"commits": commits["n"] or 0, "onchain": commits["onchain"] or 0,
                         "records_uncommitted": uncommitted},
                "note": "premium_usdc is gross premium; underwriter P&L is before the protocol fee. HOUSE rows are "
                        "shadow quotes (no purchase) settled offchain by the same resolver; notional only. REPLAY rows are "
                        "real onchain policies on historical windows (demo of the PAYOUT/REFUSE paths), excluded "
                        "from the live statistics. STUB rows were priced by the temporary stub pricer, not the fitted "
                        "model: they stay on the book but are excluded from calibration and P&L (see `stub`)."}

    def _stub_block(self) -> dict:
        r = self.db.one("""SELECT COUNT(*) n, SUM(p.status='active') active,
                           SUM(p.status IN ('payout','no_event','refused','claimed')) settled,
                           SUM(p.status IN ('payout','claimed')) payouts FROM policies p
                           JOIN quotes q ON q.quote_id=p.quote_id WHERE COALESCE(q.stub,0)=1""")
        return {"quotes": self.db.one("SELECT COUNT(*) n FROM quotes WHERE COALESCE(stub,0)=1")["n"],
                "policies": r["n"] or 0, "active": r["active"] or 0, "settled": r["settled"] or 0,
                "observed_payouts": r["payouts"] or 0, "excluded_from_stats": True}

    @staticmethod
    def outcome_deadline(kind: int, records: list[dict]) -> int | None:
        """Earliest end of a 24h window that a forward record (quote or policy) in a commit speaks about.

        Anchoring a commit onchain before this time proves its records were fixed before any of those
        outcomes were known. Verdicts (outcomes themselves) and REPLAY records (historical windows) have none."""
        ends = []
        for rec in records:
            if kind == KIND_QUOTE and not (int(rec.get("flags") or 0) & 1):
                ends.append(int(rec.get("issued_at") or 0) + WINDOW_S)
            elif kind == KIND_POLICY and not rec.get("replay"):
                ends.append(int(rec["end_ts"]))
        return min(ends) if ends else None

    def _commit_deadline(self, seq: int, kind: int) -> int | None:
        recs = [json.loads(r["record_json"]) for r in
                self.db.all("SELECT record_json FROM book_records WHERE commit_seq=?", [seq])]
        return self.outcome_deadline(kind, recs)

    def _anchored_at(self, seq: int) -> int | None:
        try:
            acc = self.chain.book_commit(seq)
        except Exception:  # noqa: BLE001
            return None
        return int(acc["committed_at"]) if acc and acc.get("committed_at") else None

    def commits(self, limit: int = 20, *, now: int | None = None) -> list[dict]:
        now = int(time.time()) if now is None else now
        rows = self.db.all("SELECT * FROM book_commits ORDER BY seq DESC LIMIT ?", [limit])
        for r in rows:
            if r["outcome_deadline"] is None and r["kind"] != KIND_VERDICT:
                r["outcome_deadline"] = self._commit_deadline(r["seq"], r["kind"])
                if r["outcome_deadline"] is not None:
                    self.db.update("book_commits", "seq", r["seq"], {"outcome_deadline": r["outcome_deadline"]})
            if r["status"] == "onchain" and r["anchored_at"] is None:
                r["anchored_at"] = self._anchored_at(r["seq"])
                if r["anchored_at"] is not None:
                    self.db.update("book_commits", "seq", r["seq"], {"anchored_at": r["anchored_at"]})
            dl = r["outcome_deadline"]
            if dl is None:
                r["anchored_before_outcome"] = None            # verdicts / replays: not a forward claim
            elif r["anchored_at"] is not None:
                r["anchored_before_outcome"] = r["anchored_at"] < dl
            else:
                r["anchored_before_outcome"] = False if now >= dl else None   # None = not anchored yet, still in time
            r["kind_name"] = KIND_NAMES.get(r["kind"])
            r["tx_url"] = self.chain.explorer_tx(r["tx_sig"]) if r["tx_sig"] else None
            r["account_url"] = self.chain.explorer_address(r["book_pda"]) if r["book_pda"] else None
        return rows

    def proof(self, record_id: str) -> dict:
        rec = self.db.one("SELECT * FROM book_records WHERE id=?", [record_id])
        if not rec:
            raise ApiFailure(404, "unknown record id")
        out: dict[str, Any] = {"record_id": record_id, "kind": rec["kind"], "record": json.loads(rec["record_json"]),
                               "record_canonical": rec["record_json"], "leaf": rec["leaf_hex"], "committed": False}
        if rec["commit_seq"] is None:
            out["note"] = "not yet assigned to a commit (the committer runs every 10 minutes)"
            return out
        commit = self.db.one("SELECT * FROM book_commits WHERE seq=?", [rec["commit_seq"]])
        leaves = [bytes.fromhex(r["leaf_hex"]) for r in self.db.all(
            "SELECT leaf_hex FROM book_records WHERE commit_seq=? ORDER BY leaf_index", [rec["commit_seq"]])]
        proof = merkle_proof(leaves, rec["leaf_index"])
        root = merkle_root(leaves)
        if root.hex() != commit["root_hex"]:
            raise ApiFailure(500, "stored commit root does not match its records")
        out.update(committed=True, seq=commit["seq"], kind_name=KIND_NAMES[commit["kind"]],
                   leaf_index=rec["leaf_index"], proof=[x.hex() for x in proof], root=commit["root_hex"],
                   count=commit["count"], commit_status=commit["status"], book_pda=commit["book_pda"],
                   tx_sig=commit["tx_sig"], tx_url=self.chain.explorer_tx(commit["tx_sig"]) if commit["tx_sig"] else None,
                   verified_locally=verify_proof(bytes.fromhex(rec["leaf_hex"]), rec["leaf_index"], proof, root),
                   how_to_verify="leaf = sha256(0x00 || record_canonical); fold the proof bottom-up with "
                                 "node = sha256(0x01 || left || right), taking left/right from the bits of leaf_index; "
                                 "compare with `root` in the BookCommit account at book_pda (see docs/BOOK.md).")
        return out

    # ------------------------------------------------------------------ book committer
    def commit_book_once(self, *, now: int, max_leaves: int = 4096) -> list[dict]:
        with self._commit_lock:
            return self._commit_book_once(now=now, max_leaves=max_leaves)

    def _commit_book_once(self, *, now: int, max_leaves: int) -> list[dict]:
        done = []
        # 1. seal new records into new commits (one per kind); the root never changes after this
        for kind in (KIND_QUOTE, KIND_POLICY, KIND_VERDICT):
            with self.db.transaction() as c:
                rows = c.execute("SELECT id, created_at, leaf_hex, record_json FROM book_records WHERE kind=?"
                                 " AND commit_seq IS NULL"
                                 " ORDER BY created_at, id LIMIT ?", [kind, max_leaves]).fetchall()
                if not rows:
                    continue
                seq = max(int(c.execute("SELECT COALESCE(MAX(seq), -1) + 1 FROM book_commits").fetchone()[0]),
                          int(self.db_meta(c, "book_seq_base", "0")))
                root = merkle_root([bytes.fromhex(r["leaf_hex"]) for r in rows])
                for i, r in enumerate(rows):
                    c.execute("UPDATE book_records SET commit_seq=?, leaf_index=? WHERE id=?", [seq, i, r["id"]])
                deadline = self.outcome_deadline(kind, [json.loads(r["record_json"]) for r in rows])
                c.execute("INSERT INTO book_commits (seq, kind, root_hex, count, from_ts, to_ts, created_at, status,"
                          " book_pda, outcome_deadline) VALUES (?,?,?,?,?,?,?,?,?,?)",
                          [seq, kind, root.hex(), len(rows), min(r["created_at"] for r in rows),
                           max(r["created_at"] for r in rows), now, "pending", str(book_pda(seq, self.pid)[0]),
                           deadline])
        # 2. anchor every pending commit onchain, in seq order (retries keep the same seq and root)
        for cm in self.db.all("SELECT * FROM book_commits WHERE status='pending' ORDER BY seq"):
            try:
                sig = self.chain.commit_book(cm["seq"], bytes.fromhex(cm["root_hex"]), cm["count"], cm["from_ts"],
                                             cm["to_ts"], cm["kind"])
                self.db.update("book_commits", "seq", cm["seq"], {"status": "onchain", "tx_sig": sig,
                                                                  "attempts": cm["attempts"] + 1, "last_error": None,
                                                                  "anchored_at": self._anchored_at(cm["seq"])})
                done.append({"seq": cm["seq"], "tx": sig})
            except Exception as e:  # noqa: BLE001
                try:
                    already = self.chain.book_commit(cm["seq"])
                except Exception:  # noqa: BLE001
                    already = None
                if already and already.get("root") == cm["root_hex"]:
                    self.db.update("book_commits", "seq", cm["seq"], {
                        "status": "onchain", "last_error": None,
                        "anchored_at": int(already["committed_at"]) if already.get("committed_at") else None})
                    continue
                self.db.update("book_commits", "seq", cm["seq"], {"attempts": cm["attempts"] + 1,
                                                                  "last_error": str(e)[:300]})
                log.warning("commit_book seq %s failed: %s", cm["seq"], str(e)[:200])
                break
        return done

    @staticmethod
    def db_meta(c, key: str, default: str) -> str:
        r = c.execute("SELECT value FROM service_meta WHERE key=?", [key]).fetchone()
        return r[0] if r else default

    # ------------------------------------------------------------------ settlement
    def _policy_dict(self, p: dict, q: dict) -> dict:
        return {"policy": p["policy_pda"] or str(house_policy_key(p["quote_id"])), "buyer": p["buyer"],
                "mint": p["mint"], "start_ts": p["start_ts"], "end_ts": p["end_ts"],
                "terms": json.loads(q["terms_json"]), "quote_id": p["quote_id"], "cover": p["cover_usdc"],
                "flags": q["flags"] or 0, "terms_commit": q["terms_commit"]}

    def _samples_for(self, terms: dict, start: int, end: int) -> list[dict]:
        pools = [x.get("pool") or x.get("address") for x in terms.get("pools", [])]
        if not pools:
            return []
        return [{"pool": r["pool"], "ts": r["ts"], "quote_reserve_raw": str(r["quote_raw"]), "slot": 0}
                for r in self.db.all(f"SELECT pool, ts, quote_raw FROM reserve_samples WHERE pool IN "
                                     f"({','.join('?' * len(pools))}) AND ts BETWEEN ? AND ? AND quote_raw IS NOT NULL"
                                     f" ORDER BY ts, pool", [*pools, start - 3600, end])]

    def settle_once(self, *, now: int, limit: int = 50) -> list[dict]:
        with self._settle_lock:
            return self._settle_once(now=now, limit=limit)

    def _settle_once(self, *, now: int, limit: int) -> list[dict]:
        out = self._discover_unconfirmed(now)
        # 1. retry posting decided-but-unposted verdicts (never re-decide a signed final verdict)
        for v in self.db.all("""SELECT v.*, p.policy_pda, p.vault, p.mint FROM verdicts v JOIN policies p
                                ON p.quote_id=v.quote_id WHERE v.posted=0 AND p.house=0 AND v.verdict!='DELAY'
                                AND p.status='active' AND p.next_attempt_at<=? LIMIT ?""", [now, limit]):
            out.append(self._post_verdict(v, now))
        # 2. decide due policies
        if self.resolver.available:
            due = self.db.all("""SELECT * FROM policies WHERE status='active' AND next_attempt_at<=?
                                 AND quote_id NOT IN (SELECT quote_id FROM verdicts WHERE verdict!='DELAY')
                                 ORDER BY next_attempt_at LIMIT ?""", [now, limit])
            for p in due:
                out.extend(self._decide(p, now))
        out.extend(self._expire_overdue(now))
        out.extend(self._track_claims())
        out.extend(self._resolve_pending_bonds())
        return out

    def _resolve_pending_bonds(self, limit: int = 50) -> list[dict]:
        """P1 bond sweeper (docs/CONTRACTS.md section 8.3): send resolve_bond for BONDED policies that are past their
        verdict (PAYOUT, NO_EVENT, REFUSE, Claimed or Expired) while their BondCover is still Reserved.

        The settler resolves the bond in the verdict transaction itself; this covers the cases where that did not
        happen (the BondCover read failed when the settle transaction was built, or a verdict was posted by someone
        else). Without it the bond owner's reserved capital would stay locked and an unresolved PAYOUT would show
        the full cover as the vault's loss. A policy is marked done in service_meta once its BondCover is
        resolved (or absent); a read or send error leaves it for the next loop."""
        read = getattr(self.chain, "bond_covers_many", None)
        send = getattr(self.chain, "resolve_bond", None)
        if not read or not send:
            return []
        rows = self.db.all("""SELECT p.quote_id, p.policy_pda, p.vault, p.mint FROM policies p JOIN quotes q
                              ON q.quote_id=p.quote_id WHERE p.house=0 AND p.policy_pda IS NOT NULL
                              AND (COALESCE(q.flags,0) & ?)!=0
                              AND p.status IN ('payout','no_event','refused','claimed','expired')
                              AND NOT EXISTS (SELECT 1 FROM service_meta m WHERE m.key='bond_resolved:'||p.quote_id)
                              ORDER BY p.end_ts LIMIT ?""", [FLAG_BONDED, limit])
        if not rows:
            return []
        try:
            covers = read([r["policy_pda"] for r in rows])
        except Exception as e:  # noqa: BLE001
            log.warning("bond sweeper: BondCover read failed: %s", str(e)[:200])
            return []
        out = []
        for r in rows:
            bc = covers.get(r["policy_pda"])
            if bc and int(bc.get("status") or 0) == 0:
                try:
                    sig = send(r["policy_pda"], r["vault"], r["mint"])
                except Exception as e:  # noqa: BLE001
                    log.warning("bond sweeper: resolve_bond %s failed: %s", r["policy_pda"], str(e)[:200])
                    out.append({"quote_id": r["quote_id"], "bond_resolved": False, "error": str(e)[:200]})
                    continue
                out.append({"quote_id": r["quote_id"], "bond_resolved": True, "tx": sig})
            self.db.meta_set(f"bond_resolved:{r['quote_id']}", "1")
        return out

    def _track_claims(self, limit: int = 20) -> list[dict]:
        """PAYOUT policies: mirror the onchain Claimed status (the buyer claims with their own wallet)."""
        out = []
        for p in self.db.all("SELECT quote_id FROM policies WHERE house=0 AND status='payout' LIMIT ?", [limit]):
            try:
                pol = self.chain.policy(uuid.UUID(p["quote_id"]).bytes)
            except Exception:  # noqa: BLE001
                continue
            if pol and pol.get("status") in (4, "4", "claimed", "Claimed"):
                self.db.update("policies", "quote_id", p["quote_id"], {"status": "claimed"})
                out.append({"quote_id": p["quote_id"], "claimed": True})
        return out

    def claim_tx(self, ident: str) -> dict:
        p = self.db.one("SELECT * FROM policies WHERE quote_id=? OR policy_pda=?", [ident, ident])
        if not p or p["house"]:
            raise ApiFailure(404, "unknown policy")
        if p["status"] != "payout":
            raise ApiFailure(409, f"policy status is {p['status']}: only a PAYOUT can be claimed")
        return {"policy": p["policy_pda"], "buyer": p["buyer"], "cover_usdc": p["cover_usdc"],
                "transaction": self.chain.claim_tx(p["buyer"], p["policy_pda"], p["vault"], p["mint"])}

    def _decide(self, p: dict, now: int) -> list[dict]:
        q = self.db.one("SELECT * FROM quotes WHERE quote_id=?", [p["quote_id"]])
        if is_replay(q):
            # a REPLAY is judged on its historical window, as of that window's own deterministic decision time
            final_window, as_of, samples = True, replay_as_of(q, now), []
        else:
            final_window, as_of = now >= p["end_ts"] + SETTLE_LAG_S, now
            samples = self._samples_for(json.loads(q["terms_json"]), p["start_ts"], min(p["end_ts"], now))
        attempt = (p["delay_count"] or 0) + 1 if final_window else 1
        try:
            v = self.resolver.decide(self._policy_dict(p, q), self.cg(), self.mainnet_rpc(), attempt=attempt,
                                     as_of=as_of, reserve_samples=samples)
        except Exception as e:  # noqa: BLE001
            log.warning("resolve %s failed: %s", p["quote_id"], str(e)[:200])
            self.db.update("policies", "quote_id", p["quote_id"],
                           {"last_error": f"resolve: {str(e)[:250]}", "next_attempt_at": now + DELAY_RETRY_S})
            return [{"quote_id": p["quote_id"], "error": str(e)[:200]}]
        kind = C.VerdictKind(int(v.verdict)).name
        if not final_window and not (kind == "PAYOUT" or (kind == "REFUSE" and int(v.code) in IN_WINDOW_REFUSALS)):
            # inside the window only a confirmed trigger (PAYOUT) or a buyer-eligibility refusal is final;
            # a manipulated crash (201-205) must not end cover early, so keep watching until the end
            nxt = p["end_ts"] + SETTLE_LAG_S if p["house"] else min(now + IN_WINDOW_CHECK_S, p["end_ts"] + SETTLE_LAG_S)
            self.db.update("policies", "quote_id", p["quote_id"], {"next_attempt_at": nxt, "last_error": None})
            return []
        if kind == "DELAY":
            self._record_verdict(p, v, attempt, now, final=False, samples=samples)
            self.db.update("policies", "quote_id", p["quote_id"],
                           {"delay_count": attempt, "next_attempt_at": now + DELAY_RETRY_S, "last_error": None})
            return [{"quote_id": p["quote_id"], "verdict": "DELAY", "code": int(v.code)}]
        vrow = self._record_verdict(p, v, attempt, now, final=True, samples=samples)
        if p["house"]:
            return [{"quote_id": p["quote_id"], "verdict": kind, "house": True}]
        return [self._post_verdict(vrow, now)]

    def _record_verdict(self, p: dict, v: Any, attempt: int, now: int, *, final: bool,
                        samples: list[dict] | None = None) -> dict:
        kind = C.VerdictKind(int(v.verdict)).name
        policy_key = p["policy_pda"] or str(house_policy_key(p["quote_id"]))
        vf = VerdictFields(verdict=int(v.verdict), code=int(v.code or 0), rule_version=v.rule_version,
                           decided_at=int(v.decided_at), evidence_commit=bytes(v.evidence_commit))
        signed = sign_verdict(vf, policy_key, self.settler, self.pid, cluster.genesis())
        evidence = getattr(v, "evidence", None)
        row = {"quote_id": p["quote_id"], "attempt": attempt, "verdict": kind, "code": int(v.code or 0),
               "rule_version": str(v.rule_version), "decided_at": int(v.decided_at),
               "evidence_commit": bytes(v.evidence_commit).hex(),
               "evidence_json": json.dumps(evidence, default=str) if evidence is not None else None,
               "message_hex": signed.message.hex(), "signature_hex": signed.signature.hex(), "posted": 0,
               "created_at": now, "samples_json": json.dumps(samples or [])}
        cur = self.db.execute(f"INSERT INTO verdicts ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                              list(row.values()))
        row["id"] = cur.lastrowid
        if final:
            fields = {"verdict": kind, "verdict_code": row["code"], "rule_version": row["rule_version"],
                      "decided_at": row["decided_at"], "evidence_commit": row["evidence_commit"], "last_error": None}
            if p["house"]:
                fields["status"] = STATUS_BY_VERDICT[kind]   # real policies change status once posted onchain
            self.db.update("policies", "quote_id", p["quote_id"], fields)
            self._add_record(f"v:{p['quote_id']}", KIND_VERDICT, now, {
                "type": "verdict", "quote_id": p["quote_id"], "policy": policy_key, "house": bool(p["house"]),
                "verdict": kind, "code": row["code"], "rule_version": row["rule_version"],
                "decided_at": row["decided_at"], "evidence_commit": row["evidence_commit"],
                "settler_signature": row["signature_hex"]})
        row.update(policy_pda=p["policy_pda"], vault=p["vault"], mint=p["mint"])
        return row

    def _post_verdict(self, v: dict, now: int) -> dict:
        signed = Signed(bytes.fromhex(v["message_hex"]), bytes.fromhex(v["signature_hex"]), self.settler.public)
        vf = VerdictFields(verdict=v["verdict"], code=v["code"], rule_version=v["rule_version"],
                           decided_at=v["decided_at"], evidence_commit=bytes.fromhex(v["evidence_commit"]))
        try:
            sig = self.chain.settle(v["policy_pda"], v["vault"], v["mint"], vf, signed)
        except Exception as e:  # noqa: BLE001
            self.db.update("policies", "quote_id", v["quote_id"], {"last_error": f"settle tx: {str(e)[:250]}",
                                                                   "next_attempt_at": now + POST_RETRY_S})
            return {"quote_id": v["quote_id"], "verdict": v["verdict"], "posted": False, "error": str(e)[:200]}
        self.db.update("verdicts", "id", v["id"], {"posted": 1, "tx_sig": sig})
        self.db.update("policies", "quote_id", v["quote_id"], {"status": STATUS_BY_VERDICT[v["verdict"]],
                                                               "settle_tx": sig, "last_error": None})
        return {"quote_id": v["quote_id"], "verdict": v["verdict"], "posted": True, "tx": sig}

    def _expire_overdue(self, now: int) -> list[dict]:
        """Real policies still Active after end_ts + grace: call `expire` (refunds the net premium, unlocks cover).

        Covers policies the settler never decided and those whose final NO_EVENT / REFUSE verdict could not be
        posted. An unposted PAYOUT is never expired: the cover is owed, so posting keeps being retried."""
        out = []
        for p in self.db.all("""SELECT * FROM policies p WHERE house=0 AND status='active' AND end_ts + ? < ?
                                AND NOT EXISTS (SELECT 1 FROM verdicts v WHERE v.quote_id=p.quote_id
                                                AND v.verdict='PAYOUT')""",
                             [EXPIRE_GRACE_S, now]):
            try:   # the verdict may have landed without us recording it: mirror the chain instead
                onchain = self.chain.policy(uuid.UUID(p["quote_id"]).bytes)
            except Exception:  # noqa: BLE001
                onchain = None
            st = int((onchain or {}).get("status") or 0)
            if st in ONCHAIN_STATUS:
                self.db.update("policies", "quote_id", p["quote_id"], {"status": ONCHAIN_STATUS[st]})
                out.append({"quote_id": p["quote_id"], "mirrored": ONCHAIN_STATUS[st]})
                continue
            try:
                sig = self.chain.expire(p["policy_pda"], p["buyer"], p["vault"], p["mint"])
                self.db.update("policies", "quote_id", p["quote_id"], {"status": "expired", "settle_tx": sig})
                out.append({"quote_id": p["quote_id"], "expired": True, "tx": sig})
            except Exception as e:  # noqa: BLE001
                self.db.update("policies", "quote_id", p["quote_id"], {"last_error": f"expire: {str(e)[:250]}"})
        return out

    # ------------------------------------------------------------------ reserve sampler
    def sample_reserves_once(self, *, now: int, max_pools: int = 40) -> int:
        if not self.reserves.available:
            return 0
        rows = self.db.all("""SELECT p.mint, p.house, q.terms_json FROM policies p JOIN quotes q
                              ON q.quote_id=p.quote_id WHERE p.status='active' AND p.start_ts<=? AND p.end_ts>=?
                              AND (COALESCE(q.flags,0) & 1)=0
                              ORDER BY p.house, p.start_ts""", [now, now - SETTLE_LAG_S])
        pools: dict[str, dict] = {}
        for r in rows:
            every = SAMPLE_HOUSE_S if r["house"] else SAMPLE_REAL_S
            terms = json.loads(r["terms_json"] or "{}")
            main = [x for x in terms.get("pools", []) if x.get("is_main")] or terms.get("pools", [])[:1]
            for x in main:
                addr = x.get("pool") or x.get("address")
                if not addr or addr in pools:
                    continue
                last = self.db.one("SELECT MAX(ts) t FROM reserve_samples WHERE pool=?", [addr])
                if last and last["t"] and now - last["t"] < every - 30:
                    continue
                pools[addr] = dict(x, pool=addr, mint=r["mint"])
        if not pools:
            return 0
        batch = list(pools.values())[:max_pools]
        try:
            samples = self.reserves.read(batch, self.mainnet_rpc(), now)
        except Exception as e:  # noqa: BLE001
            log.warning("reserve sampling failed: %s", str(e)[:200])
            return 0
        n = 0
        for s in samples:
            if s["pool"] not in pools:
                continue
            self.db.execute("INSERT OR IGNORE INTO reserve_samples (pool, ts, token_mint, quote_mint, quote_raw, "
                            "token_raw) VALUES (?,?,?,?,?,?)", [s["pool"], s["ts"], s["token_mint"], s["quote_mint"],
                                                                s["quote_raw"], s.get("token_raw")])
            n += 1
        return n

    # ------------------------------------------------------------------ house book
    def house_book_once(self, *, now: int, n: int = 20) -> list[dict]:
        if not self.house_candidates or self.house_disabled:
            return []
        out: list[dict] = []
        seen = {r["mint"] for r in self.db.all("SELECT DISTINCT mint FROM quotes WHERE house=1 AND created_at>?",
                                               [now - 6 * 3600])}
        for mint in self.house_candidates(now):
            if len(out) >= n:
                break
            if mint in seen:
                continue
            seen.add(mint)
            try:
                r = self.create_quote(mint, HOUSE_BUYER, HOUSE_COVER, now=now, house=True)
                out.append({"mint": mint, "ok": r["ok"], "code": (r.get("refusal") or {}).get("code")})
            except Exception as e:  # noqa: BLE001
                log.warning("house quote %s failed: %s", mint, str(e)[:200])
        return out

    # ------------------------------------------------------------------ faucet
    def faucet(self, wallet: str, *, now: int) -> dict:
        try:
            to_pubkey(wallet)
        except Exception:  # noqa: BLE001
            raise ApiFailure(400, "wallet must be a base58 public key") from None
        last = self.db.one("SELECT MAX(ts) t FROM faucet_grants WHERE wallet=?", [wallet])
        if last and last["t"] and now - last["t"] < FAUCET_COOLDOWN_S:
            raise ApiFailure(429, "faucet: one grant per wallet per 24h",
                             retry_after_s=FAUCET_COOLDOWN_S - (now - last["t"]))
        if self.db.one("SELECT COUNT(*) n FROM faucet_grants WHERE ts>?", [now - 3600])["n"] >= FAUCET_GLOBAL_PER_HOUR:
            raise ApiFailure(429, "faucet: global hourly limit reached", retry_after_s=600)
        try:
            sig = self.chain.faucet(wallet, FAUCET_AMOUNT)
        except Exception as e:  # noqa: BLE001
            raise ApiFailure(503, f"faucet unavailable: {str(e)[:200]}") from None
        self.db.insert("faucet_grants", {"wallet": wallet, "ts": now, "amount": FAUCET_AMOUNT, "tx_sig": sig})
        return {"wallet": wallet, "amount_usdc": FAUCET_AMOUNT, "tx": sig, "tx_url": self.chain.explorer_tx(sig)}
