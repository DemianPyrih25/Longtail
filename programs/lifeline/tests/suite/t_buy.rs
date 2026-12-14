use super::common::*;
use lifeline::error::LifelineError;
use lifeline::instructions::{ConfigUpdate, VaultParams};

#[test]
fn buy_policy_happy_path_and_premium_split() {
    let mut env = Env::new();
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    let mut q = env.quote(&buyer.key(), &mint, 150 * USDC, 4_500_000);
    q.flags = 0b11; // REPLAY | BLINK_ORIGIN
    let before_vault = env.vault_state();
    let m = assert_ok(&env.buy(&q, &buyer));
    assert!(m.logs.iter().any(|l| l.starts_with("Program data: ")), "PolicyBought event emitted");
    println!("buy_policy compute units: {}", m.compute_units_consumed);
    assert!(m.compute_units_consumed < 200_000);

    let p = env.policy(&q.quote_id);
    assert_eq!(p.quote_id, q.quote_id);
    assert_eq!(p.buyer, buyer.key());
    assert_eq!(p.token_mint, mint);
    assert_eq!(p.vault, env.vault);
    assert_eq!(p.cover, 150 * USDC);
    assert_eq!(p.premium, 4_500_000);
    assert_eq!(p.start_ts, T0);
    assert_eq!(p.end_ts, T0 + 86_400);
    assert_eq!(p.terms_commit, q.terms_commit);
    assert_eq!(p.model_version, MODEL_VERSION);
    assert_eq!(p.flags, 0b11);
    assert_eq!(p.status, 0);
    assert_eq!(p.verdict_code, 0);
    assert_eq!(p.decided_at, 0);
    // fee 10% -> treasury, rest -> vault
    assert_eq!(p.premium_net, 4_050_000);
    assert_eq!(env.token_balance(&env.treasury.clone()), 450_000);
    assert_eq!(env.token_balance(&buyer.usdc), 100 * USDC - 4_500_000);
    let v = env.vault_state();
    assert_eq!(v.total_assets, before_vault.total_assets + 4_050_000);
    assert_eq!(env.token_balance(&env.vault_usdc.clone()), v.total_assets);
    assert_eq!(v.locked, 150 * USDC);
    assert_eq!(v.day_sold, 150 * USDC);
    assert_eq!(v.day_index, T0 / 86_400);
    assert_eq!(env.exposure(&mint).open_cover, 150 * USDC);
    assert_eq!(env.exposure(&mint).token_mint, mint);
}

#[test]
fn buy_policy_paused() {
    let mut env = Env::new();
    assert_ok(&env.update_config(ConfigUpdate { paused: Some(true), ..Default::default() }));
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    let q = env.quote(&buyer.key(), &mint, 10 * USDC, 300_000);
    let r = env.buy(&q, &buyer);
    assert_lifeline_err(&r, 1, LifelineError::Paused);
}

#[test]
fn buy_policy_quote_expired() {
    let mut env = Env::new();
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    let q = env.quote(&buyer.key(), &mint, 10 * USDC, 300_000);
    env.set_time(q.expires_at); // still valid at exactly expires_at
    assert_ok(&env.buy(&q, &buyer));
    let q2 = env.quote(&buyer.key(), &mint, 10 * USDC, 300_000);
    env.set_time(q2.expires_at + 1);
    let r = env.buy(&q2, &buyer);
    assert_lifeline_err(&r, 1, LifelineError::QuoteExpired);
}

#[test]
fn buy_policy_expires_before_issued() {
    let mut env = Env::new();
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    let mut q = env.quote(&buyer.key(), &mint, 10 * USDC, 300_000);
    q.issued_at = q.expires_at + 1;
    let r = env.buy(&q, &buyer);
    assert_lifeline_err(&r, 1, LifelineError::QuoteExpired);
}

#[test]
fn buy_policy_ttl_too_long() {
    let mut env = Env::new();
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    let mut q = env.quote(&buyer.key(), &mint, 10 * USDC, 300_000);
    q.expires_at = q.issued_at + 121;
    let r = env.buy(&q, &buyer);
    assert_lifeline_err(&r, 1, LifelineError::QuoteTtlTooLong);
    // 120 is the bound and is accepted
    let mut q = env.quote(&buyer.key(), &mint, 10 * USDC, 300_000);
    q.expires_at = q.issued_at + 120;
    assert_ok(&env.buy(&q, &buyer));
}

#[test]
fn buy_policy_ttl_above_config_bound() {
    let mut env = Env::new();
    assert_ok(&env.update_config(ConfigUpdate { max_quote_ttl_secs: Some(60), ..Default::default() }));
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    let q = env.quote(&buyer.key(), &mint, 10 * USDC, 300_000); // ttl 90 > 60
    let r = env.buy(&q, &buyer);
    assert_lifeline_err(&r, 1, LifelineError::QuoteTtlTooLong);
}

#[test]
fn buy_policy_bad_window() {
    let mut env = Env::new();
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    let mut q = env.quote(&buyer.key(), &mint, 10 * USDC, 300_000);
    q.window_secs = 3_600;
    let r = env.buy(&q, &buyer);
    assert_lifeline_err(&r, 1, LifelineError::BadWindow);
}

