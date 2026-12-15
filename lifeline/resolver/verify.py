"""`lifeline verify`: recompute a policy's verdict from scratch with the user's own data access.

1. Fetch the policy: the backend API record (http://localhost:8787/v1/policies/<id>) and the onchain Policy
   account on the program's cluster (the onchain fields win where both exist). A verify is ANCHORED only when
   the Policy account was read: a missing account, an unknown PDA or a failed read is a failed check (exit 1),
   because otherwise every published value would come from the operator's own API and be compared with itself.
   `--no-chain` (rpc_devnet=None) skips the chain explicitly and the result is labelled UNANCHORED.
2. Fetch the revealed TermsDoc and re-hash it against the onchain `terms_commit`.
3. Re-collect the bundle with the user's own COINGECKO_API_KEY and Solana RPC (as of the verdict's decided_at),
   re-run resolve(), and compare verdict, code and evidence_commit with the published ones; print an evidence
   diff against the published PublicEvidence document.
"""
from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from typing import Any, Callable

import requests

from .. import codes as C
from ..codec.canonical import evidence_commit as commit_of, terms_commit as terms_commit_of
from . import rules as R
from .engine import resolve
from .types import PolicyView, ReserveSample, TermsDoc, Verdict

DEFAULT_API = "http://localhost:8787"
STATUS_TO_VERDICT = {1: "PAYOUT", 2: "NO_EVENT", 3: "REFUSE", 4: "PAYOUT"}


class VerifyError(RuntimeError):
    pass


class NotSettledError(VerifyError):
    """The policy has no verdict yet. Its TermsDoc is revealed only at settlement, so nothing can be verified."""


@dataclass
class VerifyResult:
    policy: str
    published: dict
    recomputed: Verdict | None
    checks: list[tuple[str, bool | None, str]] = field(default_factory=list)   # (name, ok / None = n/a, detail)
    diff: list[str] = field(default_factory=list)
    anchored: bool = False            # True when the published values were read from the onchain Policy account

    @property
    def match(self) -> bool:
        decisive = [ok for _, ok, _ in self.checks if ok is not None]
        return bool(decisive) and all(decisive)

    def to_dict(self) -> dict:
        return {"policy": self.policy, "match": self.match, "anchored": self.anchored, "published": self.published,
                "recomputed": self.recomputed.summary() if self.recomputed else None,
                "checks": [{"name": n, "ok": ok, "detail": d} for n, ok, d in self.checks], "diff": self.diff}


# ----------------------------------------------------------------------------------------------- fetching
def _get_json(url: str, timeout: int = 20) -> Any | None:
    try:
        r = requests.get(url, timeout=timeout, headers={"accept": "application/json"})
    except requests.RequestException:
        return None
    if r.status_code != 200:
        return None
    try:
        return r.json()
    except ValueError:
        return None


def _unwrap(x: Any, *keys: str) -> Any:
    for k in keys:
        if isinstance(x, dict) and k in x and isinstance(x[k], (dict, list)):
            return x[k]
    return x


def fetch_api(policy_id: str, api_base: str, get: Callable[[str], Any] | None = None) -> dict:
    get = get or _get_json
    base = api_base.rstrip("/") + f"/v1/policies/{policy_id}"
    rec = get(base)
    if rec is None:
        return {}
    rec = _unwrap(rec, "policy") if isinstance(rec, dict) and "policy" in rec and isinstance(rec["policy"], dict) else rec
    out = {"record": rec}
    terms = rec.get("terms") if isinstance(rec.get("terms"), dict) else None
    if terms is None and isinstance(rec.get("terms_json"), str):
        terms = json.loads(rec["terms_json"])
    if terms is None:
        t = get(base + "/terms")
        terms = _unwrap(t, "terms") if t is not None else None
    out["terms"] = terms
    ev = rec.get("evidence") if isinstance(rec.get("evidence"), dict) else None
    if ev is None:
        e = get(base + "/evidence")
        ev = _unwrap(e, "evidence") if e is not None else None
    out["evidence"] = ev if isinstance(ev, dict) and ev.get("schema") else None
    rs = rec.get("reserve_samples")
    if rs is None:
        r = get(base + "/reserve-samples")
        rs = _unwrap(r, "samples", "reserve_samples") if r is not None else None
    out["reserve_samples"] = rs if isinstance(rs, list) else None
    return out


def fetch_onchain(policy_pda: str, rpc_devnet: Any) -> dict | None:
    from ..chain.accounts import decode
    from ..codec.messages import unpack_version
    acc = rpc_devnet.get_account_info(policy_pda)
    if not acc:
        return None
    data = acc.get("data")
    raw = base64.b64decode(data[0] if isinstance(data, list) else data)
    d = decode("Policy", raw)
    d["rule_version_str"] = unpack_version(int(d["rule_version"])) if d.get("rule_version") else None
    return d


