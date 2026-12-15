# Lifeline

**Crash and rug cover for long-tail Solana tokens.** Keep your bag. If the token dies in the next 24 hours, the
cover pays. Priced by a calibrated model, settled by a resolver that refuses to pay manipulators, and every verdict
can be re-run by anyone.

<p align="center">
  <img src="docs/assets/screens/landing.png" width="100%" alt="Lifeline landing page: 'If it crashes or rugs, the cover pays.' with a PAYOUT ticket, a REFUSE 201 ticket and a signed quote">
</p>

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screens/protect.png" alt="Protect: a signed quote of $0.50 for $50 of 24 h cover, with the parts of the price"><br><sub><b>Protect.</b> Pick a token, get a signed quote and see every part of the price.</sub></td>
    <td width="50%"><img src="docs/assets/screens/refuse.png" alt="Policy page: REFUSE 201, three linked wallets made 78.4% of the crash selling"><br><sub><b>Refused.</b> The price crossed the trigger, but three linked wallets made 78.4% of the selling. The verdict names them.</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/assets/screens/payout.png" alt="Policy page: PAYOUT, $100 test USDC claimed"><br><sub><b>Paid.</b> A real crash, every check passed, 100 test USDC claimed onchain (REPLAY).</sub></td>
    <td width="50%"><img src="docs/assets/screens/gallery.png" alt="Manipulation gallery: four real crashes Lifeline would not pay"><br><sub><b>Gallery.</b> Four real crashes we would not pay, each linked to its mainnet transactions.</sub></td>
  </tr>
  <tr>
    <td colspan="2"><img src="docs/assets/screens/book.png" alt="Public forward book: quotes, refusals, policies and onchain commits"><br><sub><b>Public book.</b> Every quote, refusal, policy and verdict, with Merkle roots committed onchain and the predicted risk next to what happened.</sub></td>
  </tr>
</table>

