//! P1 creator bonds (docs/CONTRACTS.md section 8): post_bond, withdraw_bond, buy_policy_bonded, resolve_bond.
//! Every new instruction, every new error path, a PAYOUT with bond first loss and one without a bond.

use anchor_lang::prelude::Pubkey;
use anchor_lang::solana_program::instruction::Instruction;
use anchor_lang::{InstructionData, ToAccountMetas};
use lifeline::constants::{
    BOND_COVER_PAID, BOND_COVER_RELEASED, BOND_COVER_RESERVED, BOND_MIN_POST_USDC, BOND_WITHDRAW_COOLDOWN_SECS,
    FLAG_BLINK_ORIGIN, FLAG_BONDED, FLAG_REPLAY,
};
use lifeline::error::LifelineError;
use lifeline::instructions::ConfigUpdate;
use lifeline::state::{Bond, BondCover};

use super::common::*;

// ---------------------------------------------------------------------------------------------
// helpers
// ---------------------------------------------------------------------------------------------

pub fn bond_pda(mint: &Pubkey) -> Pubkey {
    Pubkey::find_program_address(&[b"bond", mint.as_ref()], &lifeline::ID).0
}
pub fn bond_usdc_pda(bond: &Pubkey) -> Pubkey {
    Pubkey::find_program_address(&[b"bond_usdc", bond.as_ref()], &lifeline::ID).0
}
pub fn bond_cover_pda(policy: &Pubkey) -> Pubkey {
    Pubkey::find_program_address(&[b"bond_cover", policy.as_ref()], &lifeline::ID).0
}

impl Env {
    pub fn bond(&self, mint: &Pubkey) -> Bond {
        self.fetch(&bond_pda(mint))
    }
    pub fn bond_cover(&self, quote_id: &[u8; 16]) -> BondCover {
        self.fetch(&bond_cover_pda(&policy_pda(quote_id)))
    }

    pub fn post_bond_ix(&self, poster: &Pubkey, poster_usdc: &Pubkey, mint: &Pubkey, amount: u64) -> Instruction {
        let bond = bond_pda(mint);
        Instruction {
            program_id: lifeline::ID,
            accounts: lifeline::accounts::PostBond {
                poster: *poster,
                config: config_pda(),
                token_mint: *mint,
                usdc_mint: self.usdc_mint,
                bond,
                bond_usdc: bond_usdc_pda(&bond),
                poster_usdc: *poster_usdc,
                token_program: TOKEN_PROGRAM_ID,
                system_program: SYSTEM_PROGRAM_ID,
            }
            .to_account_metas(None),
            data: lifeline::instruction::PostBond { amount }.data(),
        }
    }

    pub fn post_bond(&mut self, u: &User, mint: &Pubkey, amount: u64) -> TxResult {
        let ix = self.post_bond_ix(&u.key(), &u.usdc, mint, amount);
        self.send(&[ix], &[&u.kp])
    }

    pub fn withdraw_bond_ix(&self, owner: &Pubkey, owner_usdc: &Pubkey, mint: &Pubkey, amount: u64) -> Instruction {
        let bond = bond_pda(mint);
        Instruction {
            program_id: lifeline::ID,
            accounts: lifeline::accounts::WithdrawBond {
                owner: *owner,
                config: config_pda(),
                bond,
                bond_usdc: bond_usdc_pda(&bond),
                owner_usdc: *owner_usdc,
                token_program: TOKEN_PROGRAM_ID,
            }
            .to_account_metas(None),
            data: lifeline::instruction::WithdrawBond { amount }.data(),
        }
    }

    pub fn withdraw_bond(&mut self, u: &User, mint: &Pubkey, amount: u64) -> TxResult {
        let ix = self.withdraw_bond_ix(&u.key(), &u.usdc, mint, amount);
        self.send(&[ix], &[&u.kp])
    }

    pub fn buy_bonded_ix(&self, q: &QuoteArgs, u: &User) -> Instruction {
        let policy = policy_pda(&q.quote_id);
        Instruction {
            program_id: lifeline::ID,
            accounts: lifeline::accounts::BuyPolicyBonded {
                buyer: u.key(),
                config: config_pda(),
                vault: self.vault,
                vault_usdc: self.vault_usdc,
                token_mint: q.token_mint,
                exposure: exposure_pda(&self.vault, &q.token_mint),
                policy,
                buyer_usdc: u.usdc,
                treasury: self.treasury,
                instructions: INSTRUCTIONS_SYSVAR_ID,
                token_program: TOKEN_PROGRAM_ID,
                system_program: SYSTEM_PROGRAM_ID,
                bond: bond_pda(&q.token_mint),
                bond_cover: bond_cover_pda(&policy),
            }
            .to_account_metas(None),
            data: lifeline::instruction::BuyPolicyBonded {
                quote_id: q.quote_id,
                cover: q.cover,
                premium: q.premium,
                window_secs: q.window_secs,
                issued_at: q.issued_at,
                expires_at: q.expires_at,
                terms_commit: q.terms_commit,
                flags: q.flags,
                model_version: q.model_version,
            }
            .data(),
        }
    }

