# Public URL for the book

P0 item 6 asks for a public, live policy book. The backend is one FastAPI service (`lifeline.api.app`); it serves
the book (`/`, `/book`), `/protect`, `/policy/{id}`, `/proof` and the JSON API from one process. This page lists
three ways to give it a public URL. Nothing here creates an account or deploys anything by itself: you pick the
host and run the steps.

| | A. Quick tunnel (tonight) | B. Render | C. Railway |
|---|---|---|---|
| Account | none | Render, from the GitHub repo | Railway, from the GitHub repo |
| Book | the live book on this PC, with its full history | free plan: read-only snapshot; paid plan + disk: live | live, on a volume |
| Keys leave this PC | no | yes (Secret Files) | yes (variables) |
| URL | random `*.trycloudflare.com`, new on every restart | `https://<name>.onrender.com` | `https://<name>.up.railway.app` |
| Stays up when the PC sleeps | no | yes (free plan sleeps after 15 min idle, wakes in about a minute) | yes |

**Use A for the submission tonight** unless the PC cannot stay on. It is the only option where the public URL shows
the same book that holds every quote and commit made so far, and no key is copied anywhere.

After any option, check the URL:

```bash
bash scripts/public_check.sh https://<public-url>
```

It reads `/v1/health` (fitted model, cluster, loops), the five pages (HTTP 200 and "Data by CoinGecko API"),
`/proof.md`, `/v1/book`, `/v1/book/stats`, `/v1/book/commits`, and checks that the admin endpoint answers 404 without
the token. It prints no secret and settles nothing. Exit 0 = `PASS`.

## The one rule: one live writer

Exactly one backend may run with the background loops on (`LIFELINE_LOOPS=1`, the default). The loops quote the
HOUSE book, settle policies and commit Merkle roots of the book onchain with the pricing key. Two live copies with
the same keys would write two different books under one commit sequence. So:

- Option A: the PC backend is the writer. Nothing else runs loops.
- Options B (paid) and C as the live book: first stop the PC backend (or restart it with `LIFELINE_LOOPS=0`), move
  the book with a seed (below), then start the host with loops on. From then on the host is the writer and the PC
  copy of `data/lifeline.db` is stale.
- A host that is only a mirror (Render free) runs with `LIFELINE_LOOPS=0` and `LIFELINE_HOUSE=0`. Note that a
  mirror still answers `POST /v1/quotes` (the Protect page), and those quotes stay in the mirror's own short-lived
  database and are never committed. Link the mirror as a read-only view, not as the place to buy cover.

## What the container needs

`Dockerfile` (repo root) builds one image that runs the README command,
`uvicorn lifeline.api.app:app`, bound to `0.0.0.0:$PORT` (default 8787). It copies only tracked source paths
(`lifeline/`, `probe/`, `models/`, `docs/`, `Anchor.toml`, `pyproject.toml`, `uv.lock`); `.dockerignore` also keeps
`.env`, `keys/`, `data/`, `target/` and keypair or seed files out of the build context. Nothing secret is in the
image. Build and run it locally (Docker Desktop must be running):

```bash
docker build -t lifeline-web:local .
MSYS_NO_PATHCONV=1 docker run --rm -p 8790:8787 --env-file .env -e LIFELINE_LOOPS=0 \
  -v "$PWD/keys:/app/keys:ro" -v "$PWD/data:/app/data" lifeline-web:local
bash scripts/public_check.sh http://127.0.0.1:8790
```

(`LIFELINE_LOOPS=0` because the PC backend on :8787 is the writer; the container shares its `data/`.)

### Environment variables (names only; values are set on the host, never in git)

From `.env.example`:

