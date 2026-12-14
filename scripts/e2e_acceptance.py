"""P0 onchain acceptance run (CLAUDE.md "P0 acceptance tests") against a running backend + the deployed program.

  LIFELINE_ADMIN_TOKEN=... uv run python scripts/e2e_acceptance.py --api http://127.0.0.1:8787
  # localnet: LIFELINE_CLUSTER=localnet ... --api http://127.0.0.1:8788 --candidates-api http://127.0.0.1:8787

Flows (each step prints what it did and its tx signature; results in data/e2e_acceptance_<cluster>.json):
  A. deposit -> buy -> settle NO_EVENT -> expire
     an underwriter wallet (keys/e2e-underwriter.json) deposits test USDC into the Core vault; a LIVE policy is
     bought on a real eligible long-tail token with a real model quote; a REPLAY NO_EVENT policy (a quiet
     historical window, labelled REPLAY) is bought, settled NO_EVENT by the settler and then finalized with
     `expire` (status Expired, no fund movement: the cover was unlocked at settlement).
  B. buy -> settle PAYOUT -> claim (REPLAY policy on a historical crash window): the buyer claims the cover.
  C. manipulated replay -> REFUSE naming the wallet(s); `lifeline verify` re-runs Fair Settle with its own cache
     and must give the same verdict, code and evidence_commit (MATCH), and name the same wallets.
  D. book commits: every stored commit is onchain with BookCommit.root == stored root (commit_book landed).

Exit 0 only if every check in `evaluate()` passes. Needs LIFELINE_ADMIN_TOKEN (same value the backend uses).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

USDC = 1_000_000
UNDERWRITER_KEY = ROOT / "keys" / "e2e-underwriter.json"
BUYER_KEY = ROOT / "keys" / "e2e-buyer.json"
CORE_TIER = 0
STATUS = {0: "active", 1: "payout", 2: "no_event", 3: "refused", 4: "claimed", 5: "expired"}

# Historical windows (mainnet tokens, CoinGecko data). Each is re-checkable with `lifeline replay`.
NOAF = "ycA8Mqn2SENchai9wM5i43jeQ7kiYGSbRiapiofpump"
NOAF_POOL = "22seqzreyHayd1ZStFx7SDgfbkAQ6NW9k3tzvz3UjYyf:base"
CASES = {
    # quiet day before the NOAF crash: min close 99.47% of the reference -> NO_EVENT
    "no_event": {"expect": "NO_EVENT", "code": 0, "mint": NOAF, "at": 1796158800, "pools": [NOAF_POOL]},
    # NOAF crash 2026-12-02 21:00 -> 2026-12-03 21:00 UTC: price to 0.01% of the reference, all checks pass
    "payout": {"expect": "PAYOUT", "code": 0, "mint": NOAF, "at": 1796245200, "pools": [NOAF_POOL]},
    # SOLV 2026-11-18 02:00 UTC: three linked wallets made 78.4% of the crash selling -> REFUSE 201
    "refuse": {"expect": "REFUSE", "code": 201, "mint": "5wQn3vMRohsB5ep6jRnu6MoHFGEsmy9oXP8WRJz4pump",
               "at": 1794967200, "pools": ["7JsAV59CnHWZiaRaHzUbHe9s3q4S6xXLKz5XQWxWFaqg:base"]},
}
WALLET_RE = re.compile(r"wallets=([1-9A-HJ-NP-Za-km-z,]+)")


def log(msg: str) -> None:
    print(msg, flush=True)


# ----------------------------------------------------------------------------------------------- pure helpers
def fired_wallets(evidence: dict | None) -> list[str]:
    """Wallets named by the fired manipulation checks of a published PublicEvidence document."""
    out: list[str] = []
    for c in (evidence or {}).get("checks") or []:
        if c.get("fired"):
            for w in c.get("wallets") or []:
                if w not in out:
                    out.append(w)
    return out


def wallets_in_text(text: str) -> list[str]:
    """Wallets printed by `lifeline verify` (recomputed side, `check ... FIRED ... wallets=a,b,c`)."""
    out: list[str] = []
    for m in WALLET_RE.finditer(text or ""):
        for w in m.group(1).split(","):
            if w and w not in out:
                out.append(w)
    return out


def no_fund_movement(before: dict, after: dict) -> bool:
    keys = ("buyer_usdc", "vault_usdc", "total_assets", "locked", "pending_payouts", "open_cover")
    return all(before.get(k) == after.get(k) for k in keys)


def evaluate(out: dict, *, require_live: bool = True) -> list[str]:
    """Every acceptance condition; returns the failures (empty = pass)."""
    f: list[str] = []
    s = out.get("steps", {})
    dep = s.get("deposit") or {}
    if not (dep.get("tx") and dep.get("shares_minted", 0) > 0 and dep.get("total_assets_delta") == dep.get("amount")):
        f.append("deposit: no tx, no shares minted or total_assets did not grow by the deposit")
    live = s.get("live") or {}
    if require_live and not (live.get("buy_tx") and live.get("onchain_status") == 0 and live.get("premium_usdc", 0) > 0):
        f.append("live buy: no real-quote policy Active onchain")
    ne = s.get("no_event") or {}
    if ne.get("verdict") != "NO_EVENT" or not ne.get("settle_tx"):
        f.append(f"no_event: verdict {ne.get('verdict')} (want NO_EVENT, settled onchain)")
    if ne.get("status_after_settle") != 2:
        f.append(f"no_event: onchain status after settle {ne.get('status_after_settle')} (want 2 NoEvent)")
    if not ne.get("expire_tx") or ne.get("status_after_expire") != 5:
        f.append(f"no_event: expire tx {ne.get('expire_tx')} status {ne.get('status_after_expire')} (want 5 Expired)")
    if not ne.get("no_fund_movement_on_expire"):
        f.append("no_event: expire moved funds")
    if not ne.get("verdict_kept_onchain"):
        f.append("no_event: expire changed verdict_code / evidence_commit / decided_at")
    po = s.get("payout") or {}
    if po.get("verdict") != "PAYOUT" or not po.get("claim_tx"):
        f.append(f"payout: verdict {po.get('verdict')} claim {po.get('claim_tx')}")
    if po.get("claimed_usdc") != po.get("cover_usdc") or po.get("onchain_status") != 4:
        f.append(f"payout: claimed {po.get('claimed_usdc')} of {po.get('cover_usdc')}, status {po.get('onchain_status')}")
    rf = s.get("refuse") or {}
    if rf.get("verdict") != "REFUSE" or rf.get("code") != 201 or rf.get("onchain_status") != 3:
        f.append(f"refuse: verdict {rf.get('verdict')} {rf.get('code')} status {rf.get('onchain_status')} (want REFUSE 201, 3)")
    if not rf.get("wallets_published"):
        f.append("refuse: the published evidence names no wallet")
    if not rf.get("wallets_verify") or set(rf.get("wallets_verify") or []) != set(rf.get("wallets_published") or []):
        f.append("refuse: `lifeline verify` does not name the same wallets")
    for name in ("no_event", "payout", "refuse"):
        v = (s.get("verify") or {}).get(name) or {}
        if not (v.get("match") is True and v.get("exit_code") == 0 and v.get("anchored") is True):
            f.append(f"verify {name}: match={v.get('match')} anchored={v.get('anchored')} exit={v.get('exit_code')}")
    cm = s.get("commits") or {}
    if not cm.get("total") or cm.get("onchain_matching") != cm.get("total"):
        f.append(f"commits: {cm.get('onchain_matching')}/{cm.get('total')} onchain with matching root")
    return f


# ----------------------------------------------------------------------------------------------- run
def main() -> int:
    from lifeline.codec.keys import load_env
    load_env()
    from solders.pubkey import Pubkey
    from solders.system_program import TransferParams, transfer

    from e2e import Api, buy, sign_and_send, usdc_balance, wait_status  # scripts/e2e.py helpers
    from lifeline import cluster
    from lifeline.chain import accounts as A
    from lifeline.chain import ix as IX
    from lifeline.chain import spl
    from lifeline.chain.client import RpcClient
    from lifeline.codec.keys import Signer, load_role, write_keypair
    from lifeline.codec.pda import book_pda, exposure_pda, position_pda, program_id, vault_pda, vault_usdc_pda

    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default=os.environ.get("LIFELINE_API", "http://127.0.0.1:8787"))
    ap.add_argument("--candidates-api", default="", help="backend whose house book lists eligible tokens")
    ap.add_argument("--deposit-usdc", type=int, default=200)
    ap.add_argument("--live-cover", type=int, default=50)
    ap.add_argument("--replay-cover", type=int, default=100)
    ap.add_argument("--skip-live", action="store_true")
    ap.add_argument("--no-fresh", action="store_true", help="verify with the default cache instead of data/cache-verify")
    a = ap.parse_args()

    api = Api(a.api, os.environ.get("LIFELINE_ADMIN_TOKEN", ""))
    rpc = RpcClient()
    cname = cluster.name()
    state = cluster.load_state()
    pid = program_id()
    mint_usdc = Pubkey.from_string(state["usdc_mint"])
    out: dict = {"cluster": cname, "rpc": rpc.url, "program_id": str(pid), "api": a.api,
                 "started_at": int(time.time()), "steps": {}}
    _, health = api.get("/v1/health")
    if health.get("cluster") != cname or health.get("pricing_stub") or health.get("program_id") != str(pid):
        raise SystemExit(f"backend health mismatch: {health}")
    log(f"[{cname}] backend {a.api}, program {pid}, model pricing")

    def wallet(path: Path) -> Signer:
        if not path.exists():
            write_keypair(path, Signer.generate())
        return Signer.from_file(path)

    def fund_sol(s: Signer, min_lamports: int = 20_000_000) -> None:
        if rpc.balance(s.pubkey_b58) >= min_lamports:
            return
        if cname == "localnet":
            rpc.airdrop(s.pubkey_b58, 2 * 10**9)
        else:
            admin = load_role("admin").solders()
            rpc.send([transfer(TransferParams(from_pubkey=admin.pubkey(), to_pubkey=s.solders().pubkey(),
                                              lamports=50_000_000))], [admin])

    def faucet(s: Signer) -> dict:
        code, fr = api.post("/v1/faucet", {"wallet": s.pubkey_b58})
        log(f"  faucet {s.pubkey_b58[:8]}..: {code} {fr.get('tx') or fr.get('error')}")
        return fr

    def vault_snapshot(tier: int, buyer: str, token_mint: str | None) -> dict:
        vk = vault_pda(tier, pid)[0]
        v = A.decode("Vault", rpc.account_data(vk))
        snap = {"total_assets": v["total_assets"], "locked": v["locked"], "pending_payouts": v["pending_payouts"],
                "total_shares": v["total_shares"],
                "vault_usdc": spl.token_account_amount(rpc.account_data(vault_usdc_pda(vk, pid)[0])),
                "buyer_usdc": usdc_balance(rpc, buyer, mint_usdc)}
        if token_mint:
            exp = rpc.account_data(exposure_pda(vk, token_mint, pid)[0])
            snap["open_cover"] = A.decode("TokenExposure", exp)["open_cover"] if exp else 0
        return snap

    def policy_onchain(pda: str) -> dict:
        return A.decode("Policy", rpc.account_data(pda))

    def run_verify(pda: str, text: bool) -> dict:
        env = dict(os.environ)
        env.setdefault("SOLANA_DEVNET_RPC", cluster.rpc_url())
        cmd = ["uv", "run", "lifeline", "verify", pda, "--api", a.api] + ([] if a.no_fresh else ["--fresh"])
        p = subprocess.run(cmd + ([] if text else ["--json"]), cwd=ROOT, env=env, capture_output=True, text=True,
                           timeout=1800)
        if text:
            return {"exit_code": p.returncode, "stdout": p.stdout, "stderr": p.stderr[-2000:]}
        try:
            res = json.loads(p.stdout)
        except ValueError:
            res = {"raw": p.stdout[-2000:], "stderr": p.stderr[-2000:]}
        res["exit_code"] = p.returncode
        return res

    def replay(name: str, buyer: Signer) -> tuple[dict, dict]:
        c = CASES[name]
        body = {"mint": c["mint"], "at": c["at"], "buyer": buyer.pubkey_b58, "cover_usdc": a.replay_cover * USDC,
                "pools": c["pools"], "label": f"REPLAY {name}"}
        code, q = api.post("/v1/admin/replay-quotes", body, admin=True)
        if code != 200:
            raise RuntimeError(f"replay quote {name} failed {code}: {q}")
        log(f"REPLAY {name}: quote {q['quote_id']} premium {q['quote']['premium_usdc'] / USDC} USDC, "
            f"window {q['quote']['replay_window']}")
        b = buy(api, rpc, q, buyer)
        log(f"  buy {b['policy_pda']} tx {b['buy_tx']}")
        pv = wait_status(api, q["quote_id"], {"payout", "refused", "no_event", "claimed"}, admin_settle=True)
        pol = pv["policy"]
        log(f"  settle {pol['verdict']} {pol['verdict_code'] or ''} tx {pol['settle_tx']}")
        rec = {**b, "mint": c["mint"], "at": c["at"], "expect": c["expect"], "verdict": pol["verdict"],
               "code": pol["verdict_code"], "evidence_commit": pol["evidence_commit"], "settle_tx": pol["settle_tx"],
               "settle_tx_url": cluster.explorer_tx(pol["settle_tx"]) if pol["settle_tx"] else None,
               "premium_usdc": q["quote"]["premium_usdc"], "cover_usdc": q["quote"]["cover_usdc"],
               "buy_tx_url": cluster.explorer_tx(b["buy_tx"])}
        return rec, q

    buyer, under = wallet(BUYER_KEY), wallet(UNDERWRITER_KEY)
    out.update(buyer=buyer.pubkey_b58, underwriter=under.pubkey_b58)
    for s in (buyer, under):
        fund_sol(s)
    out["steps"]["faucet"] = {"buyer": faucet(buyer), "underwriter": faucet(under)}

    # ---- A1. deposit (underwriter -> Core vault)
    amount = a.deposit_usdc * USDC
    have = usdc_balance(rpc, under.pubkey_b58, mint_usdc)
    if have < amount:
        raise RuntimeError(f"underwriter has {have / USDC} test USDC, needs {a.deposit_usdc} (faucet cooldown?)")
    vk = vault_pda(CORE_TIER, pid)[0]
    pos_key = position_pda(vk, under.solders().pubkey(), pid)[0]
    pos0 = rpc.account_data(pos_key)
    shares0 = A.decode("Position", pos0)["shares"] if pos0 else 0
    v0 = vault_snapshot(CORE_TIER, under.pubkey_b58, None)
    dsig = rpc.send([spl.create_ata_idempotent(under.solders().pubkey(), under.solders().pubkey(), mint_usdc),
                     IX.deposit(under.solders().pubkey(), mint_usdc, CORE_TIER, amount, pid)], [under.solders()])
    v1 = vault_snapshot(CORE_TIER, under.pubkey_b58, None)
    shares1 = A.decode("Position", rpc.account_data(pos_key))["shares"]
    out["steps"]["deposit"] = {"tx": dsig, "tx_url": cluster.explorer_tx(dsig), "vault": str(vk), "amount": amount,
                               "position": str(pos_key), "shares_minted": shares1 - shares0,
                               "total_assets_delta": v1["total_assets"] - v0["total_assets"],
                               "vault_usdc_delta": v1["vault_usdc"] - v0["vault_usdc"]}
    log(f"DEPOSIT {a.deposit_usdc} test USDC -> Core vault {vk}: {shares1 - shares0} shares, tx {dsig}")

    # ---- A2. LIVE buy with a real model quote on a real long-tail token
    if not a.skip_live:
        _, book = Api(a.candidates_api or a.api, "").get("/v1/book", params={"limit": 200, "house": "true"})
        cands: list[str] = []
        for r in book.get("rows", []):
            if r.get("quote_status") != "refused" and r["mint"] not in cands:
                cands.append(r["mint"])
        live = None
        for mint in cands[:15]:
            code, q = api.post("/v1/quotes", {"mint": mint, "buyer": buyer.pubkey_b58, "cover_usdc": a.live_cover * USDC})
            if code == 200 and q.get("ok"):
                live = q
                break
            rf = q.get("refusal") or {}
            log(f"  quote {mint[:8]}..: {code} {rf.get('code')} {rf.get('name')}")
        if live is None:
            raise RuntimeError("no eligible token among the recent house quotes")
        b = buy(api, rpc, live, buyer)
        onchain = policy_onchain(b["policy_pda"])
        out["steps"]["live"] = {**b, "mint": live["quote"]["mint"], "cover_usdc": live["quote"]["cover_usdc"],
                                "premium_usdc": live["quote"]["premium_usdc"], "hazard": live["quote"]["hazard"],
                                "onchain_status": onchain["status"], "end_ts": onchain["end_ts"],
                                "buy_tx_url": cluster.explorer_tx(b["buy_tx"])}
        log(f"LIVE {live['quote']['mint']}: cover {live['quote']['cover_usdc'] / USDC} premium "
            f"{live['quote']['premium_usdc'] / USDC} USDC (P(event 24h) {live['quote']['hazard']}), policy "
            f"{b['policy_pda']} tx {b['buy_tx']}")

    # ---- A3. REPLAY NO_EVENT -> settle -> expire (finalize, no funds move)
    ne, _ = replay("no_event", buyer)
    p_settled = policy_onchain(ne["policy_pda"])
    ne["status_after_settle"] = p_settled["status"]
    before = vault_snapshot(CORE_TIER, buyer.pubkey_b58, p_settled["token_mint"])
    caller = buyer.solders()
    esig = rpc.send([IX.expire(caller.pubkey(), p_settled["buyer"], mint_usdc, ne["policy_pda"], p_settled["vault"],
                               p_settled["token_mint"], pid)], [caller])
    after = vault_snapshot(CORE_TIER, buyer.pubkey_b58, p_settled["token_mint"])
    p_exp = policy_onchain(ne["policy_pda"])
    ne.update(expire_tx=esig, expire_tx_url=cluster.explorer_tx(esig), status_after_expire=p_exp["status"],
              vault_before_expire=before, vault_after_expire=after,
              no_fund_movement_on_expire=no_fund_movement(before, after),
              verdict_kept_onchain=all(p_exp[k] == p_settled[k] for k in
                                       ("verdict_code", "evidence_commit", "decided_at", "rule_version")))
    out["steps"]["no_event"] = ne
    log(f"  expire tx {esig}: onchain status {p_settled['status']} -> {p_exp['status']} "
        f"({STATUS.get(p_exp['status'])}), funds moved: {not ne['no_fund_movement_on_expire']}")

    # ---- B. REPLAY PAYOUT -> settle -> claim
    po, q = replay("payout", buyer)
    if po["verdict"] == "PAYOUT":
        before_bal = usdc_balance(rpc, buyer.pubkey_b58, mint_usdc)
        _, ct = api.get(f"/v1/policies/{q['quote_id']}/claim-tx")
        csig = sign_and_send(rpc, ct["transaction"], buyer)
        after_bal = usdc_balance(rpc, buyer.pubkey_b58, mint_usdc)
        wait_status(api, q["quote_id"], {"claimed"}, admin_settle=True, timeout_s=300)
        po.update(claim_tx=csig, claim_tx_url=cluster.explorer_tx(csig), claimed_usdc=after_bal - before_bal,
                  onchain_status=policy_onchain(po["policy_pda"])["status"])
        log(f"  claim {(after_bal - before_bal) / USDC} USDC tx {csig} (onchain status {po['onchain_status']})")
    out["steps"]["payout"] = po

    # ---- C. manipulated REPLAY -> REFUSE naming the wallets
    rf, q = replay("refuse", buyer)
    rf["onchain_status"] = policy_onchain(rf["policy_pda"])["status"]
    _, ev = api.get(f"/v1/policies/{q['quote_id']}/evidence")
    rf["wallets_published"] = fired_wallets(ev.get("evidence"))
    log(f"  REFUSE {rf['code']} names {rf['wallets_published']}")
    out["steps"]["refuse"] = rf

    # ---- D. book commits (settle-now also runs the committer)
    api.post("/v1/admin/settle-now", admin=True)
    _, commits = api.get("/v1/book/commits", params={"limit": 200})
    checked = []
    for cm in commits:
        acc = rpc.account_data(book_pda(cm["seq"], pid)[0])
        onchain_root = A.decode("BookCommit", acc)["root"] if acc else None
        checked.append({"seq": cm["seq"], "kind": cm.get("kind"), "count": cm.get("count"), "status": cm["status"],
                        "tx": cm["tx_sig"], "tx_url": cluster.explorer_tx(cm["tx_sig"]) if cm.get("tx_sig") else None,
                        "root_matches": onchain_root == cm["root_hex"]})
    ok = [c for c in checked if c["status"] == "onchain" and c["root_matches"]]
    out["steps"]["commits"] = {"total": len(checked), "onchain_matching": len(ok), "commits": checked}
    log(f"book commits: {len(ok)}/{len(checked)} onchain with matching root")

    # ---- verify (independent re-run) for the three settled replays
    ver: dict = {}
    for name, rec in (("no_event", ne), ("payout", po), ("refuse", rf)):
        v = run_verify(rec["policy_pda"], text=False)
        ver[name] = {"policy": rec["policy_pda"], "match": v.get("match"), "anchored": v.get("anchored"),
                     "exit_code": v["exit_code"], "published": v.get("published"), "recomputed": v.get("recomputed"),
                     "checks": {c["name"]: c["ok"] for c in v.get("checks", [])}}
        log(f"verify {name} {rec['policy_pda']}: match={v.get('match')} exit={v['exit_code']} {ver[name]['checks']}")
    t = run_verify(rf["policy_pda"], text=True)
    rf["wallets_verify"] = wallets_in_text(t["stdout"])
    rf["verify_text_tail"] = t["stdout"][-3000:]
    log(f"verify refuse (text) names {rf['wallets_verify']}, exit {t['exit_code']}")
    out["steps"]["verify"] = ver

    out["finished_at"] = int(time.time())
    failures = evaluate(out, require_live=not a.skip_live)
    out["failures"] = failures
    out["pass"] = not failures
    dest = ROOT / "data" / f"e2e_acceptance_{cname}.json"
    dest.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    log(f"wrote {dest.relative_to(ROOT)}")
    for x in failures:
        log(f"FAIL {x}")
    log("ACCEPTANCE PASS" if not failures else f"ACCEPTANCE FAIL ({len(failures)})")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
