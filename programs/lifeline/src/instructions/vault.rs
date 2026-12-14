use anchor_lang::prelude::*;
use anchor_spl::token::{self, Token, TokenAccount, Transfer};

use crate::constants::*;
use crate::error::LifelineError;
use crate::events::*;
use crate::math;
use crate::state::*;

#[derive(Accounts)]
pub struct Deposit<'info> {
    #[account(mut)]
    pub owner: Signer<'info>,
    #[account(seeds = [CONFIG_SEED], bump = config.bump)]
    pub config: Box<Account<'info, Config>>,
    #[account(mut, seeds = [VAULT_SEED, &[vault.tier]], bump = vault.bump)]
    pub vault: Box<Account<'info, Vault>>,
    #[account(mut, address = vault.usdc_vault @ LifelineError::WrongVault)]
    pub vault_usdc: Box<Account<'info, TokenAccount>>,
    #[account(
        init_if_needed,
        payer = owner,
        space = Position::DISCRIMINATOR.len() + Position::INIT_SPACE,
        seeds = [POSITION_SEED, vault.key().as_ref(), owner.key().as_ref()],
        bump
    )]
    pub position: Box<Account<'info, Position>>,
    #[account(
        mut,
        constraint = owner_usdc.mint == config.usdc_mint @ LifelineError::WrongMint,
        constraint = owner_usdc.owner == owner.key() @ LifelineError::Unauthorized
    )]
    pub owner_usdc: Box<Account<'info, TokenAccount>>,
    pub token_program: Program<'info, Token>,
    pub system_program: Program<'info, System>,
}

pub fn deposit(ctx: Context<Deposit>, amount: u64) -> Result<()> {
    require!(!ctx.accounts.config.paused, LifelineError::Paused);
    require!(amount > 0, LifelineError::ZeroAmount);
    let vault = &ctx.accounts.vault;
    let shares = math::shares_for_deposit(amount, vault.total_assets, vault.total_shares)?;
    require!(shares > 0, LifelineError::ZeroAmount);

    token::transfer(
        CpiContext::new(
            ctx.accounts.token_program.key(),
            Transfer {
                from: ctx.accounts.owner_usdc.to_account_info(),
                to: ctx.accounts.vault_usdc.to_account_info(),
                authority: ctx.accounts.owner.to_account_info(),
            },
        ),
        amount,
    )?;

    let vault_key = ctx.accounts.vault.key();
    let owner_key = ctx.accounts.owner.key();
    let vault = &mut ctx.accounts.vault;
    vault.total_assets = math::add(vault.total_assets, amount)?;
    vault.total_shares = math::add(vault.total_shares, shares)?;

    let pos = &mut ctx.accounts.position;
    if pos.owner == Pubkey::default() {
        pos.owner = owner_key;
        pos.vault = vault_key;
        pos.bump = ctx.bumps.position;
    }
    pos.shares = math::add(pos.shares, shares)?;
    // Any deposit restarts the cooldown for the whole position (conservative and simple).
    pos.last_deposit_ts = Clock::get()?.unix_timestamp;

    emit!(Deposited { vault: vault_key, owner: owner_key, amount, shares });
    Ok(())
}

#[derive(Accounts)]
pub struct Withdraw<'info> {
    #[account(mut)]
    pub owner: Signer<'info>,
    #[account(seeds = [CONFIG_SEED], bump = config.bump)]
    pub config: Box<Account<'info, Config>>,
    #[account(mut, seeds = [VAULT_SEED, &[vault.tier]], bump = vault.bump)]
    pub vault: Box<Account<'info, Vault>>,
    #[account(mut, address = vault.usdc_vault @ LifelineError::WrongVault)]
    pub vault_usdc: Box<Account<'info, TokenAccount>>,
    #[account(
        mut,
        seeds = [POSITION_SEED, vault.key().as_ref(), owner.key().as_ref()],
        bump = position.bump,
        constraint = position.owner == owner.key() @ LifelineError::Unauthorized
    )]
    pub position: Box<Account<'info, Position>>,
    #[account(
        mut,
        constraint = owner_usdc.mint == config.usdc_mint @ LifelineError::WrongMint,
        constraint = owner_usdc.owner == owner.key() @ LifelineError::Unauthorized
    )]
    pub owner_usdc: Box<Account<'info, TokenAccount>>,
    pub token_program: Program<'info, Token>,
}

pub fn withdraw(ctx: Context<Withdraw>, shares: u64) -> Result<()> {
    require!(shares > 0, LifelineError::ZeroAmount);
    require!(ctx.accounts.position.shares >= shares, LifelineError::InsufficientShares);
    let now = Clock::get()?.unix_timestamp;
    let unlock_at = ctx
        .accounts
        .position
        .last_deposit_ts
        .checked_add(WITHDRAW_COOLDOWN_SECS)
        .ok_or(LifelineError::MathOverflow)?;
    require!(now >= unlock_at, LifelineError::TooEarly);
    // Share price uses total_assets, which already excludes covers decided PAYOUT (pending_payouts),
    // so nobody can exit at a pre-loss NAV between settle_policy and claim.
    let vault = &ctx.accounts.vault;
    let amount = math::assets_for_shares(shares, vault.total_assets, vault.total_shares)?;
    require!(amount > 0, LifelineError::ZeroAmount);
    let free = math::sub(vault.total_assets, vault.locked)?;
    require!(amount <= free, LifelineError::InsufficientFreeCapital);

    let tier = [vault.tier];
    let bump = [vault.bump];
    let seeds: &[&[u8]] = &[VAULT_SEED, &tier, &bump];
    token::transfer(
        CpiContext::new_with_signer(
            ctx.accounts.token_program.key(),
            Transfer {
                from: ctx.accounts.vault_usdc.to_account_info(),
                to: ctx.accounts.owner_usdc.to_account_info(),
                authority: ctx.accounts.vault.to_account_info(),
            },
            &[seeds],
        ),
        amount,
    )?;

    let vault_key = ctx.accounts.vault.key();
    let vault = &mut ctx.accounts.vault;
    vault.total_assets = math::sub(vault.total_assets, amount)?;
    vault.total_shares = math::sub(vault.total_shares, shares)?;
    let pos = &mut ctx.accounts.position;
    pos.shares = math::sub(pos.shares, shares)?;

    emit!(Withdrawn { vault: vault_key, owner: ctx.accounts.owner.key(), amount, shares });
    Ok(())
}
