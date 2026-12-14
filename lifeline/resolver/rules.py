"""Fair Settle rule set 1.0.0: every constant the resolver compares against.

All ratios are integer ppm (1_000_000 = 100%). All durations are seconds. Every threshold comparison in the
engine is an integer comparison on ppm, so verdicts are bit-reproducible.

Changing any value here is a new rule version (bump RULE_VERSION).
"""
from __future__ import annotations

RULE_VERSION = "1.0.0"
SUPPORTED_RULE_VERSIONS = ("1.0.0",)

PPM = 1_000_000
HOUR = 3_600
WINDOW_S = 86_400

# --- triggers (docs/CONTRACTS.md section 6) ------------------------------------------------------------
PRICE_TRIGGER_RATIO_PPM = 200_000          # LW clean hourly close <= 20% of P_ref
LIQ_TRIGGER_DRAIN_PPM = 900_000            # main-pool quote reserves down >= 90% vs purchase
LIQ_CONFIRM_SPAN_S = 300                   # 2 samples >= 5 min apart, every sample between them drained
LIQ_EPISODE_END_PPM = 500_000              # a liquidity episode ends when drain < 50% again
BAD_PRINT_FRAC_PPM = 500_000               # clean-close filter: < 50% of prev and next back >= 50%
MAIN_POOL_MIN_WEIGHT_PPM = 200_000
MAX_MAIN_POOLS = 3
MAX_POOLS = 5
MAX_TRIGGER_EPISODES = 4
EPISODE_RECOVERY_CLOSES = 2                # closes above threshold that separate two price episodes

# --- crash window --------------------------------------------------------------------------------------
CW_HALF_PPM = 500_000                      # crash start = first hour of the final run of closes <= 50% of ref
CW_PAD_BEFORE_S = 2 * HOUR                 # CW = [open of that hour - 2h, trigger boundary]
ACTIVITY_PAD_S = HOUR                      # trades are also fetched for [b* - 1h, b* + 1h] (divergence activity)

# --- manipulation checks (REFUSE 201-205) --------------------------------------------------------------
DS_SHARE_PPM = 500_000                     # 201: one wallet > 50% of CW sell quantity (strict concept rule)
DS_MIN_SELLS = 3                           # below this many non-anomalous sells, share checks are N/A
SD_OWN_MIN_PPM = 10_000                    # 202: linked sellers >= 1% of CW sell quantity
FUND_MIN_LAMPORTS = 50_000_000             # 202: >= 0.05 SOL from buyer/creator to a seller = funding link
FUND_MIN_STABLE_RAW = 10_000_000           # 202: >= 10 USDC/USDT (6 decimals)
FUND_SCAN_TXS = 50                         # 202: one-hop scan bounded to 50 txs before the seller's last CW sell
FUND_SCAN_MAX_SELLERS = 5                  # scan at most the top 5 sellers ...
FUND_SCAN_MIN_SHARE_PPM = 10_000           # ... that each sold >= 1% of CW quantity
DIV_MIN_WEIGHT_PPM = 200_000               # 203: healthy pools with >= 20% of weight ...
DIV_HEALTHY_RATIO_PPM = 500_000            # ... staying > 50% of their own reference close ...
DIV_ACTIVE_MIN_TRADES = 3                  # ... while actually trading (>= 3 non-anomalous trades in b* +- 1h)
SR_REVERT_RATIO_PPM = 500_000              # 204: back >= 50% of ref ...
SR_LOOKAHEAD_TRADED_HOURS = 2              # ... within the next 2 traded hours
AO_FLAGGED_SHARE_PPM = 900_000             # 205: >= 90% of CW sell quantity flagged anomalous also fires

# Report order when several checks fire in one episode (first = reported code).
REFUSE_PRECEDENCE = (202, 205, 204, 203, 201)

# --- timing and completeness (DELAY 401-410) -----------------------------------------------------------
SETTLE_FINALITY_DELAY_S = 900              # CoinGecko hourly closes are final ~15 min after the boundary
TRIGGER_HOLD_S = 2 * HOUR                  # observe 2h after a trigger (revert / divergence lookahead)
LOOKAHEAD_S = 4 * HOUR                     # OHLCV fetched up to window_end + 4h for the lookahead tests
PRE_REF_S = 24 * HOUR                      # OHLCV fetched from ref_boundary - 24h (clean-close context)
COVERAGE_WEIGHT_MIN_PPM = 900_000          # >= 90% of LW weight must have OHLCV fetched OK
RESERVE_GAP_MAX_S = 600                    # max gap between reserve samples of a main pool
RESERVE_BASELINE_S = 600                   # baseline = median of samples in [start - 600, start]
REF_TOL_PPM = 20_000                       # recomputed vs committed reference (note only: committed governs)

