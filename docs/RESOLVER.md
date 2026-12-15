# Fair Settle — the Lifeline resolver (rule set 1.0.0)

Fair Settle decides every policy: **PAYOUT**, **NO_EVENT**, **REFUSE(code)** or **DELAY(code)**. It is a pure,
deterministic function of its inputs. No LLM produces any number or verdict, and anyone can re-run it with
their own data access through `lifeline verify`.

Code: `lifeline/resolver/` (engine, series, triggers, checks, evidence, collect, replay, verify),
`lifeline/rpc/` (Solana RPC client, one-hop funding scan), `lifeline/cli.py`.
Every constant is in `lifeline/resolver/rules.py`.

```
resolve(bundle: EvidenceBundle, rule_version="1.0.0") -> Verdict      # pure: no I/O, no clock
collect_bundle(policy: PolicyView, cg, rpc, *, as_of, attempt, reserve_samples=None) -> EvidenceBundle
```

`Verdict` carries `verdict` (`codes.VerdictKind`), `code`, `rule_version`, `decided_at` (= `bundle.as_of`, never
the wall clock), `evidence` (PublicEvidence dict), `evidence_bytes` (canonical JSON) and `evidence_commit`
(`SHA-256("LIFELINE_EVIDENCE_V1" ‖ 0x00 ‖ canonical JSON)`, via `lifeline/codec/canonical.py`). The attribute
names match `lifeline.codec.messages.verdict_message`, so a verdict can be signed directly.

## 1. Inputs

