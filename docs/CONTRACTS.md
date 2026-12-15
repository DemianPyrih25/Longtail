# Lifeline hackathon build — shared contracts (normative)

Every component (Anchor program, Python core, backend, CLI, web) MUST follow this file byte-for-byte.
If a change is needed, change this file first, then all consumers. `IMPLEMENTATION_PLAN.md` is a future
roadmap only; this file wins for the hackathon build.

## 1. Repository layout

```
Anchor.toml, Cargo.toml (workspace)      # Anchor workspace at repo root
programs/lifeline/                       # Anchor program (Rust)
programs/lifeline/tests/                 # LiteSVM Rust tests (one per instruction + every error path)
lifeline/                                # Python package (src of truth for offchain logic)
  cg/          CoinGecko Pro client (evolved from probe/client.py), disk cache
  data/        cohort builder, SQLite store, event counting
  model/       hazard model (Beta-binomial EB), premium formula, refusal rules, calibration
  signals/     live signals (holders, creator selling, anomalous share, reserve drain)
  rpc/         Solana RPC helpers: reserve readers per DEX, token balances, tx history
  codec/       byte layouts of signed messages (section 3), ed25519 signing, PDA derivation
  resolver/    Fair Settle (pure, deterministic) + evidence
  chain/       transaction builders for the program (solders), devnet client
  api/         the ONE backend service (FastAPI): quotes, policies, book, settle loop, book page
  cli.py       `lifeline` CLI: `lifeline verify <policy>`, `lifeline quote <mint>`, ...
scripts/                                 # one-off jobs: build_cohort.py, fit_model.py, calibrate.py, deploy_devnet.py
tests/                                   # pytest (existing probe tests stay)
docs/PROOF.md                            # out-of-sample calibration report (generated)
data/                                    # gitignored: cache, sqlite db (data/lifeline.db), artifacts
probe/                                   # original feasibility probe (kept, reused by import)
```

Secrets and config come from `.env` (never printed, never committed):
`COINGECKO_API_KEY`, `SOLANA_DEVNET_RPC` (default `https://api.devnet.solana.com`),
`SOLANA_MAINNET_RPC` (default `https://api.mainnet-beta.solana.com`), `LIFELINE_PRICING_KEY`,
`LIFELINE_SETTLER_KEY`, `LIFELINE_ADMIN_KEY` (paths to Solana JSON keypair files under `keys/`, gitignored).

## 2. Units and conventions

- USDC amounts: u64 raw units, 6 decimals (1 USDC = 1_000_000). Test-USDC mint on devnet is created by
  `scripts/deploy_devnet.py` (6 decimals, mint authority = admin key; a faucet endpoint mints to users).
- Times: i64 unix seconds UTC. Window = 86_400 s.
- Basis points: u16, 10_000 = 100%.
- All integers little-endian. Pubkeys 32 raw bytes. Strings never appear in signed messages.
- `genesis_hash`: 32 raw bytes of the cluster genesis hash (devnet: base58
  `EtWTRABZaYq6iMfeYKouRu166VU2xqa1wcaWoxPkrZBG`).
- Covered token: the MAINNET mint pubkey of the long-tail token (risk data is mainnet). Holdings checks use
  mainnet RPC offchain. The program never sees CoinGecko numbers or hashes of CoinGecko responses.

## 3. Signed messages (Ed25519, verified onchain via the Ed25519 native program + instructions sysvar)

The transaction carries an Ed25519Program instruction (single signature, message inline in the same
instruction) placed IMMEDIATELY BEFORE the Lifeline instruction. The program loads the previous
instruction from the instructions sysvar, checks program id == Ed25519SigVerify111111111111111111111111111,
num_signatures == 1, all three `*_instruction_index` fields == u16::MAX (data inline), the public key equals
the expected Config key, and the message bytes equal the bytes it reconstructs from instruction args +
accounts. Any mismatch → error.

### 3.1 LIFELINE_QUOTE_V1 — signed by the pricing key (266 bytes)