# --- price at purchase (no cover for a crash the buyer has already seen) -------------------------------
# P_ref is the clean close of the last closed hour, so up to ~1h of trading sits between P_ref and start_ts.
# (a) TermsDoc `price_at_quote` (live LW pool price when the quote was signed) binds the reference: the price
#     trigger is <= 20% of min(P_ref, price_at_quote), i.e. threshold_eff = 20% x min(1, price_at_quote / P_ref).
# (b) Trades in (ref_boundary, start_ts]: their LW price is the price at purchase. If it is already <= 50% of
#     P_ref, a price episode whose crash run reaches back to the first evaluated close is VOID (the crash began
#     before the cover), and every later price episode must reach 20% of that pre-start price to count.
# (c) Reserves: a main-pool drain already >= 50% at the last sample at or before start_ts voids a liquidity
#     episode that never recovered below 50% drain after start_ts.
PRE_START_MAX_RATIO_PPM = 500_000
PRE_START_TRADES = 3                       # median of the last 3 non-anomalous trades per pool before start_ts
PRE_START_DRAIN_PPM = 500_000

# Settler retry policy (docs/CONTRACTS.md section 3.2): DELAY is never posted onchain; max 6 attempts,
# 30 min apart; the 6th attempt is final and must decide PAYOUT / NO_EVENT / REFUSE with the data it has.
MAX_ATTEMPTS = 6
RETRY_INTERVAL_S = 1_800

# --- notes (informational numbers in evidence; not verdict codes) --------------------------------------
N_CREATOR_DUMP = 501
N_LIQ_NOT_ESTABLISHED = 503
N_BAD_PRINT_REMOVED = 505
N_REF_DRIFT = 507
N_FINAL_RULE_APPLIED = 509
N_POOL_UNPRICED = 510
N_SINGLE_POOL = 511
N_EPISODES_TRUNCATED = 515
N_REPLAY = 520
N_REPLAY_WEIGHTS = 521
N_NO_CREATOR = 522
N_FUNDING_PARTIAL = 523
N_TRADES_PARTIAL = 524
N_PRE_START_CRASH = 525
N_PRICE_AT_QUOTE = 526
N_PRE_START_DRAIN = 527

NOTE_TEXT = {
    N_CREATOR_DUMP: "The dominant seller is the token creator (organic rug pattern).",
    N_LIQ_NOT_ESTABLISHED: "Reserve samples are missing: the liquidity trigger could not be established.",
    N_BAD_PRINT_REMOVED: "An isolated bad print that reverted on the next trade was removed from the clean closes.",
    N_REF_DRIFT: "The recomputed reference price differs from the committed one by more than 2%; the committed one governs.",
    N_FINAL_RULE_APPLIED: "Final attempt: decided with the data available.",
    N_POOL_UNPRICED: "A pool had no trade at or before the reference hour and was left out of the price.",
    N_SINGLE_POOL: "Only one priced pool: cross-pool divergence is not applicable.",
    N_EPISODES_TRUNCATED: "More than 4 trigger episodes; only the first 4 were evaluated.",
    N_REPLAY: "Historical replay: labelled REPLAY, not a live policy.",
    N_REPLAY_WEIGHTS: "Historical replay: pool weights are 24h USD volume shares before the reference hour.",
    N_NO_CREATOR: "No creator address in the terms: creator funding links were not checked.",
    N_FUNDING_PARTIAL: "A funding scan failed: links for that wallet are not established.",
    N_TRADES_PARTIAL: "Trade pages were incomplete for part of the crash window.",
    N_PRE_START_CRASH: "The price was already <= 50% of the reference before the policy started: that crash "
                       "began before the cover and is not covered.",
    N_PRICE_AT_QUOTE: "The price at quote was below the reference: the price trigger is measured against the "
                      "price at quote.",
    N_PRE_START_DRAIN: "Pool reserves were already drained >= 50% before the policy started: that drain is not "
                       "covered.",
}

SOL_MINT = "So11111111111111111111111111111111111111112"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDT_MINT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
STABLE_MINTS = (USDC_MINT, USDT_MINT)

ATTRIBUTION = {"text": "Data by CoinGecko API (on-chain data by GeckoTerminal)",
               "url": "https://www.coingecko.com/en/api"}


def rules_table() -> dict[str, int | str]:
    """Every public constant of this rule set (published in docs and evidence digests)."""
    return {k: v for k, v in globals().items()
            if k.isupper() and isinstance(v, (int, str)) and not k.startswith("N_")}