    pub fn buy_bonded(&mut self, q: &QuoteArgs, u: &User) -> TxResult {
        let ed = ed25519_ix(&self.pricing.clone(), &self.quote_msg(q));
        let ix = self.buy_bonded_ix(q, u);
        self.send(&[ed, ix], &[&u.kp])
    }

    /// Quote flagged BONDED for `cover` with a 3% premium, bought through buy_policy_bonded.
    pub fn buy_bonded_simple(&mut self, u: &User, mint: &Pubkey, cover: u64) -> QuoteArgs {
        let mut q = self.quote(&u.key(), mint, cover, cover * 3 / 100);
        q.flags = FLAG_BONDED;
        assert_ok(&self.buy_bonded(&q, u));
        q
    }

    pub fn resolve_bond_ix_with(&self, quote_id: &[u8; 16], mint: &Pubkey, caller: &Pubkey, bond_usdc: &Pubkey, vault: &Pubkey, vault_usdc: &Pubkey) -> Instruction {
        let policy = policy_pda(quote_id);
        Instruction {
            program_id: lifeline::ID,
            accounts: lifeline::accounts::ResolveBond {
                caller: *caller,
                policy,
                bond_cover: bond_cover_pda(&policy),
                bond: bond_pda(mint),
                bond_usdc: *bond_usdc,
                vault: *vault,
                vault_usdc: *vault_usdc,
                token_program: TOKEN_PROGRAM_ID,
            }
            .to_account_metas(None),
            data: lifeline::instruction::ResolveBond {}.data(),
        }
    }

    pub fn resolve_bond_ix(&self, q: &QuoteArgs, caller: &Pubkey) -> Instruction {
        let bu = bond_usdc_pda(&bond_pda(&q.token_mint));
        self.resolve_bond_ix_with(&q.quote_id, &q.token_mint, caller, &bu, &self.vault, &self.vault_usdc)
    }

    pub fn resolve_bond(&mut self, q: &QuoteArgs) -> TxResult {
        let caller = self.new_user(0);
        let ix = self.resolve_bond_ix(q, &caller.key());
        self.send(&[ix], &[&caller.kp])
    }

    /// Token balance of a bond's USDC account.
    pub fn bond_balance(&self, mint: &Pubkey) -> u64 {
        self.token_balance(&bond_usdc_pda(&bond_pda(mint)))
    }
}

/// Env with the default vault (1,000 USDC deposited), a creator holding 500 USDC who posted `bond` against a
/// fresh mint, and a buyer holding 100 USDC.
fn setup(bond: u64) -> (Env, User, User, Pubkey) {
    let mut env = Env::new();
    let creator = env.new_user(500 * USDC);
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    if bond > 0 {
        assert_ok(&env.post_bond(&creator, &mint, bond));
    }
    (env, creator, buyer, mint)
}

fn payout(env: &mut Env, q: &QuoteArgs) {
    let v = env.verdict(&q.quote_id, 1, 0);
    assert_ok(&env.settle(&v, &q.token_mint));
}

fn vault_balanced(env: &Env) {
    let v = env.vault_state();
    assert_eq!(env.token_balance(&env.vault_usdc), v.total_assets + v.pending_payouts, "vault token balance");
}

// ---------------------------------------------------------------------------------------------
// post_bond
// ---------------------------------------------------------------------------------------------

#[test]
fn post_bond_creates_bond_and_tops_up() {
    let (mut env, creator, _buyer, mint) = setup(0);
    let m = assert_ok(&env.post_bond(&creator, &mint, 60 * USDC));
    assert!(m.logs.iter().any(|l| l.starts_with("Program data: ")), "BondPosted event emitted");
    let b = env.bond(&mint);
    assert_eq!(b.token_mint, mint);
    assert_eq!(b.owner, creator.key());
    assert_eq!(b.bond_usdc, bond_usdc_pda(&bond_pda(&mint)));
    assert_eq!((b.amount, b.reserved, b.paid_total, b.posted_total), (60 * USDC, 0, 0, 60 * USDC));
    assert_eq!(b.last_post_ts, T0);
    assert_eq!(env.bond_balance(&mint), 60 * USDC);
    assert_eq!(env.token_balance(&creator.usdc), 440 * USDC);

    env.set_time(T0 + 100);
    assert_ok(&env.post_bond(&creator, &mint, BOND_MIN_POST_USDC));
    let b = env.bond(&mint);
    assert_eq!(b.amount, 70 * USDC);
    assert_eq!(b.posted_total, 70 * USDC);
    assert_eq!(b.last_post_ts, T0 + 100, "a top-up restarts the cooldown");
    assert_eq!(env.bond_balance(&mint), 70 * USDC);
}