| Off | Size | Field | Notes |
|---|---|---|---|
| 0 | 17 | domain | ASCII `LIFELINE_QUOTE_V1` |
| 17 | 32 | program_id | |
| 49 | 32 | genesis_hash | |
| 81 | 16 | quote_id | UUIDv7 bytes; also PDA seed of the Policy |
| 97 | 32 | buyer | wallet that must sign `buy_policy` |
| 129 | 32 | token_mint | mainnet mint of the covered token |
| 161 | 32 | vault | Vault PDA |
| 193 | 8 | cover_usdc | u64 |
| 201 | 8 | premium_usdc | u64 |
| 209 | 4 | window_secs | u32, 86_400 |
| 213 | 8 | issued_at | i64 |
| 221 | 8 | expires_at | i64, issued_at + 90 (QUOTE_TTL_S); program bound: ≤ issued_at + 120 |
| 229 | 32 | terms_commit | SHA-256(`LIFELINE_TERMS_V1` ‖ 0x00 ‖ canonical JSON of TermsDoc incl. 32-byte random salt). TermsDoc = our own derived terms (reference price, pool set, model version, salt). Stored offchain, revealed at settlement. |
| 261 | 1 | flags | bit0 REPLAY (historical replay, labelled), bit1 BLINK_ORIGIN, bit2 BONDED (P1, section 8: buy only through `buy_policy_bonded`), others 0 |
| 262 | 4 | model_version | u32 packed MAJOR<<16 \| MINOR<<8 \| PATCH |

REPLAY quotes (integration note): the TermsDoc carries `replay: true` and `replay_window: {start_ts, end_ts}` (the
historical window judged); the resolver uses that window instead of the Policy's start/end and decides as of
`end_ts + 4 h + 15 min`. Issued only by the admin endpoint; excluded from live statistics. The genesis hash is
compiled into the program from `LIFELINE_GENESIS_B58` (default devnet; `programs/lifeline/build.rs`).

### 3.2 LIFELINE_VERDICT_V1 — signed by the settler key (162 bytes)

| Off | Size | Field | Notes |
|---|---|---|---|
| 0 | 19 | domain | ASCII `LIFELINE_VERDICT_V1` |
| 19 | 32 | program_id | |
| 51 | 32 | genesis_hash | |
| 83 | 32 | policy | Policy PDA |
| 115 | 1 | verdict | 1 PAYOUT, 2 NO_EVENT, 3 REFUSE, 4 DELAY |
| 116 | 2 | code | u16: 0 for PAYOUT/NO_EVENT; 200..=399 for REFUSE; 400..=499 for DELAY |
| 118 | 4 | rule_version | u32 packed (resolver rule set) |
| 122 | 8 | decided_at | i64 |
| 130 | 32 | evidence_commit | SHA-256(`LIFELINE_EVIDENCE_V1` ‖ 0x00 ‖ canonical JSON of PublicEvidence) |

Canonical JSON = RFC 8785 style: UTF-8, sorted keys, no whitespace, integers as integers, decimals as
strings with fixed precision (prices: 12 significant digits as string). Implemented once in
`lifeline/codec/canonical.py`.

DELAY verdicts are NOT posted onchain (settler retries offchain, max 6 attempts, 30 min apart; after that
the resolver must decide PAYOUT/NO_EVENT/REFUSE with the data it has). The program rejects verdict 4.

## 4. Onchain program `lifeline`

Seeds (all `b"..."` ASCII):

| Account | Seeds | Key fields |
|---|---|---|
| Config | `["config"]` | admin, pricing_key, settler_key, usdc_mint, treasury (USDC token acct), protocol_fee_bps (default 1000), max_quote_ttl_secs (120), expire_grace_secs (21_600), paused: bool, bump |
| Vault | `["vault", tier u8]` (0 Core, 1 Frontier) | tier, usdc_vault (token acct PDA `["vault_usdc", vault]`), total_assets u64, total_shares u64, locked u64, max_utilization_bps (8000), per_token_cap_usdc, per_policy_max_usdc, daily_cap_bps_of_assets (2500), day_index i64, day_sold u64, bump |
| Position | `["position", vault, owner]` | owner, vault, shares u64, bump |
| TokenExposure | `["exposure", vault, token_mint]` | open_cover u64 |
| Policy | `["policy", quote_id[16]]` | quote_id, buyer, token_mint, vault, cover, premium, start_ts, end_ts, terms_commit, model_version, flags, status u8 (0 Active, 1 Payout, 2 NoEvent, 3 Refused, 4 Claimed, 5 Expired), verdict_code u16, rule_version u32, evidence_commit [32], decided_at i64, bump |
| BookCommit | `["book", seq u64 LE]` | seq, root [32], count u32, from_ts, to_ts, kind u8 (1 quotes, 2 policies, 3 verdicts) |

