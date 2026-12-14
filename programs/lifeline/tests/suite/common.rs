//! Shared LiteSVM harness for the Lifeline program tests.
//!
//! Token mints and token accounts are written directly into the SVM (packed SPL Token state),
//! everything else goes through real transactions against the built `lifeline.so`.

#![allow(dead_code)]

use anchor_lang::prelude::Pubkey;
use anchor_lang::{AccountDeserialize, InstructionData, ToAccountMetas};
use ed25519_dalek::{Signer as DalekSigner, SigningKey};
use litesvm::types::{FailedTransactionMetadata, TransactionMetadata};
use litesvm::LiteSVM;
use solana_account::Account;
use solana_instruction_error::InstructionError;
use solana_keypair::Keypair;
use solana_program_option::COption;
use solana_program_pack::Pack;
use solana_signer::Signer;
use solana_transaction::Transaction;
use solana_transaction_error::TransactionError;

use anchor_lang::solana_program::instruction::{AccountMeta, Instruction};
use lifeline::error::LifelineError;
use lifeline::instructions::{ConfigUpdate, VaultParams};
use lifeline::state::{BookCommit, Config, Policy, Position, TokenExposure, Vault};

pub type TxResult = Result<TransactionMetadata, FailedTransactionMetadata>;

pub const USDC: u64 = 1_000_000;
/// 2026-12-14 00:00:00 UTC
pub const T0: i64 = 1_797_206_400;
pub const QUOTE_TTL: i64 = 90;
pub const WINDOW: u32 = 86_400;
pub const GRACE: i64 = 21_600;
pub const MODEL_VERSION: u32 = (1 << 16) | (0 << 8) | 0;
pub const RULE_VERSION: u32 = 1 << 16;

pub const ED25519_PROGRAM_ID: Pubkey = solana_sdk_ids::ed25519_program::ID;
pub const TOKEN_PROGRAM_ID: Pubkey = spl_token_interface::ID;
pub const SYSTEM_PROGRAM_ID: Pubkey = solana_sdk_ids::system_program::ID;
pub const INSTRUCTIONS_SYSVAR_ID: Pubkey = solana_sdk_ids::sysvar::instructions::ID;
pub const COMPUTE_BUDGET_ID: Pubkey = solana_sdk_ids::compute_budget::ID;
pub const BPF_LOADER_UPGRADEABLE_ID: Pubkey = solana_sdk_ids::bpf_loader_upgradeable::ID;

pub fn so_path() -> String {
    format!("{}/../../target/deploy/lifeline.so", env!("CARGO_MANIFEST_DIR"))
}

pub fn err_code(e: LifelineError) -> u32 {
    6000 + e as u32
}

/// Assert that the transaction failed in instruction `ix_index` with the given Lifeline error.
pub fn assert_lifeline_err(res: &TxResult, ix_index: u8, e: LifelineError) {
    let want = err_code(e);
    match res {
        Ok(_) => panic!("expected error {} ({}), transaction succeeded", e, want),
        Err(f) => {
            let ok = matches!(
                &f.err,
                TransactionError::InstructionError(i, InstructionError::Custom(c)) if *i == ix_index && *c == want
            );
            if !ok {
                panic!(
                    "expected InstructionError({}, Custom({}) = {:?}), got {:?}\nlogs:\n{}",
                    ix_index,
                    want,
                    e,
                    f.err,
                    f.meta.logs.join("\n")
                );
            }
        }
    }
}

pub fn assert_failed(res: &TxResult) {
    if let Ok(m) = res {
        panic!("expected failure, transaction succeeded\nlogs:\n{}", m.logs.join("\n"));
    }
}

pub fn assert_ok(res: &TxResult) -> TransactionMetadata {
    match res {
        Ok(m) => m.clone(),
        Err(f) => panic!("transaction failed: {:?}\nlogs:\n{}", f.err, f.meta.logs.join("\n")),
    }
}

pub fn pk(sk: &SigningKey) -> Pubkey {
    Pubkey::new_from_array(sk.verifying_key().to_bytes())
}