| Name | Needed | Notes |
|---|---|---|
| `COINGECKO_API_KEY` | yes, for quotes | secret. Without it the app starts but every quote is refused |
| `SOLANA_MAINNET_RPC` | recommended | secret if the URL embeds an API key; empty = the rate-limited public RPC |
| `LIFELINE_CLUSTER` | set to `devnet` | already the image default |
| `SOLANA_DEVNET_RPC` | optional | empty = `https://api.devnet.solana.com` |
| `LIFELINE_MODEL_PATH` | set to `models/model.json` | already the image default |
| `LIFELINE_LOOPS`, `LIFELINE_HOUSE` | `1` for the live writer, `0` for a mirror | see the rule above |
| `LIFELINE_PRICING_KEY`, `LIFELINE_SETTLER_KEY` | yes (or the `_JSON` form below) | path of each keypair file on the host |
| `LIFELINE_ADMIN_KEY` | no (recommended: leave unset) | only the test-USDC faucet uses it |
| `LIFELINE_ADMIN_TOKEN` | no (recommended: leave unset) | unset = the admin endpoints do not exist |
| `LIFELINE_CG_RATE`, `LIFELINE_PROGRAM_ID`, `LIFELINE_GENESIS_B58`, `LIFELINE_DB`, `LIFELINE_CHAIN` | no | leave unset on a host (`LIFELINE_DB` must stay `data/lifeline.db`: `/proof` reads that path) |

Read only by the container start script (`lifeline-start` in the `Dockerfile`):

| Name | Notes |
|---|---|
| `PORT` | set by Render and Railway; default 8787 |
| `LIFELINE_PRICING_KEY_JSON`, `LIFELINE_SETTLER_KEY_JSON` (`LIFELINE_ADMIN_KEY_JSON`) | for hosts without secret files: the keypair file's content (the 64-number JSON array). Written to a private temp file at start and removed from the environment before the server starts. Ignored when `LIFELINE_<ROLE>_KEY` is set |
| `LIFELINE_SEED_FILE` | optional path of a book seed on the host (`.tar.gz` or its base64 text) |
| `LIFELINE_SEED_URL` | optional HTTPS URL of a book seed (never printed) |

### Keys

The backend needs two of the three keypairs that `scripts/keys.py` wrote into `keys/` (gitignored):

- `keys/pricing.json` signs quotes and book commits. Required.
- `keys/settler.json` signs verdicts and pays settle fees. Required.
- `keys/admin.json` is the program's upgrade authority and the test-USDC mint authority. Keep it off public hosts:
  the backend starts without it, and only `POST /v1/faucet` stops working (HTTP 503 "faucet unavailable").
  Testers can still be given test USDC from the PC.

Give them to the host as **secret files** where the host has them (Render: Secret Files, mounted at
`/etc/secrets/<name>`; then `LIFELINE_PRICING_KEY=/etc/secrets/pricing.json`, `LIFELINE_SETTLER_KEY=/etc/secrets/settler.json`),
otherwise as the `_JSON` variables above. Copy the content straight from the file into the host's form (for example
open `keys/pricing.json` in an editor, select all, paste). Do not `cat` key files in a shared terminal, a screen
recording or a chat. The start script refuses to start with a clear message if the pricing or settler key is
missing, and never prints key material.

### Data the book needs

