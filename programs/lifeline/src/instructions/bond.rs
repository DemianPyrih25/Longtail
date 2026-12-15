//! P1 creator bonds (docs/CONTRACTS.md section 8): first-loss USDC posted against one covered token.
//!
//! - `post_bond` / `withdraw_bond`: the bond owner adds capital, or takes out the part not reserved by open
//!   bonded policies once the cooldown since the latest post has passed.
//! - `buy_policy_bonded`: `buy_policy` (same instruction data, same signed quote, flag BONDED required) that
//!   also reserves min(cover, bond free capital) of the bond for this policy in a BondCover account.
//! - `resolve_bond` (permissionless): after the verdict, a PAYOUT moves the reserved share from the bond
//!   into the policy's vault (the bond pays first, the vault pays the rest of the claim); NO_EVENT, REFUSE
//!   and Expired release it back to the bond's free capital.
//!
//! Nothing here changes the P0 accounts or instructions: claim, settle_policy and expire are untouched.

use anchor_lang::prelude::*;
use anchor_spl::token::{self, Mint, Token, TokenAccount, Transfer};

use crate::constants::*;
use crate::error::LifelineError;
use crate::events::*;
use crate::math;
use crate::state::*;

use super::policy::{buy_core, BuyAccounts, BuyArgs};

/// Signs a CPI out of the bond USDC account with the Bond PDA seeds.
fn transfer_from_bond<'info>(
    token_program: &Program<'info, Token>,
    bond: &Account<'info, Bond>,
    from: &Account<'info, TokenAccount>,
    to: &Account<'info, TokenAccount>,
    amount: u64,
) -> Result<()> {
    let bump = [bond.bump];
    let seeds: &[&[u8]] = &[BOND_SEED, bond.token_mint.as_ref(), &bump];
    token::transfer(
        CpiContext::new_with_signer(
            token_program.key(),
            Transfer {
                from: from.to_account_info(),
                to: to.to_account_info(),
                authority: bond.to_account_info(),
            },
            &[seeds],
        ),
        amount,
    )
}

// ---------------------------------------------------------------------------------------------
// post_bond
// ---------------------------------------------------------------------------------------------

#[derive(Accounts)]
pub struct PostBond<'info> {
    #[account(mut)]
    pub poster: Signer<'info>,
    #[account(seeds = [CONFIG_SEED], bump = config.bump)]
    pub config: Box<Account<'info, Config>>,
    /// CHECK: mainnet mint pubkey of the covered token; only its address is used (seed of the Bond).
    pub token_mint: UncheckedAccount<'info>,
    #[account(address = config.usdc_mint @ LifelineError::WrongMint)]
    pub usdc_mint: Box<Account<'info, Mint>>,
    #[account(
        init_if_needed,
        payer = poster,
        space = Bond::DISCRIMINATOR.len() + Bond::INIT_SPACE,
        seeds = [BOND_SEED, token_mint.key().as_ref()],
        bump
    )]
    pub bond: Box<Account<'info, Bond>>,
    #[account(
        init_if_needed,
        payer = poster,
        seeds = [BOND_USDC_SEED, bond.key().as_ref()],
        bump,
        token::mint = usdc_mint,
        token::authority = bond
    )]
    pub bond_usdc: Box<Account<'info, TokenAccount>>,
    #[account(
        mut,
        constraint = poster_usdc.mint == config.usdc_mint @ LifelineError::WrongMint,
        constraint = poster_usdc.owner == poster.key() @ LifelineError::Unauthorized
    )]
    pub poster_usdc: Box<Account<'info, TokenAccount>>,
    pub token_program: Program<'info, Token>,
    pub system_program: Program<'info, System>,
}

