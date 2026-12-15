# Lifeline

<p align="center"><img src="docs/assets/cover.png" width="1200" height="630" alt="Lifeline: a pearlescent halo of light on a dark graphite ground"></p>

**Survival cover for long-tail Solana tokens.** Keep your bag. If the token dies in the next 24 hours, you get
paid. Priced from real CoinGecko history, settled by a resolver that refuses to pay manipulators, and anyone can
re-verify every verdict.

Hackathon build for *Long Tail: a CoinGecko API Hackathon on Solana* (track: Trading & Financial Markets).
Concept: [LIFELINE_CONCEPT.md](LIFELINE_CONCEPT.md). Shared byte layouts, PDAs and codes:
[docs/CONTRACTS.md](docs/CONTRACTS.md).

Data by CoinGecko API.

## For judges

**In three lines.** You pay a small USDC premium for 24 hours of cover on a long-tail Solana token and keep the
token. If it crashes to ≤ 20% of its reference price (or its pool loses ≥ 90% of its reserve), the vault pays. A
crash made by one seller entity is refused, with the wallets named, and anyone can re-check the verdict with
`lifeline verify`.

**Links**

| What | Where |
|---|---|
| Live app (Protect, policy book, `/proof`) | *devnet pending*: not public yet, the backend listens on 127.0.0.1 only |
| Program on devnet | *devnet pending*: `FqqS8sjGb2Durn8z1z115DK4AzD9RuScwjZM4axdU2T2` is not deployed on devnet yet (the admin key has 0 devnet SOL) |
| Demo video | *link pending* |
| Deploy guide | [docs/DEPLOY.md](docs/DEPLOY.md) |
| Status of every P0 item, with evidence | [docs/P0_STATUS.md](docs/P0_STATUS.md) |
| Out-of-sample calibration | [docs/PROOF.md](docs/PROOF.md) (also served at `/proof`) |
| Fair Settle resolver spec and real REPLAY cases | [docs/RESOLVER.md](docs/RESOLVER.md) |
| Submission text and demo script | [docs/SUBMISSION.md](docs/SUBMISSION.md), [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md) |

