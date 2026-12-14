# The public forward book

Lifeline publishes its own track record while it runs: every quote it signs (including refusals), every
policy sold, and every verdict. The records are anchored onchain in Merkle commits so that nobody, including
us, can edit the history after the fact. This is the evidence for the pricing model: not a backtest, a live
record of predicted risk next to what actually happened.

- Page: `GET /` or `GET /book` on the backend (default `http://127.0.0.1:8787`), refreshed every 10 s.
- JSON: `GET /v1/book`, `GET /v1/book/stats`, `GET /v1/book/commits`, `GET /v1/book/proof/{record_id}`,
  `GET /v1/policies/{quote_id | policy_pda}`.

## What is public

| Record | id | When | Fields |
|---|---|---|---|
| quote | `q:<quote_id>` | at issue | quote_id, issued_at, mint, buyer, tier, cover, premium, predicted 24h event probability (`hazard`, our model output), model_version, flags, house/stub labels, status (`quoted` or `refused`), refusal code, terms_commit, pricing signature |
| policy | `p:<quote_id>` | when a purchase is confirmed onchain (or a HOUSE shadow policy opens) | policy PDA, buyer, mint, vault, cover, premium, start/end, buy tx |

A purchase does not depend on the buyer calling `POST /v1/policies/confirm`: every settler pass looks up the
Policy PDA (`["policy", quote_id]`) of each unconfirmed quote 30 s after it expired (one `getAccountInfo` each).
A policy found there gets the same `p:` record (with `buy_tx: null`) and is settled like any other; a quote with
no Policy account 120 s after expiry is marked `lapsed` and never polled again.
| verdict | `v:<quote_id>` | when the settler decides | verdict (PAYOUT / NO_EVENT / REFUSE), code, rule_version, decided_at, evidence_commit, settler signature |

The quote id is a UUIDv7 and the seed of the Policy PDA (`["policy", quote_id]`).

What is NOT public until settlement: the TermsDoc (reference price, pinned pool set, salt). Its hash
(`terms_commit`) is inside the signed quote and the Policy account from the start; the document itself is
revealed by `GET /v1/policies/{id}` once the policy is decided, and the response says whether it matches the
commit (`terms.matches_commit`). Hiding it while the policy is active keeps the salted terms from being gamed.

No CoinGecko data and no hash of a CoinGecko response is ever written onchain. Commits contain only roots of
Lifeline's own records (CoinGecko API terms; CONTRACTS section 2).

### HOUSE quotes

Every hour the backend quotes a rotating sample of ~20 real, currently eligible long-tail tokens for a $100
notional and records those quotes without any purchase. They are labelled **HOUSE** everywhere, are settled
offchain by the same resolver after their 24 h window, and feed the predicted-vs-realized statistics so that
calibration accumulates from day one. Their verdicts are signed by the settler key over a stand-in policy key
`sha256("LIFELINE_HOUSE_POLICY" || quote_id)` that can never be a real Policy account, and are never posted onchain.
The sample rotates over creation-age slices (7-14 d, 14-30 d, 30-90 d, 90-180 d) and pages ordered by creation
time, so it never depends on outcomes.

Quotes priced by the temporary stub pricer before the fitted model existed (the first 19 house quotes) stay
labelled **STUB** on the book and are settled like the others, but they are excluded from every statistic
(expected vs observed events, calibration, premium, P&L); `stats.stub` counts them separately. The stub has since
been removed: without the fitted model every quote is refused (5002).

### REPLAY policies

Real onchain policies (quote flag bit0 REPLAY) on a historical 24 h window of a real token, issued only through
the token-gated admin endpoint to demonstrate the PAYOUT / REFUSE / claim path end to end. Their TermsDoc pins
`replay_window`; the resolver judges that window as of its own deterministic decision time, so `lifeline verify`
reproduces them exactly. They are labelled **REPLAY** on the page and in the API (`replay: true`) and are counted
only in `stats.replay`, never in the live forward-book statistics.

## Statistics (`GET /v1/book/stats`)

Separately for `live` (real policies) and `house` (shadow policies), over settled non-STUB policies:
expected events = sum of predicted hazards; observed = PAYOUT count; premium vs payouts; underwriter P&L
(gross premium minus payouts, before the protocol fee); loss ratio; calibration buckets of predicted hazard
(0-0.5%, 0.5-1%, 1-2%, 2%+) with n, events, mean predicted and observed rate.

## Commits

Every 10 minutes the committer seals the not-yet-committed records of each kind (1 quotes, 2 policies,
3 verdicts) into one Merkle tree, in `(created_at, id)` order, and sends
`commit_book(seq, root, count, from_ts, to_ts, kind)` to the program, signed by the pricing key. The program
creates a `BookCommit` account at PDA `["book", seq u64 LE]`. Once sealed, a commit's leaves and root never
change: if the transaction fails it is retried with the same `seq` and root (shown as `pending` on the page).

Tree (lifeline/codec/merkle.py):

```
leaf  = SHA-256(0x00 || canonical JSON of the record)
node  = SHA-256(0x01 || left || right)
```

