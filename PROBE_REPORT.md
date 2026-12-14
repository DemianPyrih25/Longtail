# PROBE_REPORT — Solana long-tail pool death insurance (feasibility probe)

## VERDICT: **GO**

- K1 dead-now pools with usable OHLCV history (measured): **4904** (kill if < 500) → pass (~6127 if the 1240 unfetched dead pools have the same 98.6% usable rate; our --max-pages cap was hit, so the same queries return more pools)
- K2 7d conditional death rate by survived age (cohort): 1d=6.8%, 3d=4.3%, 7d=1.9%, 14d=1.5%, 30d=1.4% — kill if ALL > 40% → pass

### Insurable buckets (7d conditional death rate ≤ 40%, n ≥ 30)

Fair premium = conditional death rate over the cover period (no loading, no expenses). Source table: `cohort_rates`.

| Survived age | 24h volume at that age | Fair premium 24h cover | Fair premium 7d cover |
|---|---|---|---|
| 1d | all volumes | 1.9% (31/1606; CI 1%–3%) | 6.8% (109/1606; CI 6%–8%) |
| 1d | <$1k | 0.8% (11/1331; CI 0%–1%) | 2.5% (33/1331; CI 2%–3%) |
| 1d | $1k-10k | 10.0% (9/90; CI 5%–18%) | 20.0% (18/90; CI 13%–29%) |
| 1d | $10k-100k | 5.4% (5/92; CI 2%–12%) | 33.7% (31/92; CI 25%–44%) |
| 1d | $100k-1M | 7.7% (5/65; CI 3%–17%) | 33.8% (22/65; CI 24%–46%) |
| 3d | all volumes | 0.8% (12/1553; CI 0%–1%) | 4.3% (67/1553; CI 3%–5%) |
| 3d | <$1k | 0.1% (2/1401; CI 0%–1%) | 2.0% (28/1401; CI 1%–3%) |
| 3d | $1k-10k | 11.7% (9/77; CI 6%–21%) | 35.1% (27/77; CI 25%–46%) |
| 3d | $10k-100k | 0.0% (0/43; CI 0%–8%) | 16.3% (7/43; CI 8%–30%) |
| 7d | all volumes | 0.6% (9/1506; CI 0%–1%) | 1.9% (28/1455; CI 1%–3%) |
| 7d | <$1k | 0.2% (3/1410; CI 0%–1%) | 1.2% (16/1362; CI 1%–2%) |
| 7d | $1k-10k | 10.9% (5/46; CI 5%–23%) | 22.2% (10/45; CI 13%–36%) |
| 7d | $10k-100k | 0.0% (0/34; CI 0%–10%) | 3.1% (1/32; CI 1%–16%) |
| 14d | all volumes | 0.1% (1/1427; CI 0%–0%) | 1.5% (21/1376; CI 1%–2%) |
| 14d | <$1k | 0.0% (0/1360; CI 0%–0%) | 0.9% (12/1311; CI 1%–2%) |
| 30d | all volumes | 0.3% (4/1251; CI 0%–1%) | 1.4% (17/1204; CI 1%–2%) |
| 30d | <$1k | 0.1% (1/1208; CI 0%–0%) | 1.1% (13/1163; CI 1%–2%) |

## Run metadata

- Run time ("now"): 2026-12-13 04:16 UTC; elapsed 2852.6 s
- Plan: `Other` — 500 req/min, 500000 credits/month, 499366 remaining before this run (from `GET /key`; rate source: GET /key)
- Live API calls: **10433** (cache hits 240, retries 0, throttle wait 0.0 s)

## Q1 — Dead-pool supply via `/onchain/pools/megafilter`

All queries: `networks=solana&pool_created_hour_min=336&pool_created_hour_max=4320` (14–180 days old), 20 pools/page. "Dead now" = `reserve_in_usd < $1k` OR `volume_usd.h24 < $1k` at snapshot time.

**Page-depth probe** (`sort=pool_created_at_desc`): page 11 → 20, page 25 → 20, page 50 → 20, page 100 → 20, page 200 → 20, page 500 → 20

