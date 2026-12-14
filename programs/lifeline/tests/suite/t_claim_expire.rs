use super::common::*;
use lifeline::error::LifelineError;
use lifeline::instructions::ConfigUpdate;

fn setup() -> (Env, User, QuoteArgs) {
    let mut env = Env::new();
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    let q = env.buy_simple(&buyer, &mint, 100 * USDC);
    (env, buyer, q)
}

fn payout(env: &mut Env, q: &QuoteArgs) {
    let v = env.verdict(&q.quote_id, 1, 0);
    assert_ok(&env.settle(&v, &q.token_mint));
}

#[test]
fn claim_happy() {
    let (mut env, buyer, q) = setup();
    payout(&mut env, &q);
    let before = env.vault_state();
    let bal = env.token_balance(&buyer.usdc);
    let m = assert_ok(&env.claim(&q, &buyer));
    assert!(m.logs.iter().any(|l| l.starts_with("Program data: ")), "PolicyClaimed event emitted");
    assert_eq!(env.token_balance(&buyer.usdc), bal + 100 * USDC);
    let v = env.vault_state();
    // NAV was already marked down at settlement; claim only pays out the earmarked cover
    assert_eq!(before.pending_payouts, 100 * USDC);
    assert_eq!(v.total_assets, before.total_assets);
    assert_eq!(v.locked, 0);
    assert_eq!(v.pending_payouts, 0);
    assert_eq!(env.token_balance(&env.vault_usdc.clone()), v.total_assets);
    assert_eq!(env.exposure(&q.token_mint).open_cover, 0);
    assert_eq!(env.policy(&q.quote_id).status, 4);
}

#[test]
fn claim_no_deadline() {
    let (mut env, buyer, q) = setup();
    payout(&mut env, &q);
    env.set_time(T0 + 365 * 86_400);
    assert_ok(&env.claim(&q, &buyer));
}

#[test]
fn claim_on_active_policy() {
    let (mut env, buyer, q) = setup();
    assert_lifeline_err(&env.claim(&q, &buyer), 0, LifelineError::NotPayout);
}

#[test]
fn claim_on_no_event_and_refused() {
    let (mut env, buyer, q) = setup();
    env.set_time(T0 + 86_400 + 60);
    let v = env.verdict(&q.quote_id, 2, 0);
    assert_ok(&env.settle(&v, &q.token_mint));
    assert_lifeline_err(&env.claim(&q, &buyer), 0, LifelineError::NotPayout);

    let (mut env, buyer, q) = setup();
    let v = env.verdict(&q.quote_id, 3, 202);
    assert_ok(&env.settle(&v, &q.token_mint));
    assert_lifeline_err(&env.claim(&q, &buyer), 0, LifelineError::NotPayout);
}

#[test]
fn claim_twice() {
    let (mut env, buyer, q) = setup();
    payout(&mut env, &q);
    assert_ok(&env.claim(&q, &buyer));
    assert_lifeline_err(&env.claim(&q, &buyer), 0, LifelineError::NotPayout);
}

#[test]
fn claim_by_non_buyer() {
    let (mut env, _buyer, q) = setup();
    payout(&mut env, &q);
    let thief = env.new_user(0);
    assert_lifeline_err(&env.claim(&q, &thief), 0, LifelineError::Unauthorized);
}

#[test]
fn claim_to_foreign_token_account() {
    let (mut env, buyer, q) = setup();
    payout(&mut env, &q);
    let other = env.new_user(0);
    let ix = env.claim_ix(&q.quote_id, &q.token_mint, &buyer.key(), &other.usdc);
    assert_lifeline_err(&env.send(&[ix], &[&buyer.kp]), 0, LifelineError::Unauthorized);
}

#[test]
fn claim_wrong_mint_account() {
    let (mut env, buyer, q) = setup();
    payout(&mut env, &q);
    let other_mint = env.fresh_pubkey();
    env.set_mint(other_mint, 6);
    let bad = env.new_token_account(&other_mint, &buyer.key(), 0);
    let ix = env.claim_ix(&q.quote_id, &q.token_mint, &buyer.key(), &bad);
    assert_lifeline_err(&env.send(&[ix], &[&buyer.kp]), 0, LifelineError::WrongMint);
}