pub fn post_bond(ctx: Context<PostBond>, amount: u64) -> Result<()> {
    require!(!ctx.accounts.config.paused, LifelineError::Paused);
    require!(amount >= BOND_MIN_POST_USDC, LifelineError::BondTooSmall);

    let poster = ctx.accounts.poster.key();
    let bond_key = ctx.accounts.bond.key();
    let bond_usdc_key = ctx.accounts.bond_usdc.key();
    let mint_key = ctx.accounts.token_mint.key();
    {
        let b = &mut ctx.accounts.bond;
        if b.owner == Pubkey::default() {
            b.token_mint = mint_key;
            b.bond_usdc = bond_usdc_key;
            b.bump = ctx.bumps.bond;
            b.bond_usdc_bump = ctx.bumps.bond_usdc;
            b.owner = poster;
        } else if b.owner != poster {
            // An empty bond (nothing held, nothing reserved) passes to the next poster, so a squatter
            // cannot hold a token's bond account without keeping capital in it.
            require!(b.amount == 0 && b.reserved == 0, LifelineError::BondNotOwner);
            b.owner = poster;
        }
    }

    token::transfer(
        CpiContext::new(
            ctx.accounts.token_program.key(),
            Transfer {
                from: ctx.accounts.poster_usdc.to_account_info(),
                to: ctx.accounts.bond_usdc.to_account_info(),
                authority: ctx.accounts.poster.to_account_info(),
            },
        ),
        amount,
    )?;

    let now = Clock::get()?.unix_timestamp;
    let b = &mut ctx.accounts.bond;
    b.amount = math::add(b.amount, amount)?;
    b.posted_total = math::add(b.posted_total, amount)?;
    b.last_post_ts = now;

    emit!(BondPosted { bond: bond_key, token_mint: mint_key, owner: poster, amount, bond_amount: b.amount });
    Ok(())
}

// ---------------------------------------------------------------------------------------------
// withdraw_bond
// ---------------------------------------------------------------------------------------------

#[derive(Accounts)]
pub struct WithdrawBond<'info> {
    pub owner: Signer<'info>,
    #[account(seeds = [CONFIG_SEED], bump = config.bump)]
    pub config: Box<Account<'info, Config>>,
    #[account(
        mut,
        seeds = [BOND_SEED, bond.token_mint.as_ref()],
        bump = bond.bump,
        constraint = bond.owner == owner.key() @ LifelineError::BondNotOwner
    )]
    pub bond: Box<Account<'info, Bond>>,
    #[account(mut, address = bond.bond_usdc @ LifelineError::WrongBond)]
    pub bond_usdc: Box<Account<'info, TokenAccount>>,
    #[account(
        mut,
        constraint = owner_usdc.mint == config.usdc_mint @ LifelineError::WrongMint,
        constraint = owner_usdc.owner == owner.key() @ LifelineError::Unauthorized
    )]
    pub owner_usdc: Box<Account<'info, TokenAccount>>,
    pub token_program: Program<'info, Token>,
}

pub fn withdraw_bond(ctx: Context<WithdrawBond>, amount: u64) -> Result<()> {
    require!(amount > 0, LifelineError::ZeroAmount);
    let now = Clock::get()?.unix_timestamp;
    let b = &ctx.accounts.bond;
    let unlock_at = b
        .last_post_ts
        .checked_add(BOND_WITHDRAW_COOLDOWN_SECS)
        .ok_or(LifelineError::MathOverflow)?;
    require!(now >= unlock_at, LifelineError::BondCooldown);
    let free = math::sub(b.amount, b.reserved)?;
    require!(amount <= free, LifelineError::BondLocked);

    transfer_from_bond(
        &ctx.accounts.token_program,
        &ctx.accounts.bond,
        &ctx.accounts.bond_usdc,
        &ctx.accounts.owner_usdc,
        amount,
    )?;

    let bond_key = ctx.accounts.bond.key();
    let b = &mut ctx.accounts.bond;
    b.amount = math::sub(b.amount, amount)?;
    emit!(BondWithdrawn { bond: bond_key, owner: b.owner, amount, bond_amount: b.amount });
    Ok(())
}

// ---------------------------------------------------------------------------------------------
// buy_policy_bonded
// ---------------------------------------------------------------------------------------------