| Experiment | Extra params | Pages | Stop reason | Pools | Alive | Dead | Unknown | reserve<$1k | vol24=0 |
|---|---|---|---|---|---|---|---|---|---|
| default_sort | `{}` | 50 | hit our max_pages=50 (more results available) | 1000 | 724 | 276 | 0 | 47 | 0 |
| created_desc | `{'sort': 'pool_created_at_desc'}` | 50 | hit our max_pages=50 (more results available) | 995 | 33 | 962 | 0 | 135 | 694 |
| volume_asc | `{'sort': 'h24_volume_usd_asc'}` | 50 | hit our max_pages=50 (more results available) | 1000 | 0 | 1000 | 0 | 934 | 1000 |
| reserve_asc | `{'sort': 'reserve_in_usd_asc'}` | 50 | hit our max_pages=50 (more results available) | 1000 | 1 | 999 | 0 | 985 | 958 |
| vol_max_1k_created_desc | `{'h24_volume_usd_max': 1000, 'sort': 'pool_created_at_desc'}` | 50 | hit our max_pages=50 (more results available) | 997 | 0 | 997 | 0 | 144 | 720 |
| reserve_max_1k_created_desc | `{'reserve_in_usd_max': 1000, 'sort': 'pool_created_at_desc'}` | 50 | hit our max_pages=50 (more results available) | 1000 | 0 | 1000 | 0 | 988 | 614 |
| reserve_max_10_created_desc | `{'reserve_in_usd_max': 10, 'sort': 'pool_created_at_desc'}` | 50 | hit our max_pages=50 (more results available) | 1000 | 3 | 997 | 0 | 963 | 661 |
| alive_vol_min_1k_vol_desc | `{'h24_volume_usd_min': 1000, 'sort': 'h24_volume_usd_desc'}` | 50 | hit our max_pages=50 (more results available) | 1000 | 989 | 11 | 0 | 11 | 0 |
| **cohort** (30 × 6h age slices, `sort=pool_created_at_desc`, ≤3 pages) | slices across 14–180d | – | – | 1730 | 26 | 1704 | 0 | 1038 | 1336 |
| **UNION (deduped)** | | | | **7469** | **1255** | **6214** | 0 | 4419 | 4790 |

"Unknown" = megafilter reported neither reserve nor 24h volume; excluded from alive/dead counts and from the Q2 sample.

Union by DEX (top 10): `pumpswap` 264A/3789D, `pump-fun` 26A/1290D, `raydium-clmm` 642A/66D, `meteora-damm-v2` 34A/468D, `raydium` 67A/315D, `meteora` 103A/73D, `orca` 64A/64D, `manifest` 7A/54D, `raydium-launchlab` 2A/27D, `stonkfun` 0A/25D

**Answer:** YES. 7469 unique Solana pools aged 14–180d collected: 6214 dead-now and 1255 alive. Experiments that surfaced the most dead pools: `volume_asc` {'sort': 'h24_volume_usd_asc'} → 1000 dead / 1000 (hit our max_pages=50 (more results available)); `reserve_max_1k_created_desc` {'reserve_in_usd_max': 1000, 'sort': 'pool_created_at_desc'} → 1000 dead / 1000 (hit our max_pages=50 (more results available)); `reserve_asc` {'sort': 'reserve_in_usd_asc'} → 999 dead / 1000 (hit our max_pages=50 (more results available)). The outcome-independent cohort gave 1730 pools (1704 dead).

## Q2 — OHLCV history for alive vs dead pools

Random sample (seeded) from the Q1 union. `include_empty_intervals=false`, so candles = intervals with real trades. "Covers creation" = first candle within 24h (hour) / 48h (day) of `pool_created_at`.

| Timeframe | Group | Pools | Non-empty | Covers creation | Errors | Median candles | Median start gap (h) | Median last-candle age (d) | Median active-interval share |
|---|---|---|---|---|---|---|---|---|---|
| day | alive | 25 | 100.0% | 96.0% | 0 | 62 | -16.1 | 0.2 | 1.021 |
| day | dead | 25 | 100.0% | 100.0% | 0 | 3 | -11.1 | 4.2 | 0.129 |
| hour | alive | 25 | 100.0% | 96.0% | 0 | 994 | -0.2 | 0.0 | 0.752 |
| hour | dead | 25 | 100.0% | 100.0% | 0 | 5 | -0.6 | 3.4 | 0.006 |

Hourly history needed 2.34 calls/pool on average (1000 candles per call).

