use super::common::*;
use lifeline::error::LifelineError;

fn setup() -> (Env, User, QuoteArgs) {
    let mut env = Env::new();
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    let q = env.buy_simple(&buyer, &mint, 100 * USDC);
    (env, buyer, q)
}

#[test]
fn settle_payout_happy() {
    let (mut env, _b, q) = setup();
    env.set_time(T0 + 3_600);
    let v = env.verdict(&q.quote_id, 1, 0);
    let m = assert_ok(&env.settle(&v, &q.token_mint));
    assert!(m.logs.iter().any(|l| l.starts_with("Program data: ")), "PolicySettled event emitted");
    println!("settle_policy compute units: {}", m.compute_units_consumed);
    assert!(m.compute_units_consumed < 200_000);
    let p = env.policy(&q.quote_id);
    assert_eq!(p.status, 1);
    assert_eq!(p.verdict_code, 0);
    assert_eq!(p.rule_version, RULE_VERSION);
    assert_eq!(p.evidence_commit, v.evidence_commit);
    assert_eq!(p.decided_at, T0 + 3_600);
    // the loss is marked at settlement: cover leaves NAV and locked, earmarked until claimed
    let vs = env.vault_state();
    assert_eq!(vs.locked, 0);
    assert_eq!(vs.pending_payouts, 100 * USDC);
    assert_eq!(vs.total_assets, 1_000 * USDC + p.premium_net - 100 * USDC);
    assert_eq!(env.token_balance(&env.vault_usdc.clone()), vs.total_assets + vs.pending_payouts);
    // per-token exposure stays occupied until the claim
    assert_eq!(env.exposure(&q.token_mint).open_cover, 100 * USDC);
}

#[test]
fn settle_payout_immediately_at_start() {
    let (mut env, _b, q) = setup();
    let v = env.verdict(&q.quote_id, 1, 0); // now == start_ts
    assert_ok(&env.settle(&v, &q.token_mint));
    assert_eq!(env.policy(&q.quote_id).status, 1);
}

#[test]
fn settle_payout_after_end_allowed() {
    let (mut env, _b, q) = setup();
    env.set_time(T0 + 86_400 + 600);
    let v = env.verdict(&q.quote_id, 1, 0);
    assert_ok(&env.settle(&v, &q.token_mint));
}

#[test]
fn settle_no_event_before_end_rejected() {
    let (mut env, _b, q) = setup();
    env.set_time(T0 + 3_600);
    let v = env.verdict(&q.quote_id, 2, 0);
    assert_lifeline_err(&env.settle(&v, &q.token_mint), 1, LifelineError::TooEarly);
    // exactly at end_ts is still too early
    env.set_time(T0 + 86_400);
    let v = env.verdict(&q.quote_id, 2, 0);
    assert_lifeline_err(&env.settle(&v, &q.token_mint), 1, LifelineError::TooEarly);
    // after end_ts but the verdict was decided before end_ts
    env.set_time(T0 + 86_400 + 60);
    let mut v = env.verdict(&q.quote_id, 2, 0);
    v.decided_at = T0 + 86_399;
    assert_lifeline_err(&env.settle(&v, &q.token_mint), 1, LifelineError::TooEarly);
    assert_eq!(env.policy(&q.quote_id).status, 0);
}

#[test]
fn settle_replay_no_event_immediate() {
    let mut env = Env::new();
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    let mut q = env.quote(&buyer.key(), &mint, 100 * USDC, 3 * USDC);
    q.flags = 0b01; // REPLAY
    assert_ok(&env.buy(&q, &buyer));
    env.set_time(T0 + 60);
    // the replay's decision time is its historical as_of, long before start_ts
    let mut v = env.verdict(&q.quote_id, 2, 0);
    v.decided_at = T0 - 30 * 86_400;
    assert_ok(&env.settle(&v, &q.token_mint));
    let p = env.policy(&q.quote_id);
    assert_eq!(p.status, 2);
    assert_eq!(p.decided_at, T0 - 30 * 86_400);
    assert_eq!(env.vault_state().locked, 0);
    assert_eq!(env.exposure(&q.token_mint).open_cover, 0);
}

#[test]
fn settle_no_event_after_end_unlocks() {
    let (mut env, _b, q) = setup();
    env.set_time(T0 + 86_400 + 1_800);
    let v = env.verdict(&q.quote_id, 2, 0);
    assert_ok(&env.settle(&v, &q.token_mint));
    let p = env.policy(&q.quote_id);
    assert_eq!(p.status, 2);
    assert_eq!(env.vault_state().locked, 0);
    assert_eq!(env.exposure(&q.token_mint).open_cover, 0);
    // premium stays with the vault
    assert_eq!(env.vault_state().total_assets, 1_000 * USDC + p.premium_net);
}