def _is_pubkey(s: str) -> bool:
    try:
        import base58
        return len(base58.b58decode(s)) == 32
    except Exception:  # noqa: BLE001
        return False


def _verdict_name(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, int):
        return C.VerdictKind(v).name
    s = str(v).upper().replace("-", "_")
    return {"REFUSED": "REFUSE", "NOEVENT": "NO_EVENT", "CLAIMED": "PAYOUT"}.get(s, s)


def policy_view(policy_id: str, api: dict, chain: dict | None) -> tuple[PolicyView, dict]:
    rec = api.get("record") or {}
    terms_raw = api.get("terms")
    if not isinstance(terms_raw, dict):
        raise VerifyError("the revealed TermsDoc is not available (backend /v1/policies/<id>/terms)")
    terms = TermsDoc.from_dict(terms_raw)
    g = lambda *ks: next((rec[k] for k in ks if rec.get(k) is not None), None)  # noqa: E731
    published = {
        "verdict": _verdict_name(g("verdict")),
        "code": g("verdict_code", "code"),
        "rule_version": g("rule_version"),
        "decided_at": g("decided_at"),
        "evidence_commit": g("evidence_commit"),
        "terms_commit": g("terms_commit"),
        "source": "api",
    }
    start, end = g("start_ts"), g("end_ts")
    if chain:
        published.update({"verdict": STATUS_TO_VERDICT.get(int(chain["status"])) or published["verdict"],
                          "code": chain["verdict_code"], "rule_version": chain["rule_version_str"],
                          "decided_at": chain["decided_at"], "evidence_commit": chain["evidence_commit"],
                          "terms_commit": chain["terms_commit"], "source": "onchain"})
        start, end = chain["start_ts"], chain["end_ts"]
    if start is None or end is None:
        raise VerifyError("policy window (start_ts / end_ts) not available")
    pv = PolicyView(policy=g("policy_pda", "policy") or policy_id, buyer=str(g("buyer") or terms.buyer),
                    mint=str(g("mint", "token_mint") or terms.mint), start_ts=int(start), end_ts=int(end), terms=terms,
                    quote_id=g("quote_id") or terms.quote_id, cover=int(g("cover", "cover_usdc") or 0),
                    flags=int(g("flags") or (1 if terms.replay else 0)), terms_commit=published["terms_commit"],
                    status=g("status") if isinstance(g("status"), int) else None, verdict_code=published["code"],
                    rule_version=published["rule_version"], evidence_commit=published["evidence_commit"],
                    decided_at=published["decided_at"])
    return pv, published


# ----------------------------------------------------------------------------------------------- diff
def diff_json(a: Any, b: Any, path: str = "$", out: list[str] | None = None, limit: int = 60) -> list[str]:
    out = [] if out is None else out
    if len(out) >= limit:
        return out
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a:
                out.append(f"{path}.{k}: missing in published, recomputed={json.dumps(b[k])[:120]}")
            elif k not in b:
                out.append(f"{path}.{k}: published={json.dumps(a[k])[:120]}, missing in recomputed")
            else:
                diff_json(a[k], b[k], f"{path}.{k}", out, limit)
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        for i, (x, y) in enumerate(zip(a, b)):
            diff_json(x, y, f"{path}[{i}]", out, limit)
    elif a != b:
        out.append(f"{path}: published={json.dumps(a)[:120]} recomputed={json.dumps(b)[:120]}")
    return out


def _cluster_name(rpc: Any) -> str:
    if rpc is None:
        return "-"
    try:
        from ..cluster import name
        return name()
    except Exception:  # noqa: BLE001
        return str(getattr(rpc, "cluster", "devnet"))


def _unsettled(rec: dict, chain: dict | None) -> bool:
    """True when no verdict exists yet: onchain status 0 (Active) or, without a chain read, API status active."""
    if chain is not None:
        return int(chain.get("status") or 0) == 0
    return str(rec.get("status") or "").lower() == "active" and not rec.get("verdict")