**Answer — coverage:** dead (n=25): hourly non-empty 100.0% / from creation 100.0%, daily non-empty 100.0% / from creation 100.0%; alive (n=25): hourly non-empty 100.0% / from creation 96.0%, daily non-empty 100.0% / from creation 96.0%.

Dead pools have history from creation; it ends at their last trade (no candles afterwards). That is the death, not truncation. The analysis fills those days as zero volume.

<details><summary>Per-pool rows</summary>

| Group | Pool | DEX | Created | Day candles | Day gap h | Hour candles | Hour gap h | Last trade (d ago) |
|---|---|---|---|---|---|---|---|---|
| alive | `AiQ7zeFPqa…` | raydium-clmm | 2026-08-16 | 120 | -21.8 | 994 | -0.8 | 0.2 |
| alive | `5zXu4FATpA…` | meteora | 2026-11-23 | 21 | -18.4 | 466 | 0.6 | 0.2 |
| alive | `CixcofsPwH…` | raydium | 2026-11-25 | 19 | -4.7 | 426 | -0.7 | 0.2 |
| alive | `3M9sVgL4u6…` | pumpswap | 2026-09-13 | 92 | -20.2 | 2089 | -0.2 | 0.2 |
| alive | `3wFVLV2o7q…` | raydium-clmm | 2026-10-31 | 44 | -16.1 | 619 | -0.1 | 0.2 |
| alive | `GkHcYZeXDi…` | pumpswap | 2026-11-16 | 28 | -17.5 | 636 | -0.5 | 0.2 |
| alive | `4ZnNKGYbSN…` | raydium-clmm | 2026-08-20 | 116 | -4.9 | 981 | -0.9 | 0.2 |
| alive | `BkaCT5b7au…` | raydium-clmm | 2026-07-26 | 141 | -5.1 | 1240 | -0.1 | 0.2 |
| alive | `Hx4P1k4xwH…` | pump-fun | 2026-11-17 | 23 | -17.6 | 136 | -0.6 | 1.2 |
| alive | `3aioPswbTx…` | meteora | 2026-11-28 | 16 | -1.2 | 350 | -0.2 | 0.2 |
| alive | `FrXXHbGiDG…` | raydium-clmm | 2026-10-16 | 59 | -10.3 | 1375 | -0.3 | 0.2 |
| alive | `7jxti2C4zy…` | raydium-clmm | 2026-08-11 | 125 | -15.5 | 1092 | -0.5 | 0.2 |
| alive | `2zXQoisGWL…` | pumpswap | 2026-11-16 | 28 | -13.1 | 639 | -0.1 | 0.2 |
| alive | `4R9J6pCFSX…` | raydium-clmm | 2026-10-20 | 55 | -17.1 | 833 | -0.1 | 0.2 |
| alive | `DtDfaWqhCE…` | pumpswap | 2026-06-30 | 167 | -17.1 | 3713 | -0.1 | 0.2 |
| alive | `DQfkVMGvZz…` | jup-lend-amm | 2026-08-10 | 51 | 1554.4 | 595 | 1556.4 | 0.2 |
| alive | `3tiHD4RAxj…` | raydium-clmm | 2026-08-24 | 112 | -16.1 | 913 | -0.1 | 0.2 |
| alive | `8HcTVMdwrg…` | raydium-clmm | 2026-09-05 | 100 | -5.7 | 764 | -0.7 | 0.2 |
| alive | `4V7CrUiP46…` | raydium-clmm | 2026-09-08 | 97 | -14.5 | 2034 | -0.5 | 0.2 |
| alive | `H64aSx6XNm…` | meteora-damm-v2 | 2026-10-13 | 62 | -19.1 | 1089 | -0.1 | 0.2 |
| alive | `DbQYhsmByp…` | hadron | 2026-10-14 | 61 | -16.4 | 1168 | -0.4 | 0.2 |
| alive | `3f8dGM2ezJ…` | raydium-clmm | 2026-07-12 | 155 | -16.1 | 1085 | -0.1 | 0.2 |
| alive | `HNh6N91WuS…` | raydium-clmm | 2026-08-27 | 109 | -0.3 | 2498 | -0.3 | 0.2 |
| alive | `5D6YvjigZa…` | meteora | 2026-10-28 | 47 | -22.6 | 1087 | -0.6 | 0.2 |
| alive | `7uyNABja19…` | raydium-clmm | 2026-08-17 | 119 | -17.0 | 994 | -0.0 | 0.2 |
| dead | `FxYMxo7tYF…` | pumpswap | 2026-08-06 | 3 | -20.8 | 4 | -0.8 | 4.2 |
| dead | `FuQUfjnpdk…` | pumpswap | 2026-08-01 | 6 | -3.8 | 6 | -0.8 | 4.2 |
| dead | `Ez5PHVx3Lg…` | pump-fun | 2026-11-28 | 2 | -14.9 | 2 | -0.9 | 6.2 |
| dead | `3QrXsKQo9J…` | meteora-damm-v2 | 2026-09-27 | 66 | -6.3 | 436 | -0.3 | 0.2 |
| dead | `EsP2LSUvCq…` | pumpswap | 2026-08-15 | 3 | -18.8 | 3 | -0.8 | 4.2 |
| dead | `F3b45bC1Bj…` | pump-fun | 2026-11-29 | 6 | -3.9 | 18 | -0.9 | 4.2 |
| dead | `Ar3ATqc1x9…` | pumpswap | 2026-09-02 | 3 | -9.8 | 4 | -0.8 | 4.2 |
| dead | `38Sp1LSgPi…` | pump-fun | 2026-09-15 | 17 | -21.4 | 57 | -0.4 | 6.2 |
| dead | `71piGkU4rF…` | pumpswap | 2026-08-18 | 3 | -6.6 | 4 | -0.6 | 4.2 |
| dead | `355Z1aPk6R…` | pump-fun | 2026-11-28 | 3 | -5.1 | 3 | -0.1 | 2.2 |
| dead | `ESQAXTzJQA…` | pump-fun | 2026-11-28 | 5 | -1.2 | 9 | -0.2 | 7.2 |
| dead | `51cRzTUazN…` | pump-fun | 2026-11-23 | 3 | -23.3 | 3 | -0.3 | 3.2 |
| dead | `8WtkEDLJqr…` | pumpswap | 2026-11-11 | 4 | -18.5 | 5 | -0.5 | 4.2 |
| dead | `BLQ9SsvNmp…` | pumpswap | 2026-08-01 | 8 | -3.8 | 9 | -0.8 | 4.2 |
| dead | `5GNSDMoeCs…` | pumpswap | 2026-07-15 | 3 | -0.1 | 4 | -0.1 | 4.2 |
| dead | `E4ybjp8waJ…` | pump-fun | 2026-11-28 | 11 | -20.9 | 18 | -0.9 | 2.2 |
| dead | `4f7FTdsxKf…` | pumpswap | 2026-08-06 | 3 | -20.9 | 5 | -0.9 | 4.2 |
| dead | `EkcHYqzY8m…` | pump-fun | 2026-10-14 | 14 | -7.6 | 62 | -0.6 | 3.2 |
| dead | `8tsUpuPtLC…` | pumpswap | 2026-09-04 | 3 | -11.1 | 3 | -0.1 | 4.2 |
| dead | `EXsnG6bPzh…` | pumpswap | 2026-09-06 | 3 | -10.9 | 3 | -0.9 | 4.2 |
| dead | `HAk2Rrhut3…` | pumpswap | 2026-08-21 | 3 | -14.9 | 3 | -0.9 | 4.2 |
| dead | `65qmYE9DnC…` | meteora | 2026-11-26 | 12 | -23.5 | 155 | -0.5 | 0.2 |
| dead | `4LPDeRNaKg…` | pump-fun | 2026-11-28 | 5 | -9.2 | 19 | -0.2 | 6.2 |
| dead | `ExycTsoghC…` | pumpswap | 2026-07-20 | 3 | -17.5 | 3 | -0.5 | 4.2 |
| dead | `Em6RvzGXhd…` | pumpswap | 2026-10-16 | 59 | -15.6 | 1354 | -0.6 | 0.2 |

