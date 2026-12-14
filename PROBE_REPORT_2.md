# PROBE_REPORT_2 — 24h drawdown rates for active Solana pools aged ≥ 7 days

Follow-up to PROBE_REPORT.md. Data as of 2026-12-13 04:16 UTC. Start points t from 2026-06-23 13:00 UTC to 2026-12-12 04:00 UTC.

## Answer

- Primary sample (outcome-independent cohort): **191 pools, 77,659 hourly start points, 24 distinct ≥ 80% events in 22 pools**. The data is thin: most age × volume cells rest on fewer than 10 events.
- P(drop ≥ 50% within 24h) = **1.76% [1.19%–2.46%]**; P(drop ≥ 80% within 24h) = **0.52% [0.28%–0.80%]** → fair premium **$0.52 per $100 of 24h cover** (all ages and volumes, last 30 days: $0.65).
- Clean-close variant (isolated one-candle bad prints that revert on the next trade are removed): 0.46% → $0.46 per $100. Long-tail tokens only (stablecoins, bridged majors and tokenized stocks removed): 0.64% → $0.64 per $100.
- Premium by age (all volumes): 7-14d $1.26, 14-30d $0.72 ⚠, 30-90d $0.11 ⚠, 90d+ $0.45 ⚠. Young pools (7–30 days) carry most of the risk.
- Stability: P(drop ≥ 80%) in the last 30 days 0.65% vs 0.45% before (disjoint periods): ratio 1.45 [0.47–4.02]; no significant change, but the CI is wide, so the data cannot rule out a 2x shift. Age-standardised ratio 2.28 [0.67–6.21]. Monthly P(drop ≥ 80%) ranges 0.00%–1.41% (months with ≥ 1,000 start points).
- Of the start points followed by a ≥ 80% drop, 78% still had an hourly close ≥ 80% below the start price at t+24h.
- ⚠ marks an estimate with fewer than 20 pools or fewer than 10 distinct ≥ 80% events: do not price from it. † marks a cell with 0 hits; its upper bound is a rule-of-three bound (3 events of up to 24 start points each), not a bootstrap.

## Fair premium per $100 cover

Fair premium = P(drop ≥ 80%) × $100: the expected payout of a cover bought at a random qualifying hour t that pays $100 if the hourly close falls ≥ 80% below the close at t within the next 24h. No loading, no expenses, no adverse selection. Each cell: **all history / last 30 days**; each half is flagged on its own. Primary sample (cohort).

| Age at t \ Volume at t | $1k-10k | $10k-100k | $100k+ | All volumes |
|---|---|---|---|---|
| 7-14d | $1.00 ⚠ / $2.31 ⚠ | $2.09 ⚠ / $5.26 ⚠ | $0.43 ⚠ / $0.00 ⚠ | $1.26 / $3.10 ⚠ |
| 14-30d | $0.20 ⚠ / $0.00 ⚠ | $1.68 ⚠ / $2.59 ⚠ | $0.53 ⚠ / $0.00 ⚠ | $0.72 ⚠ / $0.70 ⚠ |
| 30-90d | $0.14 ⚠ / $0.27 ⚠ | $0.06 ⚠ / $0.18 ⚠ | $0.11 ⚠ / $0.27 ⚠ | $0.11 ⚠ / $0.25 ⚠ |
| 90d+ | $0.48 ⚠ / $0.00 ⚠ | $0.86 ⚠ / $0.00 ⚠ | $0.00 ⚠ / $0.00 ⚠ | $0.45 ⚠ / $0.00 ⚠ |
| All ages | $0.34 / $0.49 ⚠ | $1.01 / $1.40 ⚠ | $0.24 ⚠ / $0.22 ⚠ | $0.52 / $0.65 ⚠ |

## Rates by bucket (primary sample: cohort)

95% CIs are pool-cluster bootstrap intervals (resampling pools, not start points): the start points before a crash all overlap the same event, so they are not independent. With only a few pools hit, the bootstrap interval is too narrow; trust the event count more. "≥80% events" counts distinct crashes: hits in the same pool less than 24h apart are one event, counted on the pool's full series before bucketing (an event whose start points span two buckets counts in both).

