"""End-to-end run of the P0 system against the running backend and the deployed program.

  uv run python scripts/e2e.py [--api http://127.0.0.1:8787] [--skip-live] [--skip-replays]

Steps (each prints what it did; results go to data/e2e_<cluster>.json):
  1. buyer wallet keys/e2e-buyer.json (generated once), SOL for fees (localnet airdrop / devnet transfer from admin),
     test USDC from the backend faucet
  2. LIVE: quote a real eligible long-tail token (from the house book, i.e. tokens our pricer accepted recently),
     sign buy_policy with the buyer, confirm with the backend, see the policy on /v1/book
  3. REPLAY PAYOUT and REPLAY REFUSE: admin-issued REPLAY quotes on historical crash windows -> buy -> settle-now ->
     verdict onchain -> claim the PAYOUT with the buyer wallet
  4. book commits: every commit onchain, BookCommit root == stored root
  5. `lifeline verify <policy>` reproduces verdict, code and evidence_commit for each settled policy

Needs LIFELINE_ADMIN_TOKEN in the environment (same value the backend was started with).
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import requests  # noqa: E402
from solders.pubkey import Pubkey  # noqa: E402
from solders.system_program import TransferParams, transfer  # noqa: E402
from solders.transaction import Transaction  # noqa: E402

from lifeline import cluster  # noqa: E402
from lifeline.chain import accounts as A  # noqa: E402
from lifeline.chain import spl  # noqa: E402
from lifeline.chain.client import RpcClient  # noqa: E402
from lifeline.codec.keys import Signer, load_env, load_role, write_keypair  # noqa: E402
from lifeline.codec.pda import ata, book_pda, program_id  # noqa: E402

USDC = 1_000_000
BUYER_KEY = ROOT / "keys" / "e2e-buyer.json"
# Historical crash windows (mainnet tokens, CoinGecko data; see docs/RESOLVER.md and docs/P0_STATUS.md)
REPLAYS = [
    {"name": "payout", "expect": "PAYOUT", "mint": "", "at": 0, "pools": []},   # filled from --payout-* args
    {"name": "refuse-201-solv", "expect": "REFUSE", "mint": "5wQn3vMRohsB5ep6jRnu6MoHFGEsmy9oXP8WRJz4pump",
     "at": 1794967200, "pools": ["7JsAV59CnHWZiaRaHzUbHe9s3q4S6xXLKz5XQWxWFaqg:base"]},
]


def log(msg: str) -> None:
    print(msg, flush=True)


class Api:
    def __init__(self, base: str, token: str):
        self.base = base.rstrip("/")
        self.h = {"x-admin-token": token} if token else {}

    def get(self, path: str, **kw):
        r = requests.get(self.base + path, timeout=120, **kw)
        return r.status_code, r.json()

    def post(self, path: str, body: dict | None = None, admin: bool = False):
        r = requests.post(self.base + path, json=body or {}, headers=self.h if admin else {}, timeout=900)
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, {"raw": r.text[:300]}


def sign_and_send(rpc: RpcClient, tx_b64: str, signer: Signer) -> str:
    tx = Transaction.from_bytes(base64.b64decode(tx_b64))
    msg = tx.message
    signed = Transaction([signer.solders()], msg, msg.recent_blockhash)
    sig = rpc.call("sendTransaction", [base64.b64encode(bytes(signed)).decode(),
                                       {"encoding": "base64", "preflightCommitment": "confirmed"}])
    rpc.confirm(sig, 90)
    return sig


def usdc_balance(rpc: RpcClient, owner, mint) -> int:
    d = rpc.account_data(ata(owner, mint))
    return spl.token_account_amount(d) if d else 0


def wait_status(api: Api, ident: str, want: set[str], admin_settle: bool, timeout_s: int = 900) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        if admin_settle:
            api.post("/v1/admin/settle-now", admin=True)
        _, pv = api.get(f"/v1/policies/{ident}")
        pol = pv.get("policy") or {}
        if pol.get("status") in want:
            return pv
        if pol.get("last_error"):
            log(f"    backend: {pol['last_error'][:160]}")
        time.sleep(5)
    raise RuntimeError(f"policy {ident} did not reach {want} in {timeout_s}s")


def run_verify(policy_pda: str, api_base: str) -> dict:
    env = dict(os.environ)
    env.setdefault("SOLANA_DEVNET_RPC", cluster.rpc_url())
    p = subprocess.run(["uv", "run", "lifeline", "verify", policy_pda, "--api", api_base, "--json"], cwd=ROOT,
                       env=env, capture_output=True, text=True, timeout=1800)
    try:
        out = json.loads(p.stdout)
    except ValueError:
        out = {"raw": p.stdout[-2000:], "stderr": p.stderr[-2000:]}
    out["exit_code"] = p.returncode
    return out


def buy(api: Api, rpc: RpcClient, quote: dict, buyer: Signer) -> dict:
    if not quote.get("transaction"):
        raise RuntimeError(f"no buy transaction: {quote.get('transaction_error')}")
    sig = sign_and_send(rpc, quote["transaction"], buyer)
    code, pv = api.post("/v1/policies/confirm", {"quote_id": quote["quote_id"], "signature": sig})
    if code != 200:
        raise RuntimeError(f"confirm failed {code}: {pv}")
    return {"buy_tx": sig, "policy_pda": quote["policy_pda"], "quote_id": quote["quote_id"]}


def main() -> int:
    load_env()
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default=os.environ.get("LIFELINE_API", "http://127.0.0.1:8787"))
    ap.add_argument("--candidates-api", default="", help="backend whose house book lists eligible tokens (default --api)")
    ap.add_argument("--skip-live", action="store_true")
    ap.add_argument("--skip-replays", action="store_true")
    ap.add_argument("--skip-verify", action="store_true")
    ap.add_argument("--live-cover", type=int, default=50)
    ap.add_argument("--payout-mint", default="")
    ap.add_argument("--payout-at", type=int, default=0)
    ap.add_argument("--payout-pool", default="")
    a = ap.parse_args()
    api = Api(a.api, os.environ.get("LIFELINE_ADMIN_TOKEN", ""))
    rpc = RpcClient()
    cname = cluster.name()
    state = cluster.load_state()
    mint_usdc = Pubkey.from_string(state["usdc_mint"])
    out: dict = {"cluster": cname, "rpc": rpc.url, "program_id": str(program_id()), "started_at": int(time.time()),
                 "steps": {}}
    _, health = api.get("/v1/health")
    if health.get("cluster") != cname or health.get("pricing_stub"):
        raise SystemExit(f"backend health mismatch: {health}")
    log(f"backend {a.api}: cluster {health['cluster']}, program {health['program_id']}, model pricing")

    # 1. buyer
    if not BUYER_KEY.exists():
        write_keypair(BUYER_KEY, Signer.generate())
    buyer = Signer.from_file(BUYER_KEY)
    out["buyer"] = buyer.pubkey_b58
    if rpc.balance(buyer.pubkey_b58) < 20_000_000:
        if cname == "localnet":
            rpc.airdrop(buyer.pubkey_b58, 2 * 10**9)
        else:
            admin = load_role("admin").solders()
            rpc.send([transfer(TransferParams(from_pubkey=admin.pubkey(), to_pubkey=buyer.solders().pubkey(),
                                              lamports=50_000_000))], [admin])
    code, fr = api.post("/v1/faucet", {"wallet": buyer.pubkey_b58})
    log(f"buyer {buyer.pubkey_b58}: faucet {code} {fr.get('tx') or fr.get('error')}")
    out["steps"]["faucet"] = fr
    log(f"buyer test USDC: {usdc_balance(rpc, buyer.pubkey_b58, mint_usdc) / USDC:,.2f}")

    # 2. live policy on a real token
    if not a.skip_live:
        _, book = Api(a.candidates_api or a.api, "").get("/v1/book", params={"limit": 200, "house": "true"})
        cands = []
        for r in book["rows"]:
            if r["quote_status"] != "refused" and r["mint"] not in cands:
                cands.append(r["mint"])
        live = None
        for mint in cands[:12]:
            code, q = api.post("/v1/quotes", {"mint": mint, "buyer": buyer.pubkey_b58, "cover_usdc": a.live_cover * USDC})
            if code == 200 and q.get("ok"):
                live = q
                break
            log(f"  quote {mint[:8]}..: {code} {(q.get('refusal') or {}).get('code')} {(q.get('refusal') or {}).get('name')}")
        if live is None:
            raise RuntimeError("no eligible token among the recent house quotes")
        log(f"LIVE quote {live['quote_id']} {live['quote'].get('symbol') or live['quote']['mint']}: cover "
            f"{live['quote']['cover_usdc'] / USDC} premium {live['quote']['premium_usdc'] / USDC} USDC "
            f"(P(event 24h) {live['quote']['hazard']})")
        b = buy(api, rpc, live, buyer)
        _, bk = api.get("/v1/book", params={"limit": 20})
        on_book = any(r["quote_id"] == live["quote_id"] and r.get("policy_pda") for r in bk["rows"])
        log(f"LIVE policy {b['policy_pda']} bought: tx {b['buy_tx']} (on /v1/book: {on_book})")
        out["steps"]["live"] = {**b, "mint": live["quote"]["mint"], "symbol": live["quote"].get("symbol"),
                                "cover_usdc": live["quote"]["cover_usdc"], "premium_usdc": live["quote"]["premium_usdc"],
                                "hazard": live["quote"]["hazard"], "on_book": on_book,
                                "buy_tx_url": cluster.explorer_tx(b["buy_tx"])}

    # 3. replays
    replays = []
    if not a.skip_replays:
        cases = [dict(c) for c in REPLAYS]
        if a.payout_mint:
            cases[0].update(mint=a.payout_mint, at=a.payout_at, pools=[a.payout_pool] if a.payout_pool else [])
        else:
            cases = cases[1:]
        for c in cases:
            body = {"mint": c["mint"], "at": c["at"], "buyer": buyer.pubkey_b58, "cover_usdc": 100 * USDC,
                    "pools": c["pools"] or None, "label": f"REPLAY {c['name']}"}
            code, q = api.post("/v1/admin/replay-quotes", body, admin=True)
            if code != 200:
                raise RuntimeError(f"replay quote {c['name']} failed {code}: {q}")
            log(f"REPLAY {c['name']}: quote {q['quote_id']} premium {q['quote']['premium_usdc'] / USDC} USDC, "
                f"window {q['quote']['replay_window']}")
            b = buy(api, rpc, q, buyer)
            log(f"  bought {b['policy_pda']} tx {b['buy_tx']}")
            pv = wait_status(api, q["quote_id"], {"payout", "refused", "no_event", "claimed"}, admin_settle=True)
            pol = pv["policy"]
            log(f"  verdict {pol['verdict']} {pol['verdict_code'] or ''} settle tx {pol['settle_tx']}")
            rec = {**b, "name": c["name"], "expect": c["expect"], "verdict": pol["verdict"],
                   "code": pol["verdict_code"], "evidence_commit": pol["evidence_commit"], "settle_tx": pol["settle_tx"],
                   "settle_tx_url": cluster.explorer_tx(pol["settle_tx"]) if pol["settle_tx"] else None,
                   "premium_usdc": q["quote"]["premium_usdc"], "mint": c["mint"], "at": c["at"]}
            if pol["status"] == "payout":
                before = usdc_balance(rpc, buyer.pubkey_b58, mint_usdc)
                code, ct = api.get(f"/v1/policies/{q['quote_id']}/claim-tx")
                csig = sign_and_send(rpc, ct["transaction"], buyer)
                after = usdc_balance(rpc, buyer.pubkey_b58, mint_usdc)
                wait_status(api, q["quote_id"], {"claimed"}, admin_settle=True, timeout_s=300)
                onchain = A.decode("Policy", rpc.account_data(b["policy_pda"]))
                rec.update(claim_tx=csig, claim_tx_url=cluster.explorer_tx(csig), claimed_usdc=after - before,
                           onchain_status=onchain["status"])
                log(f"  claimed {(after - before) / USDC} USDC tx {csig} (onchain status {onchain['status']})")
            replays.append(rec)
        out["steps"]["replays"] = replays

    # 4. book commits
    api.post("/v1/admin/settle-now", admin=True)
    _, commits = api.get("/v1/book/commits", params={"limit": 200})
    checked = []
    for cm in commits:
        acc = rpc.account_data(book_pda(cm["seq"], program_id())[0])
        onchain_root = A.decode("BookCommit", acc)["root"] if acc else None
        checked.append({"seq": cm["seq"], "status": cm["status"], "tx": cm["tx_sig"],
                        "root_matches": onchain_root == cm["root_hex"]})
    ok = [c for c in checked if c["status"] == "onchain" and c["root_matches"]]
    log(f"book commits: {len(ok)}/{len(checked)} onchain with matching root")
    out["steps"]["commits"] = {"total": len(checked), "onchain_matching": len(ok), "commits": checked}

    # 5. verify
    if not a.skip_verify:
        ver = []
        for rec in replays:
            v = run_verify(rec["policy_pda"], a.api)
            checks = {c["name"]: c["ok"] for c in v.get("checks", [])}
            ver.append({"policy": rec["policy_pda"], "match": v.get("match"), "exit_code": v["exit_code"],
                        "checks": checks})
            log(f"verify {rec['name']} {rec['policy_pda']}: match={v.get('match')} exit={v['exit_code']} {checks}")
        out["steps"]["verify"] = ver

    out["finished_at"] = int(time.time())
    dest = ROOT / "data" / f"e2e_{cname}.json"
    dest.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    log(f"wrote {dest.relative_to(ROOT)}")
    good = all(r["verdict"] == r["expect"] for r in replays) and len(ok) == len(checked) and \
        all(v["match"] for v in out["steps"].get("verify", []))
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