// ---------------------------------------------------------------------------------------------
// Independent message encoders (do NOT call the program's encoder; golden test compares both)
// ---------------------------------------------------------------------------------------------

#[derive(Clone, Debug)]
pub struct QuoteArgs {
    pub quote_id: [u8; 16],
    pub buyer: Pubkey,
    pub token_mint: Pubkey,
    pub vault: Pubkey,
    pub cover: u64,
    pub premium: u64,
    pub window_secs: u32,
    pub issued_at: i64,
    pub expires_at: i64,
    pub terms_commit: [u8; 32],
    pub flags: u8,
    pub model_version: u32,
}

pub fn encode_quote(program_id: &Pubkey, genesis: &[u8; 32], q: &QuoteArgs) -> Vec<u8> {
    let mut m = Vec::with_capacity(266);
    m.extend_from_slice(b"LIFELINE_QUOTE_V1");
    m.extend_from_slice(program_id.as_ref());
    m.extend_from_slice(genesis);
    m.extend_from_slice(&q.quote_id);
    m.extend_from_slice(q.buyer.as_ref());
    m.extend_from_slice(q.token_mint.as_ref());
    m.extend_from_slice(q.vault.as_ref());
    m.extend_from_slice(&q.cover.to_le_bytes());
    m.extend_from_slice(&q.premium.to_le_bytes());
    m.extend_from_slice(&q.window_secs.to_le_bytes());
    m.extend_from_slice(&q.issued_at.to_le_bytes());
    m.extend_from_slice(&q.expires_at.to_le_bytes());
    m.extend_from_slice(&q.terms_commit);
    m.push(q.flags);
    m.extend_from_slice(&q.model_version.to_le_bytes());
    assert_eq!(m.len(), 266);
    m
}

#[derive(Clone, Debug)]
pub struct VerdictArgs {
    pub policy: Pubkey,
    pub verdict: u8,
    pub code: u16,
    pub rule_version: u32,
    pub decided_at: i64,
    pub evidence_commit: [u8; 32],
}

pub fn encode_verdict(program_id: &Pubkey, genesis: &[u8; 32], v: &VerdictArgs) -> Vec<u8> {
    let mut m = Vec::with_capacity(162);
    m.extend_from_slice(b"LIFELINE_VERDICT_V1");
    m.extend_from_slice(program_id.as_ref());
    m.extend_from_slice(genesis);
    m.extend_from_slice(v.policy.as_ref());
    m.push(v.verdict);
    m.extend_from_slice(&v.code.to_le_bytes());
    m.extend_from_slice(&v.rule_version.to_le_bytes());
    m.extend_from_slice(&v.decided_at.to_le_bytes());
    m.extend_from_slice(&v.evidence_commit);
    assert_eq!(m.len(), 162);
    m
}

/// Devnet genesis hash, decoded independently from base58 at test time.
pub fn devnet_genesis() -> [u8; 32] {
    Pubkey::from_str_const("EtWTRABZaYq6iMfeYKouRu166VU2xqa1wcaWoxPkrZBG").to_bytes()
}

// ---------------------------------------------------------------------------------------------
// Ed25519 instruction builders
// ---------------------------------------------------------------------------------------------

/// One entry: (public key, signature, message).
pub type SigEntry = ([u8; 32], [u8; 64], Vec<u8>);

/// Build an Ed25519SigVerify instruction with all data inline. `ix_index` is written into the three
/// `*_instruction_index` fields (u16::MAX = this instruction).
pub fn ed25519_ix_entries(entries: &[SigEntry], ix_index: u16) -> Instruction {
    let n = entries.len();
    let header = 2 + 14 * n;
    let mut body: Vec<u8> = Vec::new();
    let mut offsets: Vec<[u16; 7]> = Vec::new();
    for (pubkey, sig, msg) in entries {
        let pk_off = (header + body.len()) as u16;
        body.extend_from_slice(pubkey);
        let sig_off = (header + body.len()) as u16;
        body.extend_from_slice(sig);
        let msg_off = (header + body.len()) as u16;
        body.extend_from_slice(msg);
        offsets.push([sig_off, ix_index, pk_off, ix_index, msg_off, msg.len() as u16, ix_index]);
    }
    let mut data = vec![n as u8, 0u8];
    for o in offsets {
        for v in o {
            data.extend_from_slice(&v.to_le_bytes());
        }
    }
    data.extend_from_slice(&body);
    Instruction { program_id: ED25519_PROGRAM_ID, accounts: vec![], data }
}

