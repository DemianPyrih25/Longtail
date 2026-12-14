use super::common::*;
use lifeline::error::LifelineError;

fn committer(env: &mut Env, which: u8) -> solana_keypair::Keypair {
    let kp = match which {
        0 => Env::keypair_of(&env.pricing),
        _ => Env::keypair_of(&env.settler),
    };
    use solana_signer::Signer;
    env.svm.airdrop(&kp.pubkey(), 1_000_000_000).unwrap();
    kp
}

#[test]
fn commit_book_by_pricing_and_settler() {
    use solana_signer::Signer;
    let mut env = Env::new();
    let p = committer(&mut env, 0);
    let ix = env.commit_book_ix(&p.pubkey(), 0, [1u8; 32], 17, T0 - 3_600, T0, 1);
    let m = assert_ok(&env.send(&[ix], &[&p]));
    assert!(m.logs.iter().any(|l| l.starts_with("Program data: ")), "BookCommitted event emitted");
    let b = env.book(0);
    assert_eq!(b.seq, 0);
    assert_eq!(b.root, [1u8; 32]);
    assert_eq!(b.count, 17);
    assert_eq!(b.from_ts, T0 - 3_600);
    assert_eq!(b.to_ts, T0);
    assert_eq!(b.kind, 1);
    assert_eq!(b.committer, p.pubkey());
    assert_eq!(b.committed_at, T0);

    let s = committer(&mut env, 1);
    let ix = env.commit_book_ix(&s.pubkey(), 1, [2u8; 32], 3, T0, T0, 3);
    assert_ok(&env.send(&[ix], &[&s]));
    assert_eq!(env.book(1).kind, 3);
}

#[test]
fn commit_book_unauthorized() {
    let mut env = Env::new();
    let mallory = env.new_user(0);
    let ix = env.commit_book_ix(&mallory.key(), 0, [1u8; 32], 1, T0, T0, 2);
    assert_lifeline_err(&env.send(&[ix], &[&mallory.kp]), 0, LifelineError::Unauthorized);
}

#[test]
fn commit_book_bad_params() {
    use solana_signer::Signer;
    let mut env = Env::new();
    let p = committer(&mut env, 0);
    for kind in [0u8, 4, 255] {
        let ix = env.commit_book_ix(&p.pubkey(), 5, [1u8; 32], 1, T0, T0, kind);
        assert_lifeline_err(&env.send(&[ix], &[&p]), 0, LifelineError::BadParam);
    }
    let ix = env.commit_book_ix(&p.pubkey(), 5, [1u8; 32], 1, T0 + 1, T0, 2);
    assert_lifeline_err(&env.send(&[ix], &[&p]), 0, LifelineError::BadParam);
}

#[test]
fn commit_book_duplicate_seq() {
    use solana_signer::Signer;
    let mut env = Env::new();
    let p = committer(&mut env, 0);
    let ix = env.commit_book_ix(&p.pubkey(), 9, [1u8; 32], 1, T0, T0, 2);
    assert_ok(&env.send(&[ix], &[&p]));
    let ix = env.commit_book_ix(&p.pubkey(), 9, [3u8; 32], 1, T0, T0, 2);
    assert_failed(&env.send(&[ix], &[&p]));
    assert_eq!(env.book(9).root, [1u8; 32]);
}