#[test]
fn buy_policy_zero_amounts() {
    let mut env = Env::new();
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    let q = env.quote(&buyer.key(), &mint, 0, 300_000);
    assert_lifeline_err(&env.buy(&q, &buyer), 1, LifelineError::ZeroAmount);
    let q = env.quote(&buyer.key(), &mint, 10 * USDC, 0);
    assert_lifeline_err(&env.buy(&q, &buyer), 1, LifelineError::ZeroAmount);
}

#[test]
fn buy_policy_premium_not_below_cover() {
    let mut env = Env::new();
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    // premium == cover and premium > cover are both rejected, even when validly signed
    let q = env.quote(&buyer.key(), &mint, 10 * USDC, 10 * USDC);
    assert_lifeline_err(&env.buy(&q, &buyer), 1, LifelineError::BadParam);
    let q = env.quote(&buyer.key(), &mint, 10 * USDC, 11 * USDC);
    assert_lifeline_err(&env.buy(&q, &buyer), 1, LifelineError::BadParam);
    assert_eq!(env.vault_state().locked, 0);
    // one unit below the cover is accepted
    let q = env.quote(&buyer.key(), &mint, 10 * USDC, 10 * USDC - 1);
    assert_ok(&env.buy(&q, &buyer));
}

#[test]
fn buy_policy_unknown_flag_bits() {
    let mut env = Env::new();
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    let mut q = env.quote(&buyer.key(), &mint, 10 * USDC, 300_000);
    q.flags = 0b100;
    assert_lifeline_err(&env.buy(&q, &buyer), 1, LifelineError::BadParam);
}

#[test]
fn buy_policy_replayed_quote_id() {
    let mut env = Env::new();
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    let q = env.quote(&buyer.key(), &mint, 10 * USDC, 300_000);
    assert_ok(&env.buy(&q, &buyer));
    let bal = env.token_balance(&buyer.usdc);
    // identical signed quote again: Policy PDA already exists
    let r = env.buy(&q, &buyer);
    assert_failed(&r);
    assert_eq!(env.token_balance(&buyer.usdc), bal, "no second premium charged");
    assert_eq!(env.vault_state().locked, 10 * USDC);
    // same quote_id, different (validly signed) terms: still rejected
    let mut q2 = env.quote(&buyer.key(), &mint, 20 * USDC, 600_000);
    q2.quote_id = q.quote_id;
    assert_failed(&env.buy(&q2, &buyer));
}

#[test]
fn buy_policy_cap_policy_max() {
    let mut env = Env::new(); // per_policy_max 200
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    let q = env.quote(&buyer.key(), &mint, 200 * USDC + 1, 6 * USDC);
    assert_lifeline_err(&env.buy(&q, &buyer), 1, LifelineError::CapPolicyMax);
}

#[test]
fn buy_policy_cap_token() {
    let params = VaultParams {
        max_utilization_bps: 10_000,
        per_token_cap_usdc: 300 * USDC,
        per_policy_max_usdc: 1_000 * USDC,
        daily_cap_bps_of_assets: 10_000,
    };
    let mut env = Env::with(params, 1_000 * USDC);
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    env.buy_simple(&buyer, &mint, 200 * USDC);
    let q = env.quote(&buyer.key(), &mint, 100 * USDC + 1, 3 * USDC);
    assert_lifeline_err(&env.buy(&q, &buyer), 1, LifelineError::CapToken);
    // exactly up to the cap is fine; another token is unaffected
    env.buy_simple(&buyer, &mint, 100 * USDC);
    let other = env.fresh_pubkey();
    env.buy_simple(&buyer, &other, 100 * USDC);
    assert_eq!(env.exposure(&mint).open_cover, 300 * USDC);
    assert_eq!(env.exposure(&other).open_cover, 100 * USDC);
}

#[test]
fn buy_policy_cap_daily_and_rollover() {
    let params = VaultParams {
        max_utilization_bps: 10_000,
        per_token_cap_usdc: 10_000 * USDC,
        per_policy_max_usdc: 10_000 * USDC,
        daily_cap_bps_of_assets: 1_000, // 100 USDC of 1000
    };
    let mut env = Env::with(params, 1_000 * USDC);
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    let q = env.quote(&buyer.key(), &mint, 100 * USDC + 1, 3 * USDC);
    assert_lifeline_err(&env.buy(&q, &buyer), 1, LifelineError::CapDaily);
    env.buy_simple(&buyer, &mint, 60 * USDC);
    // total_assets grew by the net premium, cap = 10% of it
    let q = env.quote(&buyer.key(), &mint, 50 * USDC, USDC);
    assert_lifeline_err(&env.buy(&q, &buyer), 1, LifelineError::CapDaily);
    // next UTC day: counter resets
    env.set_time(T0 + 86_400);
    env.buy_simple(&buyer, &mint, 60 * USDC);
    assert_eq!(env.vault_state().day_sold, 60 * USDC);
    assert_eq!(env.vault_state().day_index, T0 / 86_400 + 1);
}