#[test]
fn post_bond_below_minimum() {
    let (mut env, creator, _buyer, mint) = setup(0);
    assert_lifeline_err(&env.post_bond(&creator, &mint, BOND_MIN_POST_USDC - 1), 0, LifelineError::BondTooSmall);
    assert_lifeline_err(&env.post_bond(&creator, &mint, 0), 0, LifelineError::BondTooSmall);
    assert!(!env.exists(&bond_pda(&mint)));
}

#[test]
fn post_bond_by_another_wallet_on_funded_bond() {
    let (mut env, _creator, _buyer, mint) = setup(50 * USDC);
    let other = env.new_user(100 * USDC);
    assert_lifeline_err(&env.post_bond(&other, &mint, 20 * USDC), 0, LifelineError::BondNotOwner);
}

#[test]
fn post_bond_takes_over_an_empty_bond_only() {
    let (mut env, creator, _buyer, mint) = setup(50 * USDC);
    env.set_time(T0 + BOND_WITHDRAW_COOLDOWN_SECS);
    assert_ok(&env.withdraw_bond(&creator, &mint, 50 * USDC));
    let other = env.new_user(100 * USDC);
    assert_ok(&env.post_bond(&other, &mint, 20 * USDC));
    let b = env.bond(&mint);
    assert_eq!(b.owner, other.key());
    assert_eq!(b.amount, 20 * USDC);
    assert_eq!(b.posted_total, 70 * USDC);
    // the previous owner can no longer touch it
    assert_lifeline_err(&env.post_bond(&creator, &mint, 20 * USDC), 0, LifelineError::BondNotOwner);
}

#[test]
fn post_bond_paused() {
    let (mut env, creator, _buyer, mint) = setup(0);
    assert_ok(&env.update_config(ConfigUpdate { paused: Some(true), ..Default::default() }));
    assert_lifeline_err(&env.post_bond(&creator, &mint, 20 * USDC), 0, LifelineError::Paused);
}

#[test]
fn post_bond_wrong_mint_and_foreign_token_account() {
    let (mut env, creator, _buyer, mint) = setup(0);
    let other_mint = env.fresh_pubkey();
    env.set_mint(other_mint, 6);
    let wrong = env.new_token_account(&other_mint, &creator.key(), 100 * USDC);
    let ix = env.post_bond_ix(&creator.key(), &wrong, &mint, 20 * USDC);
    assert_lifeline_err(&env.send(&[ix], &[&creator.kp]), 0, LifelineError::WrongMint);

    // usdc_mint account other than Config.usdc_mint
    let mut ix = env.post_bond_ix(&creator.key(), &creator.usdc, &mint, 20 * USDC);
    ix.accounts[3].pubkey = other_mint;
    assert_lifeline_err(&env.send(&[ix], &[&creator.kp]), 0, LifelineError::WrongMint);

    // someone else's USDC account
    let victim = env.new_user(100 * USDC);
    let ix = env.post_bond_ix(&creator.key(), &victim.usdc, &mint, 20 * USDC);
    assert_lifeline_err(&env.send(&[ix], &[&creator.kp]), 0, LifelineError::Unauthorized);
}

// ---------------------------------------------------------------------------------------------
// withdraw_bond
// ---------------------------------------------------------------------------------------------

#[test]
fn withdraw_bond_after_cooldown() {
    let (mut env, creator, _buyer, mint) = setup(60 * USDC);
    env.set_time(T0 + BOND_WITHDRAW_COOLDOWN_SECS);
    let m = assert_ok(&env.withdraw_bond(&creator, &mint, 25 * USDC));
    assert!(m.logs.iter().any(|l| l.starts_with("Program data: ")), "BondWithdrawn event emitted");
    assert_eq!(env.bond(&mint).amount, 35 * USDC);
    assert_eq!(env.bond_balance(&mint), 35 * USDC);
    assert_eq!(env.token_balance(&creator.usdc), 465 * USDC);
}