Leaves are ordered by index and padded to the next power of two with
`EMPTY = SHA-256(0x00 || "LIFELINE_BOOK_EMPTY")`; no sorted pairs, no odd-node promotion. A one-leaf tree's
root is the leaf. Canonical JSON: UTF-8, keys sorted by UTF-16 code units, no whitespace, no floats
(decimals are strings).

### Forward property: anchored before the outcome

A quote or policy record only proves forward pricing if its commit was fixed **before** the 24 h window it talks
about ended. `GET /v1/book/commits` reports per commit:

- `outcome_deadline`: the earliest window end among its records (quote: `issued_at + 86400`; policy: `end_ts`;
  REPLAY records and verdict commits have none, they are not forward claims);
- `anchored_at`: `BookCommit.committed_at` (the program's clock when the commit landed);
- `anchored_before_outcome`: `true` if `anchored_at < outcome_deadline`, `false` if it landed later or is still
  pending after the deadline, `null` if not applicable or still pending but in time.

Status of the devnet commits sealed so far (snapshot 2026-12-14 03:20 UTC; none is anchored yet because the
admin key `FXfhgvotYGXttt4DD7UffmnJ8kSc1Z5ePTu2VHM1u7XT` has 0 devnet SOL and the program is not deployed there):

| seq | kind | count | root | sealed (UTC) | must be anchored before (UTC) |
|---|---|---|---|---|---|
| 0 | 1 quotes | 19 | `338dbd80b2f542bca3639f77d23da71c6cd43b08f92b186a37f16f890f170f24` | 2026-12-14 01:25 | 2026-12-15 01:22 |
| 1 | 2 policies | 19 | `637de3803299d8e9c00826c3084f7666ac7ff20ee4e43936899d1a2fab921aac` | 2026-12-14 01:25 | 2026-12-15 01:22 |
| 2 | 1 quotes | 20 | `8e01bb90f98142c293a882d09d1d3a419e7c9744cf961af87167f7085e660528` | 2026-12-14 02:35 | 2026-12-15 02:25 |
| 3 | 2 policies | 10 | `b77d99f511dcd3588048dfd54af7779cd911544199bedacdaa2a2d5ac45a6335` | 2026-12-14 02:35 | 2026-12-15 02:25 |
| 4 | 1 quotes | 3 | `0254cf4b9f60eafa16c335c6eb76839781e8e70ae81257591e5756e657c6902d` | 2026-12-14 03:08 | 2026-12-15 02:58 |
| 5 | 1 quotes | 1 | `bbef975d05a87c2ff5fcbe4e7ce52861b29ff0df9878415452c38643b3c8036b` | 2026-12-14 03:18 | 2026-12-15 03:10 |

A root written in this file is only as trustworthy as the clock of wherever the file is published. Until the
commits land onchain, publish the manifest with an independent timestamp (a pushed git commit, a public gist):
`uv run python -m lifeline.api.roots > book_roots.json` (read-only on the database; includes a
`manifest_sha256`). Commits anchored after their deadline are reported as `anchored_before_outcome: false` and
should not be counted as forward evidence.

## How to verify inclusion

1. `GET /v1/book/proof/q:<quote_id>` (or `p:` / `v:`). The response holds `record_canonical`, `leaf`,
   `leaf_index`, `proof` (sibling hashes, bottom-up), `root`, `seq`, `book_pda` and the commit tx.
2. Recompute `leaf = sha256(b"\x00" + record_canonical.encode())`.
3. Fold: for each sibling `s`, if the current index is even `h = sha256(b"\x01" + h + s)` else
   `h = sha256(b"\x01" + s + h)`; then halve the index.
4. Read the `BookCommit` account at `book_pda` from devnet (`getAccountInfo`, skip the 8-byte Anchor
   discriminator; layout: seq u64, root [32], count u32, from_ts i64, to_ts i64, kind u8, committer, committed_at,
   bump) and compare its `root` with `h`.

```python
import hashlib, httpx
p = httpx.get("http://127.0.0.1:8787/v1/book/proof/q:<quote_id>").json()
h, i = hashlib.sha256(b"\x00" + p["record_canonical"].encode()).digest(), p["leaf_index"]
for s in map(bytes.fromhex, p["proof"]):
    h = hashlib.sha256(b"\x01" + (h + s if i % 2 == 0 else s + h)).digest(); i //= 2
assert h.hex() == p["root"]          # then compare with the onchain BookCommit.root at p["book_pda"]
```

Signatures can be checked too: `message_hex` / `signature_hex` of a quote (`GET /v1/policies/{id}`) is the
266-byte `LIFELINE_QUOTE_V1` message signed by the pricing key, and each verdict is the 162-byte
`LIFELINE_VERDICT_V1` message signed by the settler key (CONTRACTS section 3). Both public keys are shown on the
page, in `GET /v1/health`, and in the program's `Config` account.

## Running it

```
uv run python scripts/keys.py            # keys/admin.json, pricing.json, settler.json (if missing)
uv run python scripts/deploy_devnet.py   # needs the program deployed and the admin funded with devnet SOL
uv run python -m lifeline.api.app        # http://127.0.0.1:8787 ; LIFELINE_LOOPS=0 disables background loops
```

Background loops: reserve sampler (5 min; main pools of active policies, HOUSE every 30 min), settler
(5 min), book committer (10 min), house book (1 h). State: SQLite `data/lifeline.db`.