### All history

| Age at t | Volume at t | Start points | Pools | P(drop ≥ 50%) [95% CI] | P(drop ≥ 80%) [95% CI] | ≥80% events | Pools with a ≥80% event | Reliability |
|---|---|---:|---:|---|---|---:|---:|---|
| 7-14d | $1k-10k | 7,012 | 116 | 2.20% [0.97%–3.71%] | 1.00% [0.03%–2.16%] | 4 | 4 | <10 events |
| 7-14d | $10k-100k | 4,790 | 69 | 5.24% [2.81%–8.04%] | 2.09% [0.64%–3.98%] | 6 | 6 | <10 events |
| 7-14d | $100k+ | 2,544 | 29 | 7.08% [2.48%–12.36%] | 0.43% [0.04%–1.21%] | 4 | 4 | <10 events |
| 14-30d | $1k-10k | 10,415 | 87 | 1.08% [0.31%–2.26%] | 0.20% [0.00%–0.52%] | 3 | 3 | <10 events |
| 14-30d | $10k-100k | 6,552 | 54 | 4.40% [1.65%–8.37%] | 1.68% [0.25%–3.74%] | 6 | 5 | <10 events |
| 14-30d | $100k+ | 4,520 | 23 | 1.79% [0.27%–4.23%] | 0.53% [0.00%–1.81%] | 1 | 1 | <10 events |
| 30-90d | $1k-10k | 17,434 | 89 | 1.15% [0.52%–1.90%] | 0.14% [0.00%–0.45%] | 2 | 2 | <10 events |
| 30-90d | $10k-100k | 9,688 | 44 | 0.38% [0.08%–0.90%] | 0.06% [0.00%–0.24%] | 1 | 1 | <10 events |
| 30-90d | $100k+ | 9,428 | 15 | 0.22% [0.00%–0.81%] | 0.11% [0.00%–0.39%] | 1 | 1 | <20 pools, <10 events |
| 90d+ | $1k-10k | 833 | 8 | 0.96% [0.00%–3.65%] | 0.48% [0.00%–1.83%] | 1 | 1 | <20 pools, <10 events |
| 90d+ | $10k-100k | 2,332 | 5 | 1.33% [0.00%–14.62%] | 0.86% [0.00%–9.43%] | 1 | 1 | <20 pools, <10 events |
| 90d+ | $100k+ | 2,111 | 4 | 0.00% [0.00%–3.41%]† | 0.00% [0.00%–3.41%]† | 0 | 0 | <20 pools, <10 events |
| **7-14d** | all | 14,346 | 145 | 4.08% [2.67%–5.59%] | 1.26% [0.54%–2.10%] | 13 | 13 | ok |
| **14-30d** | all | 21,487 | 107 | 2.24% [1.14%–3.50%] | 0.72% [0.20%–1.37%] | 7 | 6 | <10 events |
| **30-90d** | all | 36,550 | 99 | 0.71% [0.34%–1.17%] | 0.11% [0.01%–0.27%] | 4 | 4 | <10 events |
| **90d+** | all | 5,276 | 10 | 0.74% [0.00%–6.23%] | 0.45% [0.00%–3.83%] | 1 | 1 | <20 pools, <10 events |
| all | **$1k-10k** | 35,694 | 179 | 1.33% [0.82%–1.90%] | 0.34% [0.12%–0.62%] | 10 | 10 | ok |
| all | **$10k-100k** | 23,362 | 103 | 2.60% [1.45%–4.26%] | 1.01% [0.43%–1.85%] | 13 | 12 | ok |
| all | **$100k+** | 18,603 | 38 | 1.52% [0.63%–3.26%] | 0.24% [0.03%–0.71%] | 6 | 6 | <10 events |
| **all** | **all** | 77,659 | 191 | 1.76% [1.19%–2.46%] | 0.52% [0.28%–0.80%] | 24 | 22 | ok |

### Last 30 days only (t ≥ now − 30d)