pub fn sign_entry(sk: &SigningKey, msg: &[u8]) -> SigEntry {
    (sk.verifying_key().to_bytes(), sk.sign(msg).to_bytes(), msg.to_vec())
}

pub fn ed25519_ix(sk: &SigningKey, msg: &[u8]) -> Instruction {
    ed25519_ix_entries(&[sign_entry(sk, msg)], u16::MAX)
}

pub fn compute_budget_ix() -> Instruction {
    // SetComputeUnitLimit(400_000)
    let mut data = vec![2u8];
    data.extend_from_slice(&400_000u32.to_le_bytes());
    Instruction { program_id: COMPUTE_BUDGET_ID, accounts: vec![], data }
}

// ---------------------------------------------------------------------------------------------
// PDAs
// ---------------------------------------------------------------------------------------------

/// ProgramData account of the lifeline program under the BPF upgradeable loader.
pub fn program_data_pda() -> Pubkey {
    Pubkey::find_program_address(&[lifeline::ID.as_ref()], &BPF_LOADER_UPGRADEABLE_ID).0
}
pub fn config_pda() -> Pubkey {
    Pubkey::find_program_address(&[b"config"], &lifeline::ID).0
}
pub fn vault_pda(tier: u8) -> Pubkey {
    Pubkey::find_program_address(&[b"vault", &[tier]], &lifeline::ID).0
}
pub fn vault_usdc_pda(vault: &Pubkey) -> Pubkey {
    Pubkey::find_program_address(&[b"vault_usdc", vault.as_ref()], &lifeline::ID).0
}
pub fn position_pda(vault: &Pubkey, owner: &Pubkey) -> Pubkey {
    Pubkey::find_program_address(&[b"position", vault.as_ref(), owner.as_ref()], &lifeline::ID).0
}
pub fn exposure_pda(vault: &Pubkey, mint: &Pubkey) -> Pubkey {
    Pubkey::find_program_address(&[b"exposure", vault.as_ref(), mint.as_ref()], &lifeline::ID).0
}
pub fn policy_pda(quote_id: &[u8; 16]) -> Pubkey {
    Pubkey::find_program_address(&[b"policy", quote_id.as_ref()], &lifeline::ID).0
}
pub fn book_pda(seq: u64) -> Pubkey {
    Pubkey::find_program_address(&[b"book", &seq.to_le_bytes()], &lifeline::ID).0
}

pub fn default_vault_params() -> VaultParams {
    VaultParams {
        max_utilization_bps: 8_000,
        per_token_cap_usdc: 300 * USDC,
        per_policy_max_usdc: 200 * USDC,
        daily_cap_bps_of_assets: 2_500,
    }
}

// ---------------------------------------------------------------------------------------------
// Environment
// ---------------------------------------------------------------------------------------------

pub struct User {
    pub kp: Keypair,
    pub usdc: Pubkey,
}

impl User {
    pub fn key(&self) -> Pubkey {
        self.kp.pubkey()
    }
}

pub struct Env {
    pub svm: LiteSVM,
    pub admin: Keypair,
    pub pricing: SigningKey,
    pub settler: SigningKey,
    pub usdc_mint: Pubkey,
    pub treasury: Pubkey,
    pub vault: Pubkey,
    pub vault_usdc: Pubkey,
    pub underwriter: User,
    pub genesis: [u8; 32],
    next_quote: u64,
    next_account: u64,
}

