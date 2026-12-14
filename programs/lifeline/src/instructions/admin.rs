use anchor_lang::prelude::*;
use anchor_spl::token::{Mint, Token, TokenAccount};

use crate::constants::*;
use crate::error::LifelineError;
use crate::state::*;

#[derive(Accounts)]
pub struct InitializeConfig<'info> {
    #[account(mut)]
    pub admin: Signer<'info>,
    #[account(
        init,
        payer = admin,
        space = Config::DISCRIMINATOR.len() + Config::INIT_SPACE,
        seeds = [CONFIG_SEED],
        bump
    )]
    pub config: Account<'info, Config>,
    pub usdc_mint: Account<'info, Mint>,
    #[account(constraint = treasury.mint == usdc_mint.key() @ LifelineError::WrongMint)]
    pub treasury: Account<'info, TokenAccount>,
    /// CHECK: this program's ProgramData account (BPF upgradeable loader, seeds = [program_id]);
    /// address and owner are checked here, the upgrade authority in `upgrade_authority_is`. Only the
    /// upgrade authority may create the Config, so nobody can front-run initialize_config after a deploy.
    /// Parsed by hand (bincode layout: u32 tag = 3, u64 slot, Option<Pubkey>) to keep serde out of the .so.
    #[account(
        seeds = [crate::ID.as_ref()],
        bump,
        seeds::program = anchor_lang::solana_program::bpf_loader_upgradeable::ID,
        owner = anchor_lang::solana_program::bpf_loader_upgradeable::ID @ LifelineError::Unauthorized,
        constraint = upgrade_authority_is(&program_data, &admin.key()) @ LifelineError::Unauthorized
    )]
    pub program_data: UncheckedAccount<'info>,
    pub system_program: Program<'info, System>,
}

/// True iff `acc` is a ProgramData account whose upgrade authority is `Some(who)`.
fn upgrade_authority_is(acc: &AccountInfo, who: &Pubkey) -> bool {
    let Ok(d) = acc.try_borrow_data() else { return false };
    d.len() >= 45 && d[0..4] == 3u32.to_le_bytes() && d[12] == 1 && d[13..45] == who.to_bytes()
}

pub fn initialize_config(
    ctx: Context<InitializeConfig>,
    pricing_key: Pubkey,
    settler_key: Pubkey,
    protocol_fee_bps: u16,
) -> Result<()> {
    require!(protocol_fee_bps <= MAX_PROTOCOL_FEE_BPS, LifelineError::BadParam);
    let c = &mut ctx.accounts.config;
    c.admin = ctx.accounts.admin.key();
    c.pricing_key = pricing_key;
    c.settler_key = settler_key;
    c.usdc_mint = ctx.accounts.usdc_mint.key();
    c.treasury = ctx.accounts.treasury.key();
    c.protocol_fee_bps = protocol_fee_bps;
    c.max_quote_ttl_secs = DEFAULT_MAX_QUOTE_TTL_SECS;
    c.expire_grace_secs = DEFAULT_EXPIRE_GRACE_SECS;
    c.paused = false;
    c.bump = ctx.bumps.config;
    Ok(())
}

/// Every field is optional; `None` keeps the current value.
#[derive(AnchorSerialize, AnchorDeserialize, Clone, Default)]
pub struct ConfigUpdate {
    pub admin: Option<Pubkey>,
    pub pricing_key: Option<Pubkey>,
    pub settler_key: Option<Pubkey>,
    pub protocol_fee_bps: Option<u16>,
    pub max_quote_ttl_secs: Option<i64>,
    pub expire_grace_secs: Option<i64>,
    pub paused: Option<bool>,
}

#[derive(Accounts)]
pub struct UpdateConfig<'info> {
    pub admin: Signer<'info>,
    #[account(
        mut,
        seeds = [CONFIG_SEED],
        bump = config.bump,
        constraint = config.admin == admin.key() @ LifelineError::Unauthorized
    )]
    pub config: Account<'info, Config>,
}

