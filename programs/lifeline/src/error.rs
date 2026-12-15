use anchor_lang::prelude::*;

/// Error order is fixed by docs/CONTRACTS.md section 4 (Anchor codes 6000..).
/// Variants after `WrongVault` are additions appended at the end so the listed codes never move.
#[error_code]
pub enum LifelineError {
    #[msg("Program is paused")]
    Paused, // 6000
    #[msg("Signer is not authorized for this action")]
    Unauthorized, // 6001
    #[msg("Missing or malformed Ed25519 verification instruction")]
    BadEd25519Ix, // 6002
    #[msg("Ed25519 public key does not match the configured key")]
    SignerMismatch, // 6003
    #[msg("Signed message does not match the instruction arguments and accounts")]
    MessageMismatch, // 6004
    #[msg("Quote has expired")]
    QuoteExpired, // 6005
    #[msg("Quote lifetime exceeds the allowed maximum")]
    QuoteTtlTooLong, // 6006
    #[msg("Policy window must be 86400 seconds")]
    BadWindow, // 6007
    #[msg("Cover exceeds the per-policy maximum")]
    CapPolicyMax, // 6008
    #[msg("Cover exceeds the per-token cap")]
    CapToken, // 6009
    #[msg("Cover exceeds the vault daily cap")]
    CapDaily, // 6010
    #[msg("Cover exceeds the vault utilization cap")]
    CapUtilization, // 6011
    #[msg("Withdrawal would breach capital locked under open policies")]
    InsufficientFreeCapital, // 6012
    #[msg("Policy is not active")]
    PolicyNotActive, // 6013
    #[msg("Verdict value not accepted onchain")]
    BadVerdict, // 6014
    #[msg("Code out of range for this verdict")]
    BadCode, // 6015
    #[msg("Too early for this action")]
    TooEarly, // 6016
    #[msg("Policy is not in Payout status")]
    NotPayout, // 6017
    #[msg("Arithmetic overflow")]
    MathOverflow, // 6018
    #[msg("Amount must be greater than zero")]
    ZeroAmount, // 6019
    #[msg("Token account mint does not match the configured USDC mint")]
    WrongMint, // 6020
    #[msg("Account does not belong to this vault")]
    WrongVault, // 6021
    // ---- appended (not in the CONTRACTS list; never reorder the ones above) ----
    #[msg("Parameter out of bounds")]
    BadParam, // 6022
    #[msg("Not enough shares in the position")]
    InsufficientShares, // 6023
    #[msg("Treasury account does not match Config.treasury")]
    WrongTreasury, // 6024
    // ---- P1 creator bonds (CONTRACTS section 8), appended ----
    #[msg("Bond post is below the minimum")]
    BondTooSmall, // 6025
    #[msg("Signer is not the owner of this bond")]
    BondNotOwner, // 6026
    #[msg("Amount exceeds the bond capital not reserved by open policies")]
    BondLocked, // 6027
    #[msg("Bond withdrawal cooldown has not passed")]
    BondCooldown, // 6028
    #[msg("Quote is not flagged BONDED")]
    BondFlagMissing, // 6029
    #[msg("Policy is still active; its bond share cannot be resolved yet")]
    BondPolicyOpen, // 6030
    #[msg("Bond share of this policy was already resolved")]
    BondAlreadyResolved, // 6031
    #[msg("Account does not belong to this bond")]
    WrongBond, // 6032
}
