use anchor_lang::prelude::*;
use anchor_spl::token::{self, Token, TokenAccount, Transfer};

use crate::constants::*;
use crate::error::LifelineError;
use crate::events::*;
use crate::math;
use crate::sig::{self, QuoteFields};
use crate::state::*;

/// Signs a CPI out of the vault USDC account with the Vault PDA seeds.
fn transfer_from_vault<'info>(
    token_program: &Program<'info, Token>,
    vault: &Account<'info, Vault>,
    from: &Account<'info, TokenAccount>,
    to: &Account<'info, TokenAccount>,
    amount: u64,
) -> Result<()> {
    let tier = [vault.tier];
    let bump = [vault.bump];
    let seeds: &[&[u8]] = &[VAULT_SEED, &tier, &bump];
    token::transfer(
        CpiContext::new_with_signer(
            token_program.key(),
            Transfer {
                from: from.to_account_info(),
                to: to.to_account_info(),
                authority: vault.to_account_info(),
            },
            &[seeds],
        ),
        amount,
    )
}

// ---------------------------------------------------------------------------------------------
// buy_policy
// ---------------------------------------------------------------------------------------------

#[derive(Accounts)]
#[instruction(quote_id: [u8; 16])]
pub struct BuyPolicy<'info> {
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
    let cfg = &ctx.accounts.config;
    require!(!cfg.paused, LifelineError::Paused);

    let buyer_key = ctx.accounts.buyer.key();
    let mint_key = ctx.accounts.token_mint.key();
    let vault_key = ctx.accounts.vault.key();
    let msg = sig::quote_message(
        &crate::ID,
        &GENESIS_HASH,
        &QuoteFields {
            quote_id: &quote_id,
            buyer: &buyer_key,
            token_mint: &mint_key,
            vault: &vault_key,
            cover_usdc: cover,
            premium_usdc: premium,
            window_secs,
            issued_at,
            expires_at,
            terms_commit: &terms_commit,
            flags,
            model_version,
        },
    );
    sig::verify_prev_ed25519(&ctx.accounts.instructions.to_account_info(), &cfg.pricing_key, &msg)?;

    let now = Clock::get()?.unix_timestamp;
    require!(now <= expires_at, LifelineError::QuoteExpired);
    require!(expires_at >= issued_at, LifelineError::QuoteExpired);
    let ttl = expires_at.checked_sub(issued_at).ok_or(LifelineError::MathOverflow)?;
    require!(
        ttl <= cfg.max_quote_ttl_secs && ttl <= QUOTE_TTL_HARD_MAX_SECS,
        LifelineError::QuoteTtlTooLong
    );
    require!(window_secs == WINDOW_SECS, LifelineError::BadWindow);
    require!(cover > 0 && premium > 0, LifelineError::ZeroAmount);
    // A premium at or above the cover is never a sane quote; it would also let `expire` refund more
    // than it unlocks and push total_assets below locked.
    require!(premium < cover, LifelineError::BadParam);
    require!(flags & !FLAGS_KNOWN_MASK == 0, LifelineError::BadParam);

    // ---- caps (all measured against total_assets before this premium) ----
    let vault = &ctx.accounts.vault;
    require!(cover <= vault.per_policy_max_usdc, LifelineError::CapPolicyMax);
    let new_open = math::add(ctx.accounts.exposure.open_cover, cover)?;
    require!(new_open <= vault.per_token_cap_usdc, LifelineError::CapToken);
    let day = now.checked_div(SECS_PER_DAY).ok_or(LifelineError::MathOverflow)?;
    let day_sold_before = if day == vault.day_index { vault.day_sold } else { 0 };
    let new_day_sold = math::add(day_sold_before, cover)?;
    let daily_cap = math::bps_of(vault.total_assets, vault.daily_cap_bps_of_assets)?;
    require!(new_day_sold <= daily_cap, LifelineError::CapDaily);
    let new_locked = math::add(vault.locked, cover)?;
    let util_cap = math::bps_of(vault.total_assets, vault.max_utilization_bps)?;
    require!(new_locked <= util_cap, LifelineError::CapUtilization);

    // ---- premium split ----
    let fee = math::bps_of(premium, cfg.protocol_fee_bps)?;
    let net = math::sub(premium, fee)?;
    if fee > 0 {
        token::transfer(
            CpiContext::new(
                ctx.accounts.token_program.key(),
                Transfer {
                    from: ctx.accounts.buyer_usdc.to_account_info(),
                    to: ctx.accounts.treasury.to_account_info(),
                    authority: ctx.accounts.buyer.to_account_info(),
                },
            ),
            fee,
        )?;
    }
    if net > 0 {
        token::transfer(
            CpiContext::new(
                ctx.accounts.token_program.key(),
                Transfer {
                    from: ctx.accounts.buyer_usdc.to_account_info(),
                    to: ctx.accounts.vault_usdc.to_account_info(),
                    authority: ctx.accounts.buyer.to_account_info(),
                },
            ),
            net,
        )?;
    }

    // ---- state ----
    let vault = &mut ctx.accounts.vault;
    vault.total_assets = math::add(vault.total_assets, net)?;
    vault.locked = new_locked;
    vault.day_index = day;
    vault.day_sold = new_day_sold;

    let exp = &mut ctx.accounts.exposure;
    if exp.vault == Pubkey::default() {
        exp.vault = vault_key;
        exp.token_mint = mint_key;
        exp.bump = ctx.bumps.exposure;
    }
    exp.open_cover = new_open;

    let start_ts = now;
    let end_ts = now
        .checked_add(window_secs as i64)
        .ok_or(LifelineError::MathOverflow)?;
    let policy_key = ctx.accounts.policy.key();
    let p = &mut ctx.accounts.policy;
    p.quote_id = quote_id;
    p.buyer = buyer_key;
    p.token_mint = mint_key;
    p.vault = vault_key;
    p.cover = cover;
    p.premium = premium;
    p.start_ts = start_ts;
    p.end_ts = end_ts;
    p.terms_commit = terms_commit;
    p.model_version = model_version;
    p.flags = flags;
    p.status = STATUS_ACTIVE;
    p.verdict_code = 0;
    p.rule_version = 0;
    p.evidence_commit = [0u8; 32];
    p.decided_at = 0;
    p.bump = ctx.bumps.policy;
    p.premium_net = net;

    emit!(PolicyBought {
        policy: policy_key,
        quote_id,
        buyer: buyer_key,
        token_mint: mint_key,
        vault: vault_key,
        cover,
        premium,
        fee,
        start_ts,
        end_ts,
        terms_commit,
        model_version,
        flags,
    });
    Ok(())
}