#[test]
fn withdraw_bond_before_cooldown() {
    let (mut env, creator, _buyer, mint) = setup(60 * USDC);
    env.set_time(T0 + BOND_WITHDRAW_COOLDOWN_SECS - 1);
    assert_lifeline_err(&env.withdraw_bond(&creator, &mint, 10 * USDC), 0, LifelineError::BondCooldown);
    // a top-up restarts the cooldown
    assert_ok(&env.post_bond(&creator, &mint, 10 * USDC));
    env.set_time(T0 + BOND_WITHDRAW_COOLDOWN_SECS + 10);
    assert_lifeline_err(&env.withdraw_bond(&creator, &mint, 10 * USDC), 0, LifelineError::BondCooldown);
    env.set_time(T0 + 2 * BOND_WITHDRAW_COOLDOWN_SECS);
    assert_ok(&env.withdraw_bond(&creator, &mint, 70 * USDC));
}

#[test]
fn withdraw_bond_by_non_owner() {
    let (mut env, _creator, _buyer, mint) = setup(60 * USDC);
    env.set_time(T0 + BOND_WITHDRAW_COOLDOWN_SECS);
    let thief = env.new_user(0);
    assert_lifeline_err(&env.withdraw_bond(&thief, &mint, 10 * USDC), 0, LifelineError::BondNotOwner);
}

#[test]
fn withdraw_bond_zero_and_wrong_accounts() {
    let (mut env, creator, _buyer, mint) = setup(60 * USDC);
    env.set_time(T0 + BOND_WITHDRAW_COOLDOWN_SECS);
    assert_lifeline_err(&env.withdraw_bond(&creator, &mint, 0), 0, LifelineError::ZeroAmount);

    let fake = env.new_token_account(&env.usdc_mint.clone(), &bond_pda(&mint), 0);
    let mut ix = env.withdraw_bond_ix(&creator.key(), &creator.usdc, &mint, 10 * USDC);
    ix.accounts[3].pubkey = fake;
    assert_lifeline_err(&env.send(&[ix], &[&creator.kp]), 0, LifelineError::WrongBond);

    let victim = env.new_user(0);
    let ix = env.withdraw_bond_ix(&creator.key(), &victim.usdc, &mint, 10 * USDC);
    assert_lifeline_err(&env.send(&[ix], &[&creator.kp]), 0, LifelineError::Unauthorized);
}

#[test]
fn withdraw_bond_only_the_unreserved_part() {
    let (mut env, creator, buyer, mint) = setup(60 * USDC);
    let q = env.buy_bonded_simple(&buyer, &mint, 40 * USDC);
    assert_eq!(env.bond_cover(&q.quote_id).amount, 40 * USDC);
    env.set_time(T0 + BOND_WITHDRAW_COOLDOWN_SECS);
    assert_lifeline_err(&env.withdraw_bond(&creator, &mint, 20 * USDC + 1), 0, LifelineError::BondLocked);
    assert_ok(&env.withdraw_bond(&creator, &mint, 20 * USDC));
    let b = env.bond(&mint);
    assert_eq!((b.amount, b.reserved), (40 * USDC, 40 * USDC));
    assert_lifeline_err(&env.withdraw_bond(&creator, &mint, 1), 0, LifelineError::BondLocked);
}

// ---------------------------------------------------------------------------------------------
// buy_policy_bonded
// ---------------------------------------------------------------------------------------------

#[test]
fn buy_bonded_reserves_min_of_cover_and_free_bond() {
    let (mut env, _creator, buyer, mint) = setup(60 * USDC);
    let q1 = env.buy_bonded_simple(&buyer, &mint, 40 * USDC);
    let q2 = env.buy_bonded_simple(&buyer, &mint, 50 * USDC);
    let q3 = env.buy_bonded_simple(&buyer, &mint, 10 * USDC);
    let c1 = env.bond_cover(&q1.quote_id);
    assert_eq!(c1.amount, 40 * USDC);
    assert_eq!(c1.status, BOND_COVER_RESERVED);
    assert_eq!(c1.policy, policy_pda(&q1.quote_id));
    assert_eq!(c1.bond, bond_pda(&mint));
    assert_eq!(c1.vault, env.vault);
    assert_eq!(env.bond_cover(&q2.quote_id).amount, 20 * USDC, "only the free 20 is left");
    assert_eq!(env.bond_cover(&q3.quote_id).amount, 0, "an exhausted bond reserves nothing");
    let b = env.bond(&mint);
    assert_eq!((b.amount, b.reserved), (60 * USDC, 60 * USDC));
    // the policy itself is a normal P0 policy: full cover locked in the vault, flags as signed
    let p = env.policy(&q1.quote_id);
    assert_eq!((p.status, p.cover, p.flags), (0, 40 * USDC, FLAG_BONDED));
    assert_eq!(env.vault_state().locked, 100 * USDC);
    assert_eq!(env.exposure(&mint).open_cover, 100 * USDC);
    vault_balanced(&env);
}