</details>

## Q3 — Death label and conditional death rates

**Death** = daily close ≤ 10% of the running peak **and** daily volume < $1k, for 3 consecutive UTC days. Peak = running max of daily closes, merged with hourly closes of the first 48h (1 extra call/pool), so a same-day pump-and-rug is caught. Wicks (high) are not used. Days without trades are filled (volume 0, price = last close).

**Event time** = the death day, i.e. the first of the 3 qualifying days (onset). "Survived a days" = no onset by the end of day a (day 0 = creation day, partial). A pool counts for horizon h at age a only if day a+h+2 is observed: the 2 extra days are needed to confirm an onset (right-censoring). The table dated at confirmation (end of the 3rd day, when a claim could be triggered) is shown below as a sensitivity check.

**Liquidity bucketing:** pool OHLCV has no reserve/liquidity history, and megafilter only gives today's reserve (using it would leak the outcome). So buckets use **24h volume of day a** (known at the conditioning time). Historical liquidity could be rebuilt from `/pools/{addr}/liquidity_events` (Analyst+); not tested here.

- Daily OHLCV fetched for 5000 of 7469 candidate pools (2469 skipped by the `--max-daily` cap; cohort dropped by cap: 0); 0 fetch errors; usable history (non-empty, starts within 48h of creation): 4928
- Dead-now pools: 6214 found, 4974 fetched, **4904 with usable history**
- Pools meeting the OHLCV death label: 882 (881 of them also dead-now by snapshot; 151 traded ≥ $1k/day again after death)
- Diagnostics: 536 pools traded on < 3 days in total (32 labelled dead; kept, not dropped). 4002 pools went 3+ days under $1k volume **without** a 90% drop (abandoned; not dead by this definition). 920 pools had a day-0 high ≥ 10× the day-0 close (intraday rug; 381 labelled dead).
- Onset day histogram: {'day 0-3': 424, 'day 4-7': 127, 'day 8-14': 123, 'day 15-30': 76, 'day 31-60': 74, 'day 61-+': 58}

