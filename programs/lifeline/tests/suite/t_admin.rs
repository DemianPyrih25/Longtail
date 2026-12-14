use super::common::*;
use lifeline::error::LifelineError;
use lifeline::instructions::ConfigUpdate;
use solana_keypair::Keypair;
use solana_signer::Signer;

#[test]
fn initialize_config_happy() {
    let mut env = Env::bare();
    assert_ok(&env.initialize_config(1_000));
    let c = env.config();
    assert_eq!(c.admin, env.admin.pubkey());
    assert_eq!(c.pricing_key, pk(&env.pricing));
    assert_eq!(c.settler_key, pk(&env.settler));
    assert_eq!(c.usdc_mint, env.usdc_mint);
    assert_eq!(c.treasury, env.treasury);
    assert_eq!(c.protocol_fee_bps, 1_000);
    assert_eq!(c.max_quote_ttl_secs, 120);
    assert_eq!(c.expire_grace_secs, 21_600);
    assert!(!c.paused);
}

#[test]
fn initialize_config_front_run_by_non_upgrade_authority() {
    let mut env = Env::bare();
    let mallory = Keypair::new();
    env.svm.airdrop(&mallory.pubkey(), 10_000_000_000).unwrap();
    let t = env.new_token_account(&env.usdc_mint.clone(), &mallory.pubkey(), 0);
    let ix = env.initialize_config_ix(&mallory.pubkey(), &t, 1_000);
    let r = env.send(&[ix], &[&mallory]);
    assert_lifeline_err(&r, 0, LifelineError::Unauthorized);
    assert!(!env.exists(&config_pda()));
    // the real upgrade authority can still initialize afterwards
    assert_ok(&env.initialize_config(1_000));
    assert_eq!(env.config().admin, env.admin.pubkey());
}

#[test]
fn initialize_config_immutable_program_rejected() {
    let mut env = Env::bare();
    env.set_upgrade_authority(None);
    let r = env.initialize_config(1_000);
    assert_lifeline_err(&r, 0, LifelineError::Unauthorized);
}

#[test]
fn initialize_config_fake_program_data_rejected() {
    let mut env = Env::bare();
    // a look-alike ProgramData account (right owner, right layout, attacker as authority) at another address
    let mallory = Keypair::new();
    env.svm.airdrop(&mallory.pubkey(), 10_000_000_000).unwrap();
    let mut fake = env.svm.get_account(&program_data_pda()).unwrap();
    fake.data[12] = 1;
    fake.data[13..45].copy_from_slice(mallory.pubkey().as_ref());
    let fake_addr = env.fresh_pubkey();
    env.svm.set_account(fake_addr, fake).unwrap();
    let t = env.new_token_account(&env.usdc_mint.clone(), &mallory.pubkey(), 0);
    let mut ix = env.initialize_config_ix(&mallory.pubkey(), &t, 1_000);
    ix.accounts[4].pubkey = fake_addr; // program_data slot
    let r = env.send(&[ix], &[&mallory]);
    assert_failed(&r); // ConstraintSeeds
    assert!(!env.exists(&config_pda()));
}

#[test]
fn initialize_config_twice_fails() {
    let mut env = Env::bare();
    assert_ok(&env.initialize_config(1_000));
    let r = env.initialize_config(500);
    assert_failed(&r);
}

#[test]
fn initialize_config_fee_too_high() {
    let mut env = Env::bare();
    let r = env.initialize_config(5_001);
    assert_lifeline_err(&r, 0, LifelineError::BadParam);
}

#[test]
fn initialize_config_treasury_wrong_mint() {
    let mut env = Env::bare();
    let other_mint = env.fresh_pubkey();
    env.set_mint(other_mint, 6);
    let admin = env.admin.insecure_clone();
    let bad_treasury = env.new_token_account(&other_mint, &admin.pubkey(), 0);
    let ix = env.initialize_config_ix(&admin.pubkey(), &bad_treasury, 1_000);
    let r = env.send(&[ix], &[&admin]);
    assert_lifeline_err(&r, 0, LifelineError::WrongMint);
}

#[test]
fn update_config_happy() {
    let mut env = Env::new();
    let new_pricing = Keypair::new().pubkey();
    let new_settler = Keypair::new().pubkey();
    assert_ok(&env.update_config(ConfigUpdate {
        pricing_key: Some(new_pricing),
        settler_key: Some(new_settler),
        protocol_fee_bps: Some(500),
        max_quote_ttl_secs: Some(60),
        expire_grace_secs: Some(3_600),
        paused: Some(true),
        ..Default::default()
    }));
    let c = env.config();
    assert_eq!(c.pricing_key, new_pricing);
    assert_eq!(c.settler_key, new_settler);
    assert_eq!(c.protocol_fee_bps, 500);
    assert_eq!(c.max_quote_ttl_secs, 60);
    assert_eq!(c.expire_grace_secs, 3_600);
    assert!(c.paused);
    // empty update is a no-op
    assert_ok(&env.update_config(ConfigUpdate::default()));
    assert_eq!(env.config().protocol_fee_bps, 500);
}

