# Lifeline HTTP API (P2)

One backend (`lifeline/api/app.py`, FastAPI). Solana devnet and test USDC only. Market-derived numbers carry
"Data by CoinGecko API" (`data_attribution` in JSON). No number or verdict here is produced by an LLM.

The public base URL used for absolute links (Blink icon, policy pages) is `LIFELINE_PUBLIC_URL` when set (for
example the HTTPS tunnel from `docs/DEPLOY.md` section A), otherwise the base URL of the request itself. No public URL
exists until you start one.

## Blink: "Insure this bag" (Solana Action)

Code: `lifeline/api/blink.py`. Tests: `tests/test_blink.py`. Spec: Solana Actions 2.4 (`@solana/actions-spec` 2.4.x).

### Endpoints

| Method | Path | What it does |
|---|---|---|
| GET, OPTIONS | `/actions.json` | Rules: `/insure/**` → `/api/actions/insure/**`, `/insure` → `/api/actions/insure`, `/api/actions/**` → itself |
| GET | `/api/actions/insure?mint=<mint>` (also `/api/actions/insure/<mint>`) | `ActionGetResponse` for that token |
| POST | `/api/actions/insure?mint=<mint>&cover=<USDC>` | body `{"account": "<wallet>"}` → `{"type": "transaction", "transaction": "<base64>", "message": …, "links": {"next": …}}` |
| POST | `/api/actions/insure/confirm?quote=<quote_id>` | chained callback, body `{"account", "signature"}` → `{"type": "completed", …}` |
| OPTIONS | `/api/actions/*` | CORS preflight, 204 |
| GET | `/insure/<mint>`, `/insure?mint=` | a person who opens the share link is sent to `/protect?mint=<mint>` |

Every Action response (errors included) carries `Access-Control-Allow-Origin: *`,
`Access-Control-Allow-Methods: GET,POST,PUT,OPTIONS`, `Access-Control-Allow-Headers: Content-Type, Authorization,
Content-Encoding, Accept-Encoding, X-Accept-Action-Version, X-Accept-Blockchain-Ids, X-Action-Version,
X-Blockchain-Ids`, `Access-Control-Expose-Headers: X-Action-Version, X-Blockchain-Ids`, `X-Action-Version: 2.4` and
`X-Blockchain-Ids: solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1` (devnet). Errors are `ActionError` `{"message": …}` with a
4xx/5xx status.

### GET: the card

- `title`: `Insure this bag — <symbol or short mint> (devnet · test USDC)`.
- `icon`: `<public base>/static/img/cover-og.png` (our own PNG).
- `description`: the trigger in plain words (clean hourly close ≤ 20% of the reference, or main-pool reserve down
  ≥ 90%, within 24 h), that a crash Fair Settle refuses as manipulated (REFUSE 201–205, including one seller with
  more than 50% of the crash selling) is not paid, the premium the pricing model quotes right now for 50 test USDC of cover and its rate,
  P(event, 24 h) and the model version, the 90 s quote life, "Solana devnet, test USDC only, no real money" and
  "Data by CoinGecko API".
- `links.actions`: presets "Cover 25 / 50 / 100 / 250 USDC" and a custom input `cover` (`type: number`, `required`,
  `min` 25 from the model, `max` = the smallest of the model maximum (1,000) and the program caps of the vault the
  token prices into: per-policy cap, open cover per token, daily sales, utilization). Presets above `max` are dropped.
- The preview price is a real quote made by the same path as `/protect` and `POST /v1/quotes`, for the read-only
  preview buyer (the system program id, which can never sign), flagged `BLINK_ORIGIN` and recorded on the public
  book. One preview per mint per minute; repeated unfurls reuse it.
- A refused token (for example younger than 7 days): `disabled: true`, `label: "Not coverable"`, no links, and
  `error.message` naming the code, e.g. `Not quoted: refusal 1001 Q_TOO_YOUNG. The token is younger than 7 days.`
- A vault without room for the minimum cover: `disabled: true` and the cap that blocks it (e.g. `6011 CapUtilization`).
- Invalid or missing mint: HTTP 400 `{"message": "mint must be a base58 Solana public key"}`.
- Extra fields (allowed by the spec): `data_attribution`, and `lifeline` with the preview quote id, cover, premium,
  hazard, model version and cover range.