#[test]
fn buy_bonded_requires_the_bonded_flag() {
    let (mut env, _creator, buyer, mint) = setup(60 * USDC);
    let q = env.quote(&buyer.key(), &mint, 40 * USDC, USDC);
    assert_lifeline_err(&env.buy_bonded(&q, &buyer), 1, LifelineError::BondFlagMissing);
    let mut q = env.quote(&buyer.key(), &mint, 40 * USDC, USDC);
    q.flags = FLAG_BLINK_ORIGIN;
    assert_lifeline_err(&env.buy_bonded(&q, &buyer), 1, LifelineError::BondFlagMissing);
    // REPLAY is outside buy_policy_bonded's mask: BadParam comes first (buy_bonded_rejects_the_replay_flag)
    let mut q = env.quote(&buyer.key(), &mint, 40 * USDC, USDC);
    q.flags = FLAG_REPLAY;
    assert_lifeline_err(&env.buy_bonded(&q, &buyer), 1, LifelineError::BadParam);
}

#[test]
fn buy_bonded_rejects_unknown_flags_and_tampered_flag() {
    let (mut env, _creator, buyer, mint) = setup(60 * USDC);
    let mut q = env.quote(&buyer.key(), &mint, 40 * USDC, USDC);
    q.flags = FLAG_BONDED | 0b1000;
    assert_lifeline_err(&env.buy_bonded(&q, &buyer), 1, LifelineError::BadParam);

    // quote signed without BONDED, instruction claims BONDED: the signed bytes differ
    let q = env.quote(&buyer.key(), &mint, 40 * USDC, USDC);
    let ed = ed25519_ix(&env.pricing.clone(), &env.quote_msg(&q));
    let mut q2 = q.clone();
    q2.flags = FLAG_BONDED;
    let ix = env.buy_bonded_ix(&q2, &buyer);
    assert_lifeline_err(&env.send(&[ed, ix], &[&buyer.kp]), 1, LifelineError::MessageMismatch);
}

#[test]
fn buy_policy_still_rejects_the_bonded_flag() {
    // P0 buy_policy is unchanged: bit2 is an unknown flag there, so a BONDED quote cannot skip the bond.
    let (mut env, _creator, buyer, mint) = setup(60 * USDC);
    let mut q = env.quote(&buyer.key(), &mint, 40 * USDC, USDC);
    q.flags = FLAG_BONDED;
    assert_lifeline_err(&env.buy(&q, &buyer), 1, LifelineError::BadParam);
}

#[test]
fn buy_bonded_without_a_bond_account_fails() {
    let (mut env, _creator, buyer, mint) = setup(0);
    let mut q = env.quote(&buyer.key(), &mint, 40 * USDC, USDC);
    q.flags = FLAG_BONDED;
    let r = env.buy_bonded(&q, &buyer);
    assert_failed(&r);
    assert!(!env.exists(&policy_pda(&q.quote_id)));
}

#[test]
fn buy_bonded_keeps_p0_caps_and_signature_checks() {
    let (mut env, _creator, buyer, mint) = setup(60 * USDC);
    // per-policy max 200
    let mut q = env.quote(&buyer.key(), &mint, 201 * USDC, USDC);
    q.flags = FLAG_BONDED;
    assert_lifeline_err(&env.buy_bonded(&q, &buyer), 1, LifelineError::CapPolicyMax);
    // wrong signer
    let mut q = env.quote(&buyer.key(), &mint, 40 * USDC, USDC);
    q.flags = FLAG_BONDED;
    let ed = ed25519_ix(&env.settler.clone(), &env.quote_msg(&q));
    let ix = env.buy_bonded_ix(&q, &buyer);
    assert_lifeline_err(&env.send(&[ed, ix], &[&buyer.kp]), 1, LifelineError::SignerMismatch);
    // paused
    assert_ok(&env.update_config(ConfigUpdate { paused: Some(true), ..Default::default() }));
    let mut q = env.quote(&buyer.key(), &mint, 40 * USDC, USDC);
    q.flags = FLAG_BONDED;
    assert_lifeline_err(&env.buy_bonded(&q, &buyer), 1, LifelineError::Paused);
}