#[test]
fn claim_works_while_paused() {
    let (mut env, buyer, q) = setup();
    payout(&mut env, &q);
    assert_ok(&env.update_config(ConfigUpdate { paused: Some(true), ..Default::default() }));
    assert_ok(&env.claim(&q, &buyer));
}

#[test]
fn expire_before_grace() {
    let (mut env, buyer, q) = setup();
    env.set_time(T0 + 86_400 + 21_600); // == end + grace: not yet
    assert_lifeline_err(&env.expire(&q, &buyer.usdc), 0, LifelineError::TooEarly);
    env.set_time(T0 + 3_600);
    assert_lifeline_err(&env.expire(&q, &buyer.usdc), 0, LifelineError::TooEarly);
}

#[test]
fn expire_happy_refunds_net_premium() {
    let (mut env, buyer, q) = setup();
    let p = env.policy(&q.quote_id);
    let before = env.vault_state();
    let bal = env.token_balance(&buyer.usdc);
    env.set_time(T0 + 86_400 + 21_601);
    let m = assert_ok(&env.expire(&q, &buyer.usdc));
    assert!(m.logs.iter().any(|l| l.starts_with("Program data: ")), "PolicyExpired event emitted");
    assert_eq!(env.token_balance(&buyer.usdc), bal + p.premium_net);
    let v = env.vault_state();
    assert_eq!(v.locked, 0);
    assert_eq!(v.total_assets, before.total_assets - p.premium_net);
    assert_eq!(v.total_assets, 1_000 * USDC, "underwriters do not profit from a settler failure");
    assert_eq!(env.exposure(&q.token_mint).open_cover, 0);
    assert_eq!(env.policy(&q.quote_id).status, 5);
    // a second expire is a no-op
    assert_ok(&env.expire(&q, &buyer.usdc));
    assert_eq!(env.token_balance(&buyer.usdc), bal + p.premium_net);
    // expired policy can no longer be settled
    let v = env.verdict(&q.quote_id, 1, 0);
    assert_lifeline_err(&env.settle(&v, &q.token_mint), 1, LifelineError::PolicyNotActive);
}

#[test]
fn expire_is_noop_for_settled_policy() {
    let (mut env, buyer, q) = setup();
    payout(&mut env, &q);
    env.set_time(T0 + 86_400 + 21_601);
    let bal = env.token_balance(&buyer.usdc);
    assert_ok(&env.expire(&q, &buyer.usdc));
    assert_eq!(env.policy(&q.quote_id).status, 1);
    assert_eq!(env.token_balance(&buyer.usdc), bal);
    assert_eq!(env.vault_state().locked, 0);
    assert_eq!(env.vault_state().pending_payouts, 100 * USDC, "expire does not touch an earmarked payout");
    // payout still claimable
    assert_ok(&env.claim(&q, &buyer));
}

#[test]
fn expire_refund_must_go_to_buyer() {
    let (mut env, _buyer, q) = setup();
    env.set_time(T0 + 86_400 + 21_601);
    let other = env.new_user(0);
    assert_lifeline_err(&env.expire(&q, &other.usdc), 0, LifelineError::Unauthorized);
}

#[test]
fn expire_respects_updated_grace() {
    let (mut env, buyer, q) = setup();
    assert_ok(&env.update_config(ConfigUpdate { expire_grace_secs: Some(0), ..Default::default() }));
    env.set_time(T0 + 86_400);
    assert_lifeline_err(&env.expire(&q, &buyer.usdc), 0, LifelineError::TooEarly);
    env.set_time(T0 + 86_401);
    assert_ok(&env.expire(&q, &buyer.usdc));
}

// ---- expire on a settled NO_EVENT / REFUSE policy: finalize, no funds move ----

