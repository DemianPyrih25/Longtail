use anchor_lang::prelude::*;

#[event]
pub struct PolicyBought {
    pub policy: Pubkey,
    pub quote_id: [u8; 16],
    pub buyer: Pubkey,
    pub token_mint: Pubkey,
    pub vault: Pubkey,
    pub cover: u64,
    pub premium: u64,
    pub fee: u64,
    pub start_ts: i64,
    pub end_ts: i64,
    pub terms_commit: [u8; 32],
    pub model_version: u32,
    pub flags: u8,
}

#[event]
pub struct PolicySettled {
    pub policy: Pubkey,
    pub verdict: u8,
    pub code: u16,
    pub rule_version: u32,
    pub decided_at: i64,
    pub evidence_commit: [u8; 32],
    pub status: u8,
}

#[event]
pub struct PolicyClaimed {
    pub policy: Pubkey,
    pub buyer: Pubkey,
    pub amount: u64,
}

#[event]
pub struct PolicyExpired {
    pub policy: Pubkey,
    pub buyer: Pubkey,
    pub refund: u64,
}

#[event]
pub struct Deposited {
    pub vault: Pubkey,
    pub owner: Pubkey,
    pub amount: u64,
    pub shares: u64,
}

#[event]
pub struct Withdrawn {
    pub vault: Pubkey,
    pub owner: Pubkey,
    pub amount: u64,
    pub shares: u64,
}

#[event]
pub struct BookCommitted {
    pub book: Pubkey,
    pub seq: u64,
    pub root: [u8; 32],
    pub count: u32,
    pub from_ts: i64,
    pub to_ts: i64,
    pub kind: u8,
    pub committer: Pubkey,
}

#[event]
pub struct BondPosted {
    pub bond: Pubkey,
    pub token_mint: Pubkey,
    pub owner: Pubkey,
    pub amount: u64,
    pub bond_amount: u64,
}

#[event]
pub struct BondWithdrawn {
    pub bond: Pubkey,
    pub owner: Pubkey,
    pub amount: u64,
    pub bond_amount: u64,
}

#[event]
pub struct BondReserved {
    pub bond: Pubkey,
    pub policy: Pubkey,
    pub amount: u64,
}

#[event]
pub struct BondResolved {
    pub bond: Pubkey,
    pub policy: Pubkey,
    pub vault: Pubkey,
    pub amount: u64,
    /// 1 Paid to the vault (PAYOUT), 2 Released.
    pub status: u8,
}
