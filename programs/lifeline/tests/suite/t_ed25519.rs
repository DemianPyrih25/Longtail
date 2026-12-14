//! Ed25519 instruction-sysvar attacks against buy_policy and settle_policy.
use super::common::*;
use ed25519_dalek::SigningKey;
use lifeline::error::LifelineError;

fn setup() -> (Env, User, QuoteArgs) {
    let mut env = Env::new();
    let buyer = env.new_user(100 * USDC);
    let mint = env.fresh_pubkey();
    let q = env.quote(&buyer.key(), &mint, 10 * USDC, 300_000);
    (env, buyer, q)
}

#[test]
fn quote_missing_ed25519_ix() {
    let (mut env, buyer, q) = setup();
    let ix = env.buy_ix(&q, &buyer);
    let r = env.send(&[ix], &[&buyer.kp]);
    assert_lifeline_err(&r, 0, LifelineError::BadEd25519Ix);
}

#[test]
fn quote_ed25519_ix_after_buy() {
    let (mut env, buyer, q) = setup();
    let ed = ed25519_ix(&env.pricing.clone(), &env.quote_msg(&q));
    let ix = env.buy_ix(&q, &buyer);
    let r = env.send(&[ix, ed], &[&buyer.kp]);
    assert_lifeline_err(&r, 0, LifelineError::BadEd25519Ix);
}

#[test]
fn quote_ed25519_ix_not_immediately_before() {
    let (mut env, buyer, q) = setup();
    let ed = ed25519_ix(&env.pricing.clone(), &env.quote_msg(&q));
    let ix = env.buy_ix(&q, &buyer);
    let r = env.send(&[ed, compute_budget_ix(), ix], &[&buyer.kp]);
    assert_lifeline_err(&r, 2, LifelineError::BadEd25519Ix);
}

#[test]
fn quote_multiple_signatures() {
    let (mut env, buyer, q) = setup();
    let msg = env.quote_msg(&q);
    let other = SigningKey::from_bytes(&[42u8; 32]);
    let ed = ed25519_ix_entries(&[sign_entry(&env.pricing.clone(), &msg), sign_entry(&other, b"x")], u16::MAX);
    let ix = env.buy_ix(&q, &buyer);
    let r = env.send(&[ed, ix], &[&buyer.kp]);
    assert_lifeline_err(&r, 1, LifelineError::BadEd25519Ix);
}

#[test]
fn quote_zero_signatures() {
    let (mut env, buyer, q) = setup();
    let ed = ed25519_ix_entries(&[], u16::MAX);
    let ix = env.buy_ix(&q, &buyer);
    let r = env.send(&[ed, ix], &[&buyer.kp]);
    // the native program itself rejects num_signatures == 0 with no data, or our check does
    assert_failed(&r);
}

#[test]
fn quote_data_not_inline() {
    // offsets point at instruction 0 (the Ed25519 ix itself) instead of u16::MAX:
    // the native program verifies it, our program must still reject it
    let (mut env, buyer, q) = setup();
    let msg = env.quote_msg(&q);
    let ed = ed25519_ix_entries(&[sign_entry(&env.pricing.clone(), &msg)], 0);
    let ix = env.buy_ix(&q, &buyer);
    let r = env.send(&[ed, ix], &[&buyer.kp]);
    assert_lifeline_err(&r, 1, LifelineError::BadEd25519Ix);
}

#[test]
fn quote_wrong_signer_key() {
    let (mut env, buyer, q) = setup();
    let attacker = SigningKey::from_bytes(&[13u8; 32]);
    let ed = ed25519_ix(&attacker, &env.quote_msg(&q));
    let ix = env.buy_ix(&q, &buyer);
    let r = env.send(&[ed, ix], &[&buyer.kp]);
    assert_lifeline_err(&r, 1, LifelineError::SignerMismatch);
}

#[test]
fn quote_signed_by_settler_key_rejected() {
    let (mut env, buyer, q) = setup();
    let ed = ed25519_ix(&env.settler.clone(), &env.quote_msg(&q));
    let ix = env.buy_ix(&q, &buyer);
    let r = env.send(&[ed, ix], &[&buyer.kp]);
    assert_lifeline_err(&r, 1, LifelineError::SignerMismatch);
}

