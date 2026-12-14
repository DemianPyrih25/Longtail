# P0 status (P0 gate)

Snapshot 2026-12-14 04:05 UTC. Commands in `docs/RUNBOOK.md`.

**Verdict: P0 is NOT complete. Do not start P1.** Everything that can be checked without devnet SOL passes: all
tests, the fresh-clone check, the web app (P0 item 7) and all three onchain acceptance flows on a freshly reset
local validator running the current program build. Two things still block P0, and both need the user:

1. **Devnet.** The admin key `FXfhgvotYGXttt4DD7UffmnJ8kSc1Z5ePTu2VHM1u7XT` has 0 devnet SOL (`getBalance` → 0 at
   04:03 UTC) and the program account `FqqS8sjGb2Durn8z1z115DK4AzD9RuScwjZM4axdU2T2` does not exist on devnet
   (`getAccountInfo` → null). The two "On devnet" acceptance flows have only run on localnet.
2. **Public URL.** The book and pages listen on 127.0.0.1 only.

## Status per P0 item

| # | Item | Status | Evidence (details below) |
|---|---|---|---|
| 1 | Data: ~10k pools, distinct events per pool-day | **PASS** | 28,198 pools, 21,989 long-tail pool-days, 111 distinct events (24 h merge); `tests/test_data_events.py` |
| 2 | Pricing model, refusals, live signals, OOS calibration → `docs/PROOF.md` | **PASS** (deliverables). The model **under-predicted** the test period | Beta-binomial age × volume, `data/model.json` = `models/model.json` v1.1.0; OOS Brier 0.005215 vs 0.005230 naive; predicted 16.3 events, realized 28 (outside the 95% range 9–25) |
| 3 | Signed ed25519 quotes verified by the program at purchase | **PASS** (LiteSVM + localnet) | 266-byte LIFELINE_QUOTE_V1, golden vectors shared by Python and Rust; 5 buys verified onchain in this localnet ledger, one of them signed in the browser through `/protect` |
| 4 | Anchor program on devnet: config, vault, buy, settle, claim, expire, caps, replay flag, tests per instruction and error path | **Program + tests: PASS. Devnet: FAIL** | 3 unit + 118 LiteSVM tests pass (re-run in this gate); errors 6000–6024 each asserted; not deployed on devnet (0 SOL) |
| 5 | Fair Settle: price + liquidity triggers, checks 201–205, signed verdicts, `lifeline verify` | **PASS** (engine + localnet onchain) | NO_EVENT, PAYOUT and REFUSE 201 settled onchain; `lifeline verify` re-run in this gate → `MATCH` on all three |
| 6 | Public live policy book, onchain commits, predicted vs realized, vault P&L | **Book: PASS locally (18/18 commits onchain on localnet). Public URL: FAIL. Devnet anchoring: PENDING** | `/book` 200 on :8787; 8 devnet commits (seq 0–7) sealed and pending, the program is not on devnet |
| 7 | Web app: Protect page, policy page with verify command, `/proof` page | **PASS** (localnet; not yet tried with a real Phantom wallet) | `/protect`, `/policy/{id}`, `/policy`, `/proof` render with no console errors at 1440 and 390 px; a LIVE policy was bought through `/protect` on localnet with an in-page web3.js signer |

## P0 acceptance tests

| Acceptance test | Result | Evidence |
|---|---|---|
| `quote` returns the premium and refusal reasons deterministically; a 3-day-old token is refused | **PASS** | `tests/test_model_pricing.py::test_token_refusals` (`age_d=3` → 1001), `test_happy_path_quote` (premium equals closed-form `premium.compute`); live in this gate: a mainnet token whose pool was minutes old (`7YPPxzFpomugctsyGc1h5EXEFU2tBVoLx9KrQGdwpump`) was quoted twice via `POST /v1/quotes` → both `1001 Q_TOO_YOUNG`, "The token is younger than 7 days.", `age_days 0.0`; the same refusal is shown on `/protect` |
| `docs/PROOF.md` with a real out-of-sample Brier score and a calibration table | **PASS** | `docs/PROOF.md`: Brier 0.005215 vs 0.005230, log-likelihood −176.0 vs −178.7, 12-cell table (12/12 inside their range), reliability chart; also rendered at `/proof` from `data/calibration.json` |
| On devnet: deposit → buy → settle NO_EVENT → expire | **FAIL on devnet. PASS on localnet** | Localnet run below (flow A). Devnet: `bash scripts/devnet_up.sh` is ready; exits 2 until the admin has ≥ 5 SOL |
| On devnet: buy → settle PAYOUT → claim (replay policy) | **FAIL on devnet. PASS on localnet** | Localnet run below (flow B): 100.00 test USDC claimed, onchain status 4 |
| A manipulated replay → REFUSE naming the wallet, and `verify` gives the same result | **PASS (localnet)** | Flow C: REFUSE 201 naming `78zAsTbEW2qc7vKkP2VSEGhbNokpbLBvHKM5nVxvoAy9`, `CaqgoXXYU81RhufY2MSZTuaCYS1YZ1mDaD5tASZZjFBB`, `XcGhHJBmdCC7VmLENZJ1ukrE2v7JzRwhcJmCdGqnsUz`; `lifeline verify` re-run at 04:00 UTC → 6/6 checks OK, `MATCH`, same three wallets. Will be repeated on devnet by `devnet_up.sh` |
| Fresh clone + `.env` from `.env.example` → the app starts by following the README | **PASS (simulated clone)** | `bash scripts/fresh_clone_check.sh` → `PASS`, exit 0 (re-run after the last code change). It copies the would-be tracked set (176 files; no `.env`, `keys/`, `data/`), runs the README blocks literally: 315 passed + 5 skipped (golden episodes that need the never-committed CoinGecko cache), server up, `/v1/health` fitted model, `/book` `/protect` `/proof` 200 with "CoinGecko API", quote reaches the model, `lifeline verify --help`. A real `git clone` needs the first commit (user decision) |