#[test]
fn update_config_rotate_admin() {
    let mut env = Env::new();
    let new_admin = env.new_user(0);
    assert_ok(&env.update_config(ConfigUpdate { admin: Some(new_admin.key()), ..Default::default() }));
    // old admin no longer authorized
    let r = env.update_config(ConfigUpdate { paused: Some(true), ..Default::default() });
    assert_lifeline_err(&r, 0, LifelineError::Unauthorized);
    assert_ok(&env.update_config_as(&new_admin.kp, ConfigUpdate { paused: Some(true), ..Default::default() }));
    assert!(env.config().paused);
}

#[test]
fn update_config_unauthorized() {
    let mut env = Env::new();
    let mallory = env.new_user(0);
    let r = env.update_config_as(&mallory.kp, ConfigUpdate { paused: Some(true), ..Default::default() });
    assert_lifeline_err(&r, 0, LifelineError::Unauthorized);
}

#[test]
fn update_config_ttl_bound() {
    let mut env = Env::new();
    let r = env.update_config(ConfigUpdate { max_quote_ttl_secs: Some(121), ..Default::default() });
    assert_lifeline_err(&r, 0, LifelineError::QuoteTtlTooLong);
    let r = env.update_config(ConfigUpdate { max_quote_ttl_secs: Some(0), ..Default::default() });
    assert_lifeline_err(&r, 0, LifelineError::BadParam);
}

#[test]
fn update_config_bad_fee_and_grace() {
    let mut env = Env::new();
    let r = env.update_config(ConfigUpdate { protocol_fee_bps: Some(5_001), ..Default::default() });
    assert_lifeline_err(&r, 0, LifelineError::BadParam);
    let r = env.update_config(ConfigUpdate { expire_grace_secs: Some(-1), ..Default::default() });
    assert_lifeline_err(&r, 0, LifelineError::BadParam);
    let r = env.update_config(ConfigUpdate { expire_grace_secs: Some(30 * 86_400 + 1), ..Default::default() });
    assert_lifeline_err(&r, 0, LifelineError::BadParam);
}

#[test]
fn create_vault_happy() {
    let mut env = Env::bare();
    assert_ok(&env.initialize_config(1_000));
    let p = default_vault_params();
    assert_ok(&env.create_vault(1, p));
    let v: lifeline::state::Vault = env.fetch(&vault_pda(1));
    assert_eq!(v.tier, 1);
    assert_eq!(v.usdc_vault, vault_usdc_pda(&vault_pda(1)));
    assert_eq!(v.total_assets, 0);
    assert_eq!(v.total_shares, 0);
    assert_eq!(v.locked, 0);
    assert_eq!(v.max_utilization_bps, 8_000);
    assert_eq!(v.per_token_cap_usdc, p.per_token_cap_usdc);
    assert_eq!(v.per_policy_max_usdc, p.per_policy_max_usdc);
    assert_eq!(v.daily_cap_bps_of_assets, 2_500);
    // vault token account is owned by the vault PDA and holds USDC
    let ta = env.svm.get_account(&vault_usdc_pda(&vault_pda(1))).unwrap();
    use solana_program_pack::Pack;
    let st = spl_token_interface::state::Account::unpack(&ta.data).unwrap();
    assert_eq!(st.owner, vault_pda(1));
    assert_eq!(st.mint, env.usdc_mint);
}

#[test]
fn create_vault_unauthorized() {
    let mut env = Env::bare();
    assert_ok(&env.initialize_config(1_000));
    let mallory = env.new_user(0);
    let r = env.create_vault_as(&mallory.kp, 0, default_vault_params());
    assert_lifeline_err(&r, 0, LifelineError::Unauthorized);
}

#[test]
fn create_vault_bad_tier_and_params() {
    let mut env = Env::bare();
    assert_ok(&env.initialize_config(1_000));
    let r = env.create_vault(2, default_vault_params());
    assert_lifeline_err(&r, 0, LifelineError::BadParam);
    let mut p = default_vault_params();
    p.max_utilization_bps = 10_001;
    let r = env.create_vault(0, p);
    assert_lifeline_err(&r, 0, LifelineError::BadParam);
    let mut p = default_vault_params();
    p.daily_cap_bps_of_assets = 10_001;
    let r = env.create_vault(0, p);
    assert_lifeline_err(&r, 0, LifelineError::BadParam);
}

#[test]
fn create_vault_twice_fails() {
    let mut env = Env::new();
    let r = env.create_vault(0, default_vault_params());
    assert_failed(&r);
}