#[test]
fn quote_invalid_signature_bytes() {
    let (mut env, buyer, q) = setup();
    let msg = env.quote_msg(&q);
    let (pkb, mut sig, m) = sign_entry(&env.pricing.clone(), &msg);
    sig[0] ^= 0xff;
    let ed = ed25519_ix_entries(&[(pkb, sig, m)], u16::MAX);
    let ix = env.buy_ix(&q, &buyer);
    let r = env.send(&[ed, ix], &[&buyer.kp]);
    assert_failed(&r); // the native Ed25519 program fails the transaction
}

/// Every signed field tampered after signing must be detected.
#[test]
fn quote_tampered_fields() {
    let tamper: Vec<(&str, Box<dyn Fn(&mut QuoteArgs)>)> = vec![
        ("cover", Box::new(|q| q.cover += 1)),
        ("premium", Box::new(|q| q.premium -= 1)),
        ("issued_at", Box::new(|q| q.issued_at += 1)),
        ("expires_at", Box::new(|q| q.expires_at -= 1)),
        ("terms_commit", Box::new(|q| q.terms_commit[31] ^= 1)),
        ("flags", Box::new(|q| q.flags ^= 1)),
        ("model_version", Box::new(|q| q.model_version += 1)),
        ("quote_id", Box::new(|q| q.quote_id[15] ^= 1)),
    ];
    for (name, f) in tamper {
        let (mut env, buyer, q) = setup();
        let ed = ed25519_ix(&env.pricing.clone(), &env.quote_msg(&q));
        let mut q2 = q.clone();
        f(&mut q2);
        let ix = env.buy_ix(&q2, &buyer);
        let r = env.send(&[ed, ix], &[&buyer.kp]);
        println!("tampered {name}");
        assert_lifeline_err(&r, 1, LifelineError::MessageMismatch);
    }
}

#[test]
fn quote_tampered_accounts() {
    // token mint swapped
    let (mut env, buyer, q) = setup();
    let ed = ed25519_ix(&env.pricing.clone(), &env.quote_msg(&q));
    let mut q2 = q.clone();
    q2.token_mint = env.fresh_pubkey();
    let ix = env.buy_ix(&q2, &buyer);
    assert_lifeline_err(&env.send(&[ed, ix], &[&buyer.kp]), 1, LifelineError::MessageMismatch);

    // quote issued to another buyer, used by a thief
    let (mut env, buyer, q) = setup();
    let thief = env.new_user(100 * USDC);
    let ed = ed25519_ix(&env.pricing.clone(), &env.quote_msg(&q));
    let ix = env.buy_ix(&q, &thief);
    assert_lifeline_err(&env.send(&[ed, ix], &[&thief.kp]), 1, LifelineError::MessageMismatch);
    let _ = buyer;
}

#[test]
fn quote_wrong_domain_program_or_genesis() {
    let (mut env, buyer, q) = setup();
    let ix = env.buy_ix(&q, &buyer);
    // wrong domain
    let mut msg = env.quote_msg(&q);
    msg[0] = b'X';
    let ed = ed25519_ix(&env.pricing.clone(), &msg);
    assert_lifeline_err(&env.send(&[ed, ix.clone()], &[&buyer.kp]), 1, LifelineError::MessageMismatch);
    // wrong genesis (e.g. mainnet quote replayed on devnet)
    let mut msg = env.quote_msg(&q);
    msg[49] ^= 1;
    let ed = ed25519_ix(&env.pricing.clone(), &msg);
    assert_lifeline_err(&env.send(&[ed, ix.clone()], &[&buyer.kp]), 1, LifelineError::MessageMismatch);
    // other program id
    let msg = encode_quote(&solana_sdk_ids::system_program::ID, &env.genesis, &q);
    let ed = ed25519_ix(&env.pricing.clone(), &msg);
    assert_lifeline_err(&env.send(&[ed, ix.clone()], &[&buyer.kp]), 1, LifelineError::MessageMismatch);
    // truncated message
    let msg = env.quote_msg(&q);
    let ed = ed25519_ix(&env.pricing.clone(), &msg[..265]);
    assert_lifeline_err(&env.send(&[ed, ix.clone()], &[&buyer.kp]), 1, LifelineError::MessageMismatch);
    // extended message
    let mut msg = env.quote_msg(&q);
    msg.push(0);
    let ed = ed25519_ix(&env.pricing.clone(), &msg);
    assert_lifeline_err(&env.send(&[ed, ix], &[&buyer.kp]), 1, LifelineError::MessageMismatch);
}