impl Env {
    /// Program + mint + treasury only (no config yet).
    pub fn bare() -> Env {
        let mut svm = LiteSVM::new();
        svm.add_program_from_file(lifeline::ID, so_path())
            .expect("target/deploy/lifeline.so missing: run `anchor build` first");
        let admin = Keypair::new();
        svm.airdrop(&admin.pubkey(), 100_000_000_000).unwrap();
        let mut env = Env {
            svm,
            admin,
            pricing: SigningKey::from_bytes(&[7u8; 32]),
            settler: SigningKey::from_bytes(&[9u8; 32]),
            usdc_mint: Pubkey::default(),
            treasury: Pubkey::default(),
            vault: vault_pda(0),
            vault_usdc: vault_usdc_pda(&vault_pda(0)),
            underwriter: User { kp: Keypair::new(), usdc: Pubkey::default() },
            genesis: devnet_genesis(),
            next_quote: 1,
            next_account: 1,
        };
        env.set_time(T0);
        let admin_key = env.admin.pubkey();
        env.set_upgrade_authority(Some(admin_key));
        let mint = env.fresh_pubkey();
        env.set_mint(mint, 6);
        env.usdc_mint = mint;
        env.treasury = env.new_token_account(&mint, &admin_key, 0);
        env
    }

    /// Config initialized, vault tier 0 created with `params`, underwriter deposited `deposit` USDC.
    pub fn with(params: VaultParams, deposit: u64) -> Env {
        let mut env = Env::bare();
        assert_ok(&env.initialize_config(1_000));
        assert_ok(&env.create_vault(0, params));
        let uw = env.new_user(deposit.max(1) * 2);
        if deposit > 0 {
            assert_ok(&env.deposit(&uw, deposit));
        }
        env.underwriter = uw;
        env
    }

    pub fn new() -> Env {
        Env::with(default_vault_params(), 1_000 * USDC)
    }

    /// Rewrite the program's ProgramData upgrade authority (LiteSVM deploys with `None`).
    /// Layout (bincode UpgradeableLoaderState::ProgramData): u32 tag=3, u64 slot, Option<Pubkey>.
    pub fn set_upgrade_authority(&mut self, authority: Option<Pubkey>) {
        let addr = program_data_pda();
        let mut acc = self.svm.get_account(&addr).expect("ProgramData missing");
        assert_eq!(&acc.data[0..4], &3u32.to_le_bytes(), "not a ProgramData account");
        match authority {
            Some(a) => {
                acc.data[12] = 1;
                acc.data[13..45].copy_from_slice(a.as_ref());
            }
            None => {
                acc.data[12] = 0;
                acc.data[13..45].fill(0);
            }
        }
        self.svm.set_account(addr, acc).unwrap();
    }

    /// Advance the clock past the withdrawal cooldown of every deposit made so far.
    pub fn pass_cooldown(&mut self) {
        let t = self.now() + lifeline::constants::WITHDRAW_COOLDOWN_SECS;
        self.set_time(t);
    }

    // ---- time ----
    pub fn set_time(&mut self, t: i64) {
        let mut c: anchor_lang::prelude::Clock = self.svm.get_sysvar();
        c.unix_timestamp = t;
        c.slot = c.slot.max(1) + 1;
        self.svm.set_sysvar(&c);
    }
    pub fn now(&self) -> i64 {
        let c: anchor_lang::prelude::Clock = self.svm.get_sysvar();
        c.unix_timestamp
    }

    // ---- accounts ----
    pub fn fresh_pubkey(&mut self) -> Pubkey {
        Keypair::new().pubkey()
    }

    pub fn set_mint(&mut self, mint: Pubkey, decimals: u8) {
        let mut data = vec![0u8; spl_token_interface::state::Mint::LEN];
        spl_token_interface::state::Mint {
            mint_authority: COption::Some(self.admin.pubkey()),
            supply: 0,
            decimals,
            is_initialized: true,
            freeze_authority: COption::None,
        }
        .pack_into_slice(&mut data);
        let lamports = self.svm.minimum_balance_for_rent_exemption(data.len());
        self.svm
            .set_account(mint, Account { lamports, data, owner: TOKEN_PROGRAM_ID, executable: false, rent_epoch: 0 })
            .unwrap();
    }