struct Snapshot {
    buyer: u64,
    vault_usdc: u64,
    total_assets: u64,
    locked: u64,
    pending: u64,
    open_cover: u64,
}

fn snapshot(env: &Env, buyer: &User, mint: &anchor_lang::prelude::Pubkey) -> Snapshot {
    let v = env.vault_state();
    Snapshot {
        buyer: env.token_balance(&buyer.usdc),
        vault_usdc: env.token_balance(&env.vault_usdc.clone()),
        total_assets: v.total_assets,
        locked: v.locked,
        pending: v.pending_payouts,
        open_cover: env.exposure(mint).open_cover,
    }
}

fn assert_no_fund_movement(a: &Snapshot, b: &Snapshot) {
    assert_eq!(a.buyer, b.buyer, "buyer balance unchanged");
    assert_eq!(a.vault_usdc, b.vault_usdc, "vault token balance unchanged");
    assert_eq!(a.total_assets, b.total_assets, "total_assets unchanged");
    assert_eq!(a.locked, b.locked, "locked unchanged (cover was unlocked at settlement)");
    assert_eq!(a.pending, b.pending, "pending_payouts unchanged");
    assert_eq!(a.open_cover, b.open_cover, "exposure unchanged (released at settlement)");
}

#[test]
fn expire_finalizes_settled_no_event() {
    let mut env = Env::new();
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    let q = env.buy_simple(&buyer, &mint, 100 * USDC);
    // a second open policy on the same token must keep its lock and exposure
    let q2 = env.buy_simple(&buyer, &mint, 50 * USDC);
    env.set_time(T0 + 86_400 + 1_800);
    let v = env.verdict(&q.quote_id, 2, 0);
    assert_ok(&env.settle(&v, &q.token_mint));
    let settled = env.policy(&q.quote_id);
    assert_eq!(settled.status, 2);
    assert_eq!(env.vault_state().locked, 50 * USDC);
    assert_eq!(env.exposure(&mint).open_cover, 50 * USDC);

    let before = snapshot(&env, &buyer, &mint);
    let m = assert_ok(&env.expire(&q, &buyer.usdc));
    assert!(m.logs.iter().any(|l| l.starts_with("Program data: ")), "PolicyExpired event emitted");
    assert_no_fund_movement(&before, &snapshot(&env, &buyer, &mint));
    let p = env.policy(&q.quote_id);
    assert_eq!(p.status, 5);
    // the verdict stays readable onchain
    assert_eq!(p.verdict_code, 0);
    assert_eq!(p.rule_version, settled.rule_version);
    assert_eq!(p.decided_at, settled.decided_at);
    assert_eq!(p.evidence_commit, settled.evidence_commit);
    assert_ne!(p.evidence_commit, [0u8; 32]);
    assert!(env.exists(&policy_pda(&q.quote_id)), "account kept, not closed");
    // the other policy is untouched
    assert_eq!(env.policy(&q2.quote_id).status, 0);

    // second expire is a no-op; a finalized policy cannot be settled or claimed
    let before = snapshot(&env, &buyer, &mint);
    assert_ok(&env.expire(&q, &buyer.usdc));
    assert_no_fund_movement(&before, &snapshot(&env, &buyer, &mint));
    assert_eq!(env.policy(&q.quote_id).status, 5);
    let v = env.verdict(&q.quote_id, 1, 0);
    assert_lifeline_err(&env.settle(&v, &q.token_mint), 1, LifelineError::PolicyNotActive);
    assert_lifeline_err(&env.claim(&q, &buyer), 0, LifelineError::NotPayout);
}