# ----------------------------------------------------------------------------------------------- main
def verify_policy(policy_id: str, *, cg: Any, rpc_mainnet: Any, rpc_devnet: Any | None = None,
                  api_base: str = DEFAULT_API, get: Callable[[str], Any] | None = None,
                  attempt: int | None = None, collect_kw: dict | None = None) -> VerifyResult:
    from .collect import collect_bundle
    api = fetch_api(policy_id, api_base, get)
    chain = None
    pda = (api.get("record") or {}).get("policy_pda") or (policy_id if _is_pubkey(policy_id) else None)
    chain_err = None
    if pda and rpc_devnet is not None:
        try:
            chain = fetch_onchain(pda, rpc_devnet)
        except Exception as e:  # noqa: BLE001
            chain_err = type(e).__name__
    if not api and not chain:
        raise VerifyError(f"policy {policy_id} not found (API {api_base} and devnet RPC)")
    if not isinstance(api.get("terms"), dict) and _unsettled(api.get("record") or {}, chain):
        raise NotSettledError(
            f"policy {pda or policy_id} is not settled yet (status Active): its TermsDoc is revealed with the "
            "verdict, so verify becomes available after settlement")
    pv, published = policy_view(policy_id, api, chain)
    res = VerifyResult(policy=pv.policy, published=published, recomputed=None, anchored=chain is not None)
    cluster = _cluster_name(rpc_devnet)
    if rpc_devnet is None:
        res.checks.append(("onchain_account", None, "not read (--no-chain): UNANCHORED, published values come "
                                                    "from the API only"))
    elif not pda:
        res.checks.append(("onchain_account", False, f"no Policy PDA known for {policy_id!r}: the published values "
                                                     "cannot be anchored onchain (use --no-chain for an "
                                                     "UNANCHORED check of the API data)"))
    elif chain_err:
        res.checks.append(("onchain_account", False, f"Policy account {pda} could not be read on {cluster} "
                                                     f"({chain_err})"))
    elif chain is None:
        res.checks.append(("onchain_account", False, f"Policy account {pda} not found on {cluster}"))
    else:
        res.checks.append(("onchain_account", True, f"Policy account {pda} read on {cluster}"))

    # terms reveal
    tc = terms_commit_of(api["terms"]).hex()
    if published.get("terms_commit"):
        res.checks.append(("terms_commit", tc == published["terms_commit"],
                           f"revealed TermsDoc hashes to {tc[:16]}..., policy has {str(published['terms_commit'])[:16]}..."))
    else:
        res.checks.append(("terms_commit", None, f"no onchain terms_commit to compare (TermsDoc hash {tc[:16]}...)"))

    # published evidence integrity
    pub_ev = api.get("evidence")
    if pub_ev is not None and published.get("evidence_commit"):
        ok = commit_of(pub_ev).hex() == published["evidence_commit"]
        res.checks.append(("published_evidence", ok, "published PublicEvidence hashes to the policy's evidence_commit"
                           if ok else "published PublicEvidence does NOT hash to the policy's evidence_commit"))

    if published.get("decided_at") in (None, 0) or published.get("verdict") is None:
        res.checks.append(("verdict", None, "policy has no terminal verdict yet; nothing to verify"))
        return res
    samples = [ReserveSample.from_dict(s) for s in (api.get("reserve_samples") or [])]
    bundle = collect_bundle(pv, cg, rpc_mainnet, as_of=int(published["decided_at"]), attempt=1,
                            reserve_samples=samples, reserve_source="api" if samples else "none",
                            **(collect_kw or {}))
    attempts = [attempt] if attempt else []
    if not attempts and pub_ev is not None:
        a = (pub_ev.get("completeness") or {}).get("attempt")
        if isinstance(a, int):
            attempts = [a]
    attempts = attempts or list(range(1, R.MAX_ATTEMPTS + 1))
    best: Verdict | None = None
    rv = published.get("rule_version") or R.RULE_VERSION
    for a in attempts:
        bundle.attempt = a
        v = resolve(bundle, rv if rv in R.SUPPORTED_RULE_VERSIONS else R.RULE_VERSION)
        if best is None or v.evidence_commit.hex() == published.get("evidence_commit"):
            best = v
        if v.evidence_commit.hex() == published.get("evidence_commit"):
            break
    assert best is not None
    res.recomputed = best
    res.checks.append(("verdict", best.verdict.name == published["verdict"],
                       f"published {published['verdict']}, recomputed {best.verdict.name}"))
    res.checks.append(("code", int(best.code) == int(published.get("code") or 0),
                       f"published {published.get('code')}, recomputed {best.code}"))
    if published.get("evidence_commit"):
        res.checks.append(("evidence_commit", best.evidence_commit.hex() == published["evidence_commit"],
                           f"recomputed {best.evidence_commit.hex()[:16]}..., published "
                           f"{str(published['evidence_commit'])[:16]}..."))
    if pub_ev is not None:
        res.diff = diff_json(pub_ev, best.evidence)
    return res