| Age at t | Volume at t | Start points | Pools | P(drop ≥ 50%) [95% CI] | P(drop ≥ 80%) [95% CI] | ≥80% events | Pools with a ≥80% event | Reliability |
|---|---|---:|---:|---|---|---:|---:|---|
| 7-14d | $1k-10k | 2,074 | 37 | 3.86% [0.60%–7.59%] | 2.31% [0.00%–5.23%] | 2 | 2 | <10 events |
| 7-14d | $10k-100k | 912 | 15 | 10.31% [5.07%–14.44%] | 5.26% [0.00%–9.81%] | 3 | 3 | <20 pools, <10 events |
| 7-14d | $100k+ | 110 | 2 | 13.64% [0.00%–16.13%] | 0.00% [0.00%–65.45%]† | 0 | 0 | <20 pools, <10 events |
| 14-30d | $1k-10k | 2,878 | 29 | 0.97% [0.00%–2.76%] | 0.00% [0.00%–2.50%]† | 0 | 0 | <10 events |
| 14-30d | $10k-100k | 1,080 | 14 | 9.81% [2.61%–19.98%] | 2.59% [0.00%–8.49%] | 1 | 1 | <20 pools, <10 events |
| 14-30d | $100k+ | 48 | 2 | 0.00% [0.00%–100.00%]† | 0.00% [0.00%–100.00%]† | 0 | 0 | <20 pools, <10 events |
| 30-90d | $1k-10k | 9,289 | 67 | 1.29% [0.51%–2.39%] | 0.27% [0.00%–0.81%] | 2 | 2 | <10 events |
| 30-90d | $10k-100k | 3,268 | 29 | 0.67% [0.00%–2.07%] | 0.18% [0.00%–0.77%] | 1 | 1 | <10 events |
| 30-90d | $100k+ | 3,733 | 10 | 0.56% [0.00%–1.88%] | 0.27% [0.00%–0.90%] | 1 | 1 | <20 pools, <10 events |
| 90d+ | $1k-10k | 580 | 6 | 0.00% [0.00%–12.41%]† | 0.00% [0.00%–12.41%]† | 0 | 0 | <20 pools, <10 events |
| 90d+ | $10k-100k | 610 | 3 | 0.00% [0.00%–11.80%]† | 0.00% [0.00%–11.80%]† | 0 | 0 | <20 pools, <10 events |
| 90d+ | $100k+ | 694 | 1 | 0.00% [0.00%–10.37%]† | 0.00% [0.00%–10.37%]† | 0 | 0 | <20 pools, <10 events |
| **7-14d** | all | 3,096 | 41 | 6.10% [2.99%–9.08%] | 3.10% [0.87%–5.53%] | 5 | 5 | <10 events |
| **14-30d** | all | 4,006 | 32 | 3.34% [0.96%–6.67%] | 0.70% [0.00%–2.40%] | 1 | 1 | <10 events |
| **30-90d** | all | 16,290 | 73 | 1.00% [0.43%–1.79%] | 0.25% [0.04%–0.61%] | 4 | 4 | <10 events |
| **90d+** | all | 1,884 | 7 | 0.00% [0.00%–3.82%]† | 0.00% [0.00%–3.82%]† | 0 | 0 | <20 pools, <10 events |
| all | **$1k-10k** | 14,821 | 113 | 1.54% [0.81%–2.42%] | 0.49% [0.04%–1.08%] | 4 | 4 | <10 events |
| all | **$10k-100k** | 5,870 | 54 | 3.78% [1.68%–7.07%] | 1.40% [0.11%–3.24%] | 4 | 4 | <10 events |
| all | **$100k+** | 4,585 | 13 | 0.79% [0.00%–2.47%] | 0.22% [0.00%–0.73%] | 1 | 1 | <20 pools, <10 events |
| **all** | **all** | 25,276 | 122 | 1.92% [1.16%–2.88%] | 0.65% [0.24%–1.22%] | 9 | 9 | <10 events |

## Stability over time

### Last 30 days vs before (disjoint periods, cohort)

