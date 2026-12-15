use anchor_lang::prelude::*;

/// `["config"]`
#[account]
#[derive(InitSpace)]
pub struct Config {
    pub admin: Pubkey,
    pub pricing_key: Pubkey,
    pub settler_key: Pubkey,
    pub usdc_mint: Pubkey,
    /// USDC token account receiving the protocol fee.
    pub treasury: Pubkey,
    pub protocol_fee_bps: u16,
    pub max_quote_ttl_secs: i64,
    pub expire_grace_secs: i64,
    pub paused: bool,
    pub bump: u8,
}

/// `["vault", tier]`
#[account]
#[derive(InitSpace)]
pub struct Vault {
    pub tier: u8,
    /// USDC token account PDA `["vault_usdc", vault]`, authority = this Vault PDA.
    pub usdc_vault: Pubkey,
    pub total_assets: u64,
    pub total_shares: u64,
    pub locked: u64,
    pub max_utilization_bps: u16,
    pub per_token_cap_usdc: u64,
    pub per_policy_max_usdc: u64,
    pub daily_cap_bps_of_assets: u16,
    pub day_index: i64,
    pub day_sold: u64,
    pub bump: u8,
    pub usdc_vault_bump: u8,
    /// Covers decided PAYOUT but not yet claimed. Already removed from `total_assets` and `locked`
    /// at settlement, so share prices are post-loss immediately. Token balance of `usdc_vault`
    /// == total_assets + pending_payouts (plus rounding dust).
    pub pending_payouts: u64,
}

/// `["position", vault, owner]`
#[account]
#[derive(InitSpace)]
pub struct Position {
    pub owner: Pubkey,
    pub vault: Pubkey,
    pub shares: u64,
    pub bump: u8,
    /// Unix time of the latest deposit into this position; withdraw requires
    /// now >= last_deposit_ts + WITHDRAW_COOLDOWN_SECS (no just-in-time premium capture).
    pub last_deposit_ts: i64,
}

/// `["exposure", vault, token_mint]`
#[account]
#[derive(InitSpace)]
pub struct TokenExposure {
    pub open_cover: u64,
    pub vault: Pubkey,
    pub token_mint: Pubkey,
    pub bump: u8,
}

/// `["policy", quote_id]`
#[account]
#[derive(InitSpace)]
pub struct Policy {
    pub quote_id: [u8; 16],
    pub buyer: Pubkey,
    pub token_mint: Pubkey,
    pub vault: Pubkey,
    pub cover: u64,
    pub premium: u64,
    pub start_ts: i64,
    pub end_ts: i64,
    pub terms_commit: [u8; 32],
    pub model_version: u32,
    pub flags: u8,
    /// 0 Active, 1 Payout, 2 NoEvent, 3 Refused, 4 Claimed, 5 Expired.
    pub status: u8,
    pub verdict_code: u16,
    pub rule_version: u32,
    pub evidence_commit: [u8; 32],
    pub decided_at: i64,
    pub bump: u8,
    /// Premium net of the protocol fee (what the vault received; refunded on `expire`).
    pub premium_net: u64,
}

/// `["book", seq u64 LE]`
#[account]
#[derive(InitSpace)]
pub struct BookCommit {
    pub seq: u64,
    pub root: [u8; 32],
    pub count: u32,
    pub from_ts: i64,
    pub to_ts: i64,
    /// 1 quotes, 2 policies, 3 verdicts.
    pub kind: u8,
    pub committer: Pubkey,
    pub committed_at: i64,
    pub bump: u8,
}

// ---- P1 creator bonds (docs/CONTRACTS.md section 8). New accounts only; the ones above are unchanged. ----

/// `["bond", token_mint]`: first-loss capital posted against one covered token.
#[account]
#[derive(InitSpace)]
pub struct Bond {
    /// Mainnet mint of the covered token (seed).
    pub token_mint: Pubkey,
    /// Wallet that posted the bond; the only one that may top it up or withdraw. Taken over by the next
    /// poster only when the bond is empty (amount == 0 and reserved == 0).
    pub owner: Pubkey,
    /// USDC token account PDA `["bond_usdc", bond]`, authority = this Bond PDA.
    pub bond_usdc: Pubkey,
    /// USDC held for first loss (posted - withdrawn - paid to vaults).
    pub amount: u64,
    /// Part of `amount` reserved by open bonded policies (sum of BondCover.amount with status Reserved).
    pub reserved: u64,
    /// Cumulative USDC paid from the bond to vaults on PAYOUT verdicts.
    pub paid_total: u64,
    /// Cumulative USDC posted.
    pub posted_total: u64,
    /// Unix time of the latest `post_bond` (withdraw cooldown anchor).
    pub last_post_ts: i64,
    pub bump: u8,
    pub bond_usdc_bump: u8,
}

/// `["bond_cover", policy]`: the bond's first-loss share of one policy, fixed at purchase.
#[account]
#[derive(InitSpace)]
pub struct BondCover {
    pub policy: Pubkey,
    pub bond: Pubkey,
    pub vault: Pubkey,
    /// min(cover, bond free capital at purchase): what the bond pays first on PAYOUT.
    pub amount: u64,
    /// 0 Reserved, 1 Paid (moved to the vault on PAYOUT), 2 Released (back to free bond capital).
    pub status: u8,
    pub resolved_at: i64,
    pub bump: u8,
}
