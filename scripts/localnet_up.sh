#!/usr/bin/env bash
# Same as devnet_up.sh on a local test validator (Docker container lifeline-localnet, RPC 127.0.0.1:8899);
# backend on :8788 with its own DB (data/localnet.db). No SOL needed.
#   bash scripts/localnet_up.sh            # (re)deploy the current program build, restart :8788, run acceptance
#   bash scripts/localnet_up.sh --reset    # first wipe the ledger (new genesis) and move data/localnet.* aside
# The acceptance run (scripts/e2e_acceptance.py) needs the devnet backend on :8787 only for --candidates-api
# (its house book lists tokens the pricer accepted recently); without it pass --skip-live via E2E_ARGS.
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1

stop_port() {
  if command -v powershell.exe >/dev/null; then
    powershell.exe -NoProfile -Command "Get-NetTCPConnection -LocalPort $1 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id \$_.OwningProcess -Force }" || true
  else
    pkill -f "uvicorn lifeline.api.app:app --host 127.0.0.1 --port $1" || true
  fi
}

if [ "${1:-}" = "--reset" ]; then
  echo "reset: stopping :8788, removing validator + ledger, moving data/localnet.* aside"
  stop_port 8788
  docker rm -f lifeline-localnet >/dev/null 2>&1 || true
  docker volume rm lifeline-ledger >/dev/null 2>&1 || true
  ts="$(date -u +%Y%m%dT%H%M%SZ)"
  mkdir -p "data/localnet-old-$ts"
  for f in data/localnet.db data/localnet.db-shm data/localnet.db-wal data/localnet.json data/e2e_localnet.json \
           data/e2e_acceptance_localnet.json; do
    [ -f "$f" ] && mv "$f" "data/localnet-old-$ts/" || true
  done
fi

if ! docker ps --format '{{.Names}}' | grep -q '^lifeline-localnet$'; then
  docker rm -f lifeline-localnet >/dev/null 2>&1 || true
  docker run -d --name lifeline-localnet --restart unless-stopped --security-opt seccomp=unconfined \
    -p 8899:8899 -p 8900:8900 -v lifeline-ledger:/ledger lifeline-anchor:local \
    bash -c "solana-test-validator --ledger /ledger --rpc-port 8899 --quiet" >/dev/null
fi
until curl -s -m 3 http://127.0.0.1:8899 -H 'content-type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"getHealth"}' | grep -q ok; do sleep 2; done
docker run --rm -v "$PWD":/work -v lifeline-cargo-registry:/usr/local/cargo/registry -v lifeline-target:/work/target \
  -v lifeline-solana-cache:/root/.cache/solana -w /work --add-host=host.docker.internal:host-gateway \
  lifeline-anchor:local bash programs/lifeline/deploy.sh localnet
export LIFELINE_CLUSTER=localnet
# lifeline.cluster.rpc_url() reads SOLANA_DEVNET_RPC for either cluster, and .env may point it at devnet;
# the environment wins over .env (load_dotenv override=False), so pin it to the local validator here.
export SOLANA_DEVNET_RPC="http://127.0.0.1:8899"
uv run python scripts/deploy_devnet.py
[ -f keys/admin_token ] || python -c "import secrets;open('keys/admin_token','w').write(secrets.token_hex(24))"
export LIFELINE_ADMIN_TOKEN="$(cat keys/admin_token)"
# always restart: the backend must load the freshly written data/localnet.json and genesis
stop_port 8788
mkdir -p data/logs
LIFELINE_HOUSE=0 nohup uv run uvicorn lifeline.api.app:app --host 127.0.0.1 --port 8788 >> data/logs/backend-localnet.log 2>&1 &
until curl -s -m 3 http://127.0.0.1:8788/v1/health | grep -q '"ok"'; do sleep 2; done
uv run python scripts/e2e_acceptance.py --api http://127.0.0.1:8788 --candidates-api http://127.0.0.1:8787 ${E2E_ARGS:-}
