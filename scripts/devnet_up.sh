#!/usr/bin/env bash
# One command from "admin funded" to "P0 running on devnet". Run from the repo root in Git Bash:
#   bash scripts/devnet_up.sh
# Needs: ~6 devnet SOL on the admin key (solana-keygen pubkey keys/admin.json), Docker image lifeline-anchor:local.
# Steps: build + deploy the program (devnet genesis) -> setup (mint, config, vaults, seed) -> restart the backend
# on :8787 -> post pending book commits -> the same acceptance run as localnet (scripts/e2e_acceptance.py):
#   deposit -> LIVE buy (real quote) -> REPLAY NO_EVENT settle -> expire; REPLAY PAYOUT settle -> claim;
#   manipulated REPLAY -> REFUSE naming the wallets; `lifeline verify` MATCH on all three; commit_book landed.
# SKIP_DEPLOY=1 skips build + deploy (program already current). Results: data/e2e_acceptance_devnet.json, log data/logs/e2e-acceptance-devnet.log. Extra args: E2E_ARGS=...
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
unset LIFELINE_CLUSTER LIFELINE_GENESIS_B58 || true
RPC="${SOLANA_DEVNET_RPC:-https://api.devnet.solana.com}"
ADMIN="$(uv run python -c "from lifeline.codec.keys import load_role;print(load_role('admin').pubkey_b58)")"
BAL="$(curl -s -m 20 "$RPC" -H 'content-type: application/json' \
  -d "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"getBalance\",\"params\":[\"$ADMIN\"]}" | sed -n 's/.*"value":\([0-9]*\).*/\1/p')"
echo "devnet admin $ADMIN balance ${BAL:-?} lamports"
if [ "${SKIP_DEPLOY:-0}" != "1" ]; then
if [ -z "$BAL" ] || [ "$BAL" -lt "${MIN_DEPLOY_LAMPORTS:-5000000000}" ]; then
  echo "admin needs >= 5 SOL on devnet (faucet.solana.com); a deploy holds ~1 SOL of ProgramData rent + a temporary buffer of the same size (refunded)." >&2
  echo "(program already deployed and current? rerun with SKIP_DEPLOY=1)" >&2
  exit 2
fi
docker run --rm -v "$PWD":/work -v lifeline-cargo-registry:/usr/local/cargo/registry -v lifeline-target:/work/target \
  -v lifeline-solana-cache:/root/.cache/solana -w /work -e SOLANA_DEVNET_RPC="$RPC" lifeline-anchor:local \
  bash programs/lifeline/deploy.sh devnet
fi
uv run python scripts/deploy_devnet.py
# restart the backend so it loads data/devnet.json (mint, treasury, vaults)
if command -v powershell.exe >/dev/null; then
  powershell.exe -NoProfile -Command "Get-NetTCPConnection -LocalPort 8787 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id \$_.OwningProcess -Force }" || true
fi
[ -f keys/admin_token ] || python -c "import secrets;open('keys/admin_token','w').write(secrets.token_hex(24))"
export LIFELINE_ADMIN_TOKEN="$(cat keys/admin_token)"
mkdir -p data/logs
nohup uv run uvicorn lifeline.api.app:app --host 127.0.0.1 --port 8787 >> data/logs/backend.log 2>&1 &
until curl -s -m 3 http://127.0.0.1:8787/v1/health | grep -q '"ok"'; do sleep 2; done
curl -s -X POST -H "x-admin-token: $LIFELINE_ADMIN_TOKEN" http://127.0.0.1:8787/v1/admin/settle-now >/dev/null || true
uv run python scripts/e2e_acceptance.py --api http://127.0.0.1:8787 ${E2E_ARGS:-} 2>&1 | tee data/logs/e2e-acceptance-devnet.log
echo "done: results in data/e2e_acceptance_devnet.json, public book at http://127.0.0.1:8787/book"
