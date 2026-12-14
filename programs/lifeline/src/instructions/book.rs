use anchor_lang::prelude::*;

use crate::constants::*;
use crate::error::LifelineError;
use crate::events::BookCommitted;
use crate::state::*;

#[derive(Accounts)]
#[instruction(seq: u64)]
pub struct CommitBook<'info> {
    #[account(
        mut,
        constraint = (committer.key() == config.pricing_key || committer.key() == config.settler_key)
            @ LifelineError::Unauthorized
    )]
    pub committer: Signer<'info>,
    #[account(seeds = [CONFIG_SEED], bump = config.bump)]
    pub config: Account<'info, Config>,
    #[account(
        init,
        payer = committer,
        space = BookCommit::DISCRIMINATOR.len() + BookCommit::INIT_SPACE,
        seeds = [BOOK_SEED, &seq.to_le_bytes()],
        bump
    )]
    pub book: Account<'info, BookCommit>,
    pub system_program: Program<'info, System>,
}

pub fn commit_book(
    ctx: Context<CommitBook>,
    seq: u64,
    root: [u8; 32],
    count: u32,
    from_ts: i64,
    to_ts: i64,
    kind: u8,
) -> Result<()> {
    require!(
        (BOOK_KIND_QUOTES..=BOOK_KIND_VERDICTS).contains(&kind),
        LifelineError::BadParam
    );
    require!(from_ts <= to_ts, LifelineError::BadParam);
    let now = Clock::get()?.unix_timestamp;
    let committer = ctx.accounts.committer.key();
    let b = &mut ctx.accounts.book;
    b.seq = seq;
    b.root = root;
    b.count = count;
    b.from_ts = from_ts;
    b.to_ts = to_ts;
    b.kind = kind;
    b.committer = committer;
    b.committed_at = now;
    b.bump = ctx.bumps.book;
    emit!(BookCommitted {
        book: b.key(),
        seq,
        root,
        count,
        from_ts,
        to_ts,
        kind,
        committer,
    });
    Ok(())
}
