//! Lifeline: parametric 24h rug cover for long-tail Solana tokens (hackathon build).
//! Normative spec: docs/CONTRACTS.md sections 3-5.
#![allow(unexpected_cfgs)]

use anchor_lang::prelude::*;

pub mod constants;
pub mod error;
pub mod events;
pub mod instructions;
pub mod math;
pub mod sig;
pub mod state;

use instructions::*;

declare_id!("FqqS8sjGb2Durn8z1z115DK4AzD9RuScwjZM4axdU2T2");

#[program]
pub mod lifeline {
    use super::*;

    pub fn initialize_config(
        ctx: Context<InitializeConfig>,
        pricing_key: Pubkey,
        settler_key: Pubkey,
        protocol_fee_bps: u16,
    ) -> Result<()> {
        instructions::admin::initialize_config(ctx, pricing_key, settler_key, protocol_fee_bps)
    }

    pub fn update_config(ctx: Context<UpdateConfig>, update: ConfigUpdate) -> Result<()> {
        instructions::admin::update_config(ctx, update)
    }

    pub fn create_vault(ctx: Context<CreateVault>, tier: u8, params: VaultParams) -> Result<()> {
        instructions::admin::create_vault(ctx, tier, params)
    }

    pub fn deposit(ctx: Context<Deposit>, amount: u64) -> Result<()> {
        instructions::vault::deposit(ctx, amount)
    }

    pub fn withdraw(ctx: Context<Withdraw>, shares: u64) -> Result<()> {
        instructions::vault::withdraw(ctx, shares)
    }

    #[allow(clippy::too_many_arguments)]
    pub fn buy_policy(
        ctx: Context<BuyPolicy>,
        quote_id: [u8; 16],
        cover: u64,
        premium: u64,
        window_secs: u32,
        issued_at: i64,
        expires_at: i64,
        terms_commit: [u8; 32],
        flags: u8,
        model_version: u32,
    ) -> Result<()> {
        instructions::policy::buy_policy(
            ctx,
            quote_id,
            cover,
            premium,
            window_secs,
            issued_at,
            expires_at,
            terms_commit,
            flags,
            model_version,
        )
    }

    pub fn settle_policy(
        ctx: Context<SettlePolicy>,
        verdict: u8,
        code: u16,
        rule_version: u32,
        decided_at: i64,
        evidence_commit: [u8; 32],
    ) -> Result<()> {
        instructions::policy::settle_policy(ctx, verdict, code, rule_version, decided_at, evidence_commit)
    }

    pub fn claim(ctx: Context<Claim>) -> Result<()> {
        instructions::policy::claim(ctx)
    }

    pub fn expire(ctx: Context<Expire>) -> Result<()> {
        instructions::policy::expire(ctx)
    }

    pub fn commit_book(
        ctx: Context<CommitBook>,
        seq: u64,
        root: [u8; 32],
        count: u32,
        from_ts: i64,
        to_ts: i64,
        kind: u8,
    ) -> Result<()> {
        instructions::book::commit_book(ctx, seq, root, count, from_ts, to_ts, kind)
    }

    // ---- P1 creator bonds (docs/CONTRACTS.md section 8), appended ----

    pub fn post_bond(ctx: Context<PostBond>, amount: u64) -> Result<()> {
        instructions::bond::post_bond(ctx, amount)
    }

    pub fn withdraw_bond(ctx: Context<WithdrawBond>, amount: u64) -> Result<()> {
        instructions::bond::withdraw_bond(ctx, amount)
    }

    #[allow(clippy::too_many_arguments)]
    pub fn buy_policy_bonded(
        ctx: Context<BuyPolicyBonded>,
        quote_id: [u8; 16],
        cover: u64,
        premium: u64,
        window_secs: u32,
        issued_at: i64,
        expires_at: i64,
        terms_commit: [u8; 32],
        flags: u8,
        model_version: u32,
    ) -> Result<()> {
        instructions::bond::buy_policy_bonded(
            ctx,
            quote_id,
            cover,
            premium,
            window_secs,
            issued_at,
            expires_at,
            terms_commit,
            flags,
            model_version,
        )
    }

    pub fn resolve_bond(ctx: Context<ResolveBond>) -> Result<()> {
        instructions::bond::resolve_bond(ctx)
    }
}
