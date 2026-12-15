# P0 status (P0 gate)

Snapshot 2026-12-15 09:05 UTC (devnet run 08:28–08:41 UTC; fix pass 08:50–09:05 UTC, see "Update 2026-12-15
09:05 UTC" below). Commands in `docs/RUNBOOK.md`. Earlier snapshots (2026-12-14 04:05 UTC, 2026-12-15 01:10 UTC) are
kept below; where they say "devnet FAIL", this section supersedes them.

**Verdict: P0 is NOT complete.** (P1 was started in parallel on 2026-12-15 with the user's approval; see "P1 (in parallel, user-approved)" below.) The program is now deployed on devnet and all three onchain
acceptance flows passed there (`scripts/devnet_up.sh` → `ACCEPTANCE PASS`, exit 0); every devnet book commit is
anchored. One P0 deliverable still fails, and it needs the user:

1. **Public URL.** The book and pages still listen on 127.0.0.1 only (`docs/DEPLOY.md` lists the options).
2. **First git commit.** Done: pushed to GitHub (`main`, commit 4605645 on 2026-12-15).

Decided by the user on 2026-12-15: the unsalted `evidence_commit` over our PublicEvidence document stays as it is
(CONTRACTS §2 reading). See "Decision: evidence_commit and the CoinGecko rule" below.

Honest caveat on the book: book commits seq 0–15 were sealed while the program was not on devnet and were anchored
only at 08:30 UTC today, **after** their `outcome_deadline`. `/v1/book/commits` marks them
`anchored_before_outcome: false`; they do not count as forward evidence. Seq 16–27 and 29–32 were anchored in time
(`true`); seq 28 and 33–39 are verdict/REPLAY commits with no deadline (`null`). From now on the committer anchors
every 10 minutes (seq 40 below).

## P1 (in parallel, user-approved) — 2026-12-15 10:50 UTC

The user approved starting P1 on 2026-12-15, after all three onchain acceptance flows passed on devnet, on the
condition that P1 does not break P0. The two P0 items above that still need the user (public URL, first commit)
are unchanged. Nothing below was committed or deployed. The devnet program is still the P0 build.

| P1 item | State | Where |
|---|---|---|
| Underwriter vault UI | Built and wired: `/vaults` (nav "Vaults"). Deposit and withdraw were signed in the page and finalized on localnet (4 tx, by the vaults agent) | `lifeline/api/vaults_page.py`, `templates/vaults.html`, `static/js/vaults.js`, `tests/test_vaults_page.py` |
| Creator bonds (first loss, "Bonded X%" badge) | Merged into main. Program: `post_bond`, `withdraw_bond`, `buy_policy_bonded`, `resolve_bond`, errors 6025–6032, spec in CONTRACTS section 8. **Not on devnet**: it needs a program upgrade (below). Until then `/bonds` says so and posting is off | `programs/lifeline/src/instructions/bond.rs`, `lifeline/bonds.py`, `lifeline/api/bonds_page.py`, `tests/test_bonds.py`, `t_bond.rs` |
| Manipulation gallery | Built and wired: `/gallery` (nav "Gallery"). The four REFUSE 201 REPLAY cases, every named sell and transfer fetched from mainnet and checked | `lifeline/api/gallery_page.py`, `gallery_cases.json`, `tests/test_gallery_page.py` |
| Wallet funding-link checks | Scan v2 for check 202 is in the resolver, switched on per policy by `"funding_scan": 2` in the TermsDoc. **Not switched on for new policies yet**, so every policy, live or REPLAY, still runs v1 | `lifeline/rpc/funding.py`, `docs/RESOLVER.md` section 10, `tests/test_funding_links.py` |

**P0 still passes after the merge (all run on the merged tree):**

- `uv run pytest -q` → **399 passed**, 0 failed (322 at the P0 gate; +77 P1 tests).
- Rust in `lifeline-anchor:local` (`anchor build && cargo test -p lifeline`) → **3 unit + 148 LiteSVM passed**,
  0 failed. These are the 118 P0 tests, unchanged, plus 30 bond tests. The new `lifeline.so` is 483,600 bytes.
- `lifeline verify` on the three devnet REPLAY policies → **MATCH**, exit 0, on all three:
  `DAYsrjWim3UouiMf7gmpAafW9yMoQ6Ybnm1AoWBTC5jS` (REFUSE 201), `DwEWN6BokXLQBkUudDCxaZYEbkp8R23wau2TtdiX77Aw`
  (PAYOUT), `59sUX84bk7ruFPcfBG5PrtZTKGqxGPs8ZNN9wZYnEtnd` (NO_EVENT). These runs used the default cache, not `--fresh`.
- Localnet acceptance from scratch (`scripts/localnet_up.sh --reset`, which deploys the bond-enabled build and runs
  `scripts/e2e_acceptance.py`) → **ACCEPTANCE PASS**. It covered deposit, a LIVE buy, REPLAY NO_EVENT → expire,
  REPLAY PAYOUT → claim of 100 test USDC, and REPLAY REFUSE 201 naming the three SOLV wallets. All 9 book commits
  are onchain, and `verify` gives MATCH on all three replays.
- A bond smoke run on the same localnet, through the real backend, signed by a throwaway wallet:
  - `post_bond` of 60 test USDC (tx `4ChctwVMMUAs79WaX55jp5tCjsHJtT1utnJd9aEcdAwYimz9qLw41DiiQFWYcFRCQnpRD4ehEUN7gAG5Z6wV2yQ7`).
  - The quote came back flagged BONDED (flags 4), and a LIVE policy was bought through `buy_policy_bonded`
    (tx `4fno9noMs4WtiojAzs7jhQGBwDbqMzqiowoCAMLZJ6PH3uvj3ygVnVFZtxNsnZ4JBEsqU1FnHuDZdZkvqorbwo4x`).
  - The bond now shows 50 reserved and 10 free, and the policy's BondCover reads "reserved".
  - The bonded PAYOUT path (`settle_policy` + `resolve_bond` in one transaction) is covered by the LiteSVM and
    Python tests only. It was not run on a validator.
- `bash scripts/fresh_clone_check.sh --port 8805` → **PASS**, exit 0. In the copy, 394 passed and 5 were skipped:
  the golden episodes that need the CoinGecko cache, which is never committed.
- Pages on a throwaway server (port 8810, loops off, devnet). `/vaults`, `/bonds`, `/gallery`, `/book` and
  `/protect` were checked at 1440, 1280, 1100, 960, 800 and 390 px. Every page returned 200 with no console
  errors. Nothing scrolled sideways, and the nav did not overflow. On devnet `/bonds` reports the upgrade as
  pending; on localnet it shows the post and withdraw form.

**Why devnet is safe before the upgrade.**
- No Bond account can exist on devnet, so no quote is flagged BONDED. Settle and expire add `resolve_bond` only when
  the policy has a BondCover, and the bond sweeper only reads BONDED policies, so it does nothing on devnet. The
  claim transaction never carries `resolve_bond` (since the 11:25 UTC pass below).
- `buy_policy`, `settle_policy`, `claim` and `expire` keep their accounts, data and error order.
- `/bonds` checks the deployed program by simulating `resolve_bond` for a policy that does not exist. The P0 build
  answers with Anchor error 101 (InstructionFallbackNotFound), so the page turns posting off and
  `POST /web/api/bonds/tx` returns 409.

**Devnet upgrade for bonds (prepared, NOT done).**
- The deployed ProgramData holds 375,960 bytes and the new build is 483,600. First run
  `solana program extend FqqS8sjGb2Durn8z1z115DK4AzD9RuScwjZM4axdU2T2 108000`. That is about 0.75 SOL and permanent.
- Then deploy the upgrade. Its buffer is about 3.4 SOL, refunded after the upgrade, so the peak is about 4.2 SOL
  against the admin's ~7.9.
- Build from main with the `cp keys/program-id.json target/deploy/lifeline-keypair.json` step first, and without
  `LIFELINE_GENESIS_B58` (devnet genesis).

**Fixed during integration (tooling only, no P0 logic changed).**
- `programs/lifeline/deploy.sh` and `scripts/devnet_up.sh` had CRLF line endings in the working copy, so
  `set -o pipefail` failed inside the Linux container. They are now LF. A new `.gitattributes` keeps `*.sh` LF.
  `devnet_up.sh` would have hit the same failure.
- `scripts/localnet_up.sh` now exports `SOLANA_DEVNET_RPC=http://127.0.0.1:8899`. `.env` points that variable at
  devnet, and `lifeline.cluster.rpc_url()` reads it for both clusters, so `deploy_devnet.py` was refusing to run
  on localnet.
- The vault P&L on `/vaults` now adds what creator bonds paid into the vault on a PAYOUT (BondCover status Paid).
  This is 0 everywhere today.

**Localnet state.** The `--reset` wiped the local ledger, including the vaults agent's clock-warp work, and moved
`data/localnet.*` to `data/localnet-old-<ts>/`. The localnet backend on :8788 was stopped after the run. :8787 was
not touched.

### P1 review fix pass — 2026-12-15 11:25 UTC

Fixes for the P1 review findings. Nothing committed, nothing deployed, no devnet transaction, no SOL spent. :8787
was not touched; throwaway servers on :8806 (fresh-clone check) and :8812 (page checks) were stopped afterwards.

- **Bond liveness (sweeper).** `Service._resolve_pending_bonds` runs in every settle loop. It finds BONDED policies
  (quote flag bit2) that are PAYOUT, NO_EVENT, REFUSE, Claimed or Expired, reads their BondCovers in one
  `getMultipleAccounts`, and sends `resolve_bond` with the relayer (`LifelineChain.resolve_bond`) for any still
  Reserved. A policy is marked done in `service_meta` (`bond_resolved:<quote_id>`) once its cover is resolved; a read
  or send error leaves it for the next loop. This covers a settle that landed without `resolve_bond` (BondCover read
  failed), an unclaimed PAYOUT, and keeps settle and resolve close (the NAV-capture window of finding 5). 4 new tests
  in `tests/test_bonds.py` (release after NO_EVENT, pay on an unclaimed PAYOUT, retry after read and send failures,
  already-resolved cover marked without sending); the fake chain gained `resolve_bond` with the program's rules.
- **Claim race (6031).** The buyer's claim transaction no longer includes `resolve_bond` (claim pays the full cover
  either way, and it would race the sweeper). `test_claim_tx_never_carries_resolve_bond`.
- **REPLAY | BONDED refused onchain.** `FLAGS_KNOWN_MASK_BONDED` is now BLINK_ORIGIN | BONDED, so `buy_policy_bonded`
  fails with BadParam (6022) for a REPLAY quote; a REPLAY can never reserve or pay out a real bond. The service never
  signed that combination anyway. Rust test `bonded_replay_policy_flags_and_settle_immediately` replaced by
  `buy_bonded_rejects_the_replay_flag`; `buy_bonded_requires_the_bonded_flag` updated. No account, instruction or
  error changes; the IDL differs only in one doc comment (re-synced from the build). `lifeline.so` is still
  483,600 bytes, so the upgrade plan above is unchanged.
- **Bond squatting** documented as a known limit (CONTRACTS 8.6 and the rules panel on `/bonds`). No program change:
  a verified-creator takeover would need mainnet data the program cannot see.
- **Gallery text.** SOLV: the unverified "from 12 Nov" and "first of 40" are gone (summary: "repeated transfers before
  the dump (one of them, from the funding evidence, is below)"; note: "one of the links in the funding evidence").
  U0DF: says creator and buyer links were not checked (a replay has no creator and a placeholder buyer) and that the
  scan found no link to the other top sellers; same correction in `docs/RESOLVER.md` §3. PCB title: "one wallet",
  not "a bot wallet" (also the RESOLVER.md §4 heading).
- **Gallery layout.** The wallet table sits in `.gal-table-scroll` (overflow-x auto). Headless Chrome at 390 px:
  page width 390, each table 454 px wide inside a 300 px box, last column reachable by scrolling; at 800 and 1440 px
  no inner scroll; no console errors. "or replay the window from scratch" now appears only in the branch that also
  shows the verify command (SOLV), not for OIF, U0DF and PCB.
- **Bond wording.** Book tooltip: "Bond share fixed at purchase, paid first on PAYOUT" (the per-policy data carries no
  creator proof); `/protect` empty state "Bond none". `/vaults` fallback: "not shown: the RPC did not return this
  position's full deposit history".

Re-run on this tree:
- `uv run pytest -q` → **404 passed**, 0 failed (399 + 5: claim test replaced by two, 4 sweeper tests, 1 removed).
- Rust (`anchor build && cargo test -p lifeline` in `lifeline-anchor:local`) → **3 unit + 148 LiteSVM passed**, 0
  failed.
- `lifeline verify` (default cache) on `DAYsrjWi…` (REFUSE 201, same three wallets), `DwEWN6Bo…` (PAYOUT),
  `59sUX84b…` (NO_EVENT) → **MATCH**, exit 0 on all three.
- `bash scripts/localnet_up.sh --reset` (deploys this build) → **ACCEPTANCE PASS**: deposit, LIVE buy, REPLAY
  NO_EVENT → expire, REPLAY PAYOUT → claim 100 test USDC, REPLAY REFUSE 201 naming the three SOLV wallets, 9/9 book
  commits, `verify` MATCH on all three replays. The localnet backend on :8788 was stopped afterwards.
- `bash scripts/fresh_clone_check.sh --port 8806` (re-run after the last change) → **PASS**, exit 0; in the copy 399 passed
  and 5 skipped (the golden episodes that need the never-committed CoinGecko cache).
- Not run on a validator: the sweeper and the REPLAY | BONDED refusal (LiteSVM and Python tests only; a bonded
  policy needs a 24 h window or a REPLAY, which is now refused).

## Status per P0 item

| # | Item | Status | Evidence (details below) |
|---|---|---|---|
| 1 | Data: ~10k pools, distinct events per pool-day | **PASS** | 28,198 pools, 21,989 long-tail pool-days, 111 distinct events (24 h merge); `tests/test_data_events.py` |
| 2 | Pricing model, refusals, live signals, OOS calibration → `docs/PROOF.md` | **PASS** (deliverables). The model **under-predicted** the test period | Beta-binomial age × volume, `data/model.json` = `models/model.json` v1.1.0; OOS Brier 0.005215 vs 0.005230 naive; predicted 16.3 events, realized 28 (outside the 95% range 9–25) |
| 3 | Signed ed25519 quotes verified by the program at purchase | **PASS** (LiteSVM, localnet, devnet) | 266-byte LIFELINE_QUOTE_V1, golden vectors shared by Python and Rust; on devnet 4 buys verified onchain by the program (table below) |
| 4 | Anchor program on devnet: config, vault, buy, settle, claim, expire, caps, replay flag, tests per instruction and error path | **PASS** | 3 unit + 118 LiteSVM tests pass (re-run 2026-12-15 08:28 UTC); deployed on devnet 08:30 UTC (deploy tx below); config, two vaults, deposit, buy, settle ×3, claim, expire all landed on devnet |
| 5 | Fair Settle: price + liquidity triggers, checks 201–205, signed verdicts, `lifeline verify` | **PASS** (engine, localnet and devnet onchain) | NO_EVENT, PAYOUT and REFUSE 201 settled on devnet; `lifeline verify --fresh` → `MATCH` on all three |
| 6 | Public live policy book, onchain commits, predicted vs realized, vault P&L | **Book + devnet anchoring: PASS (41/41 commits onchain, roots match; seq 0–15 late, see caveat). Public URL: FAIL** | `/book` 200 on :8787; `/v1/book/commits` lists a tx signature for every commit, none pending |
| 7 | Web app: Protect page, policy page with verify command, `/proof` page | **PASS** (localnet buy through the page; devnet pages serve the devnet policies; not yet tried with a real Phantom wallet) | `/policy/{pda}` 200 for the four devnet policies with REPLAY label, wallets, verify command and "Data by CoinGecko API" |

## P0 acceptance tests

| Acceptance test | Result | Evidence |
|---|---|---|
| `quote` returns the premium and refusal reasons deterministically; a 3-day-old token is refused | **PASS** | `tests/test_model_pricing.py::test_token_refusals` (`age_d=3` → 1001), `test_happy_path_quote` (premium equals closed-form `premium.compute`); live on 2026-12-14: a mainnet token whose pool was minutes old (`7YPPxzFpomugctsyGc1h5EXEFU2tBVoLx9KrQGdwpump`) was quoted twice via `POST /v1/quotes` → both `1001 Q_TOO_YOUNG`, "The token is younger than 7 days.", `age_days 0.0`; the same refusal is shown on `/protect` |
| `docs/PROOF.md` with a real out-of-sample Brier score and a calibration table | **PASS** | `docs/PROOF.md`: Brier 0.005215 vs 0.005230, log-likelihood −176.0 vs −178.7, 12-cell table (12/12 inside their range), reliability chart; also rendered at `/proof` from `data/calibration.json` |
| On devnet: deposit → buy → settle NO_EVENT → expire | **PASS (devnet, 2026-12-15 08:31 UTC)** | Flow A in the devnet table below: deposit 200 test USDC, LIVE buy with a real model quote, REPLAY NO_EVENT buy → settle NO_EVENT → `expire` (onchain status 2 → 5 Expired, no funds moved, verdict kept onchain); all tx `finalized`, no error |
| On devnet: buy → settle PAYOUT → claim (replay policy) | **PASS (devnet, 2026-12-15 08:31 UTC)** | Flow B: REPLAY PAYOUT (NOAF crash window) buy → settle PAYOUT → claim 100.00 test USDC (= cover); onchain status 4 Claimed, flags REPLAY |
| A manipulated replay → REFUSE naming the wallet, and `verify` gives the same result | **PASS (devnet and localnet)** | Flow C on devnet: REPLAY (SOLV window) → REFUSE 201 naming `78zAsTbEW2qc7vKkP2VSEGhbNokpbLBvHKM5nVxvoAy9`, `CaqgoXXYU81RhufY2MSZTuaCYS1YZ1mDaD5tASZZjFBB`, `XcGhHJBmdCC7VmLENZJ1ukrE2v7JzRwhcJmCdGqnsUz`; `lifeline verify DAYsrjWim3UouiMf7gmpAafW9yMoQ6Ybnm1AoWBTC5jS --fresh` → 6/6 checks OK, `MATCH`, exit 0, same three wallets |
| Fresh clone + `.env` from `.env.example` → the app starts by following the README | **PASS (simulated clone)** | `bash scripts/fresh_clone_check.sh` → `PASS`, 23/23 checks, exit 0 (last run 2026-12-15 08:58 UTC, after every change of this fix pass). It copies the would-be tracked set (195 files; no `.env`, `keys/`, `data/`), runs the README blocks literally: 317 passed + 5 skipped (golden episodes that need the never-committed CoinGecko cache), server up, `/v1/health` fitted model, `/book` `/protect` `/proof` 200 with "CoinGecko API", quote reaches the model, `lifeline verify --help`. A real `git clone` needs the first commit (user decision) |

## Test totals

- **Python:** `uv run pytest -q` → **322 passed**, 0 failed (2026-12-15 08:57 UTC, after the fix pass: 2 new verify
  tests; earlier 320 on 2026-12-14 03:55 UTC and 2026-12-15 01:10 UTC).
- **Rust (re-run 2026-12-15 08:28 UTC, current tree, nothing changed in `programs/` since the commit):** in
  `lifeline-anchor:local`,
  `bash -c "cp keys/program-id.json target/deploy/lifeline-keypair.json; anchor build && cargo test -p lifeline"`
  → **3 unit + 118 LiteSVM integration passed, 0 failed**. The deployed `.so` (375,960 bytes) is that build; its
  build-script output holds the devnet genesis `EtWTRABZaYq6iMfeYKouRu166VU2xqa1wcaWoxPkrZBG`.
- **Fresh clone:** `bash scripts/fresh_clone_check.sh` (2026-12-15 08:58 UTC) → **PASS**, exit 0 (195 files copied,
  23/23 checks; in the copy 317 passed, 5 skipped).
- **Localnet acceptance:** `ACCEPTANCE PASS` on 2026-12-14 03:35 UTC (table further below).
- **Devnet acceptance:** `bash scripts/devnet_up.sh` (2026-12-15 08:28–08:31 UTC) → exit 0, `ACCEPTANCE PASS`,
  `data/e2e_acceptance_devnet.json` (`"pass": true`, `"failures": []`), full log
  `data/logs/devnet-up-20261215.log`. Re-checked afterwards: every signature below with `getSignatureStatuses`
  (`searchTransactionHistory`) → `finalized`, `err: null`; every Policy account read and decoded from devnet.

## Devnet acceptance run (evidence)

Cluster devnet (genesis `EtWTRABZaYq6iMfeYKouRu166VU2xqa1wcaWoxPkrZBG`), program
`FqqS8sjGb2Durn8z1z115DK4AzD9RuScwjZM4axdU2T2` (ProgramData `CsNeRSZ7Rb6SttPjfUanNZt6W4sXVF5N4mHXAoYcSwH6`, upgrade
authority = admin `FXfhgvotYGXttt4DD7UffmnJ8kSc1Z5ePTu2VHM1u7XT`, last deployed slot 533282295), backend :8787.
Test-USDC mint `E7ZLayz6mh1cPKoTMK31dMACcp3XU3R6AEFJSH7mH3mR`, treasury `7mfgYAQwgHHsHXWQcRzQ3quVFzhWDd2k1pG3sZVKAhUo`,
Config `62eDFspR2pafArzCxSfAtzuVEBfZcrKWfAbVv8Chh4nm`, Core vault `gtJoMihP9guQTbaSePaR58zQksfcCm7nKRvL5ihFwjL`,
Frontier vault `Cq5doufTBhnLdr5rbxrKTFVEJPbeWJ1MyHMoJcoxcF1N`. Buyer `59tVqkMus4TMfdNLWqN2a8grSmLNJ2uTKheATPczD3aY`,
underwriter `F6vbxXvjqDyE4T23KvysXTrTdKngH23rtB4DP4FdeFYZ`. Explorer: `https://explorer.solana.com/tx/<sig>?cluster=devnet`.

Setup (deploy + `scripts/deploy_devnet.py`):

| Step | Transaction |
|---|---|
| program deploy | [`EojTPDo97XWMpU6WPg5SBTPy1xJspKqEip8xFjKaqPtrTBUktvG3qrE54UXmL4JMtuoTUoP9g9J9yobs1EGLgLy`](https://explorer.solana.com/tx/EojTPDo97XWMpU6WPg5SBTPy1xJspKqEip8xFjKaqPtrTBUktvG3qrE54UXmL4JMtuoTUoP9g9J9yobs1EGLgLy?cluster=devnet) |
| fund pricing key | [`655zL5XLQdrxLsQ1rjdcuYvTE4NWcjyX7BBMHsevoKtQsWaPLmGUbsY7PKbaSNZc6LQwYiibEMvJdZyRddbtLiJA`](https://explorer.solana.com/tx/655zL5XLQdrxLsQ1rjdcuYvTE4NWcjyX7BBMHsevoKtQsWaPLmGUbsY7PKbaSNZc6LQwYiibEMvJdZyRddbtLiJA?cluster=devnet) |
| fund settler key | [`4qTRUZ8Vz3uGndqFChXUHw5V7UHKTDe7EJdM5scNEFxUigjuXietarnW2o2HmiumRfKKKbasf2zKczaxnNMeyCUK`](https://explorer.solana.com/tx/4qTRUZ8Vz3uGndqFChXUHw5V7UHKTDe7EJdM5scNEFxUigjuXietarnW2o2HmiumRfKKKbasf2zKczaxnNMeyCUK?cluster=devnet) |
| create test-USDC mint | [`2ZsQhMGhXPeUpJopWQv8Cm5qKpsM325i8WAni2xpLfa7nYpZpDZWRB4WijQJgCk8j8ZqqdBz5UEDReUSz2Shts62`](https://explorer.solana.com/tx/2ZsQhMGhXPeUpJopWQv8Cm5qKpsM325i8WAni2xpLfa7nYpZpDZWRB4WijQJgCk8j8ZqqdBz5UEDReUSz2Shts62?cluster=devnet) |
| treasury ATA | [`4p5CFeDS4S3RLREVBuFoEU9bexY9g8vLAodjtDrjbcW9qPrVo81dgecQtTFpGCSrDPXMmGA1cVz3mf56Jw2ftYp9`](https://explorer.solana.com/tx/4p5CFeDS4S3RLREVBuFoEU9bexY9g8vLAodjtDrjbcW9qPrVo81dgecQtTFpGCSrDPXMmGA1cVz3mf56Jw2ftYp9?cluster=devnet) |
| `initialize_config` | [`3nEZ2D3NwmZWFg6FCg9ocfQQcRyticP39SWMLDyN5nDD49SRHRcYfnYkC5UtsVXyDsdba6TjhN93MrTTQ95SPXNM`](https://explorer.solana.com/tx/3nEZ2D3NwmZWFg6FCg9ocfQQcRyticP39SWMLDyN5nDD49SRHRcYfnYkC5UtsVXyDsdba6TjhN93MrTTQ95SPXNM?cluster=devnet) |
| `create_vault` Core | [`4ix3SCpjRBcZtcjGX2pamnfWcjppWZwWCWJLhaE5koK8Xgm6MCkb43BHLM18CWA4spmNt7Kg4t2JnX32ZhKgf7aU`](https://explorer.solana.com/tx/4ix3SCpjRBcZtcjGX2pamnfWcjppWZwWCWJLhaE5koK8Xgm6MCkb43BHLM18CWA4spmNt7Kg4t2JnX32ZhKgf7aU?cluster=devnet) |
| `create_vault` Frontier | [`sYSEuAzZ62bU47FZZaAzKcd2A2E1xy5ZVAcytntwLMf1hP3xvQ9DfvPiZ5RB5SgUkyMPCukuKnPVispDMkfKXyM`](https://explorer.solana.com/tx/sYSEuAzZ62bU47FZZaAzKcd2A2E1xy5ZVAcytntwLMf1hP3xvQ9DfvPiZ5RB5SgUkyMPCukuKnPVispDMkfKXyM?cluster=devnet) |
| seed deposit Core 50,000 | [`3q2136HJNz3nUNmNHJHVTctjDgM8A3axtXkKdEgyeFShpds8NE7LsWmV1UfyK2VL6rmG8k8oRGLwvqL9oiZQjmGk`](https://explorer.solana.com/tx/3q2136HJNz3nUNmNHJHVTctjDgM8A3axtXkKdEgyeFShpds8NE7LsWmV1UfyK2VL6rmG8k8oRGLwvqL9oiZQjmGk?cluster=devnet) |
| seed deposit Frontier 25,000 | [`BQfYYdWvR5HSWRPsozQvCm1WRxRuhC6FRfZz9F4mW5iNaXkHRbjMmaDvzbSWFpFgDU4EV6VMJPzfYK4khhvEhes`](https://explorer.solana.com/tx/BQfYYdWvR5HSWRPsozQvCm1WRxRuhC6FRfZz9F4mW5iNaXkHRbjMmaDvzbSWFpFgDU4EV6VMJPzfYK4khhvEhes?cluster=devnet) |
| top up pricing to 0.5 SOL (book committer fee payer; after the run) | [`3hHMuLkgN63obDfaasyc8Uz1My2NfyTzbf4WQwLB5mnunHU3oa3PRG15kaHXcVwyhJLff5SD8RAM6PNWwJwKtbKJ`](https://explorer.solana.com/tx/3hHMuLkgN63obDfaasyc8Uz1My2NfyTzbf4WQwLB5mnunHU3oa3PRG15kaHXcVwyhJLff5SD8RAM6PNWwJwKtbKJ?cluster=devnet) |
| top up settler to 0.5 SOL (after the run) | [`3P4SRvqnCF2cae1aJV4TsdW1xbyebTSzfUVKKzYrGeFYAtRALKWvcNKNvoF2mwZcomk4pbcjju4uNSRUrVt5joiS`](https://explorer.solana.com/tx/3P4SRvqnCF2cae1aJV4TsdW1xbyebTSzfUVKKzYrGeFYAtRALKWvcNKNvoF2mwZcomk4pbcjju4uNSRUrVt5joiS?cluster=devnet) |

Flows (`scripts/e2e_acceptance.py`; REPLAY policies are real onchain policies on historical windows, flag bit0,
labelled REPLAY on the book and the policy page):

| Flow | Policy PDA | Transactions | Onchain Policy account (decoded after the run) |
|---|---|---|---|
| A. deposit 200 test USDC (underwriter → Core vault, position `ZqKM8n37bJhqL5yBaRnrvUpU1WpgMpR9mBw24Co9BGT`) | – | deposit [`4kDzc3jczqwzzXSzC4UEvQmzJSorzpD2GzzBR4KC9KUJYpXvsdpmwp3vgbfVS5j1wVhfRKdXDXrzoSG5oBb8fBVo`](https://explorer.solana.com/tx/4kDzc3jczqwzzXSzC4UEvQmzJSorzpD2GzzBR4KC9KUJYpXvsdpmwp3vgbfVS5j1wVhfRKdXDXrzoSG5oBb8fBVo?cluster=devnet) | total_assets grew by exactly 200 USDC, shares minted |
| A. LIVE buy (real model quote, `9F3cYEdZSw3BeNerZafSsDoqBoefRg5QTAPos2vjpump`, premium 1.80 USDC for 50 USDC cover, P(event 24 h) 1.34%) | `5KwcEkCCJgL7Gy421Lv6TtqB92tmP2dMrdkqctoxAsHB` | buy [`38SBWVpYyXCCV14RYQTZQDNfiw5TpUn1NYbAUmXPN8xUGUZtrSK5fR4LJ2VyuW7QpvMtmbcm9W1rgJjv62K6Rbhg`](https://explorer.solana.com/tx/38SBWVpYyXCCV14RYQTZQDNfiw5TpUn1NYbAUmXPN8xUGUZtrSK5fR4LJ2VyuW7QpvMtmbcm9W1rgJjv62K6Rbhg?cluster=devnet) | status 0 Active, flags 0 (LIVE), window ends 2026-12-16 08:31 UTC; the settler loop decides it then |
| A. REPLAY NO_EVENT → expire (NOAF, quiet window 2026-12-01 21:00 UTC) | `59sUX84bk7ruFPcfBG5PrtZTKGqxGPs8ZNN9wZYnEtnd` | buy [`2gDyRVmmjGUWu1WLLDqavD5KSaiLCNZEvQU6SJRJZD6tBpfqQcZ2LdhkwUsuJtsAwLVvxDizg4abYcuEFBKs8uSK`](https://explorer.solana.com/tx/2gDyRVmmjGUWu1WLLDqavD5KSaiLCNZEvQU6SJRJZD6tBpfqQcZ2LdhkwUsuJtsAwLVvxDizg4abYcuEFBKs8uSK?cluster=devnet), settle [`zMDf7Zr46gqZ1sGeQjLyKjfyQemu8Ep3AQDbcaHeS8VDB8qFZ3hfF8F1KrVLjP7MTXDmubkF2Pc3CLa9wUAxXUk`](https://explorer.solana.com/tx/zMDf7Zr46gqZ1sGeQjLyKjfyQemu8Ep3AQDbcaHeS8VDB8qFZ3hfF8F1KrVLjP7MTXDmubkF2Pc3CLa9wUAxXUk?cluster=devnet), expire [`2tGQrKaZsAbpuHE71bh5kK1w134PxuwcfAYEjUR7zGH6pf35Dy2fFT1YSifJTRaMrCLby1rQJYKbznhdqxHQGmKu`](https://explorer.solana.com/tx/2tGQrKaZsAbpuHE71bh5kK1w134PxuwcfAYEjUR7zGH6pf35Dy2fFT1YSifJTRaMrCLby1rQJYKbznhdqxHQGmKu?cluster=devnet) | status 5 Expired, flags REPLAY, code 0, evidence `3bf984ba…`; buyer and vault balances identical before and after expire |
| B. REPLAY PAYOUT → claim (NOAF crash, window 2026-12-02 21:00 UTC) | `DwEWN6BokXLQBkUudDCxaZYEbkp8R23wau2TtdiX77Aw` | buy [`5DgGA3Fpdm3jijqbDGPeQ2SBi6CJLu2xq2Q2AsqSrez6HTX9d1Bbse7K3JPr8jSCaHiAuStJbAKBXMSgAhYsoh6H`](https://explorer.solana.com/tx/5DgGA3Fpdm3jijqbDGPeQ2SBi6CJLu2xq2Q2AsqSrez6HTX9d1Bbse7K3JPr8jSCaHiAuStJbAKBXMSgAhYsoh6H?cluster=devnet), settle [`3JQTXFmbtqjqYGyXZGvPcfiTvN8EspKN5NTZP6a4KSXedpV2ZkiyQto87opdohRmmC1zLbxNbim2wiCEJAYNmnLS`](https://explorer.solana.com/tx/3JQTXFmbtqjqYGyXZGvPcfiTvN8EspKN5NTZP6a4KSXedpV2ZkiyQto87opdohRmmC1zLbxNbim2wiCEJAYNmnLS?cluster=devnet), claim [`3zz1YU5A1hxWFCwMUYWH8HD13eeBfRf1wG9ZiWBKiy11AUkeY86HEZXg4rFDpsGz5YKt1nLADjKbwxB8SCcY9Y2X`](https://explorer.solana.com/tx/3zz1YU5A1hxWFCwMUYWH8HD13eeBfRf1wG9ZiWBKiy11AUkeY86HEZXg4rFDpsGz5YKt1nLADjKbwxB8SCcY9Y2X?cluster=devnet) | status 4 Claimed, flags REPLAY, evidence `e77d860f…`; 100.00 test USDC paid (= cover) |
| C. REPLAY REFUSE 201 (SOLV, window 2026-11-18 02:00 UTC) | `DAYsrjWim3UouiMf7gmpAafW9yMoQ6Ybnm1AoWBTC5jS` | buy [`eu7DfCnHRePS3FdQRrp3okAAVEgAhJbwEUg6gTbCve7DqLFuYhXrzouBBj4WiB5dDapsiw7ozVCuui5XEUvy7cP`](https://explorer.solana.com/tx/eu7DfCnHRePS3FdQRrp3okAAVEgAhJbwEUg6gTbCve7DqLFuYhXrzouBBj4WiB5dDapsiw7ozVCuui5XEUvy7cP?cluster=devnet), settle [`4oGCqjS6s2nk97FDCeUeVUNttyGS4QzYL6Uqv8krGT3hnxzauoDhfk26d4QpTzz2EwSy7cqcKJtUx58oReweEeVc`](https://explorer.solana.com/tx/4oGCqjS6s2nk97FDCeUeVUNttyGS4QzYL6Uqv8krGT3hnxzauoDhfk26d4QpTzz2EwSy7cqcKJtUx58oReweEeVc?cluster=devnet) | status 3 Refused, code 201, flags REPLAY, evidence `941c1819…`; names the three wallets above |
| D. book commits | – | 40/40 `commit_book` onchain with matching roots during the run (seq 0–39, e.g. seq 0 [`4T3Uvg7U…`](https://explorer.solana.com/tx/4T3Uvg7UMBZKakkjhhRCmrKxsj8GdtzrrJUtgp27UkCoNM5BrcimjnvuuECw9dQVdD9aSKKDUmmPeRvsSz99FXFm?cluster=devnet), seq 39 [`4qv2VGAB…`](https://explorer.solana.com/tx/4qv2VGABEhefTqd6B1vkUDEqME4oFvgM7BB4VKpMFaJr4R3UWncyKGarE1g2NTNFWbA2DNXv6U8i5Proe2edUV8b?cluster=devnet)); then seq 40 sealed and anchored by the backend's own 10-minute committer loop at 08:40 UTC, [`9v4EQRAf…`](https://explorer.solana.com/tx/9v4EQRAfVVqgo3LxaEBCQyeEjTo94EZCnAAybPUAgoYKo9kiwwgaYeRkyd6NMqvsFrBt2E6U76SJBcLNbbFQZSg?cluster=devnet), BookCommit `RBb3TXxRpcoKn7tPLx3JpcW9rqRUedS3QLRRs3PHLqi`, root matches, `anchored_before_outcome: true` | all 41 signatures `finalized`, no error; every signature is listed in `/v1/book/commits` and `data/e2e_acceptance_devnet.json` |

`lifeline verify <pda> --fresh` (run by the acceptance script, own CoinGecko cache `data/cache-verify`): all six
checks (onchain_account, terms_commit, published_evidence, verdict, code, evidence_commit) OK, `MATCH`, exit 0 for
`59sUX84b…` (NO_EVENT, Expired onchain), `DwEWN6Bo…` (PAYOUT, Claimed) and `DAYsrjWi…` (REFUSE 201, same three
wallets in the text output).

Backend :8787 after the run (restarted by `devnet_up.sh` at 08:30 UTC with the same command as RUNBOOK §6, still
running): `/v1/health` ok, cluster devnet, `pricing_stub` false, all four loops ok; `/policy/{pda}` 200 for the four
policies above; `/book`, `/protect`, `/proof`, `/v1/book/stats`, `/v1/vaults` 200; `/v1/book/commits` 41 commits,
all `onchain` with a tx signature, none pending.

SOL (devnet): admin 10.000 → 9.029 after the deploy (ProgramData rent 0.9685 SOL; the upload buffer was refunded)
→ 8.722 after setup and the flows → **7.897 SOL remaining** after topping up the pricing and settler keys to 0.5 SOL
each (pricing pays `commit_book`, about 0.0006 SOL per commit). Buyer 0.044 SOL, underwriter 0.049 SOL.
Note: RUNBOOK §4 estimated about 2.6 SOL of rent for the deploy; the actual ProgramData rent on devnet was 0.9685 SOL
(`getAccountInfo` → 968,542,475 lamports for 376,005 bytes, equal to `getMinimumBalanceForRentExemption(376005)`).
RUNBOOK §4, `scripts/devnet_up.sh` and `programs/lifeline/deploy.sh` now say about 1 SOL of ProgramData rent plus a
temporary buffer of the same size during a deploy or upgrade (fixed in the 09:05 UTC pass).

## Localnet acceptance run (evidence)

Validator container `lifeline-localnet`, genesis `5huSncuG7iYT4vWGwAFqXmZkiQmh9BkaSJFadJuaSAVx`, program
`FqqS8sjGb2Durn8z1z115DK4AzD9RuScwjZM4axdU2T2` (current build), backend :8788. Buyer
`59tVqkMus4TMfdNLWqN2a8grSmLNJ2uTKheATPczD3aY`, underwriter `F6vbxXvjqDyE4T23KvysXTrTdKngH23rtB4DP4FdeFYZ`.

| Flow | Policy | Transactions | Onchain Policy account now (decoded in this gate) |
|---|---|---|---|
| A. deposit | Core vault `gtJoMihP9guQTbaSePaR58zQksfcCm7nKRvL5ihFwjL` | deposit 200 test USDC `5CypQuFCZXxLyEWaAgBCbojSV15HFjKN34QqNz7YfyR2MPMC5M8fkMgLJmq8E1EdovDEaHp7JRUmMUDPefMYPnNK` | – |
| A. LIVE buy (real quote, `6f27mW2djEWSoJ5NCKAeXXsehwQJbvHVLqwfqhJYpump`, 0.50 USDC for 50 USDC, P(event 24 h) 0.237%) | `2ByXV7bMyMteyqCWJyDDTHFyEDno5xsXbb6GQPf42cR4` | buy `2qJP53qbGBindaDysxBdARrSqV2V7DP4QPwQDBhkAQwb41a5R7atYuMXL8WUWsCjGKPZT8zUy9CAR9fx1VwYcGHd` | status 0 Active, window ends 2026-12-15 03:34 UTC |
| A. REPLAY NO_EVENT → expire (NOAF, quiet window 2026-12-01 21:00 UTC) | `9xxbiMQU2Rc7LxSwkwfsRP3fbEuScyqbZgQXmoZbvsZf` | buy `4xsgdVzvKzzjPzLpwAN6DEwaBY1fKsg8n7cjwaHBttkJudsBRzporn4vPkY4xG77tA68B8CQCttUP4wdooX3MXUs`, settle `2Rb5HKpTKQVyTiqsXM6etSz6jMXRY8u3T3QV6gaH287zE52sb2Agtq3TT4FssSLT2WBDtpiXg1MWLJ12Cu5Quu1p`, expire `2ixQTAVc22Sa1cspy4584EAdBcTAJSMGLZjkKho2cCG35ruQakjXCKJJsD1Cm9PC8oCQ4BgAu1SNSxsi5QuYCd1C` | status 5 Expired, flags REPLAY, code 0, evidence `aa51de9a…`; buyer and vault balances identical before and after expire |
| B. REPLAY PAYOUT → claim (NOAF crash, window 2026-12-02 21:00 UTC) | `5D3mWE2Rm5KSKyBM2eqWS6oMkf5aVqhyn1811ZEyyAaD` | buy `2we7g54XfdQcyNUqXh8ENosfa1epmdRJs7EfoWdgjjKGT5ZtJRHtnXQhPEx25kFv1UCvftg6896hYyZcxN55aA5z`, settle `pbX32WQV7MiCWf81QFQ29eWb7BgohsQhDSrjNyiS4ZgU6RXsSx6VvQX9pCG8ueGhSt9NYfMSH6RQfYX8AmBJTuL`, claim `2UHF4QVWrBckqF5FCCc6nHuaM1m7PyL55zLwoE1EvK4Qb68m63ycmaeVusmjyRxcHtW5oE9D1iZgtVhWQZHQ1ubU` | status 4 Claimed, flags REPLAY, evidence `b6c4ff40…`; 100.00 test USDC paid |
| C. REPLAY REFUSE 201 (SOLV, window 2026-11-18 02:00 UTC) | `4ZaxjEjEz94ga5uWTRA3CSLW6SWrJvwr6RPTzyfE7zU1` | buy `3TMVLtzkpiYXCs9kYhXBjbTjMDJhf3SYUtLFoQKggXPa1uo7KY3SaGFUrwfM3Cox7G95uqoZdXw3eno1M29u7mwj`, settle `5uxSL7XrMjnqc531o6Z8Kek9G2DMfJuL1Zp81JjouxHf7SDe9VDEpRE1UjeRbVVGPeJzDbgugqpeG3o78h25mE58` | status 3 Refused, code 201, flags REPLAY, evidence `e49f61fd…` |
| D. book commits | – | 18/18 `commit_book` onchain with matching roots (seq 0–17), e.g. seq 17 `2Niba8HBUaGqEbooqYoUxroj51wzmYfYSTXrAmS4RdWCobfrjTEsZJGLxWswAzYTDrPKtijfgmdnFFY6BrFcHeEm` | – |
| Web buy (this gate, through `/protect`) | `J3nXnXrz9t17M2FyWZnC8Vyv8ALmKWSefu6gXhSYD4Xk` | buy `4SGccxHDc5wZv2becaYEf5Lbpog6j6b9KfxUvyzHhbA1wNsWPDEqCQ3KWjnXfCqwqWSc4Y7JPuAPAA1DyVh2RfT4` (`getSignatureStatuses` → finalized, no error) | status 0 Active, window ends 2026-12-15 03:58 UTC |

`lifeline verify` re-run in this gate (`LIFELINE_CLUSTER=localnet uv run lifeline verify <pda> --api http://127.0.0.1:8788`):
all six checks (onchain_account, terms_commit, published_evidence, verdict, code, evidence_commit) OK and `MATCH`
for `4ZaxjE…` (REFUSE 201, same three wallets, group share 78.4%, top wallet 64.2%), `9xxbiM…` (NO_EVENT, now
Expired onchain) and `5D3mWE…` (PAYOUT, top seller 3.4%).

Note: the local validator keeps only recent transaction history (first available block 3637 of slot 3682 at
04:00 UTC), so the acceptance signatures above no longer resolve with `getSignatureStatuses`. The decoded Policy
accounts (status, code, evidence commit) are the durable evidence; the signatures are in
`data/e2e_acceptance_localnet.json`.

**Deviation from the build spec, kept on purpose:** `expire` on a settled NO_EVENT or REFUSE policy sets status
Expired but does not close the account (no rent refund), so `lifeline verify` can still read it afterwards
(`docs/CONTRACTS.md` §4). A nonzero `evidence_commit` on an Expired policy means it was finalized after a verdict.

---

## 1. Data — PASS

- **Cohort:** 28,198 pools sampled by creation time, alive and dead (30,151 CoinGecko calls, under the 60k budget).
  It went past the 10k target because 10k pools gave only 33 events.
- **Long tail:** 1,049 long-tail pools with qualifying exposure, 21,989 pool-days, 111 distinct ≥ 80% crash events.
- **Event counting:** hits less than 24 h apart count as one event (`lifeline/data/events.py`); on average 15.2
  overlapping start points collapse into each event.
- **Tests:** `tests/test_data_events.py`, 11 tests. Files: `data/lifeline.db` (not tracked),
  `lifeline/data/{store,cohort,events}.py`, `scripts/build_cohort.py`, `docs/PROOF.md` §1.

## 2. Pricing model and calibration — PASS (deliverables), calibration miss stated

- **Model:** `lifeline/model/hazard.py` (hierarchical Beta-binomial empirical Bayes, leave-cell-out priors) and
  `premium.py` (adverse-selection load, capital charge, fee gross-up, minimum premium, 2001/2002 refusals).
  Artifact v1.1.0 in `data/model.json`, tracked copy `models/model.json` (aggregate parameters only).
- The activity split is **not proven** (LR 2.24 train / 1.01 production, below the 5% critical value 2.71; out of
  sample age-only scored −175.83 vs −176.01). PROOF.md §2 says so.
- **Quote function:** `pricing.py` `quote()` applies every refusal code in CONTRACTS §5, plus 1101, the
  4006/4008/4009 caps and 5002. No stub: without a loadable model every quote is refused with 5002.
- **Live signals:** `lifeline/signals/live.py` (concentration, creator selling, holder selling, anomalous share,
  reserve drain); reserve readers in `lifeline/rpc/reserves.py` checked against 8 DEX types on mainnet.
- **Out of sample** (4,423 pool-days, 28 events): Brier 0.005215 vs 0.005230 naive, log-likelihood −176.0 vs −178.7.
  **Predicted 16.3, realized 28, outside the 95% range 9–25: the model under-predicted** (test-period crash rate
  1.34× the fit period's). Simulated book loss ratio 54.7% (P5–P95 38–73%), only thanks to the loads.
- **Live quote today:** `6f27mW2d…pump` priced at P(event 24 h) 0.237%, 0.50 USDC per 50 USDC (minimum premium
  binds); breakdown and plain-English reasons shown on `/protect`.
- **Tests:** hazard 16, premium 6, pricing 11, calibration 7, signals 11, pricing-adapter labels 2.
- **Gaps:** signals are not in the backtest (no historical inputs); reserve drain needs an earlier sample; demo mode
  lets a wallet holding none of the token buy up to 250 USDC of cover (stated in the quote breakdown).

## 3. Signed quotes — PASS

- `lifeline/codec/messages.py`: 266-byte LIFELINE_QUOTE_V1 and 162-byte LIFELINE_VERDICT_V1, bound to program id
  and genesis hash (localnet signatures cannot be replayed on devnet).
- Golden vectors both ways (`tests/golden/messages.json` asserted by Rust `t_golden.rs`; `messages_rust.json`
  re-encoded by Python).
- Rust `t_ed25519.rs`, `t_buy.rs`: wrong signer, every tampered field and account, expiry, TTL, role keys, rotation.
- Onchain: every buy in the table above verified the pricing signature in the program, including the one signed in
  the browser.

## 4. Anchor program — PASS (devnet deployed 2026-12-15 08:30 UTC)

- **Code:** `programs/lifeline/src/**`; IDL `programs/lifeline/idl/lifeline.json` identical to the fresh build.
  `tests/test_codec_chain.py` checks every Python instruction builder against the IDL.
- **Tests:** 118 LiteSVM integration + 3 unit. Every error 6000–6024 asserted. New in this round: 7 `expire` tests
  (NO_EVENT finalize with a second open policy untouched, REPLAY NO_EVENT before end, REFUSE 201, wrong token account
  rejected, works while paused, no-op on Claimed, capital stays withdrawable).
- **Vault accounting:** PAYOUT marks the loss at settle (`pending_payouts`), claim pays only the earmarked cover,
  24 h withdraw cooldown after the latest deposit, `premium < cover`.
- **Known limitation:** an underwriter past the cooldown can still withdraw between a public crash and the posted
  PAYOUT at a pre-loss price (needs a withdrawal queue; out of scope).
- **Config front-running closed:** `initialize_config` requires the ProgramData upgrade authority.
- **Localnet:** reset and redeployed with the current build at 03:33 UTC (deploy
  `3nxMUHSYvSVG6mwS7oV4G8x2ysDf2iEQw2uu3xweusVRCsBNComSQ4hm6fKUq5pqaEifhXyrp64C53eTLReYdRse`, `initialize_config`
  `4vZ6hkfLocfVrr24oLobumsY2FEmWotqhbSE65HuVCP2FvGfnE3g8tLEPbxqgz9LZvKnvyXUtuww5f6D9rmiQsh8`); state in
  `data/localnet.json`.
- **Devnet: PASS (2026-12-15).** Was FAIL at the 2026-12-14 snapshot (admin 0 SOL). Deployed by `scripts/devnet_up.sh`
  at 08:30 UTC (deploy tx `EojTPDo9…`, ProgramData `CsNeRSZ7…`, rent 0.97 SOL); full evidence in "Devnet acceptance
  run" above.

## 5. Fair Settle — PASS

- Engine `lifeline/resolver/*`, pure and deterministic (integer ppm); `docs/RESOLVER.md`. 88 resolver/CLI tests.
- No cover for a crash seen before purchase (pre-start VOID, `price_at_quote` binding, pre-drained reserve VOID).
- REPLAY policies: real onchain policies (flag bit0) on historical windows, issued only through the token-gated
  admin endpoint, labelled REPLAY on the book and the policy page, excluded from live statistics.
- All three verdict kinds now posted onchain from the current build and re-verified (`MATCH`) in this gate.
- **Gaps:** hourly revert detection only; replays have no historical reserves (liquidity trigger not established,
  note 503); LP removals by the buyer not detected; rule 201 refuses lone creator/whale dumps too (stated in
  `docs/RESOLVER.md` §4); `verify` for an Expired policy takes the verdict label from the API (code and
  evidence_commit still come from the chain).

## 6. Public real-time book — book PASS, devnet anchoring PASS (seq 0–15 late), public URL FAIL

- **Devnet backend :8787** (restarted in this gate with the new pages): `/v1/health` ok, `pricing_stub` false, all
  four loops ok. Book at 04:03 UTC: 83 quotes (78 HOUSE, 19 STUB kept and labelled), 47 refusals, 0 onchain policies.
- **Merkle commits:** `lifeline/codec/merkle.py`, `docs/BOOK.md`. Localnet: 18/18 onchain with matching roots.
- **Devnet (2026-12-14 snapshot; superseded):** 8 commits (seq 0–7) sealed and pending. They must land before their `outcome_deadline` to count as
  forward evidence: **seq 0–1 by 2026-12-15 01:22 UTC**, seq 7 by 2026-12-15 03:55 UTC
  (`/v1/book/commits` lists `outcome_deadline` per commit). Stopgap: publish `uv run python -m lifeline.api.roots`
  output somewhere externally timestamped.
- **Devnet (2026-12-15 08:41 UTC):** all 41 commits (seq 0–40) onchain with matching roots. Seq 0–15 landed after
  their `outcome_deadline` (the deadlines above were missed while the program was not deployed), so
  `/v1/book/commits` marks them `anchored_before_outcome: false`. Seq 40 was sealed and anchored by the backend's own
  10-minute committer loop.
- **Not public:** bound to 127.0.0.1.

## 7. Web app — PASS (localnet), real wallet untested

Files: `lifeline/api/pages.py`, `lifeline/api/templates/{base,protect,policy,policy_lookup,proof,book}.html`,
`lifeline/api/static/{css,js,vendor}`; tests `tests/test_web_pages.py` (18).

- **`/protect`:** wallet connect or pasted mint, mainnet token list, cover slider, premium with breakdown and plain
  English reasons, refusal panel (code, name, reason), 90 s countdown with auto re-quote, buy steps, vault capacity,
  test-USDC faucet, cluster badge. Checked live: 1001 refusal on devnet backend; full quote on localnet.
- **Real purchase through the page (this gate):** headless Chromium on `http://127.0.0.1:8788/protect`, a wallet
  provider that signs with the e2e buyer keypair using the page's own vendored `@solana/web3.js`; the page fetched
  the quote, the backend-built transaction was signed in the page, relayed by `POST /web/api/send-tx`, confirmed,
  recorded via `/v1/policies/confirm`, and the browser landed on `/policy/J3nXnXrz…` (ACTIVE, 24 h countdown,
  verify command). Buy tx finalized without error; Policy account status 0.
- **`/policy/{id}`:** status chips, countdown, price vs reference chart with the 20% trigger, reserve vs −90%,
  verdict and evidence table naming wallets and tx hashes (mainnet links), resolver notes, REPLAY label, verify
  command, Claim button on PAYOUT. Checked on the ACTIVE, NO_EVENT→Expired, CLAIMED and REFUSE 201 policies above.
- **`/proof`:** every number read from `data/` (calibration, train model, model); states the under-prediction
  plainly; `/proof.md` serves `docs/PROOF.md`.
- **Gaps:** no real Phantom test; Claim button not clicked live (no unclaimed PAYOUT on localnet; covered by tests);
  wallet token list shows shortened mints (no symbols from RPC); on 390 px the evidence table scrolls inside its
  panel. (Fixed at 09:05 UTC: the side panel that called all five top sellers "named" now names only the wallets
  check 201 names; the Active page no longer offers a verify command that cannot work yet.)

---

## Changes made in this gate

- `lifeline/api/pages.py`, `lifeline/api/templates/policy.html`: a NO_EVENT / REFUSE policy that was later
  finalized onchain with `expire` (status 5) was shown as plain NO_EVENT, and a mirrored `expired` status said "the
  net premium was refunded". The policy page now reads the Policy account for settled policies, marks EXPIRED
  alongside the verdict, says no funds moved, and labels the premium as kept by the vault.
  Test `test_settled_policy_finalized_with_expire_is_not_shown_as_refunded`.
- `lifeline/api/pricing_adapter.py`: refusals on the public book were labelled model `1.0.0` (a hard-coded default)
  while the live model is 1.1.0; they now carry the loaded model's version. New `tests/test_pricing_adapter_labels.py`
  (2 tests). Rows written before this fix keep the old label.
- `docs/RUNBOOK.md`: test counts (320 Python, 118 LiteSVM), pages and page helpers, `scripts/e2e_acceptance.py`
  replaces `scripts/e2e.py` in §4, §5 and §7, `--reset`, localnet history note.
- Restarted both backends (:8787 devnet, :8788 localnet) so they serve the pages.

## Update 2026-12-15 01:10 UTC (Pearl light restyle, fix pass)

**Verdict unchanged: P0 is NOT complete.** The devnet flows have still not run (admin 0 devnet SOL, program not
deployed) and there is no public URL. Nothing in `programs/` changed.

- Contrast (WCAG AA) on the policy verdict card: the bloom core is lighter (`color-mix` 60% → 45%, edge 28% → 24%)
  and secondary text inside `.verdict-reveal` uses `#C9C6C0`. Measured in headless Chromium with reduced motion
  (full bloom), 5th-percentile contrast of the "Verdict" label, the refusal code and the reason line is now
  ≥ 6.4:1 under every bloom (PAYOUT, NO_EVENT, REFUSE, DELAY, ACTIVE; DELAY and the others checked by swapping
  the card class) at 1440 and 390 px.
- `/protect` vault status and error lines use the secondary text colour (5.3:1 measured on the raised box).
- `.kv .v` (and the protect quote meta line) wrap with `overflow-wrap: anywhere` instead of `word-break:
  break-all`: words now break at spaces, long hashes still break.
- `/book` and `/` "Predicted vs realized": when every bucket has n = 0 the panel shows "No settled live or house
  policies yet" instead of empty axes.
- Policy page at narrow widths: the sideways-scrolling price chart opens on the trigger episode (mark and
  callout); verified at 390 px on the PAYOUT and REFUSE replays.
- `light.js`: a ±0.5/255 dither on the shader output against banding in the dark ground.
- `docs/image-prompts.md`: the two non-English reference file names replaced by `design/refs/light-main.jpeg`
  (a scan of all tracked plus untracked non-ignored files now finds no Cyrillic).
- Re-run: `uv run pytest -q` → 320 passed; `bash scripts/fresh_clone_check.sh` → PASS (187 files copied, in the
  copy 315 passed + 5 skipped). Rust tests not re-run in this pass (Docker Desktop stopped; no change in
  `programs/`, last result 3 unit + 118 LiteSVM passed on 2026-12-14).
- The backends on :8787 and :8788 were already down when this pass started (last log lines 2026-12-14 14:21 and
  05:26 UTC). They were not restarted here.
- **User decision before the first commit:** `lifeline/api/static/img/pearl-field.png` is a downscaled derivative
  of the reference photo `design/refs/light-main.jpeg`, whose source and licence are not recorded. Nothing reads it
  any more: `light.js` now uses `pearl-field-own.png`, made from our own hero image. Leave `pearl-field.png` out of
  the commit (or delete it) unless that photo is yours or free to publish.

## Update 2026-12-15 09:05 UTC (fix pass after the devnet run)

**Verdict unchanged: P0 is NOT complete** (public URL; first commit). No program change, no new devnet
transaction, no SOL spent (admin still 7.897 SOL). Backend :8787 restarted at 08:55 UTC with the RUNBOOK §6 command
so it serves the new pages; `/v1/health` ok, devnet, all four loops ok; `/policy/{pda}` 200 for the four devnet
policies.

- **`verify` on an Active policy** (`lifeline/resolver/verify.py`, `lifeline/cli.py`): it used to fail with
  `error: the revealed TermsDoc is not available`, exit 2, because terms are revealed only at settlement. Now, when
  the terms are not revealed and the policy is unsettled (onchain status 0, or API status `active` with
  `--no-chain`), it prints `policy <pda> is not settled yet (status Active): its TermsDoc is revealed with the
  verdict, so verify becomes available after settlement` and exits **3**. Checked live:
  `uv run lifeline verify 5KwcEkCCJgL7Gy421Lv6TtqB92tmP2dMrdkqctoxAsHB` → that message, exit 3;
  `uv run lifeline verify DAYsrjWim3UouiMf7gmpAafW9yMoQ6Ybnm1AoWBTC5jS` → 6/6 OK, `MATCH`, exit 0 (unchanged).
  Tests `test_verify_active_policy_is_not_settled_yet`, `test_verify_onchain_active_status_is_not_settled_yet`.
  Exit code 3 documented in README, RUNBOOK §8 and RESOLVER.md.
- **Policy page while Active or DELAY** (`policy.html`, `pages.py` `verify_ready`): no copyable verify command; the
  side card and the terminal panel say "verify becomes available after settlement (terms are revealed then)" and
  that running it now exits 3. Settled policies still show the command (checked on `DAYsrjWi…`).
- **"Dominant sellers named in the evidence"** on `/policy/DAYsrjWi…` listed five wallets from
  `facts.top_sellers`, two of which check 201 does not name. The panel now reads "Check 201 names 3 wallets as one
  selling entity · 78.4% of sells", lists exactly `facts.entity.wallets` (78zAsTbE…, CaqgoXXY…, XcGhHJBm…) in full,
  and shows the five under "Top sellers in the crash window" with only the three named ones marked `named`.
  `tests/test_web_pages.py::test_policy_page_refuse_names_the_wallet` asserts the split.
- **Policy page footer** under "Onchain facts" now says the onchain hashes are of our own terms (salted) and
  evidence documents, and that those documents include prices derived from CoinGecko closes (see the open decision).
- **Rent estimates** fixed in RUNBOOK §4, `scripts/devnet_up.sh` and `programs/lifeline/deploy.sh` (text only; the
  5 SOL pre-deploy check in `devnet_up.sh` is unchanged and keeps a reserve for the next upgrade buffer).
- Re-run: `uv run pytest -q` → 322 passed; `bash scripts/fresh_clone_check.sh` → PASS (195 files, 23/23, 317 passed +
  5 skipped in the copy). Rust tests not re-run (nothing in `programs/` changed except the `deploy.sh` comment).

### Decision: evidence_commit and the CoinGecko rule

**Decided 2026-12-15 by the user: keep as it is.** The analysis below is kept for the record.

`evidence_commit = SHA-256("LIFELINE_EVIDENCE_V1" ‖ 0x00 ‖ canonical JSON of PublicEvidence)` is unsalted and is
written onchain in every settled Policy account; the book's verdict leaves (kind 3) carry it too, so it is also
inside the onchain book roots. PublicEvidence is our own document and holds no raw CoinGecko rows, but it does hold
numbers derived from CoinGecko: `reference.ref_price` (e.g. `0.000245272698923` for `DAYsrjWi…`), `series.lwcc` and
`series.pools.*.clean` (cleaned hourly closes; with one pool at weight 1,000,000 ppm the LWCC series equals that
pool's CoinGecko hourly closes after bad-print removal), ratios computed from them, and seller quantities from the
trades endpoint.

- **Reading used by the build (CONTRACTS §2):** "The program never sees CoinGecko numbers or hashes of CoinGecko
  responses." No CoinGecko number is onchain and the hash is of our document, not of a CoinGecko response, so it is
  allowed. `terms_commit` also covers `ref_price`, salted.
- **Strict reading of CLAUDE.md** ("No CoinGecko data or hashes of it onchain"): a hash over a document containing
  CoinGecko-derived numbers would not be allowed.
- **Not confirmed by the user yet.** This pass did not change it, because adding a salt (as for TermsDoc) does not
  change what the hash covers: the salt must be published with the evidence for `verify` to work, after which
  anyone can recompute the hash exactly as now; the document is already unguessable (wallets, tx signatures,
  timestamps). A salt would need a new evidence schema, resolver and verify changes and new REPLAY settlements for no
  change in substance. If the strict reading is chosen, the substantive fix is to commit only fields that are not
  derived from CoinGecko (verdict, code, wallets, tx signatures, timestamps, reserve raw amounts) and publish the
  price series uncommitted, which weakens `verify` (the price basis would no longer be bound onchain).
- Already onchain and permanent either way: devnet `59sUX84b…` (`3bf984ba…`), `DwEWN6Bo…` (`e77d860f…`),
  `DAYsrjWi…` (`941c1819…`), the localnet REPLAY policies, and the book roots that include their verdict leaves.

## Manual steps for the user

1. ~~**Fund the devnet admin.**~~ Done 2026-12-15 08:26 UTC (10 SOL); `devnet_up.sh` ran at 08:28 UTC, `ACCEPTANCE PASS`.
   Original step: https://faucet.solana.com → devnet → `FXfhgvotYGXttt4DD7UffmnJ8kSc1Z5ePTu2VHM1u7XT`
   → **6 SOL** in total (several requests or a GitHub-linked login if rate-limited). Then
   `bash scripts/devnet_up.sh` (deploy, setup, backend restart on :8787, pending book commits, acceptance run →
   `data/e2e_acceptance_devnet.json`). **Do it before 2026-12-15 01:22 UTC** so book commits seq 0–1 still land
   before their outcome deadline.
2. **Choose hosting for a public URL.** Either a quick tunnel (`cloudflared tunnel --url http://127.0.0.1:8787`, URL
   changes on restart) or a small VM/PaaS running `uvicorn lifeline.api.app:app --host 0.0.0.0` with `.env`,
   `keys/` and `data/` copied over (never committed).
3. **Allow the first git commit.** Nothing is committed. The fresh-clone check simulates the tracked set (187 files,
   no `.env`, `keys/`, `data/`); a real clone and the submission need the commit (and a remote, if wanted).
4. Optional: try `/protect` once with a real Phantom wallet on devnet (the program is deployed now).
5. ~~Confirm the `evidence_commit` reading~~ Done: the user chose to keep it as it is (2026-12-15).