#[test]
fn buy_policy_cap_utilization() {
    let params = VaultParams {
        max_utilization_bps: 1_000, // 100 USDC of 1000
        per_token_cap_usdc: 10_000 * USDC,
        per_policy_max_usdc: 10_000 * USDC,
        daily_cap_bps_of_assets: 10_000,
    };
    let mut env = Env::with(params, 1_000 * USDC);
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    let q = env.quote(&buyer.key(), &mint, 100 * USDC + 1, 3 * USDC);
    assert_lifeline_err(&env.buy(&q, &buyer), 1, LifelineError::CapUtilization);
    env.buy_simple(&buyer, &mint, 90 * USDC);
    env.set_time(T0 + 86_400); // daily counter irrelevant: locked persists
    let q = env.quote(&buyer.key(), &mint, 20 * USDC, USDC);
    assert_lifeline_err(&env.buy(&q, &buyer), 1, LifelineError::CapUtilization);
}

#[test]
fn buy_policy_empty_vault_rejects() {
    let mut env = Env::with(default_vault_params(), 0);
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    let q = env.quote(&buyer.key(), &mint, 10 * USDC, 300_000);
    assert_lifeline_err(&env.buy(&q, &buyer), 1, LifelineError::CapDaily);
}

#[test]
fn buy_policy_wrong_buyer_token_mint() {
    let mut env = Env::new();
    let buyer = env.new_user(0);
    let other = env.fresh_pubkey();
    env.set_mint(other, 6);
    let bad = env.new_token_account(&other, &buyer.key(), 100 * USDC);
    let mint = env.fresh_pubkey();
    let q = env.quote(&buyer.key(), &mint, 10 * USDC, 300_000);
    let ed = ed25519_ix(&env.pricing.clone(), &env.quote_msg(&q));
    let ix = env.buy_ix_with(&q, &buyer.key(), &bad, &env.treasury.clone(), &env.vault.clone(), &env.vault_usdc.clone());
    let r = env.send(&[ed, ix], &[&buyer.kp]);
    assert_lifeline_err(&r, 1, LifelineError::WrongMint);
}

#[test]
fn buy_policy_wrong_treasury() {
    let mut env = Env::new();
    let buyer = env.new_user(100 * USDC);
    let usdc = env.usdc_mint;
    let fake_treasury = env.new_token_account(&usdc, &buyer.key(), 0);
    let mint = env.fresh_pubkey();
    let q = env.quote(&buyer.key(), &mint, 10 * USDC, 300_000);
    let ed = ed25519_ix(&env.pricing.clone(), &env.quote_msg(&q));
    let ix = env.buy_ix_with(&q, &buyer.key(), &buyer.usdc, &fake_treasury, &env.vault.clone(), &env.vault_usdc.clone());
    let r = env.send(&[ed, ix], &[&buyer.kp]);
    assert_lifeline_err(&r, 1, LifelineError::WrongTreasury);
}

#[test]
fn buy_policy_wrong_vault_token_account() {
    let mut env = Env::new();
    assert_ok(&env.create_vault(1, default_vault_params()));
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    let q = env.quote(&buyer.key(), &mint, 10 * USDC, 300_000);
    let ed = ed25519_ix(&env.pricing.clone(), &env.quote_msg(&q));
    let ix = env.buy_ix_with(&q, &buyer.key(), &buyer.usdc, &env.treasury.clone(), &env.vault.clone(), &vault_usdc_pda(&vault_pda(1)));
    let r = env.send(&[ed, ix], &[&buyer.kp]);
    assert_lifeline_err(&r, 1, LifelineError::WrongVault);
}

#[test]
fn buy_policy_quote_for_other_vault() {
    // quote signed for vault 1, submitted against vault 0 -> message mismatch
    let mut env = Env::new();
    assert_ok(&env.create_vault(1, default_vault_params()));
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    let mut q = env.quote(&buyer.key(), &mint, 10 * USDC, 300_000);
    q.vault = vault_pda(1);
    let r = env.buy(&q, &buyer);
    assert_lifeline_err(&r, 1, LifelineError::MessageMismatch);
}

#[test]
fn buy_policy_insufficient_buyer_funds() {
    let mut env = Env::new();
    let buyer = env.new_user(100_000); // 0.1 USDC
    let mint = env.fresh_pubkey();
    let q = env.quote(&buyer.key(), &mint, 10 * USDC, 300_000);
    assert_failed(&env.buy(&q, &buyer));
    assert!(!env.exists(&policy_pda(&q.quote_id)));
}

#[test]
fn buy_policy_zero_fee_config() {
    let mut env = Env::new();
    assert_ok(&env.update_config(ConfigUpdate { protocol_fee_bps: Some(0), ..Default::default() }));
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    let q = env.buy_simple(&buyer, &mint, 10 * USDC);
    assert_eq!(env.token_balance(&env.treasury.clone()), 0);
    assert_eq!(env.policy(&q.quote_id).premium_net, q.premium);
}
