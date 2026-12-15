#!/usr/bin/env bash
# Build the lifeline program for a cluster and deploy (or upgrade) it. Run from the repo root inside the image:
#   MSYS_NO_PATHCONV=1 docker run --rm -v "$PWD":/work -v lifeline-cargo-registry:/usr/local/cargo/registry \
#     -v lifeline-target:/work/target -v lifeline-solana-cache:/root/.cache/solana -w /work \
#     --add-host=host.docker.internal:host-gateway lifeline-anchor:local bash programs/lifeline/deploy.sh devnet|localnet
# devnet:   keys/admin.json pays (~1 SOL of ProgramData rent for the ~376 KB program, plus a temporary upload
#           buffer of the same size during a deploy or upgrade, refunded at the end; fund it at faucet.solana.com).
# localnet: the local validator (container lifeline-localnet, port 8899) airdrops the admin; the genesis hash of
#           that ledger is compiled into the program (build.rs) so signed messages are cluster-bound.
set -euo pipefail
CLUSTER="${1:-devnet}"
case "$CLUSTER" in
  devnet)   RPC="${SOLANA_DEVNET_RPC:-https://api.devnet.solana.com}"; unset LIFELINE_GENESIS_B58 || true ;;
  localnet) RPC="${SOLANA_LOCALNET_RPC:-http://host.docker.internal:8899}"
            export LIFELINE_GENESIS_B58="$(solana genesis-hash --url "$RPC")"
            echo "localnet genesis $LIFELINE_GENESIS_B58"
            solana airdrop 100 "$(solana-keygen pubkey keys/admin.json)" --url "$RPC" >/dev/null ;;
  *) echo "usage: deploy.sh devnet|localnet" >&2; exit 64 ;;
esac
mkdir -p target/deploy
cp keys/program-id.json target/deploy/lifeline-keypair.json
anchor build
cp target/deploy/lifeline.so "target/deploy/lifeline-$CLUSTER.so"
solana balance "$(solana-keygen pubkey keys/admin.json)" --url "$RPC"
solana program deploy "target/deploy/lifeline-$CLUSTER.so" \
  --program-id keys/program-id.json \
  --keypair keys/admin.json \
  --upgrade-authority keys/admin.json \
  --url "$RPC"
solana program show "$(solana-keygen pubkey keys/program-id.json)" --url "$RPC" --keypair keys/admin.json