### Primary: outcome-independent cohort (1689 usable of 1730; 293 deaths)

Cohort = pools picked by creation time only (`sort=pool_created_at_desc` inside narrow age slices), so the sample is not selected on whether the pool is alive or dead today. **All GO/NO-GO decisions use this table.**

| Survived ≥ | At risk (24h) | P(die ≤24h) | At risk (7d) | P(die ≤7d) | Censored (7d) | Already dead |
|---|---|---|---|---|---|---|
| 1d | 1606 | 1.9% (31/1606; CI 1%–3%) | 1606 | 6.8% (109/1606; CI 6%–8%) | 0 | 83 |
| 3d | 1553 | 0.8% (12/1553; CI 0%–1%) | 1553 | 4.3% (67/1553; CI 3%–5%) | 0 | 136 |
| 7d | 1506 | 0.6% (9/1506; CI 0%–1%) | 1455 | 1.9% (28/1455; CI 1%–3%) | 51 | 183 |
| 14d | 1427 | 0.1% (1/1427; CI 0%–0%) | 1376 | 1.5% (21/1376; CI 1%–2%) | 51 | 202 |
| 30d | 1251 | 0.3% (4/1251; CI 0%–1%) | 1204 | 1.4% (17/1204; CI 1%–2%) | 90 | 217 |

By 24h volume on day a (7d horizon / 24h horizon):

| Survived ≥ | <$1k | $1k-10k | $10k-100k | $100k-1M | >=$1M |
|---|---|---|---|---|---|
| 1d | 7d 2% (n=1331) / 24h 1% (n=1331) | 7d 20% (n=90) / 24h 10% (n=90) | 7d 34% (n=92) / 24h 5% (n=92) | 7d 34% (n=65) / 24h 8% (n=65) | 7d 18% (n=28) / 24h 4% (n=28) |
| 3d | 7d 2% (n=1401) / 24h 0% (n=1401) | 7d 35% (n=77) / 24h 12% (n=77) | 7d 16% (n=43) / 24h 0% (n=43) | 7d 18% (n=28) / 24h 4% (n=28) | 7d 0% (n=4) / 24h 0% (n=4) |
| 7d | 7d 1% (n=1362) / 24h 0% (n=1410) | 7d 22% (n=45) / 24h 11% (n=46) | 7d 3% (n=32) / 24h 0% (n=34) | 7d 7% (n=14) / 24h 7% (n=14) | 7d 0% (n=2) / 24h 0% (n=2) |
| 14d | 7d 1% (n=1311) / 24h 0% (n=1360) | 7d 17% (n=29) / 24h 3% (n=30) | 7d 17% (n=23) / 24h 0% (n=24) | 7d 0% (n=12) / 24h 0% (n=12) | 7d 0% (n=1) / 24h 0% (n=1) |
| 30d | 7d 1% (n=1163) / 24h 0% (n=1208) | 7d 10% (n=21) / 24h 9% (n=22) | 7d 20% (n=10) / 24h 9% (n=11) | 7d 0% (n=10) / 24h 0% (n=10) | – |

