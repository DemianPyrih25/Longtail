use super::common::*;
use lifeline::error::LifelineError;
use lifeline::instructions::ConfigUpdate;

#[test]
fn deposit_happy_first_and_second() {
    let mut env = Env::with(default_vault_params(), 0);
    let a = env.new_user(1_000 * USDC);
    let m = assert_ok(&env.deposit(&a, 100 * USDC));
    assert!(m.logs.iter().any(|l| l.starts_with("Program data: ")), "Deposited event emitted");
    let v = env.vault_state();
    assert_eq!(v.total_assets, 100 * USDC);
    // shares = amount * (0 + 1e6) / (0 + 1)
    assert_eq!(v.total_shares, 100 * USDC * 1_000_000);
    assert_eq!(env.position(&a.key()).shares, v.total_shares);
    assert_eq!(env.position(&a.key()).owner, a.key());
    assert_eq!(env.position(&a.key()).vault, env.vault);
    assert_eq!(env.token_balance(&env.vault_usdc.clone()), 100 * USDC);
    assert_eq!(env.token_balance(&a.usdc), 900 * USDC);

    // second deposit into the same position
    assert_ok(&env.deposit(&a, 50 * USDC));
    let v2 = env.vault_state();
    let expect = (50 * USDC) as u128 * (v.total_shares as u128 + 1_000_000) / (v.total_assets as u128 + 1);
    assert_eq!(v2.total_shares - v.total_shares, expect as u64);
    assert_eq!(env.position(&a.key()).shares, v2.total_shares);
}

#[test]
fn deposit_zero_amount() {
    let mut env = Env::new();
    let a = env.new_user(10 * USDC);
    let r = env.deposit(&a, 0);
    assert_lifeline_err(&r, 0, LifelineError::ZeroAmount);
}

#[test]
fn deposit_paused() {
    let mut env = Env::new();
    assert_ok(&env.update_config(ConfigUpdate { paused: Some(true), ..Default::default() }));
    let a = env.new_user(10 * USDC);
    let r = env.deposit(&a, USDC);
    assert_lifeline_err(&r, 0, LifelineError::Paused);
}

#[test]
fn deposit_wrong_mint() {
    let mut env = Env::new();
    let a = env.new_user(0);
    let other = env.fresh_pubkey();
    env.set_mint(other, 6);
    let bad = env.new_token_account(&other, &a.key(), 10 * USDC);
    let ix = env.deposit_ix(&a.key(), &bad, &env.vault.clone(), &env.vault_usdc.clone(), USDC);
    let r = env.send(&[ix], &[&a.kp]);
    assert_lifeline_err(&r, 0, LifelineError::WrongMint);
}

#[test]
fn deposit_wrong_vault_token_account() {
    let mut env = Env::new();
    assert_ok(&env.create_vault(1, default_vault_params()));
    let a = env.new_user(10 * USDC);
    // vault 0 with vault 1's USDC account
    let ix = env.deposit_ix(&a.key(), &a.usdc, &env.vault.clone(), &vault_usdc_pda(&vault_pda(1)), USDC);
    let r = env.send(&[ix], &[&a.kp]);
    assert_lifeline_err(&r, 0, LifelineError::WrongVault);
}

#[test]
fn deposit_from_someone_elses_token_account() {
    let mut env = Env::new();
    let a = env.new_user(10 * USDC);
    let b = env.new_user(10 * USDC);
    let ix = env.deposit_ix(&a.key(), &b.usdc, &env.vault.clone(), &env.vault_usdc.clone(), USDC);
    let r = env.send(&[ix], &[&a.kp]);
    assert_lifeline_err(&r, 0, LifelineError::Unauthorized);
}

#[test]
fn withdraw_happy_full() {
    let mut env = Env::with(default_vault_params(), 0);
    let a = env.new_user(100 * USDC);
    assert_ok(&env.deposit(&a, 100 * USDC));
    env.pass_cooldown();
    let shares = env.position(&a.key()).shares;
    let m = assert_ok(&env.withdraw(&a, shares));
    assert!(m.logs.iter().any(|l| l.starts_with("Program data: ")));
    let v = env.vault_state();
    assert_eq!(v.total_shares, 0);
    // virtual offset rounding can leave dust in the vault; never more than 1 unit
    assert!(v.total_assets <= 1);
    assert!(env.token_balance(&a.usdc) >= 100 * USDC - 1);
    assert_eq!(env.position(&a.key()).shares, 0);
}

#[test]
fn withdraw_partial_with_locked_capital() {
    let mut env = Env::new(); // 1000 USDC deposited by underwriter
    let buyer = env.new_user(1_000 * USDC);
    let mint = env.fresh_pubkey();
    env.buy_simple(&buyer, &mint, 200 * USDC); // locks 200
    let v = env.vault_state();
    assert_eq!(v.locked, 200 * USDC);
    let uw = std::mem::replace(&mut env.underwriter, User { kp: solana_keypair::Keypair::new(), usdc: Default::default() });
    let pos = env.position(&uw.key()).shares;
    env.pass_cooldown();
    // withdraw ~half: allowed (free = total_assets - 200)
    assert_ok(&env.withdraw(&uw, pos / 2));
    let v2 = env.vault_state();
    assert!(v2.total_assets >= v2.locked);
}