#[test]
fn bond_cover_cannot_be_created_twice() {
    let (mut env, _creator, buyer, mint) = setup(60 * USDC);
    let q = env.buy_bonded_simple(&buyer, &mint, 40 * USDC);
    // same quote again: Policy and BondCover already exist
    let mut q2 = q.clone();
    q2.issued_at = env.now();
    q2.expires_at = env.now() + QUOTE_TTL;
    assert_failed(&env.buy_bonded(&q2, &buyer));
    assert_eq!(env.bond(&mint).reserved, 40 * USDC);
}

// ---------------------------------------------------------------------------------------------
// resolve_bond and the payout path
// ---------------------------------------------------------------------------------------------

#[test]
fn payout_with_bond_first_loss() {
    // bond 60, cover 100: the bond pays 60 first, the vault pays the remaining 40.
    let (mut env, creator, buyer, mint) = setup(60 * USDC);
    let before = env.vault_state();
    let q = env.buy_bonded_simple(&buyer, &mint, 100 * USDC);
    let net = env.policy(&q.quote_id).premium_net;
    assert_eq!(env.bond_cover(&q.quote_id).amount, 60 * USDC);

    payout(&mut env, &q);
    let m = assert_ok(&env.resolve_bond(&q));
    assert!(m.logs.iter().any(|l| l.starts_with("Program data: ")), "BondResolved event emitted");
    let c = env.bond_cover(&q.quote_id);
    assert_eq!(c.status, BOND_COVER_PAID);
    assert!(c.resolved_at > 0);
    let b = env.bond(&mint);
    assert_eq!((b.amount, b.reserved, b.paid_total), (0, 0, 60 * USDC));
    assert_eq!(env.bond_balance(&mint), 0);
    let v = env.vault_state();
    assert_eq!(v.total_assets, before.total_assets + net - 40 * USDC, "vault loses only cover - bond part");
    assert_eq!(v.pending_payouts, 100 * USDC);
    vault_balanced(&env);

    // the buyer claims the full cover with the unchanged P0 claim
    let bal = env.token_balance(&buyer.usdc);
    assert_ok(&env.claim(&q, &buyer));
    assert_eq!(env.token_balance(&buyer.usdc), bal + 100 * USDC);
    let v = env.vault_state();
    assert_eq!(v.total_assets, before.total_assets + net - 40 * USDC);
    assert_eq!((v.locked, v.pending_payouts), (0, 0));
    assert_eq!(env.exposure(&mint).open_cover, 0);
    vault_balanced(&env);
    // the creator cannot get the paid bond back
    env.set_time(T0 + BOND_WITHDRAW_COOLDOWN_SECS);
    assert_lifeline_err(&env.withdraw_bond(&creator, &mint, 1), 0, LifelineError::BondLocked);
}

#[test]
fn payout_with_bond_larger_than_cover() {
    // bond 150, cover 100: the bond pays the whole claim; the vault keeps the premium and loses nothing.
    let (mut env, creator, buyer, mint) = setup(150 * USDC);
    let before = env.vault_state();
    let q = env.buy_bonded_simple(&buyer, &mint, 100 * USDC);
    let net = env.policy(&q.quote_id).premium_net;
    payout(&mut env, &q);
    assert_ok(&env.resolve_bond(&q));
    assert_ok(&env.claim(&q, &buyer));
    assert_eq!(env.vault_state().total_assets, before.total_assets + net);
    let b = env.bond(&mint);
    assert_eq!((b.amount, b.reserved, b.paid_total), (50 * USDC, 0, 100 * USDC));
    vault_balanced(&env);
    env.set_time(T0 + BOND_WITHDRAW_COOLDOWN_SECS);
    assert_ok(&env.withdraw_bond(&creator, &mint, 50 * USDC));
}

#[test]
fn payout_without_a_bond() {
    // Plain P0 path on a token that has no bond: the vault pays the whole cover; another token's bond is untouched.
    let (mut env, _creator, buyer, bonded_mint) = setup(60 * USDC);
    let mint = env.fresh_pubkey();
    let before = env.vault_state();
    let q = env.buy_simple(&buyer, &mint, 100 * USDC);
    let net = env.policy(&q.quote_id).premium_net;
    assert!(!env.exists(&bond_cover_pda(&policy_pda(&q.quote_id))));
    payout(&mut env, &q);
    // nothing to resolve: there is no BondCover for this policy
    assert_failed(&env.resolve_bond(&q));
    assert_ok(&env.claim(&q, &buyer));
    assert_eq!(env.vault_state().total_assets, before.total_assets + net - 100 * USDC);
    let b = env.bond(&bonded_mint);
    assert_eq!((b.amount, b.reserved, b.paid_total), (60 * USDC, 0, 0));
    vault_balanced(&env);
}

