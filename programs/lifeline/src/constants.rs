//! Seeds, message domains, protocol bounds and code ranges (docs/CONTRACTS.md sections 3-5).

/// PDA seeds (ASCII).
pub const CONFIG_SEED: &[u8] = b"config";
pub const VAULT_SEED: &[u8] = b"vault";
pub const VAULT_USDC_SEED: &[u8] = b"vault_usdc";
pub const POSITION_SEED: &[u8] = b"position";
pub const EXPOSURE_SEED: &[u8] = b"exposure";
pub const POLICY_SEED: &[u8] = b"policy";
pub const BOOK_SEED: &[u8] = b"book";

/// Signed message domains and lengths (CONTRACTS 3.1 / 3.2).
pub const QUOTE_DOMAIN: &[u8; 17] = b"LIFELINE_QUOTE_V1";
pub const VERDICT_DOMAIN: &[u8; 19] = b"LIFELINE_VERDICT_V1";
pub const QUOTE_MSG_LEN: usize = 266;
pub const VERDICT_MSG_LEN: usize = 162;

// Cluster genesis hash: devnet unless built with LIFELINE_GENESIS_B58 (see build.rs).
include!(concat!(env!("OUT_DIR"), "/genesis.rs"));

/// Policy window (seconds). The only accepted value.
pub const WINDOW_SECS: u32 = 86_400;
/// Hard program bound on quote lifetime: expires_at - issued_at <= 120.
pub const QUOTE_TTL_HARD_MAX_SECS: i64 = 120;

/// Config defaults.
pub const DEFAULT_PROTOCOL_FEE_BPS: u16 = 1_000;
pub const DEFAULT_MAX_QUOTE_TTL_SECS: i64 = 120;
pub const DEFAULT_EXPIRE_GRACE_SECS: i64 = 21_600;
/// Upper bounds on admin-settable parameters.
pub const MAX_PROTOCOL_FEE_BPS: u16 = 5_000;
pub const MAX_EXPIRE_GRACE_SECS: i64 = 30 * 86_400;

/// Vault defaults (informational; create_vault takes explicit params).
pub const DEFAULT_MAX_UTILIZATION_BPS: u16 = 8_000;
pub const DEFAULT_DAILY_CAP_BPS: u16 = 2_500;

/// Minimum time between a deposit and any withdrawal from the same position (one policy window).
pub const WITHDRAW_COOLDOWN_SECS: i64 = 86_400;

pub const BPS_DENOM: u128 = 10_000;
pub const SECS_PER_DAY: i64 = 86_400;

/// Share math virtual offsets (defeat donation / inflation attacks).
pub const VIRTUAL_SHARES: u128 = 1_000_000;
pub const VIRTUAL_ASSETS: u128 = 1;

/// Vault tiers.
pub const TIER_CORE: u8 = 0;
pub const TIER_FRONTIER: u8 = 1;

/// Quote flags (CONTRACTS 3.1 offset 261).
pub const FLAG_REPLAY: u8 = 1 << 0;
pub const FLAG_BLINK_ORIGIN: u8 = 1 << 1;
pub const FLAGS_KNOWN_MASK: u8 = FLAG_REPLAY | FLAG_BLINK_ORIGIN;

/// Verdicts (CONTRACTS 3.2 offset 115).
pub const VERDICT_PAYOUT: u8 = 1;
pub const VERDICT_NO_EVENT: u8 = 2;
pub const VERDICT_REFUSE: u8 = 3;
pub const VERDICT_DELAY: u8 = 4;

/// Code ranges (CONTRACTS section 5). Range checks only; the catalogue lives in lifeline/codes.py.
pub const REFUSE_CODE_MIN: u16 = 200;
pub const REFUSE_CODE_MAX: u16 = 399;
pub const DELAY_CODE_MIN: u16 = 400;
pub const DELAY_CODE_MAX: u16 = 499;

/// Policy status values.
pub const STATUS_ACTIVE: u8 = 0;
pub const STATUS_PAYOUT: u8 = 1;
pub const STATUS_NO_EVENT: u8 = 2;
pub const STATUS_REFUSED: u8 = 3;
pub const STATUS_CLAIMED: u8 = 4;
pub const STATUS_EXPIRED: u8 = 5;

/// BookCommit kinds.
pub const BOOK_KIND_QUOTES: u8 = 1;
pub const BOOK_KIND_POLICIES: u8 = 2;
pub const BOOK_KIND_VERDICTS: u8 = 3;

// ---- P1 creator bonds (docs/CONTRACTS.md section 8) ----

/// PDA seeds of the bond accounts.
pub const BOND_SEED: &[u8] = b"bond";
pub const BOND_USDC_SEED: &[u8] = b"bond_usdc";
pub const BOND_COVER_SEED: &[u8] = b"bond_cover";
/// Quote flag bit2: the pricing key requires this purchase to go through `buy_policy_bonded`.
/// `buy_policy` keeps rejecting it as an unknown flag (BadParam), exactly as in P0.
pub const FLAG_BONDED: u8 = 1 << 2;
/// Mask of `buy_policy_bonded`: BLINK_ORIGIN | BONDED. REPLAY is left out on purpose, so a REPLAY quote can never
/// reserve (and on a historical PAYOUT move) a real bond: REPLAY | BONDED fails with BadParam.
pub const FLAGS_KNOWN_MASK_BONDED: u8 = FLAG_BLINK_ORIGIN | FLAG_BONDED;
/// Minimum amount of one `post_bond` (10 test USDC).
pub const BOND_MIN_POST_USDC: u64 = 10_000_000;
/// `withdraw_bond` is allowed only this long after the latest `post_bond`.
pub const BOND_WITHDRAW_COOLDOWN_SECS: i64 = 86_400;
/// BondCover status values.
pub const BOND_COVER_RESERVED: u8 = 0;
pub const BOND_COVER_PAID: u8 = 1;
pub const BOND_COVER_RELEASED: u8 = 2;