**How to run.** `uv sync`, `cp .env.example .env` (set `COINGECKO_API_KEY`), `uv run python scripts/keys.py`,
then `uv run uvicorn lifeline.api.app:app --host 127.0.0.1 --port 8787` and open http://127.0.0.1:8787/protect.
The exact commands are in [Quick start](#quick-start); `bash scripts/fresh_clone_check.sh` runs them in a clean copy.

**P0 status** (snapshot of [docs/P0_STATUS.md](docs/P0_STATUS.md), 2026-12-14 04:05 UTC):

| P0 item | Status |
|---|---|
| 1. Data: 28,198 pools, 21,989 long-tail pool-days, 111 distinct crash events | Done |
| 2. Pricing model, refusals, live signals, out-of-sample calibration | Done. The model **under-predicted** the test period: 16.3 events predicted, 28 realized |
| 3. ed25519 signed quotes verified by the program at purchase | Done (LiteSVM tests and a local validator) |
| 4. Anchor program: vaults, buy, settle, claim, expire, caps, replay flag | Program and tests done (3 unit + 118 LiteSVM). **Devnet deploy pending** |
| 5. Fair Settle: triggers, manipulation checks, signed verdicts, `lifeline verify` | Done. NO_EVENT, PAYOUT and REFUSE 201 settled on a local validator; `verify` → `MATCH` on all three |
| 6. Public policy book with onchain Merkle commits | Done locally (18/18 commits onchain on localnet). **Public URL and devnet anchoring pending** |
| 7. Web app: Protect, policy page, `/proof` | Done on localnet (one LIVE policy bought through `/protect`). Not yet tried with a real Phantom wallet |

P0 acceptance tests: the quote/refusal test, PROOF.md, the manipulated-replay REFUSE + `verify` and the
fresh-clone start all pass; the two "on devnet" flows pass on a local validator and are **pending on devnet**.
P1 was started on 2026-12-15 with the user's approval, after all three onchain acceptance flows passed on devnet
(see [P1 features](#p1-features-user-approved-2026-12-15)). P2 is not started.

## What it does

1. **Quote.** Pick a token and an amount of cover. The backend prices 24 h cover from a Bayesian hazard model
   (Beta-binomial by token age × trading activity) fitted on 28,198 Solana pools sampled by creation time, plus
   live signals (holder concentration, creator selling, anomalous trades, pool reserve drain). Uninsurable
   tokens are refused with a code and a reason (for example `1001`: a 3-day-old token is too young).
2. **Buy.** The quote is signed with ed25519 by the pricing key. The Anchor program checks the signature and the
   exact 266-byte message at `buy_policy`, takes the USDC premium and locks cover in an underwriter vault.
   Your tokens never move.
3. **Fair Settle.** After the window (or as soon as a trigger fires) the resolver decides: price trigger (clean,
   liquidity-weighted hourly close at ≤ 20% of the reference) or liquidity trigger (pool reserve down ≥ 90%),
   then manipulation checks (one wallet > 50% of the selling, seller linked to the buyer or creator, cross-pool
   divergence, spike and revert, anomalous-only trades). Verdict: `PAYOUT`, `NO_EVENT`, `REFUSE(code)` naming
   the wallets, or `DELAY`, signed by the settler key and posted onchain.
4. **Verify.** `lifeline verify <policy>` re-collects the data with your own CoinGecko key and RPC, re-runs the
   resolver and compares the verdict and the `evidence_commit` with what is onchain.
5. **Public book.** Every quote (refusals too), policy and verdict goes into a public book. Merkle roots of the
   book are committed onchain (only our own data, never CoinGecko numbers). The book page shows predicted vs
   realized events and the underwriter P&L.

## P1 features (user-approved, 2026-12-15)

Built after the P0 acceptance flows passed on devnet. The P0 paths are unchanged, and every P0 test still passes.

- **Underwriter vaults** (`/vaults`): total assets, locked and free capital, utilization, share price and the four
  purchase caps (computed with the program's own integer math), open cover per token (LIVE / REPLAY), and the
  vault P&L worked out from its Policy accounts. A connected wallet sees its shares, the 24 h cooldown and what it
  can withdraw now. Deposit and withdraw are real `deposit` / `withdraw` transactions, simulated on the cluster
  before the wallet signs.
- **Creator bonds** (`/bonds`, normative spec in [docs/CONTRACTS.md](docs/CONTRACTS.md) section 8): anyone can
  lock test USDC behind a token as first-loss capital. A bonded policy reserves `min(cover, free bond capital)`
  at purchase (instruction `buy_policy_bonded`, quote flag BONDED signed by the pricing key). On PAYOUT the bond's
  share moves into the vault in the same transaction as the verdict. On NO_EVENT, REFUSE or expiry it is released.
  Protect and the public book show a "Bonded X%" badge. A bond is called the creator's only when the posting
  wallet is the token's mainnet mint authority or Metaplex update authority. The bond instructions need a program
  upgrade: until the deployed program has them, `/bonds` says so and posting is off (the page checks the deployed
  program by simulation).
- **Manipulation gallery** (`/gallery`): the four REFUSE 201 REPLAY cases (SOLV, OIF, U0DF, PCB). Every sell and
  transfer it names was fetched from Solana mainnet and checked, and each one links to its transaction. Each case
  has its `lifeline replay` command and golden test. Every case is labelled REPLAY.
- **Wallet funding links, scan v2** ([docs/RESOLVER.md](docs/RESOLVER.md) section 10): the 202 check can follow a
  seller's first funding and signed SOL and token transfers from the buyer or the creator. It is switched on per
  policy by `"funding_scan": 2` in the committed terms, so every settled policy keeps verifying with v1.

## Architecture

| Path | What |
|---|---|
| `programs/lifeline/` | Anchor program (Rust): config, vaults, `buy_policy`, `settle_policy`, `claim`, `expire`, `commit_book`, caps, replay flag; P1 creator bonds (`post_bond`, `withdraw_bond`, `buy_policy_bonded`, `resolve_bond`). 148 LiteSVM tests |
| `lifeline/api/` | The one backend service (FastAPI): quotes, policies, settler and book loops, web pages |
| `lifeline/model/` | Hazard model, premium formula, refusal rules, calibration |
| `lifeline/resolver/` | Fair Settle (pure, deterministic, integer ppm). Spec: [docs/RESOLVER.md](docs/RESOLVER.md) |
| `lifeline/codec/` | Signed message layouts, ed25519, PDAs, Merkle book proofs ([docs/BOOK.md](docs/BOOK.md)) |
| `lifeline/chain/`, `lifeline/rpc/` | Transaction builders and cluster client; mainnet reserve readers for 8 DEX types |
| `lifeline/cg/`, `lifeline/data/` | CoinGecko Pro client with disk cache; cohort builder and event counting |
| `lifeline/cli.py` | `lifeline verify`, `lifeline replay`, `lifeline resolve-bundle` |
| `models/` | Bundled fitted model (aggregate parameters only, see [models/README.md](models/README.md)) |
| `scripts/` | Cohort build, model fit, calibration, keys, deploy, end-to-end run, fresh-clone check |
| `docs/PROOF.md` | Out-of-sample calibration (generated by `scripts/calibrate.py`) |
| `probe/`, `run_probe.py` | The original feasibility probe ([PROBE_REPORT.md](PROBE_REPORT.md)) |

Storage is SQLite (`data/lifeline.db`). Keys are Solana JSON keypairs in `keys/`. `.env`, `keys/` and `data/` are
gitignored and never committed.

## Quick start

Needs [uv](https://docs.astral.sh/uv/) (Python 3.12+ is fetched by uv if missing) and Git Bash or any POSIX
shell. Run every command from the repo root. A CoinGecko API key on the Analyst plan or higher is needed for
quotes; without it the app still starts and refuses every quote.

<!-- fresh-clone:setup -->
```bash
uv sync                          # Python environment from uv.lock
cp .env.example .env             # then edit .env and set COINGECKO_API_KEY
uv run python scripts/keys.py    # keys/admin.json, pricing.json, settler.json (gitignored); prints public keys only
```

Every variable the code reads is documented in [.env.example](.env.example). The defaults run against devnet.

### The pricing model

`.env.example` points `LIFELINE_MODEL_PATH` at `models/model.json`, the fitted model (v1.1.0) shipped with the
repo. It holds only parameters we derived (per-cell counts and posteriors), no CoinGecko data. Without a
loadable model every quote is refused with code `5002`; there is no fallback price.

To rebuild it from scratch (about 30k CoinGecko calls, resumable, cached in `data/cache/`):

```bash
uv run python scripts/build_cohort.py --target 28000   # data/lifeline.db
uv run python scripts/fit_model.py                     # data/model.json, data/model_train.json
uv run python scripts/calibrate.py                     # docs/PROOF.md, docs/img/*.png
```

Then clear `LIFELINE_MODEL_PATH` in `.env` to use `data/model.json`, or copy it over `models/model.json`.

### Run the tests

<!-- fresh-clone:test -->
```bash
uv run pytest -q
```

They are offline (fake CoinGecko and fake chain). In a fresh clone 5 golden-episode tests in
`tests/test_resolver_golden.py` are skipped: they replay raw CoinGecko responses from `data/cache/`, which is
never committed. Program tests need the Docker toolchain, see [Solana program](#solana-program).

### Start the app

<!-- fresh-clone:start -->
```bash
uv run uvicorn lifeline.api.app:app --host 127.0.0.1 --port 8787
```

Then open:

- http://127.0.0.1:8787/book : the public policy book (quotes, policies, verdicts, predicted vs realized, vault
  P&L, onchain book commits)
- http://127.0.0.1:8787/protect : pick a token, see the price and the reasons, buy with a wallet
- http://127.0.0.1:8787/proof : out-of-sample calibration of the model
- http://127.0.0.1:8787/vaults : underwriter vaults (P1): capital, caps, P&L, deposit and withdraw
- http://127.0.0.1:8787/bonds : creator bonds (P1): first-loss capital behind a token
- http://127.0.0.1:8787/gallery : manipulation gallery (P1): the REFUSE 201 REPLAY cases with mainnet tx links
- http://127.0.0.1:8787/v1/health : JSON health (cluster, program id, public keys, loop status)

The API: `POST /v1/quotes`, `POST /v1/policies/confirm`, `GET /v1/policies/{id}` (+ `/terms`, `/evidence`,
`/claim-tx`), `/v1/book`, `/v1/book/stats`, `/v1/book/commits`, `/v1/book/proof/{record_id}`, `/v1/vaults`,
`POST /v1/faucet` (test USDC).

Background loops start with the server: reserve sampler (5 min), settler (5 min), book committer (10 min), house
book (1 h, it quotes eligible tokens so the book fills and spends CoinGecko calls). `LIFELINE_LOOPS=0` turns them
all off, `LIFELINE_HOUSE=0` only the house book. Admin endpoints (`/v1/admin/replay-quotes` for REPLAY demo
policies, `/v1/admin/settle-now`) exist only when `LIFELINE_ADMIN_TOKEN` is set.

Quick quote from the shell (the answer is a signed quote or a refusal with its code):

```bash
curl -s -X POST http://127.0.0.1:8787/v1/quotes -H 'content-type: application/json' \
  -d '{"mint":"<token mint>","buyer":"<your wallet>","cover_usdc":50000000}'
```

### Check the fresh-clone path

```bash
bash scripts/fresh_clone_check.sh
```

It copies only the files git would track into a temp dir, runs the blocks above literally (with the key from your
environment or `.env`, never printed), starts the server on port 8797 with the loops off, checks `/v1/health`,
`/book`, `/protect`, `/proof`, a quote and the verify CLI, and prints PASS or FAIL.

## Localnet vs devnet

`LIFELINE_CLUSTER` selects the cluster: `devnet` (default) or `localnet`. Quotes and verdicts bind the cluster's
genesis hash, so a signature made for one cluster can never be used on another.

| | devnet | localnet |
|---|---|---|
| RPC | `https://api.devnet.solana.com` (`SOLANA_DEVNET_RPC`) | `http://127.0.0.1:8899` (`solana-test-validator` in Docker) |
| State file | `data/devnet.json` | `data/localnet.json` |
| Backend DB | `data/lifeline.db` | `data/localnet.db` |
| Setup | `bash scripts/devnet_up.sh` (needs about 6 devnet SOL on the admin key) | `bash scripts/localnet_up.sh` (no SOL needed) |

Both scripts build and deploy the program, run `scripts/deploy_devnet.py` (test-USDC mint, treasury,
`initialize_config`, Core and Frontier vaults, seed deposits), start a backend and run the end-to-end script
(`scripts/e2e.py`: live buy, REPLAY PAYOUT + claim, REPLAY REFUSE, book commits, `verify`). Details:
[docs/RUNBOOK.md](docs/RUNBOOK.md).

A fresh clone has new keys, so it is its own deployment. The program id in `Anchor.toml` and `lib.rs`
(`FqqS8sjGb2Durn8z1z115DK4AzD9RuScwjZM4axdU2T2`) belongs to our keypair, which is not in git. To deploy your own
copy, create `keys/program-id.json` (`solana-keygen new -o keys/program-id.json` inside the Docker image), put its
public key in `declare_id!` (`programs/lifeline/src/lib.rs`) and in `Anchor.toml`, then run one of the scripts
above. Without a deployment the app still runs: quotes, the book and the pages work, buying and settling onchain
do not.

## Solana program

The Solana and Anchor toolchain lives only in Docker:

```bash
docker build -t lifeline-anchor:local -f programs/lifeline/Dockerfile.toolchain programs/lifeline
MSYS_NO_PATHCONV=1 docker run --rm -v "$PWD":/work -v lifeline-cargo-registry:/usr/local/cargo/registry \
  -v lifeline-target:/work/target -v lifeline-solana-cache:/root/.cache/solana -w /work lifeline-anchor:local \
  bash -c "mkdir -p target/deploy; [ -f keys/program-id.json ] && cp keys/program-id.json target/deploy/lifeline-keypair.json; anchor build && cargo test -p lifeline"
```

Use `bash -c`, not `bash -lc` (a login shell drops cargo from PATH). `MSYS_NO_PATHCONV=1` is for Git Bash on
Windows. `anchor build` without `LIFELINE_GENESIS_B58` builds the devnet program.

## Verify a verdict yourself

```bash
uv run lifeline verify <policy_pda_or_quote_id> --api http://127.0.0.1:8787
uv run lifeline replay 5wQn3vMRohsB5ep6jRnu6MoHFGEsmy9oXP8WRJz4pump --at 2026-11-18T02:00Z
```

`verify` reads the Policy account from the cluster, re-hashes the revealed terms against `terms_commit`,
re-collects CoinGecko and mainnet RPC data with your own keys (its own cache, `data/cache-verify`), re-runs the
resolver and compares verdict, code and `evidence_commit`. Exit 0 = match, 1 = mismatch, 2 = error,
3 = not settled yet (an Active policy's terms are revealed only at settlement). `replay`
runs Fair Settle on a real token's historical 24 h window with fresh CoinGecko data (needs the key); its result
is labelled REPLAY.

## Honest status and limitations

Full detail with evidence: [docs/P0_STATUS.md](docs/P0_STATUS.md). In short:

- **Works and is tested:** data (28,198 pools, 111 distinct crash events), the model and refusals, signed
  quotes verified onchain, the program (3 unit + 118 LiteSVM tests, every error 6000–6024 asserted), Fair
  Settle (88 resolver and CLI tests), the public book with onchain Merkle commits. End to end on a local
  validator: LIVE buy, REPLAY PAYOUT claimed (100 test USDC), REPLAY REFUSE 201 naming three linked wallets,
  `verify` → MATCH.
- **Devnet:** the program is not deployed on devnet yet (the admin key needs devnet SOL and the RPC faucet is
  closed). Until then onchain evidence is from localnet.
- **The model under-predicted the test period:** out of sample it predicted 16.3 events, 28 happened (outside the
  95% range 9–25). The Brier score beats the naive rate only slightly (0.005215 vs 0.005230); the activity split
  is not statistically proven. See [docs/PROOF.md](docs/PROOF.md).
- **Not covered:** single-wallet dumps (rule 201 refuses any death where one wallet made > 50% of the selling),
  LP removals by the buyer, sub-hour spike-and-revert (hourly data only). Replays have no historical reserves, so
  the liquidity trigger is not established for them.
- **Demo shortcuts:** test USDC only; in demo holdings mode a wallet that holds none of the token may buy up to
  250 USDC of cover (shown in the quote breakdown). REPLAY policies run on historical windows to show the PAYOUT
  and REFUSE paths; they are always labelled REPLAY and excluded from live statistics.
- **Known gap in the vault:** an underwriter can still withdraw after a public crash but before the settler
  posts PAYOUT (up to end + 4 h 15 min), within free capital. Closing it needs a withdrawal queue; out of scope.
- No LLM produces any number or verdict. No CoinGecko data, or hash of it, is written onchain.

## Original feasibility probe

`run_probe.py` and `run_drawdown.py` are the one-off probe that came before the product
([BRIEF.md](BRIEF.md), [PROBE_REPORT.md](PROBE_REPORT.md), [PROBE_REPORT_2.md](PROBE_REPORT_2.md)):
`uv run python run_probe.py` (or `--fake` offline), `uv run python run_drawdown.py --cache-only`.

Data by CoinGecko API.
