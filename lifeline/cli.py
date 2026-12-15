"""`lifeline` command line.

  lifeline verify <policy_pda_or_id> [--api URL] [--json]     re-run Fair Settle with your own data access
  lifeline replay <mint> --at <iso> [--pool ADDR[:side]] ...   resolve a historical window (labelled REPLAY)
  lifeline resolve-bundle <bundle.json>                        re-run resolve() on a saved bundle (offline)

Exit codes: 0 = verdict and evidence match (verify) / success, 1 = mismatch, 2 = error,
            3 = not settled yet (verify on an Active policy: its terms are revealed at settlement).
Keys: COINGECKO_API_KEY, SOLANA_MAINNET_RPC, SOLANA_DEVNET_RPC from the environment or .env (never printed).
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

EXIT_MATCH, EXIT_MISMATCH, EXIT_ERROR, EXIT_NOT_SETTLED = 0, 1, 2, 3


def _ts(s: str) -> int:
    if s.isdigit():
        return int(s)
    d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return int(d.timestamp())


def _iso(t: int | None) -> str:
    if t is None:
        return "-"
    return datetime.fromtimestamp(int(t), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


def _cg(fresh: bool = False) -> Any:
    from .cg.client import CoinGeckoClient
    c = CoinGeckoClient(use_cache=not fresh)
    c.set_rate_limit(500)
    return c


def verify_cache_dir() -> Path:
    """`verify` keeps its own CoinGecko response cache (default data/cache-verify, env LIFELINE_VERIFY_CG_CACHE),
    so it never re-reads the bytes the backend settler wrote into data/cache: a verify run on the same machine
    as the settler is still an independent re-fetch (the first time; later runs reuse the verifier's own cache)."""
    import os
    from .cg.client import ROOT
    return Path(os.environ.get("LIFELINE_VERIFY_CG_CACHE", "").strip() or ROOT / "data" / "cache-verify")


def _cg_verify(fresh: bool = False) -> Any:
    import hashlib
    from .cg.client import CoinGeckoClient
    cache_dir = verify_cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)

    class VerifierCoinGeckoClient(CoinGeckoClient):
        @staticmethod
        def _cache_path(path: str, params: dict | None) -> Path:
            blob = json.dumps({"p": path, "q": params or {}}, sort_keys=True, default=str)
            return cache_dir / (hashlib.sha1(blob.encode()).hexdigest() + ".json")

    c = VerifierCoinGeckoClient(use_cache=not fresh)
    c.set_rate_limit(500)
    return c


def _rpc(cluster: str) -> Any:
    from .rpc.client import RpcClient
    return RpcClient(cluster=cluster)