Share math: virtual offset to defeat donation/inflation: `shares = amount * (total_shares + 1e6) / (total_assets + 1)`
(rounded down); redeem `amount = shares * (total_assets + 1) / (total_shares + 1e6)` (rounded down). Free
capital = total_assets − locked. Withdraw requires amount ≤ free capital.

Instructions:

| Ix | Signer | Effect / checks |
|---|---|---|
| `initialize_config(pricing_key, settler_key, protocol_fee_bps)` | admin | creates Config; usdc_mint + treasury accounts |
| `update_config(...)` | admin | rotate keys, fee, pause flag, ttl/grace bounds |
| `create_vault(tier, params)` | admin | creates Vault + its USDC token account |
| `deposit(amount)` | underwriter | transfers USDC in, mints shares to Position |
| `withdraw(shares)` | underwriter | burns shares, transfers USDC out; fails `InsufficientFreeCapital` if it would breach locked |
| `buy_policy(quote_id, cover, premium, window_secs, issued_at, expires_at, terms_commit, flags, model_version)` | buyer | requires Ed25519 ix (3.1) by Config.pricing_key; now ≤ expires_at; expires_at − issued_at ≤ max_quote_ttl; window == 86_400; Policy PDA init (replay of quote_id impossible); caps: cover ≤ per_policy_max, token open_cover + cover ≤ per_token_cap, day_sold + cover ≤ daily_cap_bps × total_assets, locked + cover ≤ max_utilization × total_assets; transfers premium from buyer: fee → treasury, rest → vault (total_assets += net); locked += cover |
| `settle_policy(verdict, code, rule_version, decided_at, evidence_commit)` | anyone (relayer) | requires Ed25519 ix (3.2) by Config.settler_key; policy Active; verdict ∈ {1,2,3}; code range check; PAYOUT allowed any time ≥ start_ts (immediate trigger); NO_EVENT only after end_ts; REFUSE any time; sets status/code/rule/evidence; NO_EVENT/REFUSE unlock cover (locked −= cover, exposure −= cover) |
| `claim(…)` | buyer | status Payout; transfers cover from vault to buyer; total_assets −= cover; locked −= cover; status Claimed; no deadline (a PAYOUT is always claimable) |
| `expire()` | anyone | status Active: only if now > end_ts + expire_grace (the settler never answered) → status Expired, cover unlocked, net premium refunded to the buyer from the vault (a settler failure must never profit underwriters). Status NoEvent or Refused: finalizes the settled policy at any time → status Expired, no funds move (settle_policy already unlocked the cover and released the exposure; the net premium stays earned by the vault); the account is kept (not closed, no rent refund) with verdict_code, rule_version, decided_at and evidence_commit unchanged so the verdict stays verifiable onchain. Expired with evidence_commit ≠ 0 = finalized after a verdict (verdict_code 0 → NO_EVENT, 200..=399 → REFUSE); evidence_commit = 0 = refunded settler failure. Payout, Claimed, Expired: no-op (a PAYOUT is never expired). buyer_usdc must be the buyer's USDC account in every case. Emits `PolicyExpired { refund }` (0 when finalizing). |
| `commit_book(seq, root, count, from_ts, to_ts, kind)` | pricing_key or settler_key | creates BookCommit (forward book anchoring of OUR quote/policy/verdict data) |

Events (`emit!`): `PolicyBought`, `PolicySettled`, `PolicyClaimed`, `PolicyExpired`, `Deposited`, `Withdrawn`, `BookCommitted`.