| Input | Source | Notes |
|---|---|---|
| TermsDoc | the pricer, committed in the quote as `terms_commit`, revealed at settlement | reference price `ref_price` (at `ref_boundary`), pool set (≤ 5) with `weight_ppm` (quote-side reserve USD at purchase), `token_side`, `is_main`, optional `quote_reserve_raw_at_quote`, `creator`/`creators` |
| Hourly OHLCV per pool | CoinGecko `/onchain/networks/solana/pools/{pool}/ohlcv/hour` | from `ref_boundary − 24h` to the data horizon; `before_timestamp` = horizon (an hour boundary), so requests do not depend on when they are made |
| Trades in each crash window | CoinGecko `/pools/{pool}/trades/range` with `include_anomalous=true` | `tx_from_address`, `tx_hash`, `block_timestamp`, `is_anomalous`; a sell = `from_token_address == mint` (CoinGecko's `kind` is ignored) |
| Reserve samples | the backend sampler table `reserve_samples` (SQLite) or the API (for verify) | gross quote-side reserve in raw units |
| Funding transfers | Solana mainnet RPC: `getSignaturesForAddress(seller, before=<seller's last crash-window sell>, limit=50)` + `getTransaction` (jsonParsed) | SOL and SPL transfers into the seller, including inner instructions |

TermsDoc parsing (`lifeline/resolver/types.py`) accepts `ref_price` / `ref_price_usd` / `ref_e30`, `pools` /
`pool_set`, `creator` / `creators` / `eligibility.creator`, and ignores unknown fields.

## 2. Liquidity-weighted clean hourly close

- Boundary `b` = an hour edge; the close at `b` is the close of the candle opening at `b − 3600`.
- No candle = no trade: the price is carried forward.
- **Clean close** (bad-print filter, ported from the probe): a real close `< 50%` of the previous real close whose
  next real close is back `≥ 50%` of it is replaced by the previous close. Removed prints are listed in the evidence.
- Pools with no trade in `[ref − 24h, ref]` are unpriced and left out (note 510); weights renormalize.
- `lwcc(b) = Σ w_p · clean_p(b) / Σ w_p`, quantized to 30 decimals; `ratio(b) = floor(lwcc(b) · 10⁶ / P_ref)` ppm.
  The **committed** `P_ref` always governs; a recomputed reference more than 2% off only adds note 507.

All comparisons are integer ppm comparisons on Decimal-derived values (prec 50, ROUND_HALF_EVEN).

## 3. Triggers and episodes

| Trigger | Rule |
|---|---|
| Price | `ratio(b) ≤ 200,000` at any evaluated close `b ∈ (start, end]` |
| Liquidity | weighted main-pool drain `D(s) = Σ w_p · max(0, 10⁶ − R_p(s)·10⁶/R0_p) / Σ w_p ≥ 900,000`, held by two samples ≥ 5 min apart with every sample between them also ≥ 900,000 |

`D` with `w_p` = purchase-time reserve USD weights equals "sum of quote-side reserves ≤ 10% of the sum at
purchase" with reserves valued at purchase-time quote prices, so SOL and USDC pools add up and a SOL price
move cannot trip it. Baseline `R0_p`: `quote_reserve_raw_at_quote` from the TermsDoc, else the median of samples in
`[start − 600, start]`, else the first sample in `(start, start + 600]`.

A window can contain several crashes. Each is an **episode** (max 4): a price episode starts at the first close
`≤ 20%` and ends before 2 consecutive closes above it; a liquidity episode ends when `D < 50%` for 2 samples. A
refused manipulation therefore cannot hide a later organic death.

**Crash window (CW)** of a price episode: `cs` = first boundary of the run of closes `≤ 50%` of ref that ends at the
trigger close `b*`; CW = `[cs − 1h − 2h, b*]` in trade time, i.e. the hour in which the price first closed at
or below half the reference, plus the two hours before it, up to the trigger. Liquidity: `cs` = last sample
before `s*` with `D < 50%`; CW = `[cs − 2h, s*]`.

### 3.1 No cover for a crash that began before the purchase

`P_ref` is the clean close of the last closed hour, so up to ~1 h of trading (plus the quote's lifetime) sits
between `ref_boundary` and `start_ts`. A buyer must not be able to watch a crash in that gap and then buy cover
for it. Three defences, all deterministic:

| Defence | Rule | Effect |
|---|---|---|
| Price at quote (TermsDoc `price_at_quote`, when the pricer pins it) | price threshold = `20% × min(1, price_at_quote / P_ref)` | the trigger is measured against the price the buyer actually bought at (note 526; evidence `terms.price_at_quote`, `terms.price_ratio_eff_ppm`) |
| Pre-start trades | LW price at purchase = per priced pool the median of the last 3 non-anomalous trades in `(ref_boundary, start_ts]` (a pool with none keeps its reference close). If it is `≤ 50%` of `P_ref`: a price episode whose crash run (`cs`) reaches back to the first evaluated close is **VOID** (`pre_start_crash`); every later price episode must reach `20%` of that pre-start price or it is VOID too (`not_below_pre_start`) | note 525 |
| Pre-start reserves | weighted main-pool drain at the last sample in `[start − 600, start]` `≥ 50%` → a liquidity episode that never went back below 50% drain after `start_ts` is **VOID** (`pre_start_drain`) | note 527 |

A VOID episode runs no checks and decides nothing: with no other episode the verdict is NO_EVENT after the window.
VOID episodes carry `void_reason` and `pre_start_ppm` in the evidence (only they do, so every other evidence
document is byte-identical to the one before this rule). Reproduction of the exploit this closes:
`tests/test_resolver_engine.py::test_crash_before_purchase_is_not_paid` (30 sells at 5% of `P_ref` between
`T0+60 s` and `T0+500 s`, purchase at `T0+600 s`: NO_EVENT, not PAYOUT). The pricer's own gate (refuse when the live
price is already far below `P_ref`, and pin `ref = min(P_ref, live)`) is the first line; this is defence in depth.

## 4. Manipulation checks (REFUSE)

Shares are measured on **covered-token quantity**, not USD (USD collapses during the crash itself).

| Code | Check | Fires when |
|---|---|---|
| 201 `R_DOMINANT_SELLER` | one wallet's share of non-anomalous CW sells | `> 50%` (needs ≥ 3 sells) |
| 202 `R_SELF_DEALING` | CW sellers that are the buyer, or received ≥ 0.05 SOL or ≥ 10 USDC/USDT from the buyer or a creator (one hop, at or before the CW end) | their combined share `≥ 1%` of CW sells |
| 203 `R_CROSS_POOL_DIVERGENCE` | priced pools (≥ 2): crashed = own ratio `≤ 20%` at `b*`; healthy = own ratio `> 50%` at `b*` and `b*+1h` **and** ≥ 3 non-anomalous trades in `b* ± 1h` | crashed pool exists and healthy weight `≥ 20%` |
| 204 `R_SPIKE_AND_REVERT` | LWCC at the next 2 traded hours after `b*` | any `≥ 50%` of ref |
| 205 `R_ANOMALOUS_ONLY` | the LWCC rebuilt with crashed pools priced by their last **non-anomalous** trade | never `≤ 20%` over the CW, or `≥ 90%` of CW sell quantity is flagged anomalous |

The funding scan covers the top 5 sellers with ≥ 1% of CW quantity each, bounded to the 50 transactions before
each seller's last CW sell (deterministic anchor). A stale pool is never "healthy" (203 requires trading).
Price episodes run 202, 205, 204, 203, 201; liquidity episodes run 202. All checks are always evaluated and
published; when several fire, the reported code follows the precedence **202 > 205 > 204 > 203 > 201**.

**Decision on rule 201 (1.0.0): single-wallet dumps are NOT covered.** Rule 201 is the concept and build-spec rule
taken literally ("one wallet > 50% of the sell volume in the crash window"), measured per seller entity (wallets
linked by transfers among themselves count as one). It therefore also refuses a creator or a whale who dumps alone,
even when that wallet has no link to the buyer; note 501 marks the creator case. This removes a real class of rugs
from cover, and it is a deliberate, stated product choice for the hackathon build, not an oversight:

- what a buyer is covered for: a crash to `≤ 20%` that is spread over many sellers (a run on the token), or a
  liquidity pull, with no link to the buyer;
- what is refused: any crash in which one seller entity made more than half of the selling.

Consequences that other parts must state the same way: the hazard model and calibration (`docs/PROOF.md`) count
every `≥ 80%` crash as an event, including the ones 201 would refuse, so the modeled event rate is an upper bound on
the payable rate (premiums are conservative for the buyer pool and generous for the vault); the book page and
PROOF.md should say that single-wallet dumps are not covered. A staged variant (201 fires only when the dominant
seller is linked to the buyer, or round-tripped: net buyer in the 24 h before the CW; an unlinked creator dump pays
with note 501) is the planned 1.1.0 rule (IMPLEMENTATION_PLAN 05.9.10).

## 5. Decision and DELAY

1. A failed OHLCV / trades / reserve source → DELAY **404**; OHLCV for `< 90%` of the pool weight → DELAY **403**.
2. Trigger episode found but its 2 h hold (+15 min finality) has not elapsed → DELAY **402**
   (`next_attempt_at` = hold end). Incomplete trade pages for the CW → **403**; failed funding scan → **404**.
3. PAYOUT as soon as any episode passes all its checks (no need to wait for the window end).
4. All episodes refused: REFUSE after the window end + 15 min; before that DELAY **402** with
   `provisional = (REFUSE, code)`.
5. No trigger: DELAY **401** until window end + 15 min; missing / gapped (> 600 s) main-pool reserve samples on a
   live policy → DELAY **410**; otherwise NO_EVENT.

Settler retry policy (CONTRACTS §3.2): DELAY is never posted onchain; retry every 30 min, at most 6 attempts.
`bundle.attempt ≥ 6` is the **final attempt**: 403 / 404 / 410 convert to a decision on the available data
(missing pools dropped, weights renormalized, liquidity trigger "not established" → notes 509, 503, 523, 524).
The one exception: with no priced pool at all there is nothing to decide from, so the verdict stays DELAY 403 and
the program's `expire()` refunds the premium after the grace period.

## 6. PublicEvidence (`lifeline.evidence/1`)

Canonical JSON, ints and fixed-precision strings only (prices: 12 significant digits). Sections: `terms` (mint,
buyer, window, reference, pool set, terms_commit), `reference` (committed vs recomputed, drift ppm), `series`
(boundaries from the reference hour to the horizon, LWCC, ratio ppm, traded flags, per-pool clean closes and ratios,
removed prints), `liquidity` (main pools, baselines, status, max gap, 5-min drain series), `trigger.episodes`,
`checks` (each with `fired`, `applicable`, `established`, ppm metrics, wallets, tx signatures, facts such as the
top sellers and funding links), `completeness` (OHLCV weight, trade windows and pages, funding scans, failed
sources, attempt, final flag), `decision` (verdict, code, notes with text, provisional, next attempt) and the
CoinGecko attribution. It holds Lifeline-computed figures for the policy's own window and chain-native
identifiers; it never holds raw CoinGecko rows, and no CoinGecko number or hash goes onchain.

## 7. Verify and replay

```
uv run lifeline verify <policy_pda_or_id> [--api http://localhost:8787] [--json] [--no-chain] [--fresh]
uv run lifeline replay <mint> --at 2026-11-18T02:00Z [--pool ADDR:base] [--creator W] [--no-funding] [--json]
uv run lifeline resolve-bundle bundle.json
```

`verify` reads the Policy account on devnet (status, verdict code, rule version, evidence_commit, decided_at,
terms_commit; onchain wins) and the backend record (`/v1/policies/<id>`, `/terms`, `/evidence`,
`/reserve-samples`), re-hashes the revealed TermsDoc against `terms_commit`, checks the published evidence against
`evidence_commit`, re-collects the bundle with **your own** `COINGECKO_API_KEY` and `SOLANA_MAINNET_RPC` as of
`decided_at`, re-runs `resolve()` and prints the verdict, the checks and a field-by-field evidence diff.
Exit code 0 = everything matches, 1 = mismatch, 2 = error (policy or terms not found), 3 = not settled yet
(onchain status Active, or API status active without a chain read: the TermsDoc is revealed only with the
verdict, so `verify` prints `not settled yet: ...` and stops).

**Anchoring.** A verify is only independent if the published values come from the chain. The `onchain_account`
check is therefore decisive: a Policy account that does not exist on the cluster (`LIFELINE_CLUSTER`, devnet or
localnet), a failed RPC read, or an id with no known Policy PDA is `[MISMATCH] onchain_account` and exit 1, even if
the API data agrees with itself. `--no-chain` is the only way to accept API-only data; the result then says
`MATCH (UNANCHORED: ...)` and the JSON has `"anchored": false`.

**Independent data.** `verify` keeps its own CoinGecko response cache, `data/cache-verify` (override with
`LIFELINE_VERIFY_CG_CACHE`), and never reads `data/cache`, which the backend settler writes. So a verify on the same
machine as the settler re-fetches the market data the first time; `--fresh` ignores the verifier's cache too.

`replay` builds a labelled REPLAY policy at a past time (flag bit0). Historical reserves do not exist, so pool
weights are the 24h USD volume shares before the reference hour (note 521) and the liquidity trigger is not
established (note 503); the buyer is a placeholder; everything else runs exactly as for a live policy.

## 8. Episodes gallery

Real historical crashes from the probe cohort, replayed with `lifeline replay` (labelled **REPLAY**: historical
windows, not live policies). In each one, **naive last-price settlement would have paid**: the pool's own hourly
close fell far below 20% of its reference. All wallets and signatures are mainnet and can be checked on any
explorer. Every case is a golden test (`tests/test_resolver_golden.py`, expected verdict, code and
`evidence_commit` in `tests/golden/resolver_episodes.json`; it runs from the local response cache and skips
without it).

How they were found: the 58 distinct ≥ 80% / 24h crash events of the probe cohort (`probe/drawdown.py`, clean
closes) were replayed; 50 are long-tail tokens. Result without funding scans: **46 PAYOUT, 4 REFUSE 201**, no
203 / 204 / 205 (most of these tokens trade in one pool). The 4 refusals were re-run with the one-hop funding scans
(Solana mainnet RPC): the verdicts held, and two dominant sellers turned out to be wallet clusters.

These are concentration facts, not proof of intent. Rule 201 in 1.0.0 is the concept rule taken literally, so a
creator dumping alone is refused too (section 4).

### 1. SOLV — three linked wallets made 78% of the crash selling (REFUSE 201)

- Token `5wQn3vMRohsB5ep6jRnu6MoHFGEsmy9oXP8WRJz4pump`, pool `7JsAV59CnHWZiaRaHzUbHe9s3q4S6xXLKz5XQWxWFaqg`
  (PumpSwap, SOLV/SOL). Replay window 2026-11-18 02:00 → 2026-11-19 02:00 UTC, reference 0.000245272698923 USD.
- Trigger: the 02:00 close on 2026-11-19 was **2.64%** of the reference. Naive settlement pays.
- Crash window 2026-11-18 23:00 → 2026-11-19 02:00: 300 non-anomalous sells by 250 wallets.
- `78zAsTbEW2qc7vKkP2VSEGhbNokpbLBvHKM5nVxvoAy9` sold 455,948,698 SOLV in **one** transaction at 01:35:32 UTC
  (`5TewTvd22E4nYHSLqXS6WrDuWTVVdb3N2gK2YEcBprCmMEjkJHana6C2wACbvdgt1KG99AfGn8d1pqJrqQk7D6oD`, ≈ $10.9k): 64.2% of the
  window's sell quantity.
- The funding scan links it to the second-largest seller `CaqgoXXYU81RhufY2MSZTuaCYS1YZ1mDaD5tASZZjFBB` (12.8%, 4
  sells): Caqgo sent SOLV to 78zAs in 40 transfers from 2026-11-12 (first:
  `Ue8cxHrRcZC5Wp5mkVPrvoTc7D7cvS5QHHuxopzGCKdsfaC8muYntRiNPCv1EMjSkTbRRX2Ng8NuS8b4PEq3gcu`), and to a third seller
  `XcGhHJBmdCC7VmLENZJ1ukrE2v7JzRwhcJmCdGqnsUz` (1.4%) on 2026-11-17
  (`3VcafZWDYkJ1v4EBT1JkVWTmvGV8WCnLcJFTUUt7szvT6PJ2ub56YnvfJsHDDJh7PkdRA2T29rTA1CsdsW4ZaYwe`).
- Seller entity {78zAs, Caqgo, XcGh}: **78.4%** > 50% → **REFUSE 201**. A per-wallet rule sees 64%; splitting the
  dump across wallets would not have hidden it.
- `uv run lifeline replay 5wQn3vMRohsB5ep6jRnu6MoHFGEsmy9oXP8WRJz4pump --at 2026-11-18T02:00Z`

### 2. OIF — 64% of the selling in 52 seconds, topped up mid-dump (REFUSE 201)

- Token `7V4U1jf2y4NScGs61tFLuGgNFq4uqtbTFKUL7EFNhxpr`, pool `5nHC4FpH6qopR1HVoqTpPwMD6uNjV5XN9y8wtkVYU3Br`
  (Meteora DAMM v2, OIF/USDC). Window 2026-11-16 17:00 → 2026-11-17 17:00 UTC, reference 0.0014665323574 USD.
- Trigger: the 17:00 close on 2026-11-17 was **0.10%** of the reference.
- `35BZsQiXmmATLspQuVd89Bg52zZYhxwyuQBTTYuWbAyq` made 10 sells between 16:46:48 and 16:47:40 UTC (≈ $9.3k), 63.9% of
  the crash-window sell quantity (61 sells, 48 wallets); first sells
  `mtCFVy7sdA7odYpJxVr2zEfoMtW2KyCDRjiEMoMxqyAJxJQKsRPhxCKJhd5fSGRzktW1bfFQxAXqi1qHPiR3v8M`,
  `3PSZ6ComNVF7waHBHcJb76PsaBVX62vrHafUdAdwhDqu2rnFpJbftLWmVeyZi96GagSBPz9TxhpaejDGbpf8ZvWM`.
- At 16:47:05, in the middle of the dump, `HSoBzLuZRb2cSueh6q5ULChvodwRZwm97v7ivGungnyF` (also a seller in the window)
  sent it OIF (`VPchvArBDnCqmYmv59NHdaxnZBNt8n41nGfts88xUuJ7YuhmBjLWMsoi7k5oLXcjqcY9VUM4dSgqHLrcPX5aUvP`): the two
  form one seller entity → **REFUSE 201**.

### 3. U0DF — one wallet, 87% of the selling (REFUSE 201)

- Token `CCkWusdPcjMVi3qjMeV5e9q3GPHpMsZHq7ErV9egXDzf`, pool `5itL9WTRVeo6XDEcBKUyPN6BnHkhWjeG1kSz1G9zrVgR`
  (Meteora DAMM v2, U0DF/USDC). Window 2026-11-27 05:00 → 2026-11-28 05:00 UTC, reference 0.0284728371059 USD.
- Trigger: the 05:00 close on 2026-11-28 was **0.004%** of the reference.
- `3eWmAxQcepHqqg2tA2PRRDZg7KiL1Q2uNoDRxmB9zRTo` made 9 sells between 02:06:40 and 04:30:32 UTC (≈ $9.4k), **87.0%** of
  the window's sell quantity (22 sells, 10 wallets); first sell
  `u9P1UiYaSesXxzfdkpFgEso67YjZGSjerwVxgtive9BsNXeGDaUyQRHnmjTuZfcEyxHifVeNBcrEvZjnsSrYPLX`. The funding scan found
  no link between this wallet and the other top sellers. Creator and buyer links were not checked: a replay carries no
  creator address and only a placeholder buyer (section 10 describes the deployer's transfer to this wallet, which
  the 1.0.0 rules do not use). → **REFUSE 201**.

### 4. PCB — one wallet with 69 sells and 60 buys (REFUSE 201)

- Token `PpYYE5KdVWc2r5W7RsvVA3Lcs4PLBkASxGVZGbmNX6r`, pool `3NojBkGcbYxYY7YZexxSPPcd3cYTNamQ4pjKsTVQk8sZ`
  (Meteora DAMM v2, PCB/USDC). Window 2026-12-07 03:00 → 2026-12-08 03:00 UTC, reference 0.00262697545084 USD.
- Trigger: the 03:00 close on 2026-12-08 was **0.005%** of the reference.
- `6GTc3FsmAoxu3h6fRreLcN9XgLtYJBgBcMjVYeDxj3SR` made 69 sells (and 60 small buys in the same span) between 00:01:04 and 02:29:57
  UTC (≈ $9.4k sold), **52.2%** of the window's sell quantity; the second wallet
  `AURApJrq6XXhKgHKxRt69o9r6KuqsoPxVWBSmAzHExtj` made 41.5% in 6 sells. Two wallets did 94% of the selling. First
  sells `3x43aEFyVGxPE1FsKvJwSgPdEmTPRPE2yftEB7GEqHFxwWfUhVTLXNpftpYP1Yk6pyfQeEZ3SLUrERonf1GkvW3d`,
  `4gmq7ryiPet8zFGw9QW8hoMX1gzRDomCVtTQmhwiG393kBjnzyKw5KMfqC9U8qsRJjojoQmMrtxJpsZnqgzzHWsk`. → **REFUSE 201**.

### 5. D42T — a $1.40 last print in a minor pool (NO_EVENT, the weighted close holds)

- Token `D42TjMjz5H7toPu5md5KBXreZkCSdZMEfLQwmBhJXvb1`, three pools. Window 2026-11-08 02:00 → 2026-11-09 02:00 UTC.
- In pool `EQEu6NyEq8nECAiem1YkTu3uDBiGTEA2tYBLBmr9YJ7Y` (34% of the replay weight), the last trade of the window was
  a sell of 612,149 tokens for **$1.40** by `BkbtvEGSyCqChwzwA9KJFWdLd4RwW9Ps78WUgpQ1Qrun` at 2026-11-09 01:45:24 UTC
  (`4Jq2Jz8Pg75oUXyQVchiBGa6hAhHqMbW3CzFr7szW7eiE3AKPEbNcg3GyBQnnxSSUi8gQv8u4osTyTeSp5RMBMXX`). That pool's close fell
  to **1.7%** of its reference and nothing traded there in the following 4 hours, so last-price settlement on that pool pays.
- The main pool `CxyUG8PvWbbKW41MLAq7J87ft3dryDJZV2A5pgwb31an` (62%) never went below 95% of its reference. The
  liquidity-weighted clean close bottomed at **73.3%** → **NO_EVENT**. No check had to fire: one pool's print moves
  the weighted mean by at most that pool's weight.


## 9. Known limits (1.0.0)

- Weights are fixed at purchase (TermsDoc), not time-varying; a drained pool keeps its weight in the LWCC (the
  liquidity trigger covers the drain itself).
- No minute / 15-second data yet: spike-and-revert works on hourly closes (2 traded hours of lookahead).
- The funding scan is one hop and bounded to 50 transactions per seller; links older than that window are missed.
  LP removals by the buyer are not detected (no LP-event source yet), only sells.
- Replays have no creator address unless `--creator` is passed, so creator-funded links are only checked when known.
- CoinGecko's `is_anomalous` algorithm is unpublished; a change in flags between settlement and `verify` shows up as
  an evidence diff.

## 10. Funding-link scan v2 for 202 (P1)

Rule 202 (`R_SELF_DEALING`: a crash-window seller is the buyer, or is funded by the buyer or a creator, one hop)
needs the funding facts. The 1.0.0 scan (section 4) reads only the 50 transactions before each seller's last sell,
so a wallet funded once at creation and then used for a week is invisible to it. Scan v2 also reads the seller's
first transactions.

**Versioning.** v2 is opt-in per policy: the TermsDoc carries `"funding_scan": 2` (it is inside `terms_commit`, so
it is pinned at purchase). Without the key the scan and the 202 check are v1, byte for byte. Every policy settled
so far, including the devnet REPLAY policies, has no key and re-verifies unchanged (`lifeline verify` MATCH on
`DAYsrjWi…`, `DwEWN6Bo…`, `59sUX84b…` after this change; the golden episodes keep their `evidence_commit`).
The rule-set string stays `1.0.0`; the evidence names the scan version (`checks[202].metrics.scan_version = 2`,
`checks[202].facts.scan_version`, `completeness.scans[].scan_version`). Code: `lifeline/rpc/funding.py`
(`scan_funding_v2`), `lifeline/resolver/checks.py` (`funding_version`, `self_dealing_v2`),
`lifeline/resolver/collect.py` (`add_funding`), tests `tests/test_funding_links.py`.

**Scan (per seller; same targets as v1: the top 5 crash-window sellers with ≥ 1% of the sell quantity each).**

| Slice | Request | Bound |
|---|---|---|
| recent | `getSignaturesForAddress(seller, before=<its last CW sell>, limit=50)` + `getTransaction` each | 50 txs (as v1) |
| first | page back with `getSignaturesForAddress(before=…, limit=1000)` to the wallet's oldest signature, then `getTransaction` for the 10 oldest | 5 pages = 5,000 signatures; beyond that `origin_reached: false` (a stated bound, not an error) and no first-slice tx is read |

From both slices it keeps SOL transfers (`transfer`, `transferWithSeed`, `createAccount`) and SPL transfers
(`transfer`, `transferChecked`, inner instructions included) **into** the seller, and transfers **from** the seller
**to the policy buyer**. The sender must have **signed** the transaction: a program paying wallets out of its own
PDA is not a funding (see the real case below). One hop. Every page is anchored on a signature, so the same anchor
gives the same pages; responses are cached under `data/cache/rpc` (gitignored).

**Links** (at or before the CW end; material = SOL / wSOL ≥ 0.05, USDC / USDT ≥ 10, or any amount of the covered
token): `buyer` (the seller is the buyer), `buyer_funded`, `creator_funded`, `funded_buyer` (the seller sent funds
to the buyer). 202 fires when the linked sellers made ≥ 1% of the CW sell quantity (unchanged). Each link carries
`src`, `dst`, `asset`, `amount_raw`, `block_ts`, `slot`, `tx_sig`; `facts.funding[]` lists every scanned seller with
`complete`, `txs_scanned`, `origin_reached`, `first_sig` and `first_funder` (`funder`, `asset`, `amount_raw`,
`block_ts`, `slot`, `tx_sig` of its earliest SOL inflow; only when the origin was reached). All chain-native
identifiers; no CoinGecko data. v2 edges between crash-window sellers also join seller entities in 201, as v1
edges do.

**Errors are never guesses.** A failed RPC call, or a signature that `getSignaturesForAddress` lists but
`getTransaction` does not serve (a node with pruned history: a public non-archive endpoint returned `null` for
2026-08 transactions in our test), marks the scan incomplete: DELAY **404** before the final attempt; on the final
attempt note 523 and the check is "not established" for that wallet. A v2 policy judged on v1 scan records (for
example a stale bundle) also counts as unscanned → 404.

**Limits.** One hop (a creator → A → B chain is not linked). SPL transfers into an existing token account that do
not reference the owner wallet are not in the owner's signature list, so neither v1 nor v2 sees them. The buyer's
own history is not scanned: a seller → buyer transfer is found only inside the seller's two slices. Creators come
from the TermsDoc; replays have none unless given. Wallets with more than ~5,050 signatures before the anchor
(bots, active traders) get the recent slice only. Bundle JSON round trip (`resolve-bundle`) keeps the v2 scan
fields only once `WalletScan.from_dict` dispatches to `funding.scan_from_dict`; until then a reloaded v2 bundle
gives DELAY 404, not a different verdict.

### 10.1 Real REPLAY run (2026-12-15, public RPC `api.mainnet-beta.solana.com`, 1 request/s)

Inputs: the replay batch file behind section 8, all labelled **REPLAY**. Section 8 reports 46 PAYOUT of 50 long-tail
events; the batch file available today holds 54 long-tail replays (without funding scans 50 PAYOUT, 4 REFUSE 201),
and all 54 were scanned. The replay buyer is a placeholder, so only creator
links can fire. Creators were derived from the chain for this run (not by the resolver): the fee payer of the
mint's oldest transaction (13 mints, paging back ≤ 25,000 signatures) or the pump.fun bonding-curve account's
`creator` field (23 mints); 13 mints (15 episodes) stayed unknown. The public endpoint throttles `getTransaction`
hard (HTTP 429 with `retry-after: 10` even at 1 request/s), so a full v2 scan of every seller (≈ 15,000
transactions) did not fit the day. Two passes instead:

1. **Every episode, exact creator test.** A creator → seller transfer has both addresses in the transaction, so it
   is in both signature lists. For each of the 260 scanned sellers the v2 slices were listed (origin reached for
   141), intersected with the creator's signature history before the CW end (full history for 33 episodes,
   bounded at 10,000 signatures for 6), and only the shared transactions were read.