## Test totals (re-run in this gate, 2026-12-14 03:55–04:05 UTC)

- **Python:** `uv run pytest -q` → **320 passed**, 0 failed, 1 warning (Starlette testclient deprecation).
- **Rust:** in `lifeline-anchor:local`,
  `bash -c "cp keys/program-id.json target/deploy/lifeline-keypair.json; anchor build && cargo test -p lifeline"`
  → **3 unit + 118 LiteSVM integration passed, 0 failed**.
- **Fresh clone:** `bash scripts/fresh_clone_check.sh` → **PASS** (23/23 checks; in the copy 315 passed, 5 skipped).
- **Localnet acceptance:** `scripts/localnet_up.sh --reset` + `scripts/e2e_acceptance.py` (run by the e2e stream,
  03:34–03:35 UTC) → exit 0, `ACCEPTANCE PASS`, `data/e2e_acceptance_localnet.json` (`"pass": true`, no failures).
  Re-checked in this gate: every Policy account read and decoded from the validator (table below) and
  `lifeline verify` re-run on the three REPLAY policies → `MATCH` ×3, exit 0.
- **Pages:** Playwright (headless Chromium) screenshots of 9 page states × 2 widths, all HTTP 200, no console
  errors, no horizontal page overflow at 390 px, "Data by CoinGecko API" on every page. Plus one real purchase
  through `/protect` (below).
- **Devnet end to end:** cannot run, program not deployed.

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

## 4. Anchor program — program PASS, devnet FAIL (blocked on SOL)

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
- **Devnet: FAIL.** Admin 0 SOL, program account null. A deploy needs about 6 SOL (2.6 SOL program-data rent plus
  the same in the upload buffer until the deploy finishes). Then `bash scripts/devnet_up.sh`.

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

## 6. Public real-time book — book PASS locally, public URL FAIL, devnet anchoring PENDING

- **Devnet backend :8787** (restarted in this gate with the new pages): `/v1/health` ok, `pricing_stub` false, all
  four loops ok. Book at 04:03 UTC: 83 quotes (78 HOUSE, 19 STUB kept and labelled), 47 refusals, 0 onchain policies.
- **Merkle commits:** `lifeline/codec/merkle.py`, `docs/BOOK.md`. Localnet: 18/18 onchain with matching roots.
- **Devnet:** 8 commits (seq 0–7) sealed and pending. They must land before their `outcome_deadline` to count as
  forward evidence: **seq 0–1 by 2026-12-15 01:22 UTC**, seq 7 by 2026-12-15 03:55 UTC
  (`/v1/book/commits` lists `outcome_deadline` per commit). Stopgap: publish `uv run python -m lifeline.api.roots`
  output somewhere externally timestamped.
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
  panel; the "Dominant sellers" side panel lists the top sellers, which can include wallets the 201 check did not
  name (the check table names only the three); on devnet Buy shows "Purchase is not available" until the program
  is deployed.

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

## Manual steps for the user

1. **Fund the devnet admin.** https://faucet.solana.com → devnet → `FXfhgvotYGXttt4DD7UffmnJ8kSc1Z5ePTu2VHM1u7XT`
   → **6 SOL** in total (several requests or a GitHub-linked login if rate-limited). Then
   `bash scripts/devnet_up.sh` (deploy, setup, backend restart on :8787, pending book commits, acceptance run →
   `data/e2e_acceptance_devnet.json`). **Do it before 2026-12-15 01:22 UTC** so book commits seq 0–1 still land
   before their outcome deadline.
2. **Choose hosting for a public URL.** Either a quick tunnel (`cloudflared tunnel --url http://127.0.0.1:8787`, URL
   changes on restart) or a small VM/PaaS running `uvicorn lifeline.api.app:app --host 0.0.0.0` with `.env`,
   `keys/` and `data/` copied over (never committed).
3. **Allow the first git commit.** Nothing is committed. The fresh-clone check simulates the tracked set (176 files,
   no `.env`, `keys/`, `data/`); a real clone and the submission need the commit (and a remote, if wanted).
4. Optional: try `/protect` once with a real Phantom wallet on devnet after step 1.