The ratio CI comes from a joint pool-cluster bootstrap. The age-standardised row reweights both periods to the all-history age mix, because recent months hold more young start points.

| Group | Before last 30d: P(≥80%) (start points) | Last 30d: P(≥80%) (start points) | Ratio last30 / before [95% CI] |
|---|---|---|---|
| overall | 0.45% (52,383) | 0.65% (25,276) | 1.45 [0.47–4.02] |
| 7-14d | 0.76% (11,250) | 3.10% (3,096) | 4.10 [0.87–15.90] |
| 14-30d | 0.73% (17,481) | 0.70% (4,006) | 0.96 [0.00–6.84] |
| 30-90d | 0.00% (20,260) | 0.25% (16,290) | n/a (0 hits in one period) |
| 90d+ | 0.71% (3,392) | 0.00% (1,884) | n/a (0 hits in one period) |
| age-standardised | 0.39% | 0.88% | 2.28 [0.67–6.21] |

### By calendar month of t (cohort)

| Month (UTC) | Start points | Pools | P(drop ≥ 50%) | P(drop ≥ 80%) [95% CI] | ≥80% events |
|---|---:|---:|---|---|---:|
| 2026-06 | 87 | 2 | 0.00% | 0.00% [0.00%–82.76%]† | 0 |
| 2026-07 | 2,416 | 6 | 3.89% | 1.41% [0.00%–3.79%] | 2 |
| 2026-08 | 5,043 | 14 | 0.71% | 0.00% [0.00%–1.43%]† | 0 |
| 2026-09 | 7,341 | 40 | 2.37% | 0.04% [0.00%–0.12%] | 2 |
| 2026-10 | 27,116 | 98 | 1.46% | 0.39% [0.12%–0.75%] | 8 |
| 2026-11 | 25,734 | 110 | 2.03% | 0.98% [0.43%–1.64%] | 11 |
| 2026-12 | 9,922 | 85 | 1.41% | 0.07% [0.00%–0.23%] | 2 |

Every pool in the sample was created 14–180 days before the data date, so early months hold only start points from the oldest pools, and the age mix shifts over the months.

## Sensitivity

### Clean close: isolated bad prints removed (cohort, all history)

A hourly close is treated as a bad print when it is below 50% of the previous traded close and the next traded close is back above 50% of it. It is replaced by the previous close (and carried through empty hours). This removes one-trade glitches, e.g. a dust trade at a stale price, that the literal close-based definition counts as crashes.

| Bucket | P(drop ≥ 80%) primary | P(drop ≥ 80%) clean close | Premium per $100: primary → clean close |
|---|---|---|---|
| age 7-14d | 1.26% | 1.26% | $1.26 → $1.26 |
| age 14-30d | 0.72% | 0.51% | $0.72 → $0.51 |
| age 30-90d | 0.11% | 0.11% | $0.11 → $0.11 |
| age 90d+ | 0.45% | 0.45% | $0.45 → $0.45 |
| volume $1k-10k | 0.34% | 0.31% | $0.34 → $0.31 |
| volume $10k-100k | 1.01% | 0.86% | $1.01 → $0.86 |
| volume $100k+ | 0.24% | 0.24% | $0.24 → $0.24 |
| 14-30d × $1k-10k | 0.20% | 0.11% | $0.20 → $0.11 |
| 14-30d × $10k-100k | 1.68% | 1.13% | $1.68 → $1.13 |
| **all** | 0.52% | 0.46% | $0.52 → $0.46 |

Clean close, last 30 days: P(drop ≥ 80%) 0.65% → $0.65 per $100.

### Long-tail tokens only (cohort, all history)

The population definition admits any active pool. The cohort's qualifying pools include 13 pools pricing a stablecoin or bridged major (13,795 start points: AVAX, ETH, ETH-USDT, LTC, TRON-USDT, USDC, USDT-ERC20, USDT-TRC20, XMR, ZEC, cNGN, hSOL, wNEAR) and 11 pools pricing a tokenized stock (9,407 start points: BABA, BLK, KOx, MU, NVDA, RLSB, SKHYx). Their P(drop ≥ 80%) is 0.22%, so they pull the rates down in every volume bucket. Classification is by symbol (heuristic).