#[derive(Accounts)]
#[instruction(quote_id: [u8; 16])]
pub struct BuyPolicyBonded<'info> {
    #[account(mut)]
    pub buyer: Signer<'info>,
    #[account(seeds = [CONFIG_SEED], bump = config.bump)]
    pub config: Box<Account<'info, Config>>,
    #[account(mut, seeds = [VAULT_SEED, &[vault.tier]], bump = vault.bump)]
    pub vault: Box<Account<'info, Vault>>,
    #[account(mut, address = vault.usdc_vault @ LifelineError::WrongVault)]
    pub vault_usdc: Box<Account<'info, TokenAccount>>,
    /// CHECK: mainnet mint pubkey of the covered token; only its address is used (bound by the quote).
    pub token_mint: UncheckedAccount<'info>,
    #[account(
        init_if_needed,
        payer = buyer,
        space = TokenExposure::DISCRIMINATOR.len() + TokenExposure::INIT_SPACE,
        seeds = [EXPOSURE_SEED, vault.key().as_ref(), token_mint.key().as_ref()],
        bump
    )]
    pub exposure: Box<Account<'info, TokenExposure>>,
    #[account(
        init,
        payer = buyer,
        space = Policy::DISCRIMINATOR.len() + Policy::INIT_SPACE,
        seeds = [POLICY_SEED, quote_id.as_ref()],
        bump
    )]
    pub policy: Box<Account<'info, Policy>>,
    #[account(
        mut,
        constraint = buyer_usdc.mint == config.usdc_mint @ LifelineError::WrongMint,
        constraint = buyer_usdc.owner == buyer.key() @ LifelineError::Unauthorized
    )]
    pub buyer_usdc: Box<Account<'info, TokenAccount>>,
    #[account(mut, address = config.treasury @ LifelineError::WrongTreasury)]
    pub treasury: Box<Account<'info, TokenAccount>>,
    /// CHECK: instructions sysvar, address-checked.
    #[account(address = solana_instructions_sysvar::ID)]
    pub instructions: UncheckedAccount<'info>,
    pub token_program: Program<'info, Token>,
    pub system_program: Program<'info, System>,
    #[account(mut, seeds = [BOND_SEED, token_mint.key().as_ref()], bump = bond.bump)]
    pub bond: Box<Account<'info, Bond>>,
    #[account(
        init,
        payer = buyer,
        space = BondCover::DISCRIMINATOR.len() + BondCover::INIT_SPACE,
        seeds = [BOND_COVER_SEED, policy.key().as_ref()],
        bump
    )]
    pub bond_cover: Box<Account<'info, BondCover>>,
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
    {
        let a = &mut *ctx.accounts;
        buy_core(
            BuyAccounts {
                buyer: &a.buyer,
                config: &a.config,
                vault: &mut a.vault,
                vault_usdc: &a.vault_usdc,
                token_mint: &a.token_mint,
                exposure: &mut a.exposure,
                exposure_bump: ctx.bumps.exposure,
                policy: &mut a.policy,
                policy_bump: ctx.bumps.policy,
                buyer_usdc: &a.buyer_usdc,
                treasury: &a.treasury,
                instructions: &a.instructions,
                token_program: &a.token_program,
            },
            &BuyArgs {
                quote_id,
                cover,
                premium,
                window_secs,
                issued_at,
                expires_at,
                terms_commit,
                flags,
                model_version,
            },
            FLAGS_KNOWN_MASK_BONDED,
            FLAG_BONDED,
        )?;
    }

    // The bond's first-loss share is fixed now, from the bond's free capital at purchase.
    let policy_key = ctx.accounts.policy.key();
    let bond_key = ctx.accounts.bond.key();
    let vault_key = ctx.accounts.vault.key();
    let b = &mut ctx.accounts.bond;
    let free = math::sub(b.amount, b.reserved)?;
    let part = cover.min(free);
    b.reserved = math::add(b.reserved, part)?;

    let bc = &mut ctx.accounts.bond_cover;
    bc.policy = policy_key;
    bc.bond = bond_key;
    bc.vault = vault_key;
    bc.amount = part;
    bc.status = BOND_COVER_RESERVED;
    bc.resolved_at = 0;
    bc.bump = ctx.bumps.bond_cover;

    emit!(BondReserved { bond: bond_key, policy: policy_key, amount: part });
    Ok(())
}