#[test]
fn payout_on_bonded_quote_with_exhausted_bond() {
    // BONDED quote but the bond had nothing free at purchase: part 0, the vault pays it all.
    let (mut env, _creator, buyer, mint) = setup(10 * USDC);
    let _q0 = env.buy_bonded_simple(&buyer, &mint, 10 * USDC);
    let before = env.vault_state();
    let q = env.buy_bonded_simple(&buyer, &mint, 50 * USDC);
    let net = env.policy(&q.quote_id).premium_net;
    assert_eq!(env.bond_cover(&q.quote_id).amount, 0);
    payout(&mut env, &q);
    assert_ok(&env.resolve_bond(&q));
    assert_eq!(env.bond_cover(&q.quote_id).status, BOND_COVER_PAID);
    assert_eq!(env.vault_state().total_assets, before.total_assets + net - 50 * USDC);
    assert_eq!(env.bond(&mint).reserved, 10 * USDC, "the first policy's reservation is untouched");
    vault_balanced(&env);
}

#[test]
fn settle_and_resolve_in_one_transaction() {
    // What the settler sends: [Ed25519, settle_policy(PAYOUT), resolve_bond]; NAV never shows the full cover lost.
    let (mut env, _creator, buyer, mint) = setup(60 * USDC);
    let q = env.buy_bonded_simple(&buyer, &mint, 100 * USDC);
    let after_buy = env.vault_state();
    let relayer = env.new_user(0);
    let v = env.verdict(&q.quote_id, 1, 0);
    let ed = ed25519_ix(&env.settler.clone(), &env.verdict_msg(&v));
    let settle = env.settle_ix(&v, &mint, &relayer.key());
    let resolve = env.resolve_bond_ix(&q, &relayer.key());
    assert_ok(&env.send(&[ed, settle, resolve], &[&relayer.kp]));
    assert_eq!(env.vault_state().total_assets, after_buy.total_assets - 40 * USDC);
    assert_eq!(env.bond_cover(&q.quote_id).status, BOND_COVER_PAID);
    vault_balanced(&env);
}

#[test]
fn resolve_after_claim_still_pays_the_vault() {
    let (mut env, _creator, buyer, mint) = setup(60 * USDC);
    let before = env.vault_state();
    let q = env.buy_bonded_simple(&buyer, &mint, 100 * USDC);
    let net = env.policy(&q.quote_id).premium_net;
    payout(&mut env, &q);
    assert_ok(&env.claim(&q, &buyer));
    assert_eq!(env.policy(&q.quote_id).status, 4);
    assert_ok(&env.resolve_bond(&q));
    assert_eq!(env.vault_state().total_assets, before.total_assets + net - 40 * USDC);
    assert_eq!(env.bond(&mint).paid_total, 60 * USDC);
    vault_balanced(&env);
}

#[test]
fn no_event_releases_the_bond() {
    let (mut env, creator, buyer, mint) = setup(60 * USDC);
    let q = env.buy_bonded_simple(&buyer, &mint, 40 * USDC);
    env.set_time(T0 + 86_400 + 60);
    let v = env.verdict(&q.quote_id, 2, 0);
    assert_ok(&env.settle(&v, &mint));
    assert_ok(&env.resolve_bond(&q));
    assert_eq!(env.bond_cover(&q.quote_id).status, BOND_COVER_RELEASED);
    let b = env.bond(&mint);
    assert_eq!((b.amount, b.reserved, b.paid_total), (60 * USDC, 0, 0));
    assert_eq!(env.bond_balance(&mint), 60 * USDC);
    assert_ok(&env.withdraw_bond(&creator, &mint, 60 * USDC));
    vault_balanced(&env);
}

#[test]
fn refuse_and_expired_release_the_bond() {
    // REFUSE
    let (mut env, _creator, buyer, mint) = setup(60 * USDC);
    let q = env.buy_bonded_simple(&buyer, &mint, 40 * USDC);
    let v = env.verdict(&q.quote_id, 3, 201);
    assert_ok(&env.settle(&v, &mint));
    assert_ok(&env.resolve_bond(&q));
    assert_eq!(env.bond_cover(&q.quote_id).status, BOND_COVER_RELEASED);
    assert_eq!(env.bond(&mint).reserved, 0);

    // settler never answered: expire refunds the premium, then the bond share is released
    let (mut env, _creator, buyer, mint) = setup(60 * USDC);
    let q = env.buy_bonded_simple(&buyer, &mint, 40 * USDC);
    env.set_time(T0 + 86_400 + GRACE + 1);
    assert_ok(&env.expire(&q, &buyer.usdc));
    assert_eq!(env.policy(&q.quote_id).status, 5);
    assert_ok(&env.resolve_bond(&q));
    assert_eq!(env.bond_cover(&q.quote_id).status, BOND_COVER_RELEASED);
    assert_eq!(env.bond(&mint).reserved, 0);
    vault_balanced(&env);
}