// ---------------------------------------------------------------------------------------------
// settle_policy
// ---------------------------------------------------------------------------------------------

#[derive(Accounts)]
pub struct SettlePolicy<'info> {
    /// Anyone may relay a verdict signed by the settler key.
    pub relayer: Signer<'info>,
    #[account(seeds = [CONFIG_SEED], bump = config.bump)]
    pub config: Box<Account<'info, Config>>,
    #[account(mut, seeds = [POLICY_SEED, policy.quote_id.as_ref()], bump = policy.bump)]
    pub policy: Box<Account<'info, Policy>>,
    #[account(mut, constraint = vault.key() == policy.vault @ LifelineError::WrongVault)]
    pub vault: Box<Account<'info, Vault>>,
    #[account(
        mut,
        seeds = [EXPOSURE_SEED, vault.key().as_ref(), policy.token_mint.as_ref()],
        bump = exposure.bump
    )]
    pub exposure: Box<Account<'info, TokenExposure>>,
    /// CHECK: instructions sysvar, address-checked.
    #[account(address = solana_instructions_sysvar::ID)]
    pub instructions: UncheckedAccount<'info>,
}

pub fn settle_policy(
    ctx: Context<SettlePolicy>,
    verdict: u8,
    code: u16,
    rule_version: u32,
    decided_at: i64,
    evidence_commit: [u8; 32],
) -> Result<()> {
    let policy_key = ctx.accounts.policy.key();
    let msg = sig::verdict_message(
        &crate::ID,
        &GENESIS_HASH,
        &policy_key,
        verdict,
        code,
        rule_version,
        decided_at,
        &evidence_commit,
    );
    sig::verify_prev_ed25519(
        &ctx.accounts.instructions.to_account_info(),
        &ctx.accounts.config.settler_key,
        &msg,
    )?;

    let p = &ctx.accounts.policy;
    require!(p.status == STATUS_ACTIVE, LifelineError::PolicyNotActive);
    let status = match verdict {
        VERDICT_PAYOUT => STATUS_PAYOUT,
        VERDICT_NO_EVENT => STATUS_NO_EVENT,
        VERDICT_REFUSE => STATUS_REFUSED,
        _ => return err!(LifelineError::BadVerdict),
    };
    match verdict {
        VERDICT_PAYOUT | VERDICT_NO_EVENT => require!(code == 0, LifelineError::BadCode),
        _ => require!(
            (REFUSE_CODE_MIN..=REFUSE_CODE_MAX).contains(&code),
            LifelineError::BadCode
        ),
    }
    let now = Clock::get()?.unix_timestamp;
    match verdict {
        VERDICT_PAYOUT => require!(now >= p.start_ts, LifelineError::TooEarly),
        // A REPLAY policy judges a closed historical window, so its NO_EVENT is final at once
        // (decided_at is that window's own historical decision time, before start_ts).
        VERDICT_NO_EVENT => {
            if p.flags & FLAG_REPLAY == 0 {
                require!(
                    now > p.end_ts && decided_at >= p.end_ts,
                    LifelineError::TooEarly
                )
            }
        }
        _ => {}
    }

    let cover = p.cover;
    let vault = &mut ctx.accounts.vault;
    if verdict == VERDICT_PAYOUT {
        // Mark the loss now: the cover leaves NAV and free capital at settlement, not at claim, so
        // underwriters cannot withdraw at a pre-loss share price. The tokens stay in usdc_vault,
        // earmarked in pending_payouts until the buyer claims. Exposure is released at claim.
        vault.total_assets = math::sub(vault.total_assets, cover)?;
        vault.locked = math::sub(vault.locked, cover)?;
        vault.pending_payouts = math::add(vault.pending_payouts, cover)?;
    } else {
        vault.locked = math::sub(vault.locked, cover)?;
        let exp = &mut ctx.accounts.exposure;
        exp.open_cover = math::sub(exp.open_cover, cover)?;
    }

    let p = &mut ctx.accounts.policy;
    p.status = status;
    p.verdict_code = code;
    p.rule_version = rule_version;
    p.evidence_commit = evidence_commit;
    p.decided_at = decided_at;

    emit!(PolicySettled {
        policy: policy_key,
        verdict,
        code,
        rule_version,
        decided_at,
        evidence_commit,
        status,
    });
    Ok(())
}