// ---------------------------------------------------------------------------------------------
// resolve_bond
// ---------------------------------------------------------------------------------------------

#[derive(Accounts)]
pub struct ResolveBond<'info> {
    /// Anyone may resolve (the settler does it in the verdict transaction, or later the backend's bond sweeper).
    pub caller: Signer<'info>,
    #[account(seeds = [POLICY_SEED, policy.quote_id.as_ref()], bump = policy.bump)]
    pub policy: Box<Account<'info, Policy>>,
    #[account(
        mut,
        seeds = [BOND_COVER_SEED, policy.key().as_ref()],
        bump = bond_cover.bump
    )]
    pub bond_cover: Box<Account<'info, BondCover>>,
    #[account(
        mut,
        seeds = [BOND_SEED, policy.token_mint.as_ref()],
        bump = bond.bump,
        constraint = bond_cover.bond == bond.key() @ LifelineError::WrongBond
    )]
    pub bond: Box<Account<'info, Bond>>,
    #[account(mut, address = bond.bond_usdc @ LifelineError::WrongBond)]
    pub bond_usdc: Box<Account<'info, TokenAccount>>,
    #[account(mut, constraint = vault.key() == policy.vault @ LifelineError::WrongVault)]
    pub vault: Box<Account<'info, Vault>>,
    #[account(mut, address = vault.usdc_vault @ LifelineError::WrongVault)]
    pub vault_usdc: Box<Account<'info, TokenAccount>>,
    pub token_program: Program<'info, Token>,
}

pub fn resolve_bond(ctx: Context<ResolveBond>) -> Result<()> {
    require!(
        ctx.accounts.bond_cover.status == BOND_COVER_RESERVED,
        LifelineError::BondAlreadyResolved
    );
    let part = ctx.accounts.bond_cover.amount;
    let status = match ctx.accounts.policy.status {
        STATUS_PAYOUT | STATUS_CLAIMED => BOND_COVER_PAID,
        STATUS_NO_EVENT | STATUS_REFUSED | STATUS_EXPIRED => BOND_COVER_RELEASED,
        _ => return err!(LifelineError::BondPolicyOpen),
    };

    if status == BOND_COVER_PAID {
        // First loss: the bond's share goes into the vault, which settle_policy(PAYOUT) already charged the
        // full cover. The vault's loss becomes cover - part; the buyer's claim (unchanged) pays the cover.
        if part > 0 {
            transfer_from_bond(
                &ctx.accounts.token_program,
                &ctx.accounts.bond,
                &ctx.accounts.bond_usdc,
                &ctx.accounts.vault_usdc,
                part,
            )?;
        }
        let b = &mut ctx.accounts.bond;
        b.amount = math::sub(b.amount, part)?;
        b.reserved = math::sub(b.reserved, part)?;
        b.paid_total = math::add(b.paid_total, part)?;
        let v = &mut ctx.accounts.vault;
        v.total_assets = math::add(v.total_assets, part)?;
    } else {
        let b = &mut ctx.accounts.bond;
        b.reserved = math::sub(b.reserved, part)?;
    }

    let now = Clock::get()?.unix_timestamp;
    let bc = &mut ctx.accounts.bond_cover;
    bc.status = status;
    bc.resolved_at = now;

    emit!(BondResolved {
        bond: ctx.accounts.bond.key(),
        policy: ctx.accounts.policy.key(),
        vault: ctx.accounts.vault.key(),
        amount: part,
        status,
    });
    Ok(())
}