#[test]
fn resolve_on_active_policy() {
    let (mut env, _creator, buyer, mint) = setup(60 * USDC);
    let q = env.buy_bonded_simple(&buyer, &mint, 40 * USDC);
    assert_lifeline_err(&env.resolve_bond(&q), 0, LifelineError::BondPolicyOpen);
}

#[test]
fn resolve_twice() {
    let (mut env, _creator, buyer, mint) = setup(60 * USDC);
    let q = env.buy_bonded_simple(&buyer, &mint, 100 * USDC);
    payout(&mut env, &q);
    assert_ok(&env.resolve_bond(&q));
    assert_lifeline_err(&env.resolve_bond(&q), 0, LifelineError::BondAlreadyResolved);
    assert_eq!(env.bond(&mint).paid_total, 60 * USDC, "paid once");
}

#[test]
fn resolve_with_wrong_accounts() {
    let (mut env, _creator, buyer, mint) = setup(60 * USDC);
    let q = env.buy_bonded_simple(&buyer, &mint, 100 * USDC);
    payout(&mut env, &q);
    let caller = env.new_user(0);

    // a USDC account that is not the bond's
    let fake = env.new_token_account(&env.usdc_mint.clone(), &bond_pda(&mint), 100 * USDC);
    let ix = env.resolve_bond_ix_with(&q.quote_id, &mint, &caller.key(), &fake, &env.vault.clone(), &env.vault_usdc.clone());
    assert_lifeline_err(&env.send(&[ix], &[&caller.kp]), 0, LifelineError::WrongBond);

    // another vault (tier 1) than the policy's
    assert_ok(&env.create_vault(1, default_vault_params()));
    let v1 = vault_pda(1);
    let bu = bond_usdc_pda(&bond_pda(&mint));
    let ix = env.resolve_bond_ix_with(&q.quote_id, &mint, &caller.key(), &bu, &v1, &vault_usdc_pda(&v1));
    assert_lifeline_err(&env.send(&[ix], &[&caller.kp]), 0, LifelineError::WrongVault);

    // the right vault but a token account that is not its usdc_vault
    let fake_vault_usdc = env.new_token_account(&env.usdc_mint.clone(), &env.vault.clone(), 0);
    let ix = env.resolve_bond_ix_with(&q.quote_id, &mint, &caller.key(), &bu, &env.vault.clone(), &fake_vault_usdc);
    assert_lifeline_err(&env.send(&[ix], &[&caller.kp]), 0, LifelineError::WrongVault);

    // another token's bond (seeds bind the bond to the policy's mint)
    let other_creator = env.new_user(100 * USDC);
    let other_mint = env.fresh_pubkey();
    assert_ok(&env.post_bond(&other_creator, &other_mint, 50 * USDC));
    let mut ix = env.resolve_bond_ix(&q, &caller.key());
    ix.accounts[3].pubkey = bond_pda(&other_mint);
    ix.accounts[4].pubkey = bond_usdc_pda(&bond_pda(&other_mint));
    assert_failed(&env.send(&[ix], &[&caller.kp]));

    // nothing moved
    assert_eq!(env.bond_cover(&q.quote_id).status, BOND_COVER_RESERVED);
    assert_ok(&env.resolve_bond(&q));
}

#[test]
fn buy_bonded_rejects_the_replay_flag() {
    // REPLAY | BONDED is refused: a REPLAY policy settles at once on a historical window, and its PAYOUT must
    // never move a real bond into the vault. Nothing is created or reserved.
    let (mut env, _creator, buyer, mint) = setup(60 * USDC);
    let mut q = env.quote(&buyer.key(), &mint, 40 * USDC, USDC);
    q.flags = FLAG_BONDED | FLAG_REPLAY;
    assert_lifeline_err(&env.buy_bonded(&q, &buyer), 1, LifelineError::BadParam);
    assert_eq!(env.bond(&mint).reserved, 0);
    assert!(!env.exists(&bond_cover_pda(&policy_pda(&q.quote_id))));

    // a plain REPLAY quote still goes through buy_policy, unchanged
    let mut q = env.quote(&buyer.key(), &mint, 40 * USDC, USDC);
    q.flags = FLAG_REPLAY;
    assert_ok(&env.buy(&q, &buyer));
    assert_eq!(env.bond(&mint).reserved, 0);
}