| Bucket | P(drop ≥ 80%) primary | P(drop ≥ 80%) long-tail only | Premium per $100: primary → long-tail only |
|---|---|---|---|
| age 7-14d | 1.26% | 1.27% | $1.26 → $1.27 |
| age 14-30d | 0.72% | 0.79% | $0.72 → $0.79 |
| age 30-90d | 0.11% | 0.17% | $0.11 → $0.17 |
| age 90d+ | 0.45% | 1.13% | $0.45 → $1.13 |
| volume $1k-10k | 0.34% | 0.37% | $0.34 → $0.37 |
| volume $10k-100k | 1.01% | 1.30% | $1.01 → $1.30 |
| volume $100k+ | 0.24% | 0.32% | $0.24 → $0.32 |
| 7-14d × $1k-10k | 1.00% | 1.04% | $1.00 → $1.04 |
| 7-14d × $10k-100k | 2.09% | 1.87% | $2.09 → $1.87 |
| 7-14d × $100k+ | 0.43% | 0.68% | $0.43 → $0.68 |
| 14-30d × $1k-10k | 0.20% | 0.22% | $0.20 → $0.22 |
| 14-30d × $10k-100k | 1.68% | 2.03% | $1.68 → $2.03 |
| 14-30d × $100k+ | 0.53% | 0.00% | $0.53 → $0.00 |
| 30-90d × $1k-10k | 0.14% | 0.17% | $0.14 → $0.17 |
| 30-90d × $10k-100k | 0.06% | 0.11% | $0.06 → $0.11 |
| 30-90d × $100k+ | 0.11% | 0.33% | $0.11 → $0.33 |
| 90d+ × $1k-10k | 0.48% | 0.92% | $0.48 → $0.92 |
| 90d+ × $10k-100k | 0.86% | 1.48% | $0.86 → $1.48 |
| **all** | 0.52% | 0.64% | $0.52 → $0.64 |

### Hourly low instead of hourly close (cohort, all history)

Uses the lowest traded price within each hour (wicks included). A cover that triggers on any trade print would pay at roughly this rate.

| Bucket | P(drop ≥ 80%) primary | P(drop ≥ 80%) hourly low | Premium per $100: primary → hourly low |
|---|---|---|---|
| age 7-14d | 1.26% | 2.06% | $1.26 → $2.06 |
| age 14-30d | 0.72% | 1.18% | $0.72 → $1.18 |
| age 30-90d | 0.11% | 0.23% | $0.11 → $0.23 |
| age 90d+ | 0.45% | 0.45% | $0.45 → $0.45 |
| volume $1k-10k | 0.34% | 0.57% | $0.34 → $0.57 |
| volume $10k-100k | 1.01% | 1.68% | $1.01 → $1.68 |
| volume $100k+ | 0.24% | 0.32% | $0.24 → $0.32 |
| 7-14d × $1k-10k | 1.00% | 1.27% | $1.00 → $1.27 |
| 7-14d × $10k-100k | 2.09% | 3.82% | $2.09 → $3.82 |
| 7-14d × $100k+ | 0.43% | 0.90% | $0.43 → $0.90 |
| 14-30d × $1k-10k | 0.20% | 0.61% | $0.20 → $0.61 |
| 14-30d × $10k-100k | 1.68% | 2.50% | $1.68 → $2.50 |
| 14-30d × $100k+ | 0.53% | 0.58% | $0.53 → $0.58 |
| 30-90d × $1k-10k | 0.14% | 0.27% | $0.14 → $0.27 |
| 30-90d × $10k-100k | 0.06% | 0.26% | $0.06 → $0.26 |
| 30-90d × $100k+ | 0.11% | 0.12% | $0.11 → $0.12 |
| **all** | 0.52% | 0.84% | $0.52 → $0.84 |

### All fetched pools (outcome-selected, context only)