pub fn update_config(ctx: Context<UpdateConfig>, u: ConfigUpdate) -> Result<()> {
    let c = &mut ctx.accounts.config;
    if let Some(fee) = u.protocol_fee_bps {
        require!(fee <= MAX_PROTOCOL_FEE_BPS, LifelineError::BadParam);
        c.protocol_fee_bps = fee;
    }
    if let Some(ttl) = u.max_quote_ttl_secs {
        require!(ttl > 0, LifelineError::BadParam);
        require!(ttl <= QUOTE_TTL_HARD_MAX_SECS, LifelineError::QuoteTtlTooLong);
        c.max_quote_ttl_secs = ttl;
    }
    if let Some(g) = u.expire_grace_secs {
        require!((0..=MAX_EXPIRE_GRACE_SECS).contains(&g), LifelineError::BadParam);
        c.expire_grace_secs = g;
    }
    if let Some(k) = u.pricing_key {
        c.pricing_key = k;
    }
    if let Some(k) = u.settler_key {
        c.settler_key = k;
    }
    if let Some(a) = u.admin {
        c.admin = a;
    }
    if let Some(p) = u.paused {
        c.paused = p;
    }
    Ok(())
}

#[derive(AnchorSerialize, AnchorDeserialize, Clone, Copy)]
pub struct VaultParams {
    pub max_utilization_bps: u16,
    pub per_token_cap_usdc: u64,
    pub per_policy_max_usdc: u64,
    pub daily_cap_bps_of_assets: u16,
}

#[derive(Accounts)]
#[instruction(tier: u8)]
pub struct CreateVault<'info> {
    #[account(mut)]
    pub admin: Signer<'info>,
    #[account(
        seeds = [CONFIG_SEED],
        bump = config.bump,
        constraint = config.admin == admin.key() @ LifelineError::Unauthorized
    )]
    pub config: Account<'info, Config>,
    #[account(
        init,
        payer = admin,
        space = Vault::DISCRIMINATOR.len() + Vault::INIT_SPACE,
        seeds = [VAULT_SEED, &[tier]],
        bump
    )]
    pub vault: Account<'info, Vault>,
    #[account(
        init,
        payer = admin,
        seeds = [VAULT_USDC_SEED, vault.key().as_ref()],
        bump,
        token::mint = usdc_mint,
        token::authority = vault,
    )]
    pub vault_usdc: Account<'info, TokenAccount>,
    #[account(address = config.usdc_mint @ LifelineError::WrongMint)]
    pub usdc_mint: Account<'info, Mint>,
    pub token_program: Program<'info, Token>,
    pub system_program: Program<'info, System>,
}

pub fn create_vault(ctx: Context<CreateVault>, tier: u8, p: VaultParams) -> Result<()> {
    require!(tier == TIER_CORE || tier == TIER_FRONTIER, LifelineError::BadParam);
    require!(p.max_utilization_bps <= 10_000, LifelineError::BadParam);
    require!(p.daily_cap_bps_of_assets <= 10_000, LifelineError::BadParam);
    let v = &mut ctx.accounts.vault;
    v.tier = tier;
    v.usdc_vault = ctx.accounts.vault_usdc.key();
    v.total_assets = 0;
    v.total_shares = 0;
    v.locked = 0;
    v.max_utilization_bps = p.max_utilization_bps;
    v.per_token_cap_usdc = p.per_token_cap_usdc;
    v.per_policy_max_usdc = p.per_policy_max_usdc;
    v.daily_cap_bps_of_assets = p.daily_cap_bps_of_assets;
    v.day_index = 0;
    v.day_sold = 0;
    v.pending_payouts = 0;
    v.bump = ctx.bumps.vault;
    v.usdc_vault_bump = ctx.bumps.vault_usdc;
    Ok(())
}