#[test]
fn withdraw_breaching_locked_capital() {
    let mut env = Env::new();
    let buyer = env.new_user(1_000 * USDC);
    let mint = env.fresh_pubkey();
    env.buy_simple(&buyer, &mint, 200 * USDC);
    let uw = std::mem::replace(&mut env.underwriter, User { kp: solana_keypair::Keypair::new(), usdc: Default::default() });
    let shares = env.position(&uw.key()).shares;
    env.pass_cooldown();
    let r = env.withdraw(&uw, shares);
    assert_lifeline_err(&r, 0, LifelineError::InsufficientFreeCapital);
    // exactly the free capital is fine, one share-worth more is not
    let v = env.vault_state();
    let free = v.total_assets - v.locked;
    // shares that redeem to <= free
    let s_ok = ((free as u128) * (v.total_shares as u128 + 1_000_000) / (v.total_assets as u128 + 1)) as u64;
    let r = env.withdraw(&uw, s_ok + 2_000_000);
    assert_lifeline_err(&r, 0, LifelineError::InsufficientFreeCapital);
    assert_ok(&env.withdraw(&uw, s_ok));
    let v = env.vault_state();
    assert!(v.total_assets >= v.locked);
}

#[test]
fn withdraw_zero_and_too_many_shares() {
    let mut env = Env::new();
    let uw = std::mem::replace(&mut env.underwriter, User { kp: solana_keypair::Keypair::new(), usdc: Default::default() });
    let r = env.withdraw(&uw, 0);
    assert_lifeline_err(&r, 0, LifelineError::ZeroAmount);
    let shares = env.position(&uw.key()).shares;
    let r = env.withdraw(&uw, shares + 1);
    assert_lifeline_err(&r, 0, LifelineError::InsufficientShares);
}

#[test]
fn withdraw_dust_shares_rounding_to_zero() {
    let mut env = Env::new();
    let uw = std::mem::replace(&mut env.underwriter, User { kp: solana_keypair::Keypair::new(), usdc: Default::default() });
    env.pass_cooldown();
    // 1 share is worth ~1e-6 units: rounds down to 0
    let r = env.withdraw(&uw, 1);
    assert_lifeline_err(&r, 0, LifelineError::ZeroAmount);
}

#[test]
fn withdraw_other_owners_position() {
    let mut env = Env::new();
    let mallory = env.new_user(0);
    // mallory has no position: the PDA derived from her key does not exist
    let r = env.withdraw(&mallory, 1);
    assert_failed(&r);
}

#[test]
fn withdraw_allowed_while_paused() {
    let mut env = Env::new();
    assert_ok(&env.update_config(ConfigUpdate { paused: Some(true), ..Default::default() }));
    let uw = std::mem::replace(&mut env.underwriter, User { kp: solana_keypair::Keypair::new(), usdc: Default::default() });
    let shares = env.position(&uw.key()).shares;
    env.pass_cooldown();
    assert_ok(&env.withdraw(&uw, shares / 2));
}

#[test]
fn withdraw_cooldown_after_deposit() {
    let mut env = Env::with(default_vault_params(), 0);
    let a = env.new_user(200 * USDC);
    assert_ok(&env.deposit(&a, 100 * USDC));
    assert_eq!(env.position(&a.key()).last_deposit_ts, T0);
    let shares = env.position(&a.key()).shares;
    // immediately, and one second before the cooldown ends: rejected
    assert_lifeline_err(&env.withdraw(&a, shares), 0, LifelineError::TooEarly);
    env.set_time(T0 + lifeline::constants::WITHDRAW_COOLDOWN_SECS - 1);
    assert_lifeline_err(&env.withdraw(&a, shares / 2), 0, LifelineError::TooEarly);
    // a top-up restarts the cooldown for the whole position
    assert_ok(&env.deposit(&a, 10 * USDC));
    env.set_time(T0 + lifeline::constants::WITHDRAW_COOLDOWN_SECS);
    assert_lifeline_err(&env.withdraw(&a, shares / 2), 0, LifelineError::TooEarly);
    env.set_time(T0 + 2 * lifeline::constants::WITHDRAW_COOLDOWN_SECS - 1);
    assert_ok(&env.withdraw(&a, shares / 2));
}