2. **Full product scan v2** (`collect.add_funding` with `"funding_scan": 2` and the creators pinned) on every
   episode where pass 1 found a link, plus the other two REFUSE cases.

Result (pass 2 confirms pass 1):

| Episode (REPLAY) | Before (v1, no creator) | v2 with creator | Link (signed by the creator, before the CW end) |
|---|---|---|---|
| U0DF `CCkWusdP…` window 2026-11-27 05:00 | REFUSE 201 | **REFUSE 202** | deployer `6pAc2ymJnjy7WAGVduH7jK8XzVXRdm3cPBD4cW9eqyzA` created the mint at 2026-11-16 23:26:02; 7 s later, in [`4kYhec2h…`](https://solscan.io/tx/4kYhec2hkpW9UWAGHXRjU2bbacEszdPTqRqRZQYBgmQhPNtTc578ac6eUahtQ7NRGcr4MxkwZHphoLzbSg9vqqdM), it sent 12,369,534 U0DF + 0.1 SOL to the later dominant seller `3eWmAxQcepHqqg2tA2PRRDZg7KiL1Q2uNoDRxmB9zRTo` (87.0% of the CW selling) and the same token amount to 7 other wallets; 514 USDC + 1.27 SOL followed 8 s later (`5ehRuMq2…`) and 9,995,583 U0DF on 2026-11-28 04:26 (`5XehJct4…`) |
| SOLV `5wQn3vMR…` window 2026-11-18 02:00 | REFUSE 201 | **REFUSE 202** | pump.fun creator `ESQrWxTo3PkKC92KQ9K4iGqRX3xjo8bZbdTVXBBJS6aq` sent **0.05 SOL** (exactly the threshold) to `78zAsTbEW2qc7vKkP2VSEGhbNokpbLBvHKM5nVxvoAy9` (64.2%) on 2026-11-05 14:42:47, its first funding (`2FArXr8g…`); outside v1's 50-tx window |
| VLX `CMZyDomG…` window 2026-12-09 11:00 | PAYOUT | **REFUSE 202** | deployer `8dxwnzbcciUapiZJHfmWuqqteAYHQy4XaSvBaSNqtrNg` is itself the top seller (27.7%) and sent 3.9 SOL to `7Jp6Cm2B…` (9.3%) and 0.8 / 5.0 / 3.7 SOL to `9c3jHr7B…` (14.4%) between 2026-07-31 and 2026-11-27 (`5VmpecaH…`, `2apv3qQk…`, `48JpRPRd…`, `fK6wWt7j…`): linked share 23.7% |
| DARK `3LgNCFW7…` window 2026-07-16 09:00 | PAYOUT | **REFUSE 202** | deployer `5tcCCzBTZdGduArU1oQwdnbn1oEv4f8PiGZNT7QGJze4` sent 40,000,000 / 30,000,000 / 550,000 DARK to three sellers a week before (`38naGwJi…`, `2pZG5ZfW…`, `624b3bCJ…`) who made 48.5% of the CW selling (covered-token links are new in v2) |
| phubber `CBcjQNdt…` window 2026-11-19 07:00 | PAYOUT | PAYOUT | rejected candidate: the pump.fun program paid hundreds of wallets (two sellers among them) out of the token's `creator` account in transactions signed by a third party (`2Kgt62j9…`); that is a protocol payout, not a funding. This case is why v2 requires the sender's signature |

So with the creator known, **2 of the 50 PAYOUT replays would flip to REFUSE 202** (VLX, DARK) and 2 of the 4
REFUSE 201 become REFUSE 202 (U0DF, SOLV; PCB and OIF stay 201). The other 48 PAYOUTs have no signed creator →
seller transfer in the scanned slices; for 15 of them (13 mints) the creator is unknown, so that question stays open
for them, and wallets whose origin lies beyond 5,000 signatures were checked on the recent slice only. These are
funding facts, not proof of intent. Under v1, which every settled policy uses, none of the verdicts changes.