### POST: the transaction

1. Validates `account` (base58) and `cover` (from the query, or `data.cover` in the body; whole or decimal test USDC,
   at most 6 decimals, 25 to 1,000).
2. Makes a fresh signed quote for `account` with `Service.create_quote`, the web path, with flag bit1 `BLINK_ORIGIN`
   set (`docs/CONTRACTS.md` 3.1). A token with free creator-bond capital also gets `BONDED` and the transaction uses
   `buy_policy_bonded`, exactly as on `/protect`.
3. Builds the same unsigned transaction as `/protect`: create the buyer's test-USDC account if missing, the Ed25519
   verify instruction with the 266-byte `LIFELINE_QUOTE_V1` message, then `buy_policy`; fee payer = `account`,
   recent devnet blockhash. Nothing is signed or sent by the server.
4. Returns `message`, e.g. `100.00 test USDC cover on <symbol> for 24h at 2.00 test USDC premium · devnet · live
   quote, not a REPLAY · quote valid 90 s · Data by CoinGecko API`, and `links.next` (type `post`) to the confirm
   callback.

Errors (`ActionError`): 400 bad account / cover; 422 `Not quoted: refusal <code> <NAME>. <reason>`; 422 cover above a
vault cap (names the program error, e.g. `6008 CapPolicyMax`); 422 the wallet holds less test USDC than the premium
(points to the faucet on `<public base>/protect`) or no devnet SOL for the fee (points to faucet.solana.com);
503 when the quote is signed but the transaction could not be built (RPC down).

The quote lives 90 s. A wallet that signs later gets `6005 QuoteExpired` from the program and nothing moves; POST
again for a new quote.

### Abuse limits

In-memory token buckets (`resolver_api.RateLimiter`, no Redis), keyed by the client address (`resolver_api.client_key`:
the socket peer, or with `LIFELINE_TRUST_PROXY=1` the LAST `X-Forwarded-For` entry, the one the proxy appended):

| Bucket | Default | Env override | Counts |
|---|---|---|---|
| `blink_read` | 60/min, burst 30, per client | `LIFELINE_BLINK_READ_PER_MIN`, `LIFELINE_BLINK_READ_BURST` | every GET card and confirm |
| `blink_price` | 10/min, burst 10, per client | `LIFELINE_BLINK_PRICE_PER_MIN`, `LIFELINE_BLINK_PRICE_BURST` | GET cards that miss the 60 s preview cache (they price the token) |
| `blink_post` | 12/min, burst 6, per client | `LIFELINE_BLINK_POST_PER_MIN`, `LIFELINE_BLINK_POST_BURST` | every POST (prices and signs a quote) |
| `blink_price_all` | 240/hour, burst 30, server-wide | `LIFELINE_BLINK_PRICE_ALL_PER_HOUR` | every pricing run from the Blink (cache misses and POSTs) |

Over a limit: **429** ActionError `{"message": "… try again in N s."}` with `Retry-After` and the Action headers.

### Confirm callback

After the wallet confirms the transaction the client POSTs `{account, signature}` to the `links.next` href. The server
checks the transaction onchain (`Service.confirm_policy`, read-only), records the policy and answers
`{"type": "completed", "title": "Covered — …", "description": "… Track the policy … at <public base>/policy/<pda>"}`.
If the purchase cannot be checked yet it still answers `completed` (label "Sent") with the policy page URL; the
settler finds every Policy account after its quote expires anyway.

### Checked on devnet (read-only)

A buy transaction with flags = `BLINK_ORIGIN` built by `LifelineChain.buy_tx` simulates without error against the
deployed program `FqqS8sjGb2Durn8z1z115DK4AzD9RuScwjZM4axdU2T2` (`simulateTransaction`, sigVerify off, 15 Dec 2026);
an unknown flag bit (bit3) fails the same simulation with `6022 BadParam`. No transaction was sent.

### Trying it once a public URL exists

The Blink needs an HTTPS origin that wallets and dial.to can reach. Until the tunnel is up, only local tests apply:
`uv run pytest -q tests/test_blink.py`.