def print_verdict(v: Any, out: Any = None) -> None:
    out = out or sys.stdout
    from . import codes as C
    ev = v.evidence
    d = ev["decision"]
    label = " [REPLAY]" if ev.get("replay") else ""
    print(f"verdict        {v.verdict.name}{label}", file=out)
    if v.code:
        print(f"code           {C.describe(v.code)}", file=out)
    if d.get("provisional"):
        print(f"provisional    {d['provisional'][0]} {C.describe(d['provisional'][1])}", file=out)
    print(f"rule_version   {v.rule_version}", file=out)
    print(f"decided_at     {_iso(v.decided_at)} ({v.decided_at})", file=out)
    print(f"evidence       {v.evidence_commit.hex()}", file=out)
    t = ev["terms"]
    print(f"window         {_iso(t['window_start'])} -> {_iso(t['window_end'])}", file=out)
    print(f"reference      {t['ref_price']} USD at {_iso(t['ref_boundary'])}", file=out)
    rs = [r for r in ev["series"]["ratio_ppm"] if r is not None]
    if rs:
        print(f"min ratio      {min(rs) / 10_000:.2f}% of reference (trigger <= {t['price_ratio_ppm'] / 10_000:.0f}%)",
              file=out)
    liq = ev["liquidity"]
    print(f"liquidity      {liq['status']} ({liq['sample_count']} reserve samples)", file=out)
    for e in ev["trigger"]["episodes"]:
        r = f"min ratio {e['min_ratio_ppm']} ppm" if e["kind"] == "price" else f"max drain {e['max_drain_ppm']} ppm"
        print(f"episode {e['index']}      {e['kind']} trigger at {_iso(e['trigger_at'])}, {r}, crash window "
              f"{_iso(e['cw'][0])} -> {_iso(e['cw'][1])}: {e['outcome']}"
              + (f" {e['code']}" if e["code"] else "")
              + (f" ({e['void_reason']}, pre-start {e['pre_start_ppm']} ppm)" if e.get("void_reason") else ""), file=out)
    for c in ev["checks"]:
        if not c["applicable"]:
            state = "n/a"
        else:
            state = "FIRED" if c["fired"] else "pass"
        m = ", ".join(f"{k}={v_}" for k, v_ in c["metrics"].items() if k.endswith("ppm") and v_ is not None)
        w = f" wallets={','.join(c['wallets'][:3])}" if c["wallets"] and c["fired"] else ""
        print(f"  check {c['numeric']} {c['code']:<24} {state:<5} {m}{w}", file=out)
    for n, txt in zip(d["notes"], d["note_text"]):
        print(f"  note {n}: {txt}", file=out)
    if v.next_attempt_at:
        print(f"next attempt   {_iso(v.next_attempt_at)}", file=out)
    print(f"attribution    {ev['attribution']['text']}", file=out)


# ----------------------------------------------------------------------------------------------- commands
def cmd_verify(a: argparse.Namespace) -> int:
    from .resolver.verify import NotSettledError, VerifyError, verify_policy
    try:
        res = verify_policy(a.policy, cg=_cg_verify(a.fresh), rpc_mainnet=_rpc("mainnet"),
                            rpc_devnet=None if a.no_chain else _rpc("devnet"), api_base=a.api, attempt=a.attempt)
    except NotSettledError as e:
        print(f"{e} (exit 3)", file=sys.stderr)
        return EXIT_NOT_SETTLED
    except VerifyError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_ERROR
    except Exception as e:  # noqa: BLE001
        print(f"error: {type(e).__name__}: {str(e)[:200]}", file=sys.stderr)
        return EXIT_ERROR
    if a.json:
        print(json.dumps(res.to_dict(), indent=2, sort_keys=True))
    else:
        print(f"policy         {res.policy}")
        p = res.published
        print(f"published      {p.get('verdict')} code={p.get('code')} evidence={str(p.get('evidence_commit'))[:16]}... "
              f"({p.get('source')})")
        if res.recomputed is not None:
            print("--- recomputed ---")
            print_verdict(res.recomputed)
        print("--- checks ---")
        for n, ok, d in res.checks:
            print(f"  [{'OK' if ok else 'n/a' if ok is None else 'MISMATCH'}] {n}: {d}")
        if res.diff:
            print("--- evidence diff (published vs recomputed) ---")
            for line in res.diff:
                print("  " + line)
        if not res.match:
            print("MISMATCH")
        elif res.anchored:
            print("MATCH")
        else:
            print("MATCH (UNANCHORED: the Policy account was not read; published values come from the API only)")
    if not any(ok is not None for _, ok, _ in res.checks):
        return EXIT_ERROR
    return EXIT_MATCH if res.match else EXIT_MISMATCH


def _write_bundle(path: str | None, bundle: Any) -> None:
    if path:
        Path(path).write_text(bundle.to_json(), encoding="utf-8")


