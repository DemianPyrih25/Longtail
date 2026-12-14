//! Checked share and cap math (CONTRACTS section 4).

use anchor_lang::prelude::*;

use crate::constants::*;
use crate::error::LifelineError;

fn to_u64(v: u128) -> Result<u64> {
    u64::try_from(v).map_err(|_| error!(LifelineError::MathOverflow))
}

/// shares = amount * (total_shares + 1e6) / (total_assets + 1), rounded down.
pub fn shares_for_deposit(amount: u64, total_assets: u64, total_shares: u64) -> Result<u64> {
    let num = (amount as u128)
        .checked_mul((total_shares as u128).checked_add(VIRTUAL_SHARES).ok_or(LifelineError::MathOverflow)?)
        .ok_or(LifelineError::MathOverflow)?;
    let den = (total_assets as u128)
        .checked_add(VIRTUAL_ASSETS)
        .ok_or(LifelineError::MathOverflow)?;
    to_u64(num / den)
}

/// amount = shares * (total_assets + 1) / (total_shares + 1e6), rounded down.
pub fn assets_for_shares(shares: u64, total_assets: u64, total_shares: u64) -> Result<u64> {
    let num = (shares as u128)
        .checked_mul((total_assets as u128).checked_add(VIRTUAL_ASSETS).ok_or(LifelineError::MathOverflow)?)
        .ok_or(LifelineError::MathOverflow)?;
    let den = (total_shares as u128)
        .checked_add(VIRTUAL_SHARES)
        .ok_or(LifelineError::MathOverflow)?;
    to_u64(num / den)
}

/// amount * bps / 10_000, rounded down.
pub fn bps_of(amount: u64, bps: u16) -> Result<u64> {
    let v = (amount as u128)
        .checked_mul(bps as u128)
        .ok_or(LifelineError::MathOverflow)?
        / BPS_DENOM;
    to_u64(v)
}

pub fn add(a: u64, b: u64) -> Result<u64> {
    a.checked_add(b).ok_or_else(|| error!(LifelineError::MathOverflow))
}

pub fn sub(a: u64, b: u64) -> Result<u64> {
    a.checked_sub(b).ok_or_else(|| error!(LifelineError::MathOverflow))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn first_deposit_gets_1e6_shares_per_usdc_unit() {
        assert_eq!(shares_for_deposit(1_000_000, 0, 0).unwrap(), 1_000_000_000_000);
        assert_eq!(assets_for_shares(1_000_000_000_000, 1_000_000, 1_000_000_000_000).unwrap(), 1_000_000);
    }

    #[test]
    fn donation_does_not_steal_from_next_depositor() {
        // attacker deposits 1 unit, then "donates" 1e9 to total_assets (premium-like growth)
        let s1 = shares_for_deposit(1, 0, 0).unwrap();
        let ta = 1 + 1_000_000_000u64;
        let s2 = shares_for_deposit(1_000_000, ta, s1).unwrap();
        assert!(s2 > 0);
    }

    #[test]
    fn bps() {
        assert_eq!(bps_of(1_000_000, 1_000).unwrap(), 100_000);
        assert_eq!(bps_of(u64::MAX, 10_000).unwrap(), u64::MAX);
    }
}