Errors (Anchor `#[error_code]`, order fixed): Paused, Unauthorized, BadEd25519Ix, SignerMismatch, MessageMismatch,
QuoteExpired, QuoteTtlTooLong, BadWindow, CapPolicyMax, CapToken, CapDaily, CapUtilization, InsufficientFreeCapital,
PolicyNotActive, BadVerdict, BadCode, TooEarly, NotPayout, MathOverflow, ZeroAmount, WrongMint, WrongVault.
Appended after them, never renumbered: BadParam (6022), InsufficientShares (6023), WrongTreasury (6024), then the
P1 bond errors 6025–6032 (section 8).

## 5. Codes (subset of IMPLEMENTATION_PLAN Appendix A, same numbers)

Verdicts: PAYOUT, NO_EVENT, REFUSE(code), DELAY(code).

REFUSE (settlement): 201 R_DOMINANT_SELLER (one wallet > 50% of sell volume in crash window), 202 R_SELF_DEALING
(seller == policy buyer, or funded by buyer/creator one hop), 203 R_CROSS_POOL_DIVERGENCE, 204 R_SPIKE_AND_REVERT,
205 R_ANOMALOUS_ONLY, 301 R_INELIGIBLE_BUYER, 302 R_POSITION_EXITED.
DELAY: 401 D_DATA_LATE, 402 D_TRIGGER_PENDING, 403 D_COVERAGE_LOW, 404 D_SOURCE_ERROR, 410 D_RESERVE_GAP.
Quote refusals (offchain only): 1001 Q_TOO_YOUNG, 1002 Q_TOO_QUIET, 1003 Q_NOT_LONG_TAIL, 1004 Q_MINT_OR_FREEZE_AUTHORITY,
1008 Q_NO_POOLS, 1101 Q_BUYER_INSIDER, 1103 Q_NO_HOLDINGS, 2001 Q_UNCERTAIN, 2002 Q_PRICE_TOO_HIGH,
3001 Q_SIGNAL_CONCENTRATION, 3003 Q_SIGNAL_CREATOR_SELLING, 3005 Q_SIGNAL_ANOMALOUS_TRADES, 3006 Q_SIGNAL_RESERVE_DRAIN,
4001 Q_CAP_HOLDINGS, 4002 Q_CAP_POLICY_MAX, 4006 Q_CAP_TOKEN, 4008 Q_CAP_VAULT_DAILY, 4009 Q_CAP_VAULT_UTILIZATION,
4011 Q_CAP_MIN_COVER, 5001 Q_DATA_STALE, 5002 Q_DATA_UNAVAILABLE.
Single source: `lifeline/codes.py` (Python) and `programs/lifeline/src/constants.rs` (range checks only).

## 6. Death triggers (policy terms)

- Reference price P_ref = liquidity-weighted clean hourly close at purchase (last closed hour).
- Price trigger: liquidity-weighted clean hourly close ≤ 0.20 × P_ref at any hour close in (start, end].
- Liquidity trigger: sum of quote-side reserves of the main pools (RPC) ≤ 0.10 × the sum at purchase, confirmed by
  2 consecutive samples ≥ 5 min apart.
- Clean close: an hourly close < 50% of the previous traded close that is back above 50% of it at the next traded
  close is a bad print → replaced by the previous close.
- Liquidity weights: pool quote-side reserve USD at purchase (from the TermsDoc pool set, max 5 pools, weight ppm).

## 7. Python interfaces (stable signatures)

```python
# lifeline/model/pricing.py
def quote(mint: str, buyer: str, cover_usdc: int, *, now: int) -> Quote | Refusal
# lifeline/resolver/engine.py
def resolve(bundle: EvidenceBundle, rule_version: str = "1.0.0") -> Verdict   # pure, deterministic
def collect_bundle(policy: PolicyView, cg: CoinGeckoClient, rpc: RpcClient) -> EvidenceBundle
# lifeline/codec/messages.py
def quote_message(q: Quote, program_id: bytes, genesis: bytes) -> bytes        # 266 bytes
def verdict_message(v: Verdict, policy_pda: bytes, program_id: bytes, genesis: bytes) -> bytes  # 162 bytes
```