#[test]
fn quote_after_pricing_key_rotation() {
    use lifeline::instructions::ConfigUpdate;
    let (mut env, buyer, q) = setup();
    let new_key = SigningKey::from_bytes(&[77u8; 32]);
    assert_ok(&env.update_config(ConfigUpdate { pricing_key: Some(pk(&new_key)), ..Default::default() }));
    // old key no longer accepted
    let r = env.buy(&q, &buyer);
    assert_lifeline_err(&r, 1, LifelineError::SignerMismatch);
    env.pricing = new_key;
    assert_ok(&env.buy(&q, &buyer));
}

// ---- settle_policy ----

fn setup_policy() -> (Env, User, QuoteArgs) {
    let (mut env, buyer, _) = setup();
    let mint = env.fresh_pubkey();
    let q = env.buy_simple(&buyer, &mint, 10 * USDC);
    (env, buyer, q)
}

#[test]
fn verdict_missing_ed25519_ix() {
    let (mut env, _b, q) = setup_policy();
    let v = env.verdict(&q.quote_id, 1, 0);
    let relayer = env.new_user(0);
    let ix = env.settle_ix(&v, &q.token_mint, &relayer.key());
    assert_lifeline_err(&env.send(&[ix], &[&relayer.kp]), 0, LifelineError::BadEd25519Ix);
}

#[test]
fn verdict_ed25519_at_wrong_index() {
    let (mut env, _b, q) = setup_policy();
    let v = env.verdict(&q.quote_id, 1, 0);
    let relayer = env.new_user(0);
    let ed = ed25519_ix(&env.settler.clone(), &env.verdict_msg(&v));
    let ix = env.settle_ix(&v, &q.token_mint, &relayer.key());
    assert_lifeline_err(&env.send(&[ed, compute_budget_ix(), ix], &[&relayer.kp]), 2, LifelineError::BadEd25519Ix);
}

#[test]
fn verdict_multiple_signatures() {
    let (mut env, _b, q) = setup_policy();
    let v = env.verdict(&q.quote_id, 1, 0);
    let relayer = env.new_user(0);
    let msg = env.verdict_msg(&v);
    let ed = ed25519_ix_entries(&[sign_entry(&env.settler.clone(), &msg), sign_entry(&env.settler.clone(), &msg)], u16::MAX);
    let ix = env.settle_ix(&v, &q.token_mint, &relayer.key());
    assert_lifeline_err(&env.send(&[ed, ix], &[&relayer.kp]), 1, LifelineError::BadEd25519Ix);
}

#[test]
fn verdict_wrong_signer_key() {
    let (mut env, _b, q) = setup_policy();
    let v = env.verdict(&q.quote_id, 1, 0);
    let relayer = env.new_user(0);
    // signed by the pricing key instead of the settler key
    let ed = ed25519_ix(&env.pricing.clone(), &env.verdict_msg(&v));
    let ix = env.settle_ix(&v, &q.token_mint, &relayer.key());
    assert_lifeline_err(&env.send(&[ed, ix], &[&relayer.kp]), 1, LifelineError::SignerMismatch);
}

#[test]
fn verdict_tampered() {
    let (mut env, buyer, q) = setup_policy();
    let q_other = env.buy_simple(&buyer, &q.token_mint, 10 * USDC);
    let relayer = env.new_user(0);
    // NO_EVENT-free tamper cases on a REFUSE verdict (always time-valid)
    let v = env.verdict(&q.quote_id, 3, 201);
    let ed = ed25519_ix(&env.settler.clone(), &env.verdict_msg(&v));
    let cases: Vec<Box<dyn Fn(&mut VerdictArgs)>> = vec![
        Box::new(|v| v.verdict = 1),
        Box::new(|v| v.code = 202),
        Box::new(|v| v.rule_version += 1),
        Box::new(|v| v.decided_at += 1),
        Box::new(|v| v.evidence_commit[0] ^= 1),
    ];
    for f in cases {
        let mut v2 = v.clone();
        f(&mut v2);
        let ix = env.settle_ix(&v2, &q.token_mint, &relayer.key());
        assert_lifeline_err(&env.send(&[ed.clone(), ix], &[&relayer.kp]), 1, LifelineError::MessageMismatch);
    }
    // verdict for policy A applied to policy B
    let mut v_b = v.clone();
    v_b.policy = policy_pda(&q_other.quote_id);
    let ix = env.settle_ix(&v_b, &q.token_mint, &relayer.key());
    assert_lifeline_err(&env.send(&[ed, ix], &[&relayer.kp]), 1, LifelineError::MessageMismatch);
    assert_eq!(env.policy(&q.quote_id).status, 0);
    assert_eq!(env.policy(&q_other.quote_id).status, 0);
}