#[test]
fn expire_finalizes_replay_no_event_before_end() {
    let mut env = Env::new();
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    let mut q = env.quote(&buyer.key(), &mint, 100 * USDC, 3 * USDC);
    q.flags = 0b01; // REPLAY
    assert_ok(&env.buy(&q, &buyer));
    env.set_time(T0 + 60);
    let mut v = env.verdict(&q.quote_id, 2, 0);
    v.decided_at = T0 - 30 * 86_400;
    assert_ok(&env.settle(&v, &q.token_mint));
    let before = snapshot(&env, &buyer, &mint);
    // no time condition: nothing economic happens, the cover was unlocked at settlement
    assert_ok(&env.expire(&q, &buyer.usdc));
    assert_no_fund_movement(&before, &snapshot(&env, &buyer, &mint));
    let p = env.policy(&q.quote_id);
    assert_eq!(p.status, 5);
    assert_eq!(p.decided_at, T0 - 30 * 86_400);
    assert_eq!(before.locked, 0);
    assert_eq!(before.total_assets, 1_000 * USDC + p.premium_net, "net premium stays with the vault");
}

#[test]
fn expire_finalizes_refused() {
    let (mut env, buyer, q) = setup();
    env.set_time(T0 + 3_600);
    let v = env.verdict(&q.quote_id, 3, 201);
    assert_ok(&env.settle(&v, &q.token_mint));
    let settled = env.policy(&q.quote_id);
    let before = snapshot(&env, &buyer, &q.token_mint);
    assert_ok(&env.expire(&q, &buyer.usdc));
    assert_no_fund_movement(&before, &snapshot(&env, &buyer, &q.token_mint));
    let p = env.policy(&q.quote_id);
    assert_eq!(p.status, 5);
    assert_eq!(p.verdict_code, 201, "REFUSE code kept onchain");
    assert_eq!(p.evidence_commit, settled.evidence_commit);
    assert_eq!(p.decided_at, settled.decided_at);
    assert_lifeline_err(&env.claim(&q, &buyer), 0, LifelineError::NotPayout);
}

#[test]
fn expire_finalize_requires_buyer_token_account() {
    let (mut env, _buyer, q) = setup();
    env.set_time(T0 + 86_400 + 60);
    let v = env.verdict(&q.quote_id, 2, 0);
    assert_ok(&env.settle(&v, &q.token_mint));
    let other = env.new_user(0);
    assert_lifeline_err(&env.expire(&q, &other.usdc), 0, LifelineError::Unauthorized);
    assert_eq!(env.policy(&q.quote_id).status, 2);
}

#[test]
fn expire_finalize_works_while_paused() {
    let (mut env, buyer, q) = setup();
    env.set_time(T0 + 86_400 + 60);
    let v = env.verdict(&q.quote_id, 2, 0);
    assert_ok(&env.settle(&v, &q.token_mint));
    assert_ok(&env.update_config(ConfigUpdate { paused: Some(true), ..Default::default() }));
    assert_ok(&env.expire(&q, &buyer.usdc));
    assert_eq!(env.policy(&q.quote_id).status, 5);
}

#[test]
fn expire_is_noop_for_claimed_policy() {
    let (mut env, buyer, q) = setup();
    payout(&mut env, &q);
    assert_ok(&env.claim(&q, &buyer));
    env.set_time(T0 + 86_400 + 21_601);
    let before = snapshot(&env, &buyer, &q.token_mint);
    assert_ok(&env.expire(&q, &buyer.usdc));
    assert_no_fund_movement(&before, &snapshot(&env, &buyer, &q.token_mint));
    assert_eq!(env.policy(&q.quote_id).status, 4);
}

#[test]
fn expire_after_finalize_frees_withdrawal_capital() {
    // NO_EVENT -> expire leaves the earned net premium with the underwriters, fully withdrawable
    let (mut env, buyer, q) = setup();
    env.set_time(T0 + 86_400 + 60);
    let v = env.verdict(&q.quote_id, 2, 0);
    assert_ok(&env.settle(&v, &q.token_mint));
    assert_ok(&env.expire(&q, &buyer.usdc));
    let v = env.vault_state();
    assert_eq!(v.locked, 0);
    assert_eq!(v.total_assets, 1_000 * USDC + env.policy(&q.quote_id).premium_net);
    assert_eq!(env.token_balance(&env.vault_usdc.clone()), v.total_assets);
}
