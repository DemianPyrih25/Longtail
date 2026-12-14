# lifeline (Anchor program)

Normative spec: `docs/CONTRACTS.md` sections 3-5. Program id (devnet): `FqqS8sjGb2Durn8z1z115DK4AzD9RuScwjZM4axdU2T2`
(keypair `keys/program-id.json`, gitignored). Anchor 1.2.2, classic SPL Token, checked arithmetic.

## Build and test (Docker only)

Image `lifeline-anchor:local` is built from `Dockerfile.toolchain` (Solana 4.1.2, Anchor 1.2.2, host Rust 1.100.1
for the LiteSVM 0.18 test dependencies).

```
docker run --rm -v "$PWD":/work -v lifeline-cargo-registry:/usr/local/cargo/registry \
  -v lifeline-target:/work/target -v lifeline-solana-cache:/root/.cache/solana -w /work lifeline-anchor:local \
  bash -c "cp keys/program-id.json target/deploy/lifeline-keypair.json; anchor build && cargo test -p lifeline -- --nocapture"
```

(Use `bash -c`, not `bash -lc`: a login shell resets PATH. On Git Bash prefix with `MSYS_NO_PATHCONV=1`.)
The IDL is copied to `programs/lifeline/idl/lifeline.json` (refresh: `cp target/idl/lifeline.json programs/lifeline/idl/`).

Tests: `tests/program.rs` + `tests/suite/*` (LiteSVM 0.18, loads `target/deploy/lifeline.so`); one happy path per
instruction and every error path. `t_golden.rs` checks hardcoded known-answer vectors, writes
`tests/golden/messages_rust.json`, and re-encodes every vector in the Python `tests/golden/messages.json`
(also verifying its Ed25519 signatures).

## Deploy

`bash programs/lifeline/deploy-devnet.sh` inside the image (admin needs ~2 devnet SOL), then `scripts/deploy_devnet.py`.

## Notes beyond CONTRACTS

- Errors 6000-6021 are exactly the CONTRACTS order. Appended (never reorder): 6022 `BadParam`, 6023 `InsufficientShares`,
  6024 `WrongTreasury`.
- `Policy` has one extra trailing field `premium_net: u64` (premium minus protocol fee; refunded by `expire`).
  `TokenExposure` stores `open_cover, vault, token_mint, bump`; `BookCommit` adds `committer, committed_at, bump`;
  `Vault` adds `usdc_vault_bump, pending_payouts: u64`; `Position` adds `last_deposit_ts: i64`.
- `initialize_config` takes one more account, `program_data` (ProgramData PDA `[program_id]` under
  `BPFLoaderUpgradeab1e11111111111111111111111`); only the program's upgrade authority may call it (else `Unauthorized`).
- The devnet genesis hash is a program constant (`constants::GENESIS_HASH`).
- `update_config(ConfigUpdate)`: all fields `Option`; ttl must be 1..=120 (`QuoteTtlTooLong` above 120), fee <= 5000 bps,
  grace 0..=30 days.
- `create_vault(tier, VaultParams{max_utilization_bps, per_token_cap_usdc, per_policy_max_usdc, daily_cap_bps_of_assets})`.
- buy_policy check order: Paused, Ed25519 (BadEd25519Ix / SignerMismatch / MessageMismatch), QuoteExpired, QuoteTtlTooLong,
  BadWindow, ZeroAmount, premium < cover (BadParam), flags (BadParam), CapPolicyMax, CapToken, CapDaily, CapUtilization. Caps use `total_assets`
  before the new premium; the daily counter resets at each UTC day (`now / 86400`).
- settle_policy: NO_EVENT also requires `decided_at >= end_ts`. PAYOUT marks the loss at once: `total_assets -= cover`,
  `locked -= cover`, `pending_payouts += cover` (usdc_vault balance = total_assets + pending_payouts). `claim` pays the
  earmarked cover and does `pending_payouts -= cover`; exposure is released at claim.
- withdraw: `TooEarly` until `last_deposit_ts + 86_400` (every deposit restarts the cooldown of the whole position).
- Pause blocks `deposit` and `buy_policy` only; withdraw, settle, claim and expire keep working.
- `expire` on a non-Active policy is a successful no-op.