    pub fn new_token_account(&mut self, mint: &Pubkey, owner: &Pubkey, amount: u64) -> Pubkey {
        let addr = self.fresh_pubkey();
        self.write_token_account(addr, mint, owner, amount);
        addr
    }

    pub fn write_token_account(&mut self, addr: Pubkey, mint: &Pubkey, owner: &Pubkey, amount: u64) {
        let mut data = vec![0u8; spl_token_interface::state::Account::LEN];
        spl_token_interface::state::Account {
            mint: *mint,
            owner: *owner,
            amount,
            delegate: COption::None,
            state: spl_token_interface::state::AccountState::Initialized,
            is_native: COption::None,
            delegated_amount: 0,
            close_authority: COption::None,
        }
        .pack_into_slice(&mut data);
        let lamports = self.svm.minimum_balance_for_rent_exemption(data.len());
        self.svm
            .set_account(addr, Account { lamports, data, owner: TOKEN_PROGRAM_ID, executable: false, rent_epoch: 0 })
            .unwrap();
    }

    pub fn new_user(&mut self, usdc: u64) -> User {
        let kp = Keypair::new();
        self.svm.airdrop(&kp.pubkey(), 10_000_000_000).unwrap();
        let mint = self.usdc_mint;
        let ata = self.new_token_account(&mint, &kp.pubkey(), usdc);
        User { kp, usdc: ata }
    }

    pub fn token_balance(&self, addr: &Pubkey) -> u64 {
        let a = self.svm.get_account(addr).expect("token account missing");
        spl_token_interface::state::Account::unpack(&a.data).unwrap().amount
    }

    pub fn fetch<T: AccountDeserialize>(&self, addr: &Pubkey) -> T {
        let a = self.svm.get_account(addr).unwrap_or_else(|| panic!("account {} missing", addr));
        T::try_deserialize(&mut a.data.as_slice()).unwrap()
    }
    pub fn exists(&self, addr: &Pubkey) -> bool {
        self.svm.get_account(addr).map(|a| a.lamports > 0).unwrap_or(false)
    }
    pub fn config(&self) -> Config {
        self.fetch(&config_pda())
    }
    pub fn vault_state(&self) -> Vault {
        self.fetch(&self.vault)
    }
    pub fn policy(&self, quote_id: &[u8; 16]) -> Policy {
        self.fetch(&policy_pda(quote_id))
    }
    pub fn position(&self, owner: &Pubkey) -> Position {
        self.fetch(&position_pda(&self.vault, owner))
    }
    pub fn exposure(&self, mint: &Pubkey) -> TokenExposure {
        self.fetch(&exposure_pda(&self.vault, mint))
    }
    pub fn book(&self, seq: u64) -> BookCommit {
        self.fetch(&book_pda(seq))
    }

    // ---- tx ----
    pub fn send(&mut self, ixs: &[Instruction], signers: &[&Keypair]) -> TxResult {
        self.svm.expire_blockhash();
        let payer = signers[0].pubkey();
        let tx = Transaction::new_signed_with_payer(ixs, Some(&payer), signers, self.svm.latest_blockhash());
        self.svm.send_transaction(tx)
    }

    // ---- admin ----
    pub fn initialize_config_ix(&self, admin: &Pubkey, treasury: &Pubkey, fee_bps: u16) -> Instruction {
        Instruction {
            program_id: lifeline::ID,
            accounts: lifeline::accounts::InitializeConfig {
                admin: *admin,
                config: config_pda(),
                usdc_mint: self.usdc_mint,
                treasury: *treasury,
                program_data: program_data_pda(),
                system_program: SYSTEM_PROGRAM_ID,
            }
            .to_account_metas(None),
            data: lifeline::instruction::InitializeConfig {
                pricing_key: pk(&self.pricing),
                settler_key: pk(&self.settler),
                protocol_fee_bps: fee_bps,
            }
            .data(),
        }
    }