#### Sensitivity: same cohort, death dated at confirmation (end of 3rd qualifying day)

| Survived ≥ | At risk (24h) | P(die ≤24h) | At risk (7d) | P(die ≤7d) | Censored (7d) | Already dead |
|---|---|---|---|---|---|---|
| 1d | 1689 | 0.7% (11/1689; CI 0%–1%) | 1689 | 10.3% (174/1689; CI 9%–12%) | 0 | 0 |
| 3d | 1606 | 1.9% (31/1606; CI 1%–3%) | 1606 | 6.8% (109/1606; CI 6%–8%) | 0 | 83 |
| 7d | 1527 | 0.8% (12/1527; CI 0%–1%) | 1476 | 3.0% (44/1476; CI 2%–4%) | 51 | 162 |
| 14d | 1432 | 0.2% (3/1432; CI 0%–1%) | 1378 | 1.2% (17/1378; CI 1%–2%) | 54 | 197 |
| 30d | 1272 | 0.0% (0/1272; CI 0%–0%) | 1205 | 1.2% (14/1205; CI 1%–2%) | 90 | 216 |

#### Context: alternative "abandonment" label (NOT the brief's definition, not used for the verdict)

Abandoned = 24h volume < $1k for 3 consecutive days **after** at least one day ≥ $1k; price is ignored. 1137 usable pools never reached $1k/day at all (born dead: they can never meet either label). Cohort pools abandoned: 1451.

| Survived ≥ | At risk (24h) | P(die ≤24h) | At risk (7d) | P(die ≤7d) | Censored (7d) | Already dead |
|---|---|---|---|---|---|---|
| 1d | 529 | 15.5% (82/529; CI 13%–19%) | 529 | 40.5% (214/529; CI 36%–45%) | 0 | 1160 |
| 3d | 405 | 7.4% (30/405; CI 5%–10%) | 405 | 25.7% (104/405; CI 22%–30%) | 0 | 1284 |
| 7d | 325 | 3.1% (10/325; CI 2%–6%) | 311 | 10.9% (34/311; CI 8%–15%) | 14 | 1364 |
| 14d | 277 | 1.4% (4/277; CI 1%–4%) | 265 | 5.7% (15/265; CI 3%–9%) | 12 | 1352 |
| 30d | 213 | 1.4% (3/213; CI 0%–4%) | 197 | 4.1% (8/197; CI 2%–8%) | 27 | 1287 |

By 24h volume on day a (7d horizon / 24h horizon):

| Survived ≥ | <$1k | $1k-10k | $10k-100k | $100k-1M | >=$1M |
|---|---|---|---|---|---|
| 1d | 7d 8% (n=254) / 24h 0% (n=254) | 7d 89% (n=90) / 24h 48% (n=90) | 7d 70% (n=92) / 24h 15% (n=92) | 7d 51% (n=65) / 24h 18% (n=65) | 7d 57% (n=28) / 24h 46% (n=28) |
| 3d | 7d 8% (n=253) / 24h 0% (n=253) | 7d 83% (n=77) / 24h 34% (n=77) | 7d 33% (n=43) / 24h 5% (n=43) | 7d 25% (n=28) / 24h 7% (n=28) | 7d 0% (n=4) / 24h 0% (n=4) |
| 7d | 7d 4% (n=225) / 24h 0% (n=237) | 7d 52% (n=40) / 24h 22% (n=41) | 7d 13% (n=30) / 24h 0% (n=31) | 7d 7% (n=14) / 24h 7% (n=14) | 7d 0% (n=2) / 24h 0% (n=2) |
| 14d | 7d 1% (n=210) / 24h 0% (n=221) | 7d 40% (n=20) / 24h 15% (n=20) | 7d 23% (n=22) / 24h 4% (n=23) | 7d 0% (n=12) / 24h 0% (n=12) | 7d 0% (n=1) / 24h 0% (n=1) |
| 30d | 7d 1% (n=167) / 24h 0% (n=182) | 7d 33% (n=12) / 24h 17% (n=12) | 7d 22% (n=9) / 24h 10% (n=10) | 7d 0% (n=9) / 24h 0% (n=9) | – |