1. Start the backend and a tunnel (`docs/DEPLOY.md` section A), then set `LIFELINE_PUBLIC_URL=https://<tunnel host>`
   in `.env` and restart the backend so the icon and links are absolute on that host.
2. Check the endpoints from a shell:
   ```sh
   curl -s https://<tunnel host>/actions.json
   curl -s "https://<tunnel host>/api/actions/insure?mint=<mint>"
   curl -s -X POST "https://<tunnel host>/api/actions/insure?mint=<mint>&cover=50" \
     -H 'content-type: application/json' -d '{"account":"<devnet wallet>"}'
   ```
3. dial.to: open `https://dial.to/?action=solana-action:https://<tunnel host>/api/actions/insure?mint=<mint>`
   (URL-encode the action URL if the client asks for it). Switch the wallet to devnet first. dial.to may refuse or
   warn about origins that are not in the Actions registry; this Blink is not registered.
4. Wallet: a Blink-aware wallet set to devnet (Backpack or Solflare; Phantom may no longer render Blinks per earlier research in IMPLEMENTATION_PLAN.md
   (ADR 0007), not re-checked). The wallet
   needs devnet SOL for the fee and test USDC for the premium: the faucet button on `/protect` grants 1,000 test
   USDC per wallet per 24 h.
5. After signing, the card shows the policy page link. `GET /v1/policies/<pda>` returns the quote with
   `flags` bit1 (`BLINK_ORIGIN`) set; `/policy/<pda>` shows status, then the verdict and the `lifeline verify` command.

Share links: `https://<tunnel host>/insure/<mint>` maps to the Action through `actions.json`; a browser without a
Blink client is redirected to `/protect?mint=<mint>`.

## Public resolver API

Anyone can read every Fair Settle verdict and check it without the web UI. Code: `lifeline/api/resolver_api.py`
(`register_resolver_api`, router factory `build_router`). Tests: `tests/test_resolver_api.py`. Rules:
`docs/RESOLVER.md`. A human-readable reference with live example responses is served at `/api`; the OpenAPI schema
(tag "Public resolver API") is at `/docs` and `/openapi.json`.

All examples use `$BASE`: `LIFELINE_PUBLIC_URL` when a public tunnel exists, else the local backend, e.g.
`BASE=http://127.0.0.1:8787`. Every link inside the responses is built on the same base.

| Method | Path | Answer |
|---|---|---|
| GET | `/v1/resolver/rules` | rule set 1.0.0: triggers, manipulation checks (201–205) with texts, thresholds and precedence, verdict and settlement codes, every constant of `lifeline/resolver/rules.py`, the `LIFELINE_VERDICT_V1` layout, settler and pricing keys, program id, cluster |
| GET | `/v1/resolver/verdicts` | settled policies with their verdicts, newest decision first, keyset pagination |
| GET | `/v1/resolver/policies/{id}` | one policy (Policy PDA or quote id): verdict, code, signed verdict message, evidence commit + URL, named wallets, chain links, REPLAY / HOUSE label |
| GET | `/v1/resolver/policies/{id}/verify` | `lifeline verify` run on this server: MATCH / MISMATCH per check, recomputed values, evidence diff |

### Rules

```sh
curl -s $BASE/v1/resolver/rules
```

`triggers[]` (price: liquidity-weighted clean hourly close ≤ 20% of the committed reference, `threshold_ppm`
200000; liquidity: main-pool quote-side reserves read over Solana RPC down ≥ 90%, held by two samples ≥ 5 min apart,
`threshold_ppm` 900000), `manipulation_checks[]` (`code`, `name`, `text` from `lifeline/codes.py`, `measures`,
`fires_when`, `thresholds`, `precedence`; 202 also describes funding scan v1 and v2), `refuse_precedence`
(202 > 205 > 204 > 203 > 201), `verdicts`, `settlement_codes` (REFUSE 201–302 and DELAY 401–410 with their texts),
`delay_policy`, `notes`, `constants`, `signed_verdict.layout`, `settler_pubkey`, `program_id`, `cluster`,
`genesis_hash`, `verify.command`. Values are read from the resolver's own constants at request time; the tests
assert they are equal.

### Verdict list