Adds pools from the first run's megafilter queries that targeted dead pools (and a few default-sort pools). These pools were picked partly *because* they are dead now, so this table over-weights pools that later crashed. Not for pricing.

### All pools, all history

| Age at t | Volume at t | Start points | Pools | P(drop ≥ 50%) [95% CI] | P(drop ≥ 80%) [95% CI] | ≥80% events | Pools with a ≥80% event | Reliability |
|---|---|---:|---:|---|---|---:|---:|---|
| 7-14d | $1k-10k | 18,201 | 297 | 2.24% [1.38%–3.19%] | 0.83% [0.33%–1.48%] | 11 | 11 | ok |
| 7-14d | $10k-100k | 17,146 | 221 | 3.88% [2.69%–5.23%] | 0.85% [0.25%–1.59%] | 9 | 9 | <10 events |
| 7-14d | $100k+ | 14,543 | 144 | 6.09% [4.29%–8.06%] | 0.25% [0.08%–0.48%] | 8 | 8 | <10 events |
| 14-30d | $1k-10k | 29,023 | 242 | 1.11% [0.61%–1.75%] | 0.15% [0.01%–0.34%] | 5 | 5 | <10 events |
| 14-30d | $10k-100k | 27,061 | 185 | 2.69% [1.80%–3.78%] | 0.50% [0.12%–0.98%] | 8 | 7 | <10 events |
| 14-30d | $100k+ | 21,381 | 111 | 2.96% [1.70%–4.51%] | 0.60% [0.15%–1.25%] | 8 | 7 | <10 events |
| 30-90d | $1k-10k | 66,920 | 232 | 0.60% [0.38%–0.86%] | 0.05% [0.01%–0.13%] | 5 | 5 | <10 events |
| 30-90d | $10k-100k | 45,140 | 161 | 1.01% [0.57%–1.56%] | 0.18% [0.03%–0.37%] | 7 | 7 | <10 events |
| 30-90d | $100k+ | 33,397 | 73 | 1.36% [0.63%–2.32%] | 0.41% [0.14%–0.77%] | 7 | 7 | <10 events |
| 90d+ | $1k-10k | 16,451 | 66 | 0.46% [0.11%–1.11%] | 0.09% [0.00%–0.27%] | 2 | 2 | <10 events |
| 90d+ | $10k-100k | 8,079 | 40 | 0.61% [0.05%–1.77%] | 0.25% [0.00%–0.93%] | 1 | 1 | <10 events |
| 90d+ | $100k+ | 12,732 | 24 | 0.01% [0.00%–0.03%] | 0.00% [0.00%–0.57%]† | 0 | 0 | <10 events |
| **7-14d** | all | 49,890 | 433 | 3.92% [3.17%–4.73%] | 0.67% [0.38%–1.03%] | 27 | 27 | ok |
| **14-30d** | all | 77,465 | 322 | 2.17% [1.59%–2.78%] | 0.40% [0.19%–0.64%] | 18 | 16 | ok |
| **30-90d** | all | 145,457 | 267 | 0.90% [0.64%–1.22%] | 0.17% [0.09%–0.29%] | 16 | 16 | ok |
| **90d+** | all | 37,262 | 83 | 0.34% [0.10%–0.72%] | 0.09% [0.00%–0.28%] | 2 | 2 | <10 events |
| all | **$1k-10k** | 130,595 | 464 | 0.92% [0.70%–1.20%] | 0.19% [0.10%–0.30%] | 22 | 22 | ok |
| all | **$10k-100k** | 97,426 | 315 | 1.95% [1.48%–2.49%] | 0.39% [0.21%–0.61%] | 24 | 23 | ok |
| all | **$100k+** | 82,053 | 171 | 2.40% [1.65%–3.35%] | 0.37% [0.19%–0.61%] | 23 | 21 | ok |
| **all** | **all** | 310,074 | 508 | 1.64% [1.36%–1.97%] | 0.30% [0.21%–0.41%] | 60 | 55 | ok |

All pools, last 30 days: P(drop ≥ 50%) 1.87% [1.42%–2.38%], P(drop ≥ 80%) 0.41% [0.24%–0.63%] (96,561 start points, 374 pools).