#[test]
fn jit_deposit_cannot_capture_premium_and_leave() {
    let mut env = Env::new(); // underwriter A: 1000 USDC at T0
    let b = env.new_user(1_000 * USDC);
    env.set_time(T0 + 100);
    assert_ok(&env.deposit(&b, 1_000 * USDC)); // B deposits right before a sale
    let buyer = env.new_user(1_000 * USDC);
    let mint = env.fresh_pubkey();
    env.buy_simple(&buyer, &mint, 200 * USDC);
    let shares = env.position(&b.key()).shares;
    assert_lifeline_err(&env.withdraw(&b, shares), 0, LifelineError::TooEarly);
}

/// Worked case from the review: TA=1000 split 50/50, one PAYOUT of 100. Withdrawing between settle and
/// claim must be priced post-loss, so both LPs carry 50 each.
#[test]
fn withdraw_between_payout_and_claim_is_priced_post_loss() {
    let mut env = Env::with(default_vault_params(), 0);
    let a = env.new_user(500 * USDC);
    let b = env.new_user(500 * USDC);
    assert_ok(&env.deposit(&a, 500 * USDC));
    assert_ok(&env.deposit(&b, 500 * USDC));
    let buyer = env.new_user(1_000 * USDC);
    let mint = env.fresh_pubkey();
    let q = env.buy_simple(&buyer, &mint, 100 * USDC); // premium 3, net 2.7 USDC
    let net = env.policy(&q.quote_id).premium_net;
    env.set_time(T0 + 3_600);
    let v = env.verdict(&q.quote_id, 1, 0);
    assert_ok(&env.settle(&v, &q.token_mint));
    let vs = env.vault_state();
    assert_eq!(vs.total_assets, 1_000 * USDC + net - 100 * USDC);
    assert_eq!(vs.locked, 0);
    assert_eq!(vs.pending_payouts, 100 * USDC);

    env.pass_cooldown();
    let sa = env.position(&a.key()).shares;
    assert_ok(&env.withdraw(&a, sa)); // A exits before the buyer claims
    let a_got = env.token_balance(&a.usdc);
    let fair = (1_000 * USDC + net - 100 * USDC) / 2;
    assert!(a_got <= fair && a_got + 2 >= fair, "A got {a_got}, fair post-loss value {fair}");

    assert_ok(&env.claim(&q, &buyer)); // the claim is still fully funded
    assert_eq!(env.token_balance(&buyer.usdc), 1_000 * USDC - q.premium + 100 * USDC);
    let sb = env.position(&b.key()).shares;
    assert_ok(&env.withdraw(&b, sb));
    let b_got = env.token_balance(&b.usdc);
    assert!(b_got + 2 >= fair && b_got <= fair + 2, "B got {b_got}, fair {fair}: loss split evenly");
    let vs = env.vault_state();
    assert_eq!(vs.pending_payouts, 0);
    assert!(vs.total_assets <= 2);
}

#[test]
fn withdraw_cannot_touch_pending_payouts() {
    // A single LP: after a PAYOUT their full withdrawal leaves exactly the earmarked cover in the vault.
    let mut env = Env::with(default_vault_params(), 0);
    let a = env.new_user(1_000 * USDC);
    assert_ok(&env.deposit(&a, 1_000 * USDC));
    let buyer = env.new_user(1_000 * USDC);
    let mint = env.fresh_pubkey();
    let q = env.buy_simple(&buyer, &mint, 200 * USDC);
    let v = env.verdict(&q.quote_id, 1, 0);
    assert_ok(&env.settle(&v, &q.token_mint));
    env.pass_cooldown();
    let sa = env.position(&a.key()).shares;
    assert_ok(&env.withdraw(&a, sa));
    assert!(env.token_balance(&env.vault_usdc.clone()) >= 200 * USDC);
    assert_ok(&env.claim(&q, &buyer));
}

#[test]
fn deposit_overflow() {
    // (1) share mint overflow: the first deposit of u64::MAX/2 would mint ~u64::MAX/2 * 1e6 shares.
    let mut env = Env::with(default_vault_params(), 0);
    let a = env.new_user(u64::MAX);
    let r = env.deposit(&a, u64::MAX / 2);
    assert_lifeline_err(&r, 0, LifelineError::MathOverflow);
    assert_eq!(env.vault_state().total_assets, 0);

    // (2) total_assets add overflow: a vault already holding near u64::MAX (state written directly).
    use anchor_lang::AccountSerialize;
    let mut v = env.vault_state();
    v.total_assets = u64::MAX - 10;
    v.total_shares = u64::MAX - 10;
    let mut data = Vec::new();
    v.try_serialize(&mut data).unwrap();
    let vault_addr = env.vault;
    let mut acc = env.svm.get_account(&vault_addr).unwrap();
    acc.data[..data.len()].copy_from_slice(&data);
    env.svm.set_account(vault_addr, acc).unwrap();
    let r = env.deposit(&a, 100);
    assert_lifeline_err(&r, 0, LifelineError::MathOverflow);
    assert_eq!(env.vault_state().total_assets, u64::MAX - 10);
}