    pub fn initialize_config(&mut self, fee_bps: u16) -> TxResult {
        let admin = self.admin.insecure_clone();
        let ix = self.initialize_config_ix(&admin.pubkey(), &self.treasury.clone(), fee_bps);
        self.send(&[ix], &[&admin])
    }

    pub fn update_config_as(&mut self, signer: &Keypair, u: ConfigUpdate) -> TxResult {
        let ix = Instruction {
            program_id: lifeline::ID,
            accounts: lifeline::accounts::UpdateConfig { admin: signer.pubkey(), config: config_pda() }
                .to_account_metas(None),
            data: lifeline::instruction::UpdateConfig { update: u }.data(),
        };
        self.send(&[ix], &[signer])
    }

    pub fn update_config(&mut self, u: ConfigUpdate) -> TxResult {
        let admin = self.admin.insecure_clone();
        self.update_config_as(&admin, u)
    }

    pub fn create_vault_as(&mut self, signer: &Keypair, tier: u8, params: VaultParams) -> TxResult {
        let vault = vault_pda(tier);
        let ix = Instruction {
            program_id: lifeline::ID,
            accounts: lifeline::accounts::CreateVault {
                admin: signer.pubkey(),
                config: config_pda(),
                vault,
                vault_usdc: vault_usdc_pda(&vault),
                usdc_mint: self.usdc_mint,
                token_program: TOKEN_PROGRAM_ID,
                system_program: SYSTEM_PROGRAM_ID,
            }
            .to_account_metas(None),
            data: lifeline::instruction::CreateVault { tier, params }.data(),
        };
        self.send(&[ix], &[signer])
    }

    pub fn create_vault(&mut self, tier: u8, params: VaultParams) -> TxResult {
        let admin = self.admin.insecure_clone();
        self.create_vault_as(&admin, tier, params)
    }

    // ---- vault ----
    pub fn deposit_ix(&self, owner: &Pubkey, owner_usdc: &Pubkey, vault: &Pubkey, vault_usdc: &Pubkey, amount: u64) -> Instruction {
        Instruction {
            program_id: lifeline::ID,
            accounts: lifeline::accounts::Deposit {
                owner: *owner,
                config: config_pda(),
                vault: *vault,
                vault_usdc: *vault_usdc,
                position: position_pda(vault, owner),
                owner_usdc: *owner_usdc,
                token_program: TOKEN_PROGRAM_ID,
                system_program: SYSTEM_PROGRAM_ID,
            }
            .to_account_metas(None),
            data: lifeline::instruction::Deposit { amount }.data(),
        }
    }

    pub fn deposit(&mut self, u: &User, amount: u64) -> TxResult {
        let ix = self.deposit_ix(&u.key(), &u.usdc, &self.vault.clone(), &self.vault_usdc.clone(), amount);
        self.send(&[ix], &[&u.kp])
    }

    pub fn withdraw_ix(&self, owner: &Pubkey, owner_usdc: &Pubkey, shares: u64) -> Instruction {
        Instruction {
            program_id: lifeline::ID,
            accounts: lifeline::accounts::Withdraw {
                owner: *owner,
                config: config_pda(),
                vault: self.vault,
                vault_usdc: self.vault_usdc,
                position: position_pda(&self.vault, owner),
                owner_usdc: *owner_usdc,
                token_program: TOKEN_PROGRAM_ID,
            }
            .to_account_metas(None),
            data: lifeline::instruction::Withdraw { shares }.data(),
        }
    }

    pub fn withdraw(&mut self, u: &User, shares: u64) -> TxResult {
        let ix = self.withdraw_ix(&u.key(), &u.usdc, shares);
        self.send(&[ix], &[&u.kp])
    }

    // ---- quotes / policies ----
    pub fn next_quote_id(&mut self) -> [u8; 16] {
        let mut id = [0u8; 16];
        id[0] = 0x01;
        id[1] = 0x9b;
        id[8..].copy_from_slice(&self.next_quote.to_be_bytes());
        self.next_quote += 1;
        id
    }

