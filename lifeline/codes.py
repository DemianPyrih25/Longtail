"""Single source of verdict / refusal / delay codes (docs/CONTRACTS.md section 5).

Numbers are normative and shared with `programs/lifeline/src/constants.rs` (range checks only).
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum


class VerdictKind(IntEnum):
    """Verdict byte in LIFELINE_VERDICT_V1 (offset 115)."""
    PAYOUT = 1
    NO_EVENT = 2
    REFUSE = 3
    DELAY = 4


class PolicyStatus(IntEnum):
    """Policy.status onchain (CONTRACTS section 4)."""
    ACTIVE = 0
    PAYOUT = 1
    NO_EVENT = 2
    REFUSED = 3
    CLAIMED = 4
    EXPIRED = 5


@dataclass(frozen=True)
class Code:
    num: int
    name: str
    kind: str          # "refuse" | "delay" | "quote"
    text: str          # plain-English explanation shown to users


_ALL: list[Code] = [
    # REFUSE (settlement)
    Code(201, "R_DOMINANT_SELLER", "refuse",
         "One wallet made more than 50% of the sell volume in the crash window."),
    Code(202, "R_SELF_DEALING", "refuse",
         "The seller behind the crash is the policy buyer, or was funded by the buyer or the creator one hop away."),
    Code(203, "R_CROSS_POOL_DIVERGENCE", "refuse",
         "The crash appears in one pool but not in the token's other pools."),
    Code(204, "R_SPIKE_AND_REVERT", "refuse",
         "The trigger rests on an isolated spike that reverted on the next trades."),
    Code(205, "R_ANOMALOUS_ONLY", "refuse",
         "The trigger rests only on trades flagged as anomalous."),
    Code(301, "R_INELIGIBLE_BUYER", "refuse",
         "The buyer was not eligible for cover on this token (insider, creator or top holder)."),
    Code(302, "R_POSITION_EXITED", "refuse",
         "The buyer no longer held the covered position when the trigger fired."),
    # DELAY
    Code(401, "D_DATA_LATE", "delay", "Market data for the window is not complete yet; retrying."),
    Code(402, "D_TRIGGER_PENDING", "delay", "A trigger candidate is waiting for confirmation; retrying."),
    Code(403, "D_COVERAGE_LOW", "delay", "Too few clean hourly prices to decide yet; retrying."),
    Code(404, "D_SOURCE_ERROR", "delay", "A data source returned an error; retrying."),
    Code(410, "D_RESERVE_GAP", "delay", "Pool reserve samples have a gap; retrying."),
    # Quote refusals (offchain only)
    Code(1001, "Q_TOO_YOUNG", "quote", "The token is younger than 7 days."),
    Code(1002, "Q_TOO_QUIET", "quote", "The token's 3-day median daily volume is below $1,000."),
    Code(1003, "Q_NOT_LONG_TAIL", "quote", "Not a long-tail token (stablecoin, bridged major or tokenized asset)."),
    Code(1004, "Q_MINT_OR_FREEZE_AUTHORITY", "quote", "The token still has an active mint or freeze authority."),
    Code(1008, "Q_NO_POOLS", "quote", "No usable liquidity pools were found for the token."),
    Code(1101, "Q_BUYER_INSIDER", "quote", "The buyer is the creator or a top holder of the token."),
    Code(1103, "Q_NO_HOLDINGS", "quote", "The buyer does not hold the token."),
    Code(2001, "Q_UNCERTAIN", "quote", "The model is too uncertain about this token (upper bound too high)."),
    Code(2002, "Q_PRICE_TOO_HIGH", "quote", "The risk is too high: the premium would exceed the allowed maximum."),
    Code(3001, "Q_SIGNAL_CONCENTRATION", "quote", "Top-holder concentration is too high."),
    Code(3003, "Q_SIGNAL_CREATOR_SELLING", "quote", "The creator or top holders are selling right now."),
    Code(3005, "Q_SIGNAL_ANOMALOUS_TRADES", "quote", "Too many recent trades are flagged as anomalous."),
    Code(3006, "Q_SIGNAL_RESERVE_DRAIN", "quote", "The main pools' reserves are draining."),
    Code(4001, "Q_CAP_HOLDINGS", "quote", "Cover exceeds the value of the buyer's holdings."),
    Code(4002, "Q_CAP_POLICY_MAX", "quote", "Cover exceeds the per-policy maximum."),
    Code(4006, "Q_CAP_TOKEN", "quote", "The per-token exposure cap is exhausted."),
    Code(4008, "Q_CAP_VAULT_DAILY", "quote", "The vault's daily sales cap is exhausted."),
    Code(4009, "Q_CAP_VAULT_UTILIZATION", "quote", "The vault's capital is fully utilized."),
    Code(4011, "Q_CAP_MIN_COVER", "quote", "Cover is below the minimum."),
    Code(5001, "Q_DATA_STALE", "quote", "Market data for the token is stale."),
    Code(5002, "Q_DATA_UNAVAILABLE", "quote", "Market data for the token is unavailable."),
]

BY_NUM: dict[int, Code] = {c.num: c for c in _ALL}
BY_NAME: dict[str, Code] = {c.name: c for c in _ALL}

REFUSE_RANGE = range(200, 400)
DELAY_RANGE = range(400, 500)


def code(ref: int | str) -> Code:
    """Look up a code by number or name. Raises KeyError for unknown codes."""
    if isinstance(ref, str):
        if ref.isdigit():
            return BY_NUM[int(ref)]
        return BY_NAME[ref]
    return BY_NUM[int(ref)]


def describe(ref: int | str | None) -> str:
    if ref in (None, 0, "0", ""):
        return ""
    try:
        c = code(ref)  # type: ignore[arg-type]
        return f"{c.num} {c.name}: {c.text}"
    except KeyError:
        return f"{ref}: unknown code"


def check_verdict_code(verdict: int, num: int) -> None:
    """Same range rules as the program's settle_policy (CONTRACTS section 3.2)."""
    v = VerdictKind(verdict)
    if v in (VerdictKind.PAYOUT, VerdictKind.NO_EVENT):
        ok = num == 0
    elif v is VerdictKind.REFUSE:
        ok = num in REFUSE_RANGE
    else:
        ok = num in DELAY_RANGE
    if not ok:
        raise ValueError(f"code {num} not valid for verdict {v.name}")
