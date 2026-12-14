//! Signed message layouts (CONTRACTS 3.1 / 3.2) and Ed25519 instruction-sysvar introspection.

use anchor_lang::prelude::*;
use solana_instructions_sysvar::{load_current_index_checked, load_instruction_at_checked};

use crate::constants::*;
use crate::error::LifelineError;

/// Ed25519SigVerify111111111111111111111111111
pub const ED25519_PROGRAM_ID: Pubkey = pubkey!("Ed25519SigVerify111111111111111111111111111");

/// Size of the Ed25519 instruction header: num_signatures u8 + padding u8 + one 14-byte offsets struct.
const ED25519_HEADER_LEN: usize = 2 + 14;

/// Inputs of a LIFELINE_QUOTE_V1 message other than program id and genesis.
pub struct QuoteFields<'a> {
    pub quote_id: &'a [u8; 16],
    pub buyer: &'a Pubkey,
    pub token_mint: &'a Pubkey,
    pub vault: &'a Pubkey,
    pub cover_usdc: u64,
    pub premium_usdc: u64,
    pub window_secs: u32,
    pub issued_at: i64,
    pub expires_at: i64,
    pub terms_commit: &'a [u8; 32],
    pub flags: u8,
    pub model_version: u32,
}

/// Build the 266-byte LIFELINE_QUOTE_V1 message.
pub fn quote_message(program_id: &Pubkey, genesis: &[u8; 32], q: &QuoteFields) -> [u8; QUOTE_MSG_LEN] {
    let mut m = [0u8; QUOTE_MSG_LEN];
    let mut o = 0usize;
    let mut put = |b: &[u8]| {
        m[o..o + b.len()].copy_from_slice(b);
        o += b.len();
    };
    put(QUOTE_DOMAIN);
    put(program_id.as_ref());
    put(genesis);
    put(q.quote_id);
    put(q.buyer.as_ref());
    put(q.token_mint.as_ref());
    put(q.vault.as_ref());
    put(&q.cover_usdc.to_le_bytes());
    put(&q.premium_usdc.to_le_bytes());
    put(&q.window_secs.to_le_bytes());
    put(&q.issued_at.to_le_bytes());
    put(&q.expires_at.to_le_bytes());
    put(q.terms_commit);
    put(&[q.flags]);
    put(&q.model_version.to_le_bytes());
    m
}

/// Build the 162-byte LIFELINE_VERDICT_V1 message.
#[allow(clippy::too_many_arguments)]
pub fn verdict_message(
    program_id: &Pubkey,
    genesis: &[u8; 32],
    policy: &Pubkey,
    verdict: u8,
    code: u16,
    rule_version: u32,
    decided_at: i64,
    evidence_commit: &[u8; 32],
) -> [u8; VERDICT_MSG_LEN] {
    let mut m = [0u8; VERDICT_MSG_LEN];
    let mut o = 0usize;
    let mut put = |b: &[u8]| {
        m[o..o + b.len()].copy_from_slice(b);
        o += b.len();
    };
    put(VERDICT_DOMAIN);
    put(program_id.as_ref());
    put(genesis);
    put(policy.as_ref());
    put(&[verdict]);
    put(&code.to_le_bytes());
    put(&rule_version.to_le_bytes());
    put(&decided_at.to_le_bytes());
    put(evidence_commit);
    m
}

fn read_u16(d: &[u8], off: usize) -> u16 {
    u16::from_le_bytes([d[off], d[off + 1]])
}

/// Verify that the instruction immediately before the current one is an Ed25519SigVerify instruction
/// with exactly one inline signature by `expected_key` over exactly `expected_msg`.
///
/// The Ed25519 native program has already verified the signature itself if the transaction executes;
/// this function binds that signature to our key and our reconstructed message.
pub fn verify_prev_ed25519(
    ix_sysvar: &AccountInfo,
    expected_key: &Pubkey,
    expected_msg: &[u8],
) -> Result<()> {
    let current = load_current_index_checked(ix_sysvar)
        .map_err(|_| error!(LifelineError::BadEd25519Ix))? as usize;
    require!(current > 0, LifelineError::BadEd25519Ix);
    let ix = load_instruction_at_checked(current - 1, ix_sysvar)
        .map_err(|_| error!(LifelineError::BadEd25519Ix))?;
    require!(
        ix.program_id == ED25519_PROGRAM_ID,
        LifelineError::BadEd25519Ix
    );
    let d = &ix.data;
    require!(d.len() >= ED25519_HEADER_LEN, LifelineError::BadEd25519Ix);
    require!(d[0] == 1, LifelineError::BadEd25519Ix);

    let sig_off = read_u16(d, 2) as usize;
    let sig_ix = read_u16(d, 4);
    let pk_off = read_u16(d, 6) as usize;
    let pk_ix = read_u16(d, 8);
    let msg_off = read_u16(d, 10) as usize;
    let msg_len = read_u16(d, 12) as usize;
    let msg_ix = read_u16(d, 14);
    require!(
        sig_ix == u16::MAX && pk_ix == u16::MAX && msg_ix == u16::MAX,
        LifelineError::BadEd25519Ix
    );

    let _sig = d
        .get(sig_off..sig_off.checked_add(64).ok_or(LifelineError::BadEd25519Ix)?)
        .ok_or(LifelineError::BadEd25519Ix)?;
    let pk = d
        .get(pk_off..pk_off.checked_add(32).ok_or(LifelineError::BadEd25519Ix)?)
        .ok_or(LifelineError::BadEd25519Ix)?;
    let msg = d
        .get(msg_off..msg_off.checked_add(msg_len).ok_or(LifelineError::BadEd25519Ix)?)
        .ok_or(LifelineError::BadEd25519Ix)?;

    require!(pk == expected_key.as_ref(), LifelineError::SignerMismatch);
    require!(msg == expected_msg, LifelineError::MessageMismatch);
    Ok(())
}