def cmd_replay(a: argparse.Namespace) -> int:
    from .resolver import rules as R
    from .resolver.collect import collect_bundle
    from .resolver.engine import resolve
    from .resolver.replay import replay_policy
    try:
        at = _ts(a.at)
        pools = None
        if a.pool:
            pools = [(p.split(":")[0], p.split(":")[1] if ":" in p else "base") for p in a.pool]
        cg = _cg(a.fresh)
        pv = replay_policy(cg, a.mint, at, pools=pools, creators=tuple(a.creator or ()))
        from .resolver.replay import default_as_of
        as_of = default_as_of(at)
        bundle = collect_bundle(pv, cg, None if a.no_funding else _rpc("mainnet"), as_of=as_of,
                                attempt=R.MAX_ATTEMPTS, reserve_samples=[], reserve_source="none")
        v = resolve(bundle)
    except Exception as e:  # noqa: BLE001
        print(f"error: {type(e).__name__}: {str(e)[:300]}", file=sys.stderr)
        return EXIT_ERROR
    _write_bundle(a.bundle_out, bundle)
    if a.json:
        print(json.dumps({"summary": v.summary(), "evidence": v.evidence}, indent=2, sort_keys=True))
    else:
        print("REPLAY (historical, labelled; not a live policy)")
        print_verdict(v)
    return EXIT_MATCH


def cmd_resolve_bundle(a: argparse.Namespace) -> int:
    from .resolver.engine import resolve
    from .resolver.types import EvidenceBundle
    try:
        b = EvidenceBundle.from_json(Path(a.bundle).read_text(encoding="utf-8"))
        if a.attempt:
            b.attempt = a.attempt
        v = resolve(b)
    except Exception as e:  # noqa: BLE001
        print(f"error: {type(e).__name__}: {str(e)[:300]}", file=sys.stderr)
        return EXIT_ERROR
    if a.json:
        print(json.dumps({"summary": v.summary(), "evidence": v.evidence}, indent=2, sort_keys=True))
    else:
        print_verdict(v)
    return EXIT_MATCH


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="lifeline", description="Lifeline: survival cover for long-tail Solana tokens")
    sub = ap.add_subparsers(dest="cmd", required=True)

    v = sub.add_parser("verify", help="re-run Fair Settle for a policy with your own data access")
    v.add_argument("policy", help="Policy PDA (base58) or backend policy id / quote id")
    v.add_argument("--api", default="http://localhost:8787", help="Lifeline backend base URL")
    v.add_argument("--attempt", type=int, default=None, help="settler attempt number (default: from evidence)")
    v.add_argument("--no-chain", action="store_true", help="do not read the Policy account on devnet")
    v.add_argument("--fresh", action="store_true",
                   help="ignore the verifier's CoinGecko response cache (data/cache-verify; never the settler's)")
    v.add_argument("--json", action="store_true")
    v.set_defaults(fn=cmd_verify)

    r = sub.add_parser("replay", help="resolve a historical 24h window on a real token (labelled REPLAY)")
    r.add_argument("mint")
    r.add_argument("--at", required=True, help="policy start, ISO-8601 UTC or unix seconds")
    r.add_argument("--pool", action="append", help="pin a pool: ADDRESS[:base|quote] (repeatable)")
    r.add_argument("--creator", action="append", help="creator wallet (repeatable), enables creator-funding links")
    r.add_argument("--no-funding", action="store_true", help="skip the Solana RPC funding scans")
    r.add_argument("--bundle-out", help="write the collected bundle JSON here (private: contains CoinGecko rows)")
    r.add_argument("--fresh", action="store_true")
    r.add_argument("--json", action="store_true")
    r.set_defaults(fn=cmd_replay)

    b = sub.add_parser("resolve-bundle", help="re-run resolve() on a saved bundle JSON (offline)")
    b.add_argument("bundle")
    b.add_argument("--attempt", type=int, default=None)
    b.add_argument("--json", action="store_true")
    b.set_defaults(fn=cmd_resolve_bundle)
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    a = build_parser().parse_args(argv)
    return int(a.fn(a))


if __name__ == "__main__":
    sys.exit(main())
