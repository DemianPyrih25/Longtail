"""Idempotent devnet setup for the deployed `lifeline` program. Writes data/devnet.json.

Steps (each skipped when already done):
  1. keys/admin.json, keys/pricing.json, keys/settler.json (scripts/keys.py)
  2. check the program account is deployed (executable) and the admin has SOL
  3. fund pricing + settler with a little SOL from admin (they pay book-commit / settle fees)
  4. test-USDC mint (6 decimals, mint authority = admin; keypair keys/usdc-mint.json)
  5. treasury = admin's USDC ATA
  6. initialize_config(pricing, settler, protocol_fee_bps=1000)  (or check that the keys match)
  7. create_vault Core (0) and Frontier (1)
  8. seed underwriter deposits from admin (Core 50,000 / Frontier 25,000 test USDC)

Usage: uv run python scripts/deploy_devnet.py [--dry-run]
       LIFELINE_CLUSTER=localnet uv run python scripts/deploy_devnet.py   (local test validator; airdrops SOL)
The devnet RPC faucet is closed; if the admin has no SOL the script prints its PUBLIC key so it can be
funded at https://faucet.solana.com, then exits with code 2.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from solders.keypair import Keypair  # noqa: E402
from solders.pubkey import Pubkey  # noqa: E402
from solders.system_program import TransferParams, transfer  # noqa: E402

from lifeline.chain import accounts as A  # noqa: E402
from lifeline.chain import ix as IX  # noqa: E402
from lifeline.chain import spl  # noqa: E402
from lifeline import cluster  # noqa: E402
from lifeline.chain.client import RpcClient  # noqa: E402
from lifeline.codec.keys import Signer, load_role, write_keypair  # noqa: E402
from lifeline.codec.pda import (  # noqa: E402
    DEVNET_GENESIS_B58, ata, config_pda, program_id, vault_pda, vault_usdc_pda,
)

sys.path.insert(0, str(ROOT / "scripts"))
from keys import ensure_keys  # noqa: E402

USDC = 1_000_000
MIN_ADMIN_SOL = 0.3
FEE_PAYER_TARGET = 100_000_000      # 0.1 SOL each for pricing / settler
VAULTS = {
    0: IX.VaultParams(max_utilization_bps=8000, per_token_cap_usdc=5_000 * USDC, per_policy_max_usdc=1_000 * USDC,
                      daily_cap_bps_of_assets=2500),
    1: IX.VaultParams(max_utilization_bps=8000, per_token_cap_usdc=2_000 * USDC, per_policy_max_usdc=500 * USDC,
                      daily_cap_bps_of_assets=2500),
}
SEED = {0: 50_000 * USDC, 1: 25_000 * USDC}
MINT_KEY = ROOT / "keys" / "usdc-mint.json"


def log(msg: str) -> None:
    print(msg, flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="only report what would be done")
    args = ap.parse_args()

    ensure_keys()
    admin, pricing, settler = load_role("admin"), load_role("pricing"), load_role("settler")
    akp = admin.solders()
    rpc = RpcClient()
    cname = cluster.name()
    DEVNET_JSON = cluster.state_path()
    genesis = rpc.genesis_hash()
    if cname == "devnet" and genesis != DEVNET_GENESIS_B58:
        log("RPC is not devnet (genesis mismatch); refusing to continue")
        return 1
    if cname == "localnet" and genesis == DEVNET_GENESIS_B58:
        log("LIFELINE_CLUSTER=localnet but the RPC is devnet; refusing to continue")
        return 1
    log(f"cluster {cname} ({rpc.url}), genesis {genesis}")
    pid = program_id()
    state = json.loads(DEVNET_JSON.read_text(encoding="utf-8")) if DEVNET_JSON.exists() else {}
    if state.get("genesis_hash") not in (None, genesis):
        log(f"{DEVNET_JSON.name} belongs to another ledger (genesis changed); starting a fresh state file")
        state = {}
    state.update(cluster=cname, rpc=rpc.url, program_id=str(pid), genesis_hash=genesis, admin=admin.pubkey_b58,
                 pricing_key=pricing.pubkey_b58, settler_key=settler.pubkey_b58)
    txs: dict[str, str] = state.setdefault("txs", {})

    def save() -> None:
        state["updated_at"] = int(time.time())
        DEVNET_JSON.parent.mkdir(parents=True, exist_ok=True)
        DEVNET_JSON.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")

    # 2. program + admin SOL (a local validator has an open faucet)
    if cname == "localnet" and rpc.balance(admin.pubkey_b58) < 10 * 10**9:
        rpc.call("requestAirdrop", [admin.pubkey_b58, 100 * 10**9])
        time.sleep(2)
    prog = rpc.call("getAccountInfo", [str(pid), {"encoding": "base64", "commitment": "confirmed"}])
    if not (prog and prog.get("value") and prog["value"].get("executable")):
        log(f"program {pid} is not deployed on {cname} yet (programs/lifeline/deploy.sh first)")
        save()
        return 3
    bal = rpc.balance(admin.pubkey_b58)
    log(f"admin {admin.pubkey_b58} balance {bal / 1e9:.3f} SOL")
    if bal < MIN_ADMIN_SOL * 1e9:
        log(f"admin needs >= {MIN_ADMIN_SOL} SOL: fund {admin.pubkey_b58} at https://faucet.solana.com (devnet)")
        save()
        return 2
    if args.dry_run:
        log("dry run: stopping before any transaction")
        return 0

    # 3. fee payers
    for role, s in (("pricing", pricing), ("settler", settler)):
        b = rpc.balance(s.pubkey_b58)
        if b < FEE_PAYER_TARGET // 2:
            sig = rpc.send([transfer(TransferParams(from_pubkey=akp.pubkey(), to_pubkey=s.solders().pubkey(),
                                                    lamports=FEE_PAYER_TARGET - b))], [akp])
            txs[f"fund_{role}"] = sig
            log(f"funded {role} {s.pubkey_b58}")

    # 4. test-USDC mint
    mint = Pubkey.from_string(state["usdc_mint"]) if state.get("usdc_mint") else None
    if mint is None or rpc.account_data(mint) is None:
        if MINT_KEY.exists():
            mkp = Signer.from_file(MINT_KEY)
        else:
            mkp = Signer.generate()
            write_keypair(MINT_KEY, mkp)
        mint = mkp.solders().pubkey()
        if rpc.account_data(mint) is None:
            lam = rpc.rent_exempt(spl.MINT_LEN)
            sig = rpc.send([spl.create_mint_account(akp.pubkey(), mint, lam),
                            spl.initialize_mint2(mint, 6, akp.pubkey())], [akp, mkp.solders()])
            txs["create_mint"] = sig
            log(f"created test-USDC mint {mint}")
        state["usdc_mint"] = str(mint)
        save()
    supply, decimals = spl.mint_supply_decimals(rpc.account_data(mint))
    assert decimals == 6, "test-USDC mint must have 6 decimals"

    # 5. treasury
    treasury = ata(akp.pubkey(), mint)
    if rpc.account_data(treasury) is None:
        txs["treasury"] = rpc.send([spl.create_ata_idempotent(akp.pubkey(), akp.pubkey(), mint)], [akp])
    state["treasury"] = str(treasury)
    save()

    # 6. config
    cfg_key = config_pda(pid)[0]
    cfg_raw = rpc.account_data(cfg_key)
    if cfg_raw is None:
        txs["initialize_config"] = rpc.send([IX.initialize_config(akp.pubkey(), mint, treasury, pricing.public,
                                                                  settler.public, 1000, pid)], [akp])
        log("initialized config")
    else:
        cfg = A.decode("Config", cfg_raw)
        if cfg["admin"] != admin.pubkey_b58:
            log(f"ERROR: Config {cfg_key} is owned by admin {cfg['admin']}, not {admin.pubkey_b58}; refusing to "
                "adopt a foreign Config (redeploy under a new program id)")
            sys.exit(1)
        if cfg["usdc_mint"] != str(mint) or cfg["treasury"] != str(treasury):
            log("existing Config (ours) points at another USDC mint/treasury; using the Config's values")
            state["usdc_mint"], state["treasury"] = cfg["usdc_mint"], cfg["treasury"]
            mint, treasury = Pubkey.from_string(cfg["usdc_mint"]), Pubkey.from_string(cfg["treasury"])
        if cfg["pricing_key"] != pricing.pubkey_b58 or cfg["settler_key"] != settler.pubkey_b58:
            txs["update_config_keys"] = rpc.send([IX.update_config(akp.pubkey(), pricing_key=pricing.public,
                                                                   settler_key=settler.public, pid=pid)], [akp])
            log("rotated pricing/settler keys in Config")
    state["config"] = str(cfg_key)
    save()

    # 7. vaults
    state.setdefault("vaults", {})
    for tier, params in VAULTS.items():
        vk = vault_pda(tier, pid)[0]
        if rpc.account_data(vk) is None:
            txs[f"create_vault_{tier}"] = rpc.send([IX.create_vault(akp.pubkey(), mint, tier, params, pid)], [akp])
            log(f"created vault tier {tier} {vk}")
        state["vaults"][("core", "frontier")[tier]] = {"vault": str(vk), "usdc": str(vault_usdc_pda(vk, pid)[0])}
    save()

    # 8. seed deposits
    admin_usdc = treasury  # admin's ATA doubles as the treasury in this hackathon setup
    for tier, amount in SEED.items():
        v = A.decode("Vault", rpc.account_data(vault_pda(tier, pid)[0]))
        if v["total_assets"] > 0:
            continue
        have = spl.token_account_amount(rpc.account_data(admin_usdc))
        ixs = []
        if have < amount:
            ixs.append(spl.mint_to(mint, admin_usdc, akp.pubkey(), amount - have))
        ixs.append(IX.deposit(akp.pubkey(), mint, tier, amount, pid))
        txs[f"seed_deposit_{tier}"] = rpc.send(ixs, [akp])
        log(f"seeded vault tier {tier} with {amount / USDC:,.0f} test USDC")
    save()
    for tier in (0, 1):
        v = A.decode("Vault", rpc.account_data(vault_pda(tier, pid)[0]))
        log(f"vault {('core', 'frontier')[tier]}: assets {v['total_assets'] / USDC:,.2f} USDC, "
            f"locked {v['locked'] / USDC:,.2f}")
    log(f"wrote {DEVNET_JSON.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())


_ = Keypair