// ---------------------------------------------------------------------------------------------
// claim
// ---------------------------------------------------------------------------------------------

#[derive(Accounts)]
pub struct Claim<'info> {
    pub buyer: Signer<'info>,
    #[account(seeds = [CONFIG_SEED], bump = config.bump)]
    pub config: Box<Account<'info, Config>>,
    #[account(
        mut,
        seeds = [POLICY_SEED, policy.quote_id.as_ref()],
        bump = policy.bump,
        constraint = policy.buyer == buyer.key() @ LifelineError::Unauthorized
    )]
    pub policy: Box<Account<'info, Policy>>,
    #[account(mut, constraint = vault.key() == policy.vault @ LifelineError::WrongVault)]
    pub vault: Box<Account<'info, Vault>>,
    #[account(mut, address = vault.usdc_vault @ LifelineError::WrongVault)]
    pub vault_usdc: Box<Account<'info, TokenAccount>>,
    #[account(
        mut,
        seeds = [EXPOSURE_SEED, vault.key().as_ref(), policy.token_mint.as_ref()],
        bump = exposure.bump
    )]
    pub exposure: Box<Account<'info, TokenExposure>>,
    #[account(
        mut,
        constraint = buyer_usdc.mint == config.usdc_mint @ LifelineError::WrongMint,
        constraint = buyer_usdc.owner == buyer.key() @ LifelineError::Unauthorized
    )]
    pub buyer_usdc: Box<Account<'info, TokenAccount>>,
    pub token_program: Program<'info, Token>,
}

pub fn claim(ctx: Context<Claim>) -> Result<()> {
    require!(ctx.accounts.policy.status == STATUS_PAYOUT, LifelineError::NotPayout);
    let cover = ctx.accounts.policy.cover;

    transfer_from_vault(
        &ctx.accounts.token_program,
        &ctx.accounts.vault,
        &ctx.accounts.vault_usdc,
        &ctx.accounts.buyer_usdc,
        cover,
    )?;

    // total_assets and locked were already reduced by settle_policy(PAYOUT).
    let vault = &mut ctx.accounts.vault;
    vault.pending_payouts = math::sub(vault.pending_payouts, cover)?;
    let exp = &mut ctx.accounts.exposure;
    exp.open_cover = math::sub(exp.open_cover, cover)?;
    let policy_key = ctx.accounts.policy.key();
    let p = &mut ctx.accounts.policy;
    p.status = STATUS_CLAIMED;

    emit!(PolicyClaimed { policy: policy_key, buyer: p.buyer, amount: cover });
    Ok(())
}