    pub fn quote(&mut self, buyer: &Pubkey, token_mint: &Pubkey, cover: u64, premium: u64) -> QuoteArgs {
        let now = self.now();
        QuoteArgs {
            quote_id: self.next_quote_id(),
            buyer: *buyer,
            token_mint: *token_mint,
            vault: self.vault,
            cover,
            premium,
            window_secs: WINDOW,
            issued_at: now,
            expires_at: now + QUOTE_TTL,
            terms_commit: [0x5au8; 32],
            flags: 0,
            model_version: MODEL_VERSION,
        }
    }

    pub fn quote_msg(&self, q: &QuoteArgs) -> Vec<u8> {
        encode_quote(&lifeline::ID, &self.genesis, q)
    }

    pub fn buy_ix_with(&self, q: &QuoteArgs, buyer: &Pubkey, buyer_usdc: &Pubkey, treasury: &Pubkey, vault: &Pubkey, vault_usdc: &Pubkey) -> Instruction {
        Instruction {
            program_id: lifeline::ID,
            accounts: lifeline::accounts::BuyPolicy {
                buyer: *buyer,
                config: config_pda(),
                vault: *vault,
                vault_usdc: *vault_usdc,
                token_mint: q.token_mint,
                exposure: exposure_pda(vault, &q.token_mint),
                policy: policy_pda(&q.quote_id),
                buyer_usdc: *buyer_usdc,
                treasury: *treasury,
                instructions: INSTRUCTIONS_SYSVAR_ID,
                token_program: TOKEN_PROGRAM_ID,
                system_program: SYSTEM_PROGRAM_ID,
            }
            .to_account_metas(None),
            data: lifeline::instruction::BuyPolicy {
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

    pub fn buy_ix(&self, q: &QuoteArgs, u: &User) -> Instruction {
        self.buy_ix_with(q, &u.key(), &u.usdc, &self.treasury, &self.vault, &self.vault_usdc)
    }

    /// Correctly signed quote + buy.
    pub fn buy(&mut self, q: &QuoteArgs, u: &User) -> TxResult {
        let ed = ed25519_ix(&self.pricing.clone(), &self.quote_msg(q));
        let ix = self.buy_ix(q, u);
        self.send(&[ed, ix], &[&u.kp])
    }

    /// Quote for `cover` with a 3% premium, bought by `u`. Returns the quote.
    pub fn buy_simple(&mut self, u: &User, token_mint: &Pubkey, cover: u64) -> QuoteArgs {
        let q = self.quote(&u.key(), token_mint, cover, cover * 3 / 100);
        assert_ok(&self.buy(&q, u));
        q
    }

    // ---- settlement ----
    pub fn verdict(&self, quote_id: &[u8; 16], verdict: u8, code: u16) -> VerdictArgs {
        VerdictArgs {
            policy: policy_pda(quote_id),
            verdict,
            code,
            rule_version: RULE_VERSION,
            decided_at: self.now(),
            evidence_commit: [0xe7u8; 32],
        }
    }

    pub fn verdict_msg(&self, v: &VerdictArgs) -> Vec<u8> {
        encode_verdict(&lifeline::ID, &self.genesis, v)
    }

    pub fn settle_ix_with(&self, v: &VerdictArgs, policy: &Pubkey, vault: &Pubkey, exposure: &Pubkey, relayer: &Pubkey) -> Instruction {
        Instruction {
            program_id: lifeline::ID,
            accounts: lifeline::accounts::SettlePolicy {
                relayer: *relayer,
                config: config_pda(),
                policy: *policy,
                vault: *vault,
                exposure: *exposure,
                instructions: INSTRUCTIONS_SYSVAR_ID,
            }
            .to_account_metas(None),
            data: lifeline::instruction::SettlePolicy {
                verdict: v.verdict,
                code: v.code,
                rule_version: v.rule_version,
                decided_at: v.decided_at,
                evidence_commit: v.evidence_commit,
            }
            .data(),
        }
    }

    pub fn settle_ix(&self, v: &VerdictArgs, token_mint: &Pubkey, relayer: &Pubkey) -> Instruction {
        self.settle_ix_with(v, &v.policy, &self.vault, &exposure_pda(&self.vault, token_mint), relayer)
    }

    /// Correctly signed verdict relayed by a fresh relayer.
    pub fn settle(&mut self, v: &VerdictArgs, token_mint: &Pubkey) -> TxResult {
        let relayer = self.new_user(0);
        let ed = ed25519_ix(&self.settler.clone(), &self.verdict_msg(v));
        let ix = self.settle_ix(v, token_mint, &relayer.key());
        self.send(&[ed, ix], &[&relayer.kp])
    }

    pub fn claim_ix(&self, quote_id: &[u8; 16], token_mint: &Pubkey, buyer: &Pubkey, buyer_usdc: &Pubkey) -> Instruction {
        Instruction {
            program_id: lifeline::ID,
            accounts: lifeline::accounts::Claim {
                buyer: *buyer,
                config: config_pda(),
                policy: policy_pda(quote_id),
                vault: self.vault,
                vault_usdc: self.vault_usdc,
                exposure: exposure_pda(&self.vault, token_mint),
                buyer_usdc: *buyer_usdc,
                token_program: TOKEN_PROGRAM_ID,
            }
            .to_account_metas(None),
            data: lifeline::instruction::Claim {}.data(),
        }
    }

    pub fn claim(&mut self, q: &QuoteArgs, u: &User) -> TxResult {
        let ix = self.claim_ix(&q.quote_id, &q.token_mint, &u.key(), &u.usdc);
        self.send(&[ix], &[&u.kp])
    }

    pub fn expire_ix(&self, quote_id: &[u8; 16], token_mint: &Pubkey, caller: &Pubkey, buyer_usdc: &Pubkey) -> Instruction {
        Instruction {
            program_id: lifeline::ID,
            accounts: lifeline::accounts::Expire {
                caller: *caller,
                config: config_pda(),
                policy: policy_pda(quote_id),
                vault: self.vault,
                vault_usdc: self.vault_usdc,
                exposure: exposure_pda(&self.vault, token_mint),
                buyer_usdc: *buyer_usdc,
                token_program: TOKEN_PROGRAM_ID,
            }
            .to_account_metas(None),
            data: lifeline::instruction::Expire {}.data(),
        }
    }

    pub fn expire(&mut self, q: &QuoteArgs, buyer_usdc: &Pubkey) -> TxResult {
        let caller = self.new_user(0);
        let ix = self.expire_ix(&q.quote_id, &q.token_mint, &caller.key(), buyer_usdc);
        self.send(&[ix], &[&caller.kp])
    }

    // ---- book ----
    #[allow(clippy::too_many_arguments)]
    pub fn commit_book_ix(&self, committer: &Pubkey, seq: u64, root: [u8; 32], count: u32, from_ts: i64, to_ts: i64, kind: u8) -> Instruction {
        Instruction {
            program_id: lifeline::ID,
            accounts: lifeline::accounts::CommitBook {
                committer: *committer,
                config: config_pda(),
                book: book_pda(seq),
                system_program: SYSTEM_PROGRAM_ID,
            }
            .to_account_metas(None),
            data: lifeline::instruction::CommitBook { seq, root, count, from_ts, to_ts, kind }.data(),
        }
    }

    /// A Solana Keypair from an ed25519-dalek key (pricing/settler keys must also sign txs for commit_book).
    pub fn keypair_of(sk: &SigningKey) -> Keypair {
        let mut b = [0u8; 64];
        b[..32].copy_from_slice(&sk.to_bytes());
        b[32..].copy_from_slice(&sk.verifying_key().to_bytes());
        Keypair::try_from(&b[..]).unwrap()
    }

    pub fn metas_readonly(keys: &[Pubkey]) -> Vec<AccountMeta> {
        keys.iter().map(|k| AccountMeta::new_readonly(*k, false)).collect()
    }
}