```sh
curl -s "$BASE/v1/resolver/verdicts?limit=20"
curl -s "$BASE/v1/resolver/verdicts?verdict=REFUSE&code=201"
curl -s "$BASE/v1/resolver/verdicts?kind=replay&status=refused"
curl -s "$BASE/v1/resolver/verdicts?limit=20&cursor=<next_cursor>"
```

Query: `kind` = `onchain` (default: LIVE + REPLAY) · `live` · `replay` · `house` (shadow quotes, settled offchain,
never posted) · `all`; `status` = `payout` · `no_event` · `refused` · `claimed` · `expired`; `verdict` = `PAYOUT` ·
`NO_EVENT` · `REFUSE`; `code`; `mint`; `limit` 1–200 (50); `cursor` = the opaque `next_cursor` of the previous page
(order `decided_at desc, quote_id desc`, stable while new verdicts arrive). A real policy is listed once its verdict
is posted onchain (status no longer `active`); DELAY is never a settled verdict. Each item: `policy`, `quote_id`,
`label` (`LIVE` / `REPLAY` / `HOUSE`), `mint`, `symbol`, `cover_usdc`, `premium_usdc` (raw, 6 decimals), window,
`status`, `verdict`, `code`, `code_name`, `rule_version`, `decided_at`, `evidence_commit`, `settle_tx` and its
explorer URL, `links` (self, verify, evidence, page). The answer also has `count`, `next_cursor`, `next` (full URL).

### One policy

```sh
curl -s $BASE/v1/resolver/policies/<policy_pda | quote_id>
```

- `verdict`, `code`, `code_name`, `code_text`, `rule_version`, `decided_at`, `evidence_commit`, `terms_commit`,
  `status`, `settled`, `label`, `replay` (+ `replay_note`), `house`.
- `signed_verdict`: `message_hex` (162-byte `LIFELINE_VERDICT_V1`), `signature_hex`, `settler_pubkey`,
  `signature_valid` (ed25519, checked by the server; check it yourself with any ed25519 library), `fields` (the
  parsed message: program id, genesis hash, policy, verdict, code, rule version, decided_at, evidence commit),
  `fields_match_record`, `posted_onchain`, `settle_tx`.
- `evidence`: `url` (the full PublicEvidence at `/v1/policies/<id>/evidence`), `commit`, `commit_matches` (the
  published document re-hashed by the server), the decision with notes, the trigger episodes, every check with its
  metrics (ppm), wallets and transaction signatures (201 also `top_sellers` and the seller `entity`).
- `named_wallets`: the wallets named by the checks that fired, with the check and their share of the crash-window
  selling (ppm) when known. A REFUSE 201 names the dominant seller entity.
- `attempts` (DELAY attempts included), `chain` (cluster, program id, policy account URL, buy and settle transactions),
  `verify` (URL and CLI command), `links`, and `data_attribution` whenever evidence (market-derived figures) is present.
- An active policy: `settled: false`, no verdict, no evidence, and `pending` says why. Terms and evidence are
  revealed only at settlement (the TermsDoc holds the salt behind `terms_commit`).

### Verify on the server

```sh
curl -s $BASE/v1/resolver/policies/<policy_pda>/verify
```