## Method

- **Population, per start point t:** pool age at t ≥ 7 days AND the median of the three trailing 24h volumes ([t−72h, t−48h], [t−48h, t−24h], [t−24h, t]) ≥ $1k. Every hour t that qualifies is a start point.
- **Outcome:** drop = 1 − (min hourly close in (t, t+24h]) / (close at t). The close at t is the close of the hourly candle ending at t; the window is the 24 hourly closes ending at t+1h … t+24h. Only start points whose full 24h window is in the past are used.
- **Buckets:** age = t − pool creation time. Volume at t = the same 3-day median daily (24h) volume used in the population filter, so every start point falls in exactly one bucket. Liquidity (reserve) is not available historically from CoinGecko (megafilter gives only the current reserve), so volume is used.
- **Gaps:** hours with no candle had no trades. The price is carried forward and the volume is 0.
- **Price side:** the long-tail token of the pair: token=quote when the base is SOL/USDC/USDT (by mint) or, by symbol, a bridged major or tokenized stock paired with a long-tail token (9 pools switched by symbol: wXMR / MONEKO, SUI / SUICAT, wXRP / XCAT, wNEAR / UMFUD, AVAX / AVAXCHAN, wXMR / MCAT, MU / EMU, ZEC / USSBH, hSOL / hINU). Pools where both sides are majors price the base token.
- **Primary sample:** the outcome-independent cohort from the first run (narrow creation-time slices, sorted by creation time; not selected on whether the pool is alive or dead now). Context table: all pools with cached daily history.
- **Last 30 days:** start points with t ≥ data date − 30 days (their windows end by the data date).

## Data and calls

- Pools from the first run: 7,469 (cohort 1,730). Pools with cached daily history: 5,062 (cohort missing: 0). 2,407 non-cohort pools were never fetched daily in the first run (its --max-daily cap) and are not used: they are outside the primary sample.
- Screen on cached daily candles: 777 pools could ever qualify (cohort 334). A pool can qualify only if some UTC day after age 3 days had ≥ $500 of volume (a 24h block ≥ $1k overlaps at most two UTC days). Hourly data was fetched only around those days.
- Hourly fetch: 777/777 pools, 1,146 requests in this run (live 0, cache hits 1,146), 0 errors, 0 pools whose span hit the per-pool call cap.
- Pools with ≥ 1 qualifying start point: 508 (cohort 191).
- Growing the primary sample: 11% of cohort pools ever qualify. Each extra 1,000 cohort pools costs about 50 megafilter calls + 1,000 daily calls + 257 hourly calls and adds about 110 qualifying pools.
- Live API calls for this follow-up over all its runs: 1,212 (5 runs; responses are cached, so re-runs cost only what is new).
- Elapsed (this run): 6s.

## Caveats

- **Thin data.** The premiums rest on a few dozen crashes. Age × volume cells mostly have fewer than 10 events, so only the age and volume marginals and the overall rate are usable, and even those have wide CIs.
- **Overlapping windows.** P is the share of qualifying hours from which a ≥ 80% drop follows, i.e. the payout probability of a 24h cover bought at a random qualifying hour. One crash makes up to 24 consecutive start points hit; use the event and pool counts and the CIs, not the start-point count.
- **Close-based trigger.** A crash inside an hour that recovers by the hour's close is not counted (see the hourly-low sensitivity). One-trade bad prints are counted (see the clean-close sensitivity). A liquidity pull (rug by LP removal) does not move the AMM price by itself; it shows up only when later trades push the price down, so some rugs are missed.
- **Survivorship.** Only pools that the megafilter still lists (created 14–180 days ago) are in the sample. Pools that the API dropped from its index are missing.
- **Adverse selection.** Fair premium assumes buyers are not better informed than a random hour. Real buyers will buy cover when they fear a crash, so the realised loss rate will be higher.
- **Sample window.** The sample covers pools created up to 180 days before the data date, so 90d+ start points come only from the oldest pools and recent months dominate.