### Context only: every pool with usable history (outcome-selected — dead-targeted queries over-sample deaths)

| Survived ≥ | At risk (24h) | P(die ≤24h) | At risk (7d) | P(die ≤7d) | Censored (7d) | Already dead |
|---|---|---|---|---|---|---|
| 1d | 4677 | 2.5% (117/4677; CI 2%–3%) | 4677 | 7.0% (328/4677; CI 6%–8%) | 0 | 251 |
| 3d | 4504 | 0.7% (32/4504; CI 1%–1%) | 4504 | 4.3% (193/4504; CI 4%–5%) | 0 | 424 |
| 7d | 4377 | 0.6% (28/4377; CI 0%–1%) | 3664 | 2.6% (95/3664; CI 2%–3%) | 713 | 551 |
| 14d | 3457 | 0.2% (7/3457; CI 0%–0%) | 2977 | 1.5% (45/2977; CI 1%–2%) | 1177 | 654 |
| 30d | 2664 | 0.2% (4/2664; CI 0%–0%) | 2610 | 0.9% (23/2610; CI 1%–1%) | 123 | 425 |

By 24h volume on day a (7d horizon / 24h horizon):

| Survived ≥ | <$1k | $1k-10k | $10k-100k | $100k-1M | >=$1M |
|---|---|---|---|---|---|
| 1d | 7d 4% (n=3997) / 24h 2% (n=3997) | 7d 20% (n=222) / 24h 9% (n=222) | 7d 31% (n=200) / 24h 7% (n=200) | 7d 24% (n=171) / 24h 5% (n=171) | 7d 16% (n=87) / 24h 6% (n=87) |
| 3d | 7d 3% (n=4118) / 24h 0% (n=4118) | 7d 33% (n=154) / 24h 10% (n=154) | 7d 16% (n=122) / 24h 1% (n=122) | 7d 13% (n=86) / 24h 2% (n=86) | 7d 4% (n=24) / 24h 0% (n=24) |
| 7d | 7d 2% (n=3415) / 24h 0% (n=4107) | 7d 26% (n=92) / 24h 10% (n=107) | 7d 3% (n=98) / 24h 0% (n=103) | 7d 4% (n=49) / 24h 2% (n=50) | 7d 0% (n=10) / 24h 0% (n=10) |
| 14d | 7d 1% (n=2793) / 24h 0% (n=3263) | 7d 25% (n=65) / 24h 3% (n=74) | 7d 8% (n=78) / 24h 1% (n=79) | 7d 3% (n=36) / 24h 0% (n=36) | 7d 0% (n=5) / 24h 0% (n=5) |
| 30d | 7d 1% (n=2497) / 24h 0% (n=2549) | 7d 7% (n=56) / 24h 4% (n=57) | 7d 5% (n=37) / 24h 3% (n=38) | 7d 0% (n=19) / 24h 0% (n=19) | 7d 0% (n=1) / 24h 0% (n=1) |

Decision cells need at least 30 at-risk pools.

## Q4 — Trades in a time range (`/pools/{addr}/trades/range`)

Params: `from`/`to` = first 7 days after creation (ISO), `per_page=300`, `include_anomalous=true`, up to 3 cursor pages.

| Pool | Dead now | Trades | Pages (more?) | tx_from_address | block_timestamp | is_anomalous | Anomalous trades | Unique senders | Top sender share | Error |
|---|---|---|---|---|---|---|---|---|---|---|
| `FxYMxo7tYF…` | True | 900 | 3 (yes) | ✅ | ✅ | ✅ | 0 | 47 | 0.091 |  |
| `FuQUfjnpdk…` | True | 491 | 2 (no) | ✅ | ✅ | ✅ | 1 | 457 | 0.01 |  |
| `Ez5PHVx3Lg…` | True | 22 | 1 (no) | ✅ | ✅ | ✅ | 0 | 9 | 0.227 |  |
| `AiQ7zeFPqa…` | False | 290 | 1 (no) | ✅ | ✅ | ✅ | 0 | 24 | 0.503 |  |
| `5zXu4FATpA…` | False | 900 | 3 (yes) | ✅ | ✅ | ✅ | 0 | 344 | 0.209 |  |