Runs `lifeline.resolver.verify.verify_policy`, the code behind `lifeline verify`: reads the Policy account on the
program cluster (anchoring), re-hashes the revealed TermsDoc against `terms_commit` and the published evidence against
`evidence_commit`, re-collects market data as of `decided_at` (the verifier's own CoinGecko cache,
`data/cache-verify`, never the settler's), re-runs `resolve()` and compares. Answer: `result` (`MATCH` / `MISMATCH`),
`label` (adds `UNANCHORED` when the Policy account was not read, e.g. on the fake chain), `anchored`, `exit_code`
(the CLI's: 0 match, 1 mismatch, 2 error), `checks[]` (`name`, `result` MATCH / MISMATCH / N/A, `detail`),
`published`, `recomputed`, `evidence_diff`, `verified_at`, `cached`, `data_attribution`. Results are cached per
(policy, evidence_commit, status); one verify runs at a time (503 with Retry-After 15 otherwise).

- Active policy: **409** `{"error": "not settled yet: …", "exit_code": 3}` (the CLI's exit 3).
- HOUSE shadow policy: 422 (never posted onchain, nothing to anchor).
- Data source failure during the re-run: 502 `{"error": "verify failed: …", "exit_code": 2}`. When the re-run
  collects incomplete market data and so recomputes `DELAY` for a posted verdict, the answer is 502
  `{"error": "verify inconclusive: … this is not a mismatch …", "exit_code": 2, "recomputed": {…}}`, not MISMATCH
  (the CLI prints that case as a mismatch; read its `recomputed DELAY` line the same way).
- Failures (except 503) are cached for 10 minutes under the same key (`"cached": true`, `Retry-After`), so retrying a
  failing policy costs no market-data calls; a 409 from the chain is cached for 60 s.
- A server-wide bucket `LIFELINE_RESOLVER_VERIFY_GLOBAL_PER_HOUR` (30, burst up to 5) counts the verifies that miss
  the cache; over it: 429 `rate limit: the server-wide verify budget is used up …`.
- No `COINGECKO_API_KEY` or RPC configured on the server: 503 `server-side verify is not configured …`, exit_code 2.

This check runs with the server's own data access. For one that does not trust the server:

```sh
uv run lifeline verify <policy_pda> --api $BASE
```

with your own `COINGECKO_API_KEY` and `SOLANA_MAINNET_RPC` (`docs/RESOLVER.md` section 7).

### Limits, caching, CORS, errors

- Rate limit: in-memory token bucket per client IP (no Redis). Reads: `LIFELINE_RESOLVER_RATE_PER_MIN` (60) with
  burst `LIFELINE_RESOLVER_BURST` (30). Verify additionally: `LIFELINE_RESOLVER_VERIFY_PER_HOUR` (12), burst
  `LIFELINE_RESOLVER_VERIFY_BURST` (2). Over the limit: **429** with `Retry-After` (seconds) and
  `{"error": "rate limit: too many requests to the resolver API", "retry_after_s": n}`. Behind a tunnel or proxy set
  `LIFELINE_TRUST_PROXY=1` so the client is the LAST `X-Forwarded-For` address (the one the proxy appended; earlier
  entries are whatever the client sent and are ignored); otherwise every visitor shares the proxy's bucket. The
  limiter's memory is bounded (at most 20,000 client keys; the idlest half is dropped when full).
- Caching: every 200 carries an `ETag` (send it in `If-None-Match` for a 304). `Cache-Control`: rules
  `public, max-age=3600`; settled policy `public, max-age=60` (a PAYOUT can still become CLAIMED, a settled policy
  EXPIRED); verdict list `public, max-age=30`; verify `public, max-age=300`; active policy `no-cache`; errors
  `no-store`.
- CORS: `Access-Control-Allow-Origin: *` on every resolver response (errors included); `OPTIONS /v1/resolver/*`
  answers 204 allowing GET with `If-None-Match`.
- Errors: the same shape as the rest of `/v1`, one `error` string and sometimes extra fields: 400 bad query
  (`limit must be between 1 and 200`, `cursor is not a value returned as next_cursor`, …), 404
  `unknown policy or quote`, 409 not settled yet, 422, 429, 502, 503.

The resolver API carries only Lifeline's own records and Lifeline-computed evidence (ratios, clean-close series of the
policy's window, check metrics) plus chain-native identifiers; it never returns raw CoinGecko rows. Nothing in it is
produced by an LLM.

## Environment variables (not yet in `.env.example`)

| Variable | Default | Used by |
|---|---|---|
| `LIFELINE_PUBLIC_URL` | the request's own base URL | Blink icon and links, resolver API links, `/api` page |
| `LIFELINE_TRUST_PROXY` | unset | `1` behind a tunnel or reverse proxy: rate-limit by the last `X-Forwarded-For` entry |
| `LIFELINE_RESOLVER_RATE_PER_MIN`, `LIFELINE_RESOLVER_BURST` | 60, 30 | resolver reads |
| `LIFELINE_RESOLVER_VERIFY_PER_HOUR`, `LIFELINE_RESOLVER_VERIFY_BURST` | 12, 2 | resolver verify, per client |
| `LIFELINE_RESOLVER_VERIFY_GLOBAL_PER_HOUR` | 30 | resolver verify cache misses, server-wide |
| `LIFELINE_BLINK_*` | see the Blink abuse-limit table | Blink routes |
