"""Premium formula and model-level refusal thresholds (pure functions, raw USDC units).

    rate_net   = [ h_mean * (1 + ADVERSE_LOAD) + CAPITAL_CHARGE_K * (h_upper - h_mean) ] * M_sig
    premium    = max( cover * rate_net / (1 - PROTOCOL_FEE), MIN_PREMIUM )   rounded UP to 0.01 USDC
    fee        = premium * PROTOCOL_FEE_BPS / 10_000 (rounded down; inside the premium, to the treasury)
    to vault   = premium - fee

Refusals: h_upper > UNC_MAX -> 2001 Q_UNCERTAIN; premium / cover > MAX_RATE -> 2002 Q_PRICE_TOO_HIGH.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass

USDC = 1_000_000
ADVERSE_LOAD = 0.5            # buyers choose when to buy: assume they are 50% riskier than a random pool-day
CAPITAL_CHARGE_K = 0.25       # charge 25% of the gap between the 95% upper bound and the mean
PROTOCOL_FEE_BPS = 1_000      # 10%, inside the premium (Config.protocol_fee_bps default)
MIN_PREMIUM_RAW = 500_000     # 0.50 USDC
PREMIUM_TICK_RAW = 10_000     # premiums are whole cents
UNC_MAX = 0.05                # refuse when the 95% upper bound of the daily hazard exceeds 5%
MAX_RATE = 0.04               # refuse when the premium exceeds 4% of cover
MIN_COVER_RAW = 25 * USDC     # 4011 Q_CAP_MIN_COVER
MAX_COVER_RAW = 1_000 * USDC  # 4002 Q_CAP_POLICY_MAX (demo vault per-policy maximum)

CONSTANTS = {
    "ADVERSE_LOAD": ADVERSE_LOAD, "CAPITAL_CHARGE_K": CAPITAL_CHARGE_K, "PROTOCOL_FEE_BPS": PROTOCOL_FEE_BPS,
    "MIN_PREMIUM_USDC": MIN_PREMIUM_RAW / USDC, "PREMIUM_TICK_USDC": PREMIUM_TICK_RAW / USDC, "UNC_MAX": UNC_MAX,
    "MAX_RATE": MAX_RATE, "MIN_COVER_USDC": MIN_COVER_RAW / USDC, "MAX_COVER_USDC": MAX_COVER_RAW / USDC,
}


@dataclass
class Premium:
    cover_raw: int
    hazard_mean: float
    hazard_upper: float
    signal_multiplier: float
    risk_rate: float            # h_mean * (1 + ADVERSE_LOAD)
    capital_rate: float         # CAPITAL_CHARGE_K * (h_upper - h_mean)
    net_rate: float             # (risk + capital) * M_sig
    gross_rate: float           # premium / cover after fee gross-up, floor and rounding
    premium_raw: int
    fee_raw: int
    vault_raw: int
    floor_binds: bool
    refuse_code: int | None

    def to_dict(self) -> dict:
        return asdict(self)


def compute(cover_raw: int, hazard_mean: float, hazard_upper: float, signal_multiplier: float = 1.0) -> Premium:
    if cover_raw <= 0:
        raise ValueError("cover must be positive")
    if signal_multiplier < 1.0:
        raise ValueError("signal multiplier must be >= 1 (signals only raise the price)")
    if not (0 <= hazard_mean <= hazard_upper <= 1):
        raise ValueError("need 0 <= mean <= upper <= 1")
    risk = hazard_mean * (1 + ADVERSE_LOAD)
    cap = CAPITAL_CHARGE_K * (hazard_upper - hazard_mean)
    net_rate = (risk + cap) * signal_multiplier
    gross = cover_raw * net_rate / (1 - PROTOCOL_FEE_BPS / 10_000)
    floor_binds = gross < MIN_PREMIUM_RAW
    raw = max(gross, MIN_PREMIUM_RAW)
    premium_raw = int(math.ceil(raw / PREMIUM_TICK_RAW - 1e-9)) * PREMIUM_TICK_RAW     # ceil to whole cents
    fee_raw = premium_raw * PROTOCOL_FEE_BPS // 10_000
    gross_rate = premium_raw / cover_raw
    refuse = None
    if hazard_upper > UNC_MAX:
        refuse = 2001
    elif gross_rate > MAX_RATE:
        refuse = 2002
    return Premium(cover_raw, hazard_mean, hazard_upper, signal_multiplier, risk, cap, net_rate, gross_rate,
                   premium_raw, fee_raw, premium_raw - fee_raw, floor_binds, refuse)