All attribute fields seen: `block_number, block_timestamp, from_token_address, from_token_amount, is_anomalous, kind, price_from_in_currency_token, price_from_in_usd, price_to_in_currency_token, price_to_in_usd, to_token_address, to_token_amount, tx_from_address, tx_hash, volume_in_usd`

**Answer:** confirmed. `tx_from_address`, `block_timestamp` and `is_anomalous` are present on every returned trade.

## Q5 — Top holders (`/tokens/{addr}/top_holders`)

| Token | holders= | Returned | `label` field | `wallet_tag` field | Labelled | Label values | Top-10 % supply | Error |
|---|---|---|---|---|---|---|---|---|
| `6pYYP7Lg8r…` | 40 | 11 | True | False | 1 | {'None': 10, 'LP': 1} | 0.67 | |
| `H5Q7zC5nfm…` | 40 | 13 | True | False | 2 | {'None': 11, 'Pool Authority': 1, 'LP': 1} | 0.04 | |
| `B7iw9M3Y9W…` | 40 | 1 | True | False | 1 | {'LP': 1} | 100.0 | |
| `DS8nzMM3Mf…` | 40 | 28 | True | False | 1 | {'None': 27, 'LP': 1} | 100.0 | |
| `65iH8k736Q…` | 40 | 40 | True | False | 1 | {'None': 39, 'Pool Authority': 1} | 24.79 | |
| `6pYYP7Lg8r…` | max | 10 | True | False | 0 | {'None': 10} | 0.67 | |
| `6pYYP7Lg8r…` | 50 | – | – | – | – | – | – | HTTP 401: {"status":{"timestamp":"2026-12-13T05:07:55.336+00:00","error_code":401,"error_message":"Your request exceeds the allowed max number for holders for Solana network (40)."}} |

`holders=max` returned 10; `holders=50` → HTTP 401: {"status":{"timestamp":"2026-12-13T05:07:55.336+00:00","error_code":401,"error_message":"Your request exceeds the allowed max number for holders for Solana network (40)."}}.

**Answer:** max holders returned with `holders=40` = **40** (docs say 40 for Solana). `wallet_tag` field is NOT present; the docs and the response use a nullable `label` instead.

## Q6 — Rate limit / cost

Live calls by endpoint in this run:

| Endpoint | Live calls | Cache hits |
|---|---|---|
| `/key` | 1 | 0 |
| `/onchain/networks/solana/pools/{pool}/ohlcv/day` | 5034 | 101 |
| `/onchain/networks/solana/pools/{pool}/ohlcv/hour` | 4941 | 84 |
| `/onchain/networks/solana/pools/{pool}/trades/range` | 10 | 0 |
| `/onchain/networks/solana/tokens/{token}/top_holders` | 7 | 0 |
| `/onchain/pools/megafilter` | 440 | 55 |
| **total** | **10433** | 240 |

Errors by endpoint/status: `{'/onchain/networks/solana/tokens/{token}/top_holders 401': 1}`

Projected cost for a full dataset:

| Dataset size | Discovery (megafilter) | Daily OHLCV | Hourly OHLCV | Trades (first 7d) | Holders | Total calls | Time at plan limit | % of monthly credits |
|---|---|---|---|---|---|---|---|---|
| 1,000 pools | 50 | 1,020 | 2,340 | 2,000 | 1,000 | 6,410 | 12.8 min | 1.3% |
| 5,000 pools | 250 | 5,100 | 11,700 | 10,000 | 5,000 | 32,050 | 64.1 min | 6.4% |
| 20,000 pools | 1,000 | 20,400 | 46,800 | 40,000 | 20,000 | 128,200 | 256.4 min | 25.6% |

Assumptions (measured in this run): discovery ≈ 20 pools/call at best (this run used 0.066 megafilter calls per unique pool because experiments overlap); daily OHLCV = 1.02 calls/pool (≤6-month range per call); hourly OHLCV = 2.34 calls/pool; trades = 2.00 pages/pool for the first 7 days (capped at 3 pages, so a lower bound for busy pools); holders = 1 call/token. Rate used for timing: 500/min (source: GET /key; the client itself throttles to 85%).