**Live app: [lifeline-production-0a341f7e.up.railway.app](https://lifeline-production-0a341f7e.up.railway.app)** (Solana devnet, test USDC)

Built for *Long Tail: a CoinGecko API Hackathon on Solana* (track: Trading & Financial Markets). Runs on Solana
devnet with test USDC. Nothing here is real money.

Data by CoinGecko API.

---

## In three lines

1. You pay a small USDC premium for 24 hours of cover on a long-tail Solana token, and you keep the token.
2. If its clean hourly close falls to 20% of the reference price or below, or its main pool loses 90% of its
   reserve, the vault pays.
3. A crash made by one seller entity is refused and the wallets are named. Anyone can re-check any verdict with
   `lifeline verify`.

## Status

| | |
|---|---|
| **P0: core** | Done. All three onchain acceptance flows passed **on devnet** (`scripts/devnet_up.sh` → `ACCEPTANCE PASS`). The live book runs at [lifeline-production-0a341f7e.up.railway.app](https://lifeline-production-0a341f7e.up.railway.app) |
| **P1: vaults, creator bonds, gallery, funding links** | Built and tested. Creator bonds are **not yet on devnet**: they need a program upgrade, and until then `/bonds` says so. Funding-link scan v2 is opt-in per policy and not switched on yet |
| **P2: Blink and public resolver API** | Done. Blink: `https://lifeline-production-0a341f7e.up.railway.app/api/actions/insure?mint=<mint>`; resolver API: `https://lifeline-production-0a341f7e.up.railway.app/v1/resolver/rules` |
| Python tests | `uv run pytest -q` → **461 passed** |
| Program tests | **3 unit + 148 LiteSVM** passed (Docker toolchain) |
| Fresh clone | `bash scripts/fresh_clone_check.sh` → PASS |

Program on devnet: [`FqqS8sjGb2Durn8z1z115DK4AzD9RuScwjZM4axdU2T2`](https://explorer.solana.com/address/FqqS8sjGb2Durn8z1z115DK4AzD9RuScwjZM4axdU2T2?cluster=devnet)

Policies on devnet. On the three REPLAY policies, `lifeline verify` re-runs the verdict and gets `MATCH`:

| Policy | What happened |
|---|---|
| [`DwEWN6…77Aw`](https://explorer.solana.com/address/DwEWN6BokXLQBkUudDCxaZYEbkp8R23wau2TtdiX77Aw?cluster=devnet) | REPLAY · **PAYOUT**: the token fell 99.99% in the window; 100 test USDC claimed |
| [`DAYsrj…C5jS`](https://explorer.solana.com/address/DAYsrjWim3UouiMf7gmpAafW9yMoQ6Ybnm1AoWBTC5jS?cluster=devnet) | REPLAY · **REFUSE 201**: three linked wallets made 78.4% of the crash selling |
| [`59sUX8…nEtnd`](https://explorer.solana.com/address/59sUX84bk7ruFPcfBG5PrtZTKGqxGPs8ZNN9wZYnEtnd?cluster=devnet) | REPLAY · **NO_EVENT**: no trigger; cover released, premium kept by the vault |
| [`5KwcEk…xAsHB`](https://explorer.solana.com/address/5KwcEkCCJgL7Gy421Lv6TtqB92tmP2dMrdkqctoxAsHB?cluster=devnet) | **LIVE**: a real model quote, bought by the devnet acceptance run (`scripts/e2e_acceptance.py`); the settler decides it automatically when its window ends |

REPLAY policies judge a real token's historical 24 h window with the live rules. They are always labelled REPLAY and
left out of live statistics.

**Docs:** [P0 status with evidence](docs/P0_STATUS.md) · [Out-of-sample proof](docs/PROOF.md) ·
[Fair Settle spec](docs/RESOLVER.md) · [Blink and resolver API](docs/API.md) · [Contracts](docs/CONTRACTS.md) ·
[Public book](docs/BOOK.md) · [Deploy](docs/DEPLOY.md) · [Runbook](docs/RUNBOOK.md) · [Concept](LIFELINE_CONCEPT.md)

## Try it on devnet (for judges)

Everything you need is on devnet. You need no real money and no help from us.

1. **Wallet.** Switch Phantom, Backpack or Solflare to **devnet**. Get a little devnet SOL for network fees from
   [faucet.solana.com](https://faucet.solana.com).
2. **Open the app** at [lifeline-production-0a341f7e.up.railway.app](https://lifeline-production-0a341f7e.up.railway.app) and press **Connect wallet** (or **Try the demo** to look around without a wallet).
3. **Test USDC.** On `/protect`, press **Get 1,000 test USDC**. The built-in faucet (`POST /v1/faucet`) mints
   1,000 test USDC to your wallet, once per wallet per 24 h.
4. **Buy cover.** Pick a token, read the signed price and its parts, and buy. Then open your policy page, which
   shows the status, the verdict when it comes, and the `verify` command.
5. **Underwrite.** Deposit test USDC into a vault on `/vaults`, and withdraw it after the 24 h cooldown.

| Item | Address or value |
|---|---|
| Program ID | [`FqqS8sjGb2Durn8z1z115DK4AzD9RuScwjZM4axdU2T2`](https://explorer.solana.com/address/FqqS8sjGb2Durn8z1z115DK4AzD9RuScwjZM4axdU2T2?cluster=devnet) |
| Live app | [https://lifeline-production-0a341f7e.up.railway.app](https://lifeline-production-0a341f7e.up.railway.app) (Railway) |
| Cluster | Solana devnet |
| Vaults | Funded: **Core** about 50,100 test USDC and **Frontier** 25,000 test USDC (2026-12-15) |
| Faucet | Checked 2026-12-15: a mint of 1,000 test USDC to a fresh address landed on devnet |

## How it works

1. **Quote.** Pick a token and an amount of cover. The backend prices 24 h cover from a Bayesian hazard model
   (Beta-binomial by token age × trading activity) fitted on 21,989 pool-days of 1,049 long-tail pools, from a
   cohort of 28,198 Solana pools sampled by creation time, plus
   live signals (holder concentration, creator selling, anomalous trades, pool reserve drain). Tokens that cannot
   be insured are refused with a code and a reason (for example `1001`: a 3-day-old token is too young).
2. **Buy.** The pricing key signs the quote with ed25519. At `buy_policy` the Anchor program checks the signature and
   the exact 266-byte message, takes the USDC premium and locks the cover in an underwriter vault. Your tokens never
   move.
3. **Fair Settle.** After the window, or as soon as a trigger fires, the resolver decides. It needs a trigger:
   - **Price:** a clean, liquidity-weighted hourly close at ≤ 20% of the reference.
   - **Liquidity:** the pool reserve is down ≥ 90%.

   Then the manipulation checks run: one wallet makes > 50% of the selling; the seller is linked to the buyer or
   the creator; the pools diverge; the price spikes and reverts; only anomalous trades remain. The verdict is
   `PAYOUT`, `NO_EVENT`, `REFUSE(code)` with the wallets named, or `DELAY`. The settler key signs PAYOUT, NO_EVENT
   and REFUSE verdicts and posts them onchain. DELAY stays offchain and the settler retries.
4. **Verify.** `lifeline verify <policy>` re-collects the data with your own CoinGecko key and RPC, re-runs the
   resolver, and compares the verdict and `evidence_commit` with what is onchain.
5. **Public book.** Every quote (refusals too), policy and verdict goes into a public book. Merkle roots of the book
   are committed onchain: only our own records, never CoinGecko numbers. The book shows predicted risk next to
   realized events, and the underwriter P&L.

## What you can do in the app

| Page | What it does |
|---|---|
| `/` | Landing. Enter with **Try the demo** (no wallet) or **Connect wallet** |
| `/protect` | Pick a token, read the signed price and its parts, buy cover with a devnet wallet |
| `/policy/<id>` | Status, verdict, evidence, wallets named, the `verify` command, claim |
| `/book` | The public forward book: quotes, refusals, policies, verdicts, onchain commits |
| `/proof` | Out-of-sample calibration of the model |
| `/gallery` | Four real REFUSE 201 crashes, every sell linked to its mainnet transaction |
| `/vaults` | Underwriter vaults: capital, caps, P&L; deposit and withdraw |
| `/bonds` | Creator bonds: first-loss capital behind a token, "Bonded X%" badge |
| `/api` | Reference for the public resolver API and the Blink |

### P1: underwriters and manipulation evidence

- **Underwriter vaults** (`/vaults`). Each vault shows:
  - total assets, locked and free capital, utilization, share price;
  - the four purchase caps, computed with the program's own integer math;
  - open cover per token, and the vault P&L worked out from its Policy accounts.

  A connected wallet also sees its shares, the 24 h cooldown and what it can withdraw now. Deposit and withdraw are
  real transactions, simulated before the wallet signs.
- **Creator bonds** (`/bonds`, spec in [docs/CONTRACTS.md](docs/CONTRACTS.md) section 8). Anyone can lock test USDC
  behind a token as first-loss capital:
  - At purchase, a bonded policy reserves `min(cover, free bond capital)`.
  - On PAYOUT, the bond's share moves into the vault in the same transaction as the verdict.
  - A bond is called the creator's only when the posting wallet is the token's mint or Metaplex update authority.
- **Manipulation gallery** (`/gallery`). The four REFUSE 201 REPLAY cases (SOLV, OIF, U0DF, PCB). Every sell and
  transfer it names was fetched from Solana mainnet and checked.
- **Wallet funding links** (check 202, scan v2, [docs/RESOLVER.md](docs/RESOLVER.md) section 10). Built and tested,
  opt-in per policy (`"funding_scan": 2` in the terms) and not switched on yet, so current policies use scan v1.
  When on, it follows a seller's first funding, plus SOL and token transfers from the buyer or the creator.

### P2: Blink and public resolver API

- **Blink "Insure this bag"** (Solana Action, `/actions.json`, `/api/actions/insure?mint=`). A card with cover
  presets and a custom amount. Tokens that cannot be insured show the refusal code. `POST` returns the same kind of
  buy transaction as `/protect` (flagged BLINK_ORIGIN), from a fresh signed quote.
- **Public resolver API** (`/v1/resolver/rules`, `/verdicts`, `/policies/{id}`, `/policies/{id}/verify`). The rules,
  the verdicts and the evidence of every policy, plus a server-side re-run of the resolver. It has rate limits,
  ETags and OpenAPI. Reference: [docs/API.md](docs/API.md), served at `/api`.

## Architecture

| Path | What |
|---|---|
| `programs/lifeline/` | Anchor program (Rust):<br>• config, vaults, `buy_policy`, `settle_policy`, `claim`, `expire`, `commit_book`, caps, replay flag<br>• creator bonds: `post_bond`, `withdraw_bond`, `buy_policy_bonded`, `resolve_bond` |
| `lifeline/api/` | The one backend service (FastAPI): quotes, policies, settler and book loops, Blink, resolver API, web pages |
| `lifeline/model/` | Hazard model, premium formula, refusal rules, calibration |
| `lifeline/resolver/` | Fair Settle (pure, deterministic, integer ppm). Spec: [docs/RESOLVER.md](docs/RESOLVER.md) |
| `lifeline/codec/` | Signed message layouts, ed25519, PDAs, Merkle book proofs ([docs/BOOK.md](docs/BOOK.md)) |
| `lifeline/chain/`, `lifeline/rpc/` | Transaction builders and cluster client; mainnet reserve readers for 8 DEX types; funding-link scan |
| `lifeline/cg/`, `lifeline/data/` | CoinGecko Pro client with disk cache; cohort builder and event counting |
| `lifeline/cli.py` | `lifeline verify`, `lifeline replay`, `lifeline resolve-bundle` |
| `models/` | Bundled fitted model (aggregate parameters only, see [models/README.md](models/README.md)) |
| `scripts/` | Cohort build, model fit, calibration, keys, deploy, end-to-end runs, fresh-clone check |

Storage is SQLite (`data/lifeline.db`). Keys are Solana JSON keypairs in `keys/`. `.env`, `keys/` and `data/` are
gitignored and never committed.

## Quick start

You need [uv](https://docs.astral.sh/uv/) and Git Bash or any POSIX shell. If Python 3.12+ is missing, uv fetches
it. Run every command from the repo root. Quotes need a CoinGecko API key on the Analyst plan or higher. Without a
key the app still starts and refuses every quote.

<!-- fresh-clone:setup -->
```bash
uv sync                          # Python environment from uv.lock
cp .env.example .env             # then edit .env and set COINGECKO_API_KEY
uv run python scripts/keys.py    # keys/admin.json, pricing.json, settler.json (gitignored); prints public keys only
```

Every variable the code reads is documented in [.env.example](.env.example). The defaults run against devnet.

### Run the tests

<!-- fresh-clone:test -->
```bash
uv run pytest -q
```

The tests run offline, against a fake CoinGecko and a fake chain. In a fresh clone, 5 golden-episode tests in
`tests/test_resolver_golden.py` are skipped. They replay raw CoinGecko responses from `data/cache/`, which is never
committed.

### Start the app

<!-- fresh-clone:start -->
```bash
uv run uvicorn lifeline.api.app:app --host 127.0.0.1 --port 8787
```

Open http://127.0.0.1:8787/ and press **Try the demo**. JSON health is at `/v1/health`.

Background loops start with the server:

| Loop | Every |
|---|---|
| Reserve sampler | 5 min |
| Settler | 5 min |
| Book committer | 10 min |
| House book (quotes eligible tokens so the book fills) | 1 h |

`LIFELINE_LOOPS=0` turns all the loops off; `LIFELINE_HOUSE=0` turns off only the house book. The admin endpoints
(REPLAY demo policies, settle now) exist only when `LIFELINE_ADMIN_TOKEN` is set.

A quote from the shell returns either a signed quote or a refusal with its code:

```bash
curl -s -X POST http://127.0.0.1:8787/v1/quotes -H 'content-type: application/json' \
  -d '{"mint":"<token mint>","buyer":"<your wallet>","cover_usdc":50000000}'
```

### Behind a public URL

Set `LIFELINE_PUBLIC_URL=https://…` and `LIFELINE_TRUST_PROXY=1` in `.env` when the app runs behind a tunnel or a
reverse proxy. The Blink needs this to work in a wallet. Hosting options: [docs/DEPLOY.md](docs/DEPLOY.md).

### The pricing model

`models/model.json` is the fitted model (v1.1.0). It holds only parameters we derived (per-cell counts and
posteriors), no CoinGecko data. Without a model that loads, every quote is refused with code `5002`; there is no
fallback price.

To rebuild the model (about 30k CoinGecko calls, resumable, cached in `data/cache/`):

```bash
uv run python scripts/build_cohort.py --target 28000   # data/lifeline.db
uv run python scripts/fit_model.py                     # data/model.json
uv run python scripts/calibrate.py                     # docs/PROOF.md, docs/img/*.png
cp data/model.json data/model_train.json data/calibration.json models/   # the app reads models/model.json
```

## Verify a verdict yourself

```bash
uv run lifeline verify DAYsrjWim3UouiMf7gmpAafW9yMoQ6Ybnm1AoWBTC5jS --api http://127.0.0.1:8787
uv run lifeline replay 5wQn3vMRohsB5ep6jRnu6MoHFGEsmy9oXP8WRJz4pump --at 2026-11-18T02:00Z
```

`verify` works in five steps:

1. Reads the Policy account from the cluster.
2. Re-hashes the revealed terms against `terms_commit`.
3. Re-collects CoinGecko and mainnet RPC data with your own keys.
4. Re-runs the resolver.
5. Compares the verdict, the code and `evidence_commit` with what is onchain.

Exit codes:

| Code | Meaning |
|---|---|
| 0 | match |
| 1 | mismatch |
| 2 | error |
| 3 | not settled yet |

`replay` runs Fair Settle on a real token's historical 24 h window. Its result is labelled REPLAY.

## Solana program

The Solana and Anchor toolchain lives only in Docker:

```bash
docker build -t lifeline-anchor:local -f programs/lifeline/Dockerfile.toolchain programs/lifeline
MSYS_NO_PATHCONV=1 docker run --rm -v "$PWD":/work -v lifeline-cargo-registry:/usr/local/cargo/registry \
  -v lifeline-target:/work/target -v lifeline-solana-cache:/root/.cache/solana -w /work lifeline-anchor:local \
  bash -c "mkdir -p target/deploy; [ -f keys/program-id.json ] && cp keys/program-id.json target/deploy/lifeline-keypair.json; anchor build && cargo test -p lifeline"
```

Use `bash -c`, not `bash -lc`: a login shell drops cargo from PATH. `MSYS_NO_PATHCONV=1` is for Git Bash on Windows.

`LIFELINE_CLUSTER` selects `devnet` (the default) or `localnet`. Quotes and verdicts bind the cluster's genesis
hash, so a signature made for one cluster never works on another. Each cluster has one setup script:

| Cluster | Script | Needs |
|---|---|---|
| devnet | `bash scripts/devnet_up.sh` | about 6 devnet SOL |
| localnet | `bash scripts/localnet_up.sh` | no SOL |

Each script builds and deploys the program, then sets up the test-USDC mint, the config and the vaults. Then it
runs the acceptance flows. Details: [docs/RUNBOOK.md](docs/RUNBOOK.md).

A fresh clone makes new keys, so it is its own deployment. The program id above belongs to our keypair, which is
not in git. To deploy your own copy, follow [docs/RUNBOOK.md](docs/RUNBOOK.md).

## Honest limits

Full detail with evidence: [docs/P0_STATUS.md](docs/P0_STATUS.md).

- **The model under-predicted the test period.** Out of sample it predicted 16.3 events, and 28 happened (outside
  the 95% range of 9–25). The Brier score beats the naive rate only slightly (0.005215 vs 0.005230). The premium
  loads are what kept the simulated book profitable. See [docs/PROOF.md](docs/PROOF.md).
- **Creator bonds are not on devnet yet.** They need a program upgrade. They pass in LiteSVM, in the Python tests
  and on a local validator.
- **Not covered:**
  - single-wallet dumps: rule 201 refuses any death where one wallet made more than 50% of the selling;
  - LP removals by the buyer;
  - sub-hour spike and revert, because the data is hourly.

  Replays have no historical reserves, so the liquidity trigger is not established for them.
- **Demo shortcuts:**
  - The app uses test USDC only.
  - In demo holdings mode, a wallet that holds none of the token may buy up to 250 USDC of cover. The quote
    breakdown shows this.
- **Known gap in the vault:** an underwriter can still withdraw, within free capital, after a public crash and
  before the settler posts PAYOUT. Closing this needs a withdrawal queue, which is out of scope.
- **Book commits 0–15** were anchored on devnet only after their outcome deadline. `/v1/book/commits` marks them
  `anchored_before_outcome: false`, and they do not count as forward evidence.
- **No LLM** produces any number or verdict.
- **No CoinGecko data, or any hash of it,** is written onchain.

## Original feasibility probe

`run_probe.py` and `run_drawdown.py` are the one-off probe that came before the product
([PROBE_REPORT.md](PROBE_REPORT.md), [PROBE_REPORT_2.md](PROBE_REPORT_2.md)).

Data by CoinGecko API.