Golden vectors: `tests/golden/messages.json` (hex of both messages for fixed inputs) — generated by Python, asserted
by the Rust tests.

## 8. P1 creator bonds (normative, append-only)

First-loss capital posted against one covered token. Everything in sections 3–4 stays byte-compatible: no existing
account layout, PDA, instruction, instruction data or error code changes. `buy_policy`, `settle_policy`, `claim` and
`expire` behave exactly as before (a P0 client never meets a bond). Constants in
`programs/lifeline/src/constants.rs`, mirrored in `lifeline/bonds.py`.

### 8.1 Accounts (new)

| Account | Seeds | Fields (Borsh, in order) |
|---|---|---|
| Bond | `["bond", token_mint]` | token_mint, owner, bond_usdc (token acct PDA `["bond_usdc", bond]`, authority = Bond PDA, mint = Config.usdc_mint), amount u64 (held: posted − withdrawn − paid), reserved u64 (Σ BondCover.amount with status Reserved), paid_total u64, posted_total u64, last_post_ts i64, bump u8, bond_usdc_bump u8 |
| BondCover | `["bond_cover", policy]` | policy, bond, vault, amount u64 (the bond's share of this policy, fixed at purchase), status u8 (0 Reserved, 1 Paid, 2 Released), resolved_at i64, bump u8 |

free = Bond.amount − Bond.reserved.

### 8.2 Quote flag

LIFELINE_QUOTE_V1 `flags` bit2 = BONDED (`FLAG_BONDED = 4`). The pricing service sets it when the token's Bond has
free > 0 at quote time (house quotes never). It is signed like every other byte, so:
- `buy_policy` keeps its P0 mask (REPLAY | BLINK_ORIGIN): a BONDED quote fails there with BadParam (6022), so a buyer
  cannot skip the bond;
- `buy_policy_bonded` accepts BLINK_ORIGIN | BONDED and requires BONDED (else BondFlagMissing). REPLAY is not in its
  mask, so REPLAY | BONDED fails with BadParam (6022): a REPLAY policy settles at once on a historical window, and its
  PAYOUT must never move a real bond. The service never signs that combination either (REPLAY quotes carry
  `flags = REPLAY` only).

### 8.3 Instructions (appended)

| Ix | Signer | Effect / checks |
|---|---|---|
| `post_bond(amount u64)` | poster | not paused; amount ≥ BOND_MIN_POST_USDC (10_000_000 = 10 test USDC) else BondTooSmall. Creates Bond + bond_usdc on first use (owner = poster). Owner rule: only `owner` may post; a different poster takes the bond over only when it is empty (amount = 0 and reserved = 0), else BondNotOwner. Transfers `amount` from the poster's USDC account; amount += , posted_total += , last_post_ts = now. Accounts: poster, config, token_mint, usdc_mint, bond, bond_usdc, poster_usdc, token_program, system_program |
| `withdraw_bond(amount u64)` | owner | amount > 0 (ZeroAmount); signer = Bond.owner (BondNotOwner); now ≥ last_post_ts + BOND_WITHDRAW_COOLDOWN_SECS (86_400) else BondCooldown; amount ≤ free else BondLocked; bond_usdc must be Bond.bond_usdc (WrongBond). Transfers to the owner's USDC account; amount −= . Allowed while paused. Accounts: owner, config, bond, bond_usdc, owner_usdc, token_program |
| `buy_policy_bonded(...)` | buyer | Instruction data identical to `buy_policy`; accounts = the 12 `buy_policy` accounts in the same order, then bond (`["bond", token_mint]`, must exist), bond_cover (init `["bond_cover", policy]`). Runs the full `buy_policy` logic (same Ed25519 quote check, caps on the FULL cover, premium split, locked += cover), then reserves part = min(cover, free): Bond.reserved += part, BondCover{amount = part, status Reserved}. part may be 0 (bond exhausted). |
| `resolve_bond()` | anyone | BondCover status must be Reserved (BondAlreadyResolved). Policy status Payout or Claimed → the bond pays first: transfers part from bond_usdc to the policy's vault_usdc, Bond.amount −= part, reserved −= part, paid_total += part, Vault.total_assets += part, status Paid. NoEvent, Refused or Expired → reserved −= part, status Released (no funds move). Active → BondPolicyOpen. Accounts: caller, policy, bond_cover, bond (seeds from policy.token_mint), bond_usdc (WrongBond), vault (= policy.vault, WrongVault), vault_usdc (WrongVault), token_program |

Payout path. `settle_policy(PAYOUT)` is unchanged and marks the full cover as lost (total_assets −= cover,
pending_payouts += cover). `resolve_bond` then moves the bond's share into the vault (total_assets += part), so the
vault's loss is cover − part and the bond's is part; `claim` is unchanged and pays the buyer the full cover from
vault_usdc. The settler sends `[Ed25519, settle_policy, resolve_bond]` in ONE transaction for policies with a
Reserved BondCover (the vault never shows the full loss), and the relayer-built expire transaction includes it
too. The buyer's claim transaction never includes it (claim pays the full cover either way, and it would race the
sweeper below: a bond resolved between build and signature would fail the whole claim with 6031). If the BondCover
read fails when the settle transaction is built, the verdict lands without `resolve_bond`; the service's bond
sweeper (each settle loop) then sends `resolve_bond` on its own for every BONDED policy that is PAYOUT, NO_EVENT,
REFUSE, Claimed or Expired with a BondCover still Reserved, and retries until it lands. Keeping settle and resolve
close matters: `resolve_bond` raises Vault.total_assets, so between a PAYOUT and its resolve a new deposit would
buy shares at the post-loss price. It is permissionless, so anyone (an underwriter, the creator) can force it;
reserved capital can never be withdrawn before it is resolved. Invariant kept:
token balance of vault_usdc == total_assets + pending_payouts; token balance of bond_usdc == Bond.amount.

