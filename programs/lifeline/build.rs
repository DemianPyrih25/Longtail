//! Emits the cluster genesis hash bound into every signed message (CONTRACTS 3).
//! Default: devnet. A localnet build sets LIFELINE_GENESIS_B58 to the local validator's genesis hash.
use std::{env, fs, path::Path};

const DEVNET_GENESIS_B58: &str = "EtWTRABZaYq6iMfeYKouRu166VU2xqa1wcaWoxPkrZBG";
const ALPHABET: &[u8] = b"123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";

fn b58_decode_32(s: &str) -> [u8; 32] {
    let mut out = [0u8; 32];
    for c in s.bytes() {
        let mut carry = ALPHABET.iter().position(|&a| a == c).expect("invalid base58 character") as u32;
        for b in out.iter_mut().rev() {
            carry += (*b as u32) * 58;
            *b = (carry & 0xff) as u8;
            carry >>= 8;
        }
        assert_eq!(carry, 0, "genesis hash longer than 32 bytes");
    }
    out
}

fn main() {
    println!("cargo:rerun-if-env-changed=LIFELINE_GENESIS_B58");
    println!("cargo:rerun-if-changed=build.rs");
    let b58 = env::var("LIFELINE_GENESIS_B58").ok().filter(|s| !s.trim().is_empty());
    let b58 = b58.as_deref().map(str::trim).unwrap_or(DEVNET_GENESIS_B58);
    let bytes = b58_decode_32(b58);
    let body = format!(
        "/// Genesis hash (base58 {b58}), bound into every signed message.\npub const GENESIS_HASH: [u8; 32] = {bytes:?};\npub const GENESIS_HASH_B58: &str = \"{b58}\";\n"
    );
    let out = Path::new(&env::var("OUT_DIR").unwrap()).join("genesis.rs");
    fs::write(out, body).unwrap();
}