// ---------------------------------------------------------------------------------------------
// expire
// ---------------------------------------------------------------------------------------------

#[derive(Accounts)]
pub struct Expire<'info> {
    /// Anyone may trigger expiry.
    pub caller: Signer<'info>,
    #[account(seeds = [CONFIG_SEED], bump = config.bump)]
    pub config: Box<Account<'info, Config>>,
    #[account(mut, seeds = [POLICY_SEED, policy.quote_id.as_ref()], bump = policy.bump)]
    pub policy: Box<Account<'info, Policy>>,
    #[account(mut, constraint = vault.key() == policy.vault @ LifelineError::WrongVault)]
    pub vault: Box<Account<'info, Vault>>,
    #[account(mut, address = vault.usdc_vault @ LifelineError::WrongVault)]
    pub vault_usdc: Box<Account<'info, TokenAccount>>,
    #[account(
        mut,
        seeds = [EXPOSURE_SEED, vault.key().as_ref(), policy.token_mint.as_ref()],
        bump = exposure.bump
    )]
    pub exposure: Box<Account<'info, TokenExposure>>,
    #[account(
        mut,
        constraint = buyer_usdc.mint == config.usdc_mint @ LifelineError::WrongMint,
        constraint = buyer_usdc.owner == policy.buyer @ LifelineError::Unauthorized
    )]
    pub buyer_usdc: Box<Account<'info, TokenAccount>>,
    pub token_program: Program<'info, Token>,
}

pub fn expire(ctx: Context<Expire>) -> Result<()> {
    let status = ctx.accounts.policy.status;
    if status == STATUS_NO_EVENT || status == STATUS_REFUSED {
        // Finalize a settled NO_EVENT / REFUSE policy: settle_policy already unlocked the cover and
        // released the exposure, and the premium is earned, so no funds move. The account is kept
        // (not closed) with its verdict code, rule version, decided_at and evidence_commit, so the
        // verdict stays readable onchain for `lifeline verify`. Expired with evidence_commit != 0 means
        // "finalized after a verdict"; evidence_commit == 0 means "the settler never answered" (refund).
        let policy_key = ctx.accounts.policy.key();
        let p = &mut ctx.accounts.policy;
        p.status = STATUS_EXPIRED;
        emit!(PolicyExpired { policy: policy_key, buyer: p.buyer, refund: 0 });
        return Ok(());
    }
    if status != STATUS_ACTIVE {
        // Payout (cover owed, claim has no deadline), Claimed and Expired are left untouched.
        msg!("expire: policy is not Active, NoEvent or Refused, nothing to do");
        return Ok(());
    }
    let now = Clock::get()?.unix_timestamp;
    let deadline = ctx
        .accounts
        .policy
        .end_ts
        .checked_add(ctx.accounts.config.expire_grace_secs)
        .ok_or(LifelineError::MathOverflow)?;
    require!(now > deadline, LifelineError::TooEarly);

    let cover = ctx.accounts.policy.cover;
    let refund = ctx.accounts.policy.premium_net;
    if refund > 0 {
        transfer_from_vault(
            &ctx.accounts.token_program,
            &ctx.accounts.vault,
            &ctx.accounts.vault_usdc,
            &ctx.accounts.buyer_usdc,
            refund,
        )?;
    }

    let vault = &mut ctx.accounts.vault;
    vault.locked = math::sub(vault.locked, cover)?;
    vault.total_assets = math::sub(vault.total_assets, refund)?;
    let exp = &mut ctx.accounts.exposure;
    exp.open_cover = math::sub(exp.open_cover, cover)?;
    let policy_key = ctx.accounts.policy.key();
    let p = &mut ctx.accounts.policy;
    p.status = STATUS_EXPIRED;

    emit!(PolicyExpired { policy: policy_key, buyer: p.buyer, refund });
    Ok(())
}