Events: `BondPosted`, `BondWithdrawn`, `BondReserved`, `BondResolved` (appended).

### 8.4 Errors (appended after 6024, order fixed)

6025 BondTooSmall, 6026 BondNotOwner, 6027 BondLocked, 6028 BondCooldown, 6029 BondFlagMissing, 6030 BondPolicyOpen,
6031 BondAlreadyResolved, 6032 WrongBond.

### 8.5 "Bonded X%" (display rule)

- Token badge: `bonded_bps = min(10_000, floor(free × 10_000 / per_token_cap_usdc))` with per_token_cap_usdc of the
  Core vault (tier 0); 0 when there is no Bond or the cap is 0. Shown as "Bonded X%" with X = floor(bonded_bps / 100),
  and "Bonded <1%" for 0 < bonded_bps < 100. Meaning: the share of the most cover anyone can hold on this token that
  the bond's free capital would absorb first. Read from the Bond and Vault accounts when shown.
- Per policy (book rows, policy views): BondCover.amount, the bond share fixed at purchase, and
  `policy_bonded_bps = floor(amount × 10_000 / cover)`. For a quote: from_bond = min(cover, free),
  from_vault = cover − from_bond, as of quote time; the purchase fixes the real number onchain.

### 8.6 Who posted it (creator proof)

The program cannot see mainnet, so it records only the posting wallet (Bond.owner). The web app labels a bond as
the creator's only when Bond.owner equals the token's current MAINNET mint authority, or the update authority of the
token's Metaplex metadata account (`["metadata", metaqbxx…, mint]` under the Token Metadata program), read from
mainnet RPC when displayed. Otherwise it says "posted by <wallet>". Covered tokens have no mint authority (refusal
1004) and pump.fun metadata is owned by the launchpad, so for those the label is always "posted by <wallet>".

Known limit (bond squatting). There is one Bond per token, and only its owner can add to a bond that holds capital.
Anyone can post the 10 test-USDC minimum for a token before its creator does and keep it there; the creator then
cannot post a bond for that token (BondNotOwner) until the squatter withdraws everything (an empty bond passes to the
next poster). No funds are at risk and the web app labels such a bond "posted by <wallet>", not the creator's. A
takeover by a verified creator would need mainnet authority data the program cannot see, so it is not built.