#[test]
fn settle_refuse_any_time_unlocks() {
    let (mut env, _b, q) = setup();
    env.set_time(T0 + 7_200);
    let v = env.verdict(&q.quote_id, 3, 201);
    assert_ok(&env.settle(&v, &q.token_mint));
    let p = env.policy(&q.quote_id);
    assert_eq!(p.status, 3);
    assert_eq!(p.verdict_code, 201);
    assert_eq!(env.vault_state().locked, 0);
    assert_eq!(env.exposure(&q.token_mint).open_cover, 0);
}

#[test]
fn settle_refuse_code_bounds_accepted() {
    for code in [200u16, 205, 301, 302, 399] {
        let (mut env, _b, q) = setup();
        let v = env.verdict(&q.quote_id, 3, code);
        assert_ok(&env.settle(&v, &q.token_mint));
        assert_eq!(env.policy(&q.quote_id).verdict_code, code);
    }
}

#[test]
fn settle_delay_verdict_rejected() {
    let (mut env, _b, q) = setup();
    let v = env.verdict(&q.quote_id, 4, 401);
    assert_lifeline_err(&env.settle(&v, &q.token_mint), 1, LifelineError::BadVerdict);
    for bad in [0u8, 5, 255] {
        let v = env.verdict(&q.quote_id, bad, 0);
        assert_lifeline_err(&env.settle(&v, &q.token_mint), 1, LifelineError::BadVerdict);
    }
    assert_eq!(env.policy(&q.quote_id).status, 0);
}

#[test]
fn settle_bad_code_ranges() {
    let (mut env, _b, q) = setup();
    for (verdict, code) in [(1u8, 1u16), (1, 201), (3, 0), (3, 199), (3, 400), (3, 401), (3, 1001), (3, u16::MAX)] {
        let v = env.verdict(&q.quote_id, verdict, code);
        println!("verdict {verdict} code {code}");
        assert_lifeline_err(&env.settle(&v, &q.token_mint), 1, LifelineError::BadCode);
    }
    env.set_time(T0 + 86_400 + 60);
    let v = env.verdict(&q.quote_id, 2, 5);
    assert_lifeline_err(&env.settle(&v, &q.token_mint), 1, LifelineError::BadCode);
    assert_eq!(env.policy(&q.quote_id).status, 0);
}

#[test]
fn settle_twice_rejected() {
    let (mut env, _b, q) = setup();
    let v = env.verdict(&q.quote_id, 1, 0);
    assert_ok(&env.settle(&v, &q.token_mint));
    let v2 = env.verdict(&q.quote_id, 3, 201);
    assert_lifeline_err(&env.settle(&v2, &q.token_mint), 1, LifelineError::PolicyNotActive);
    // replaying the exact same verdict is also rejected
    assert_lifeline_err(&env.settle(&v, &q.token_mint), 1, LifelineError::PolicyNotActive);
}

#[test]
fn settle_wrong_vault() {
    let (mut env, _b, q) = setup();
    assert_ok(&env.create_vault(1, default_vault_params()));
    let v = env.verdict(&q.quote_id, 3, 201);
    let relayer = env.new_user(0);
    let ed = ed25519_ix(&env.settler.clone(), &env.verdict_msg(&v));
    let ix = env.settle_ix_with(&v, &v.policy, &vault_pda(1), &exposure_pda(&env.vault.clone(), &q.token_mint), &relayer.key());
    assert_lifeline_err(&env.send(&[ed, ix], &[&relayer.kp]), 1, LifelineError::WrongVault);
}

#[test]
fn settle_wrong_exposure_account() {
    let (mut env, buyer, q) = setup();
    let other_mint = env.fresh_pubkey();
    env.buy_simple(&buyer, &other_mint, 10 * USDC);
    let v = env.verdict(&q.quote_id, 3, 201);
    let relayer = env.new_user(0);
    let ed = ed25519_ix(&env.settler.clone(), &env.verdict_msg(&v));
    let ix = env.settle_ix_with(&v, &v.policy, &env.vault.clone(), &exposure_pda(&env.vault.clone(), &other_mint), &relayer.key());
    assert_failed(&env.send(&[ed, ix], &[&relayer.kp]));
    assert_eq!(env.exposure(&other_mint).open_cover, 10 * USDC);
}

#[test]
fn settle_works_while_paused() {
    use lifeline::instructions::ConfigUpdate;
    let (mut env, _b, q) = setup();
    assert_ok(&env.update_config(ConfigUpdate { paused: Some(true), ..Default::default() }));
    let v = env.verdict(&q.quote_id, 1, 0);
    assert_ok(&env.settle(&v, &q.token_mint));
}