Everything lives in `data/` (in the container `/app/data`; mount the host's volume or disk there):

| File | What it is | Where it comes from on a host |
|---|---|---|
| `data/lifeline.db` | the book: quotes, policies, verdicts, book records, commits, reserve samples | created empty at first start, or taken from a seed |
| `data/calibration.json`, `model_train.json`, `model.json` | aggregate model and calibration numbers for `/proof` | copied from the tracked `models/` at first start (same files as `data/`, see `models/README.md`), or from a seed |
| `data/devnet.json` | public addresses of the devnet deployment (test-USDC mint, treasury), written by `scripts/deploy_devnet.py` | from a seed. Without it buying shows "Purchase is not available" (also the case today: the program is not on devnet yet) |
| `data/cache/` | CoinGecko and RPC response cache | written by the host itself while it runs. It stays on the host's disk: it is never in the image, never in a seed, never in git |

**Seed.** To move the existing book to a host, make a seed on this PC:

```bash
bash scripts/public_check.sh --make-seed --b64      # -> data/seed/lifeline-seed.tar.gz and .tar.gz.b64
```

It reads `data/lifeline.db` read-only (safe while the backend runs) and writes a book-only copy: the backend tables
plus the three aggregate cohort counters `/proof` shows. It leaves out the raw cohort tables (pools, OHLCV, events,
exposure) and the CoinGecko cache. It does contain the private terms (salts) of policies that are not settled yet,
so it is a secret: it stays under `data/` (gitignored), it is never committed or published, and it goes to the host
only as a secret file or a private URL. At start the container extracts only `lifeline.db`, `devnet.json` and the
three model files. `lifeline.db` is taken only when `data/` has no book yet (an existing book is never overwritten);
the small public JSON files are refreshed from the seed on every start. Make the seed right before
the cutover (after stopping the PC loops) so nothing is lost in between. A host without a seed starts with an
empty book.

---

## A. Quick tunnel from this PC (no account)

`cloudflared` is installed (`cloudflared --version` → 2026.8.2). A quick tunnel gives a random HTTPS URL that
forwards to the backend on this PC. No Cloudflare account is needed.

1. Make sure the devnet backend runs on :8787 (`curl -s http://127.0.0.1:8787/v1/health`). If it does not, start
   it as in `docs/RUNBOOK.md` §6 (for the public URL you can leave out `LIFELINE_ADMIN_TOKEN=...`, then the admin
   endpoints do not exist):
   ```bash
   nohup uv run uvicorn lifeline.api.app:app --host 127.0.0.1 --port 8787 >> data/logs/backend.log 2>&1 &
   ```
2. In a second terminal:
   ```bash
   cloudflared tunnel --url http://127.0.0.1:8787
   ```
   It prints `https://<random-words>.trycloudflare.com`. Keep this terminal open.
3. `bash scripts/public_check.sh https://<random-words>.trycloudflare.com` → `PASS`.
4. Put that URL in the submission. The URL changes if `cloudflared` restarts, so keep the PC awake (power settings:
   never sleep while plugged in) until judging, and check the link again before you submit.

Limits: Cloudflare offers quick tunnels for testing, without an uptime guarantee; if the PC, the network or the
terminal goes away, so does the URL. The backend still binds 127.0.0.1 only; the tunnel is the only way in, and
closing it ends public access.

## B. Render (web service from the GitHub repo)

Needs: the repo on GitHub (a commit and a push, your decision) and a Render account linked to GitHub.
`render.yaml` in the repo root describes the service (Docker runtime, free plan, health check `/v1/health`).

1. Render dashboard → **New** → **Blueprint** → pick the repository. Render reads `render.yaml` and shows the
   service `lifeline`.
2. Fill the values it asks for (the `sync: false` variables): `COINGECKO_API_KEY`, `SOLANA_MAINNET_RPC` (or leave
   empty), `SOLANA_DEVNET_RPC` (empty is fine). Click **Apply**. The first build takes a few minutes.
   (Without Blueprints: **New** → **Web Service** → the repo → Language **Docker**, Instance type **Free**,
   Health Check Path `/v1/health`, and the variables from `render.yaml` by hand.)
3. Service → **Environment** → **Secret Files** → add:
   - `pricing.json` with the content of `keys/pricing.json`
   - `settler.json` with the content of `keys/settler.json`
   - optional `lifeline-seed.tar.gz.b64` with the content of `data/seed/lifeline-seed.tar.gz.b64` (see Seed)

   Save, then **Manual Deploy** → **Deploy latest commit**. The `Dockerfile` never copies secret files into the
   image (explicit copy list, and `.dockerignore` drops those names).
4. Logs should show `lifeline-start: ...` lines and `Uvicorn running on http://0.0.0.0:10000` (Render's `PORT`).
5. `bash scripts/public_check.sh https://lifeline-XXXX.onrender.com` → `PASS` (the first request can take about a
   minute while a sleeping free service wakes up; the script retries).

**What the free plan gives you:** no persistent disk, so every restart, deploy or wake-up starts again from the
image plus the seed. That is why `render.yaml` sets `LIFELINE_LOOPS=0` and `LIFELINE_HOUSE=0`: the free service is a
read-only snapshot of the seeded book (see the rule above), and it sleeps after 15 minutes without traffic.
**To run the live book on Render:** choose a paid instance type, uncomment the `disk:` block in `render.yaml`
(mount path `/app/data`), stop the PC loops, make a fresh seed, set `LIFELINE_LOOPS=1` and `LIFELINE_HOUSE=1`, and
deploy. The seed is used once; afterwards the book lives on the disk.

## C. Railway (alternative, live book on a volume)

Needs: the repo on GitHub and a Railway account (check its current trial and plan terms).

One Railway project with **one service** (`lifeline`): the same FastAPI process serves the web pages and the API, so
there is no separate web service. The book is SQLite on a Railway **Volume** at `/app/data`; its tables are created
by the app at start (`CREATE TABLE IF NOT EXISTS`), so there is no separate migration step and no Postgres.
`railway.toml` (repo root) sets the Dockerfile build, the start command `lifeline-start`, the health check
`/v1/health` and one replica (the one-live-writer rule).

| Variable (service `lifeline`) | Value |
|---|---|
| `COINGECKO_API_KEY` | secret, server only |
| `SOLANA_MAINNET_RPC` | secret if the URL embeds a key (Helius), server only |
| `SOLANA_DEVNET_RPC` | optional |
| `LIFELINE_PRICING_KEY_JSON`, `LIFELINE_SETTLER_KEY_JSON` | the keypair files' content |
| `LIFELINE_ADMIN_KEY_JSON` | only for the test-USDC faucet (devnet mint authority) |
| `LIFELINE_CLUSTER` | `devnet` |
| `LIFELINE_MODEL_PATH` | `models/model.json` |
| `LIFELINE_LOOPS`, `LIFELINE_HOUSE` | `1` once this host is the live writer, `0` before the cutover |
| `LIFELINE_PUBLIC_URL` | `https://<name>.up.railway.app` |
| `LIFELINE_TRUST_PROXY` | `1` |

The browser never receives any of these: pages get only the cluster name, the program id, the test-USDC mint and the
explorer suffix.

1. **New Project** → **Deploy from GitHub repo** → pick the repository (or `railway up` from the repo root).
   Railway builds the `Dockerfile` as `railway.toml` says.
2. Service → **Variables**: `COINGECKO_API_KEY`, `SOLANA_MAINNET_RPC`, `LIFELINE_CLUSTER=devnet`,
   `LIFELINE_MODEL_PATH=models/model.json`, `LIFELINE_LOOPS=1`, `LIFELINE_HOUSE=1`, and the keys as
   `LIFELINE_PRICING_KEY_JSON` and `LIFELINE_SETTLER_KEY_JSON` (paste each file's content; Railway has no secret
   files). Railway sets `PORT` itself.
3. Service → **Settings** → add a **Volume** mounted at `/app/data`, so the book survives restarts and deploys.
4. Moving the existing book: stop the PC loops first. A seed is about 250 KB as base64, which is too large for a
   normal variable, so give it as `LIFELINE_SEED_URL`: an HTTPS link only you know that downloads
   `data/seed/lifeline-seed.tar.gz` (for example a short-lived private download link). Remove the variable after the
   first successful start. Without a seed the Railway book starts empty and the PC book remains the record of what
   came before.
5. Service → **Settings** → **Networking** → **Generate Domain**.
6. `bash scripts/public_check.sh https://<name>.up.railway.app` → `PASS`, and `/v1/health` should list all four loops
   with `"ok": true` after about 10 minutes.

## After the URL exists

- Readers verify a policy against the public backend with
  `uv run lifeline verify <policy_pda_or_quote_id> --api https://<public-url>` (the CLI default is
  `http://localhost:8787`, and on devnet the policy page does not add `--api` to the command it shows).
- Book commits land onchain only after the program is deployed on devnet (`bash scripts/devnet_up.sh`, needs devnet
  SOL on the admin key, see `docs/P0_STATUS.md`). `devnet_up.sh` also restarts the PC backend on :8787 with the
  loops on, so do it before a cutover to a host (or stop that PC backend again afterwards). The host then needs the
  new `data/devnet.json`: give it a fresh seed (the book on the host is kept, `devnet.json` is refreshed).

Data by CoinGecko API.
