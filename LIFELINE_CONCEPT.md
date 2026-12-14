# Lifeline — Concept

> **Survival cover for long-tail Solana tokens.**
> Keep your bag. If the token dies in the next 24 hours, you get paid.
> Priced from real CoinGecko history, backed by underwriters and creator bonds, settled by a resolver that refuses to pay manipulators — and that anyone can re-verify.

Hackathon: Long Tail — a CoinGecko API Hackathon on Solana · Track: Trading & Financial Markets

---

## 1. The problem

Long-tail tokens are where Solana's speculative money lives, and where it dies. A holder of a token that is a week or a month old faces three bad options:

1. **Sell** — give up the upside, and on a thin pool pay 10–20% in slippage just to get out.
2. **Set a stop-loss** — on thin liquidity the stop fills far below where it was set (Jupiter itself defaults stop-loss slippage to 20% because execution certainty matters more than price), and a liquidity pull can leave nothing to sell into at all.
3. **Hold and hope** — and lose everything if the token is rugged while you sleep.

There is no way to **protect a long-tail position without selling it**. Options and protection products exist only for majors (SOL, BTC) or for listed assets with deep markets. Risk-scoring tools tell you the odds a token dies, but nothing lets you act on those odds and get paid.

The second, quieter problem: anything that pays out on a price event in a thin market is easy to steal from. One wallet can push a thin pool at the right moment. Prediction markets learned this the hard way — Polymarket moved away from single-snapshot settlement after manipulators extracted millions by nudging prices at expiry. **Settlement is where the money gets stolen.**

## 2. The insight

1. **The risk is measurable.** CoinGecko's onchain data covers millions of Solana pools, dead ones included, with hourly and sub-minute history. From it we can measure how often tokens of a given age and activity actually crash. Our probe on an outcome-independent sample of active pools (age ≥ 7 days, ≥ $1k daily volume) found:
   - P(price falls ≥ 80% within 24h) ≈ **0.52%** overall (≈ 0.65% in the last 30 days)
   - ≈ **1.26%** for pools 7–14 days old, ≈ 0.72% for 14–30 days, ≈ 0.1–0.5% for older pools
   - 78% of those crashes are still ≥ 80% down at the end of the day
   - → a **fair premium of roughly $0.50–$1.30 per $100 of 24h cover**, before loads.
   Protection is cheap enough to be worth buying and real enough to be worth selling.
2. **The risk can be pooled.** Most covered tokens don't die on any given day. Underwriters who sell many policies earn the premiums of the ones that survive and pay the few that die — the same mechanics as any insurance book.
3. **The payout can be made manipulation-resistant.** With trade-level data (wallet addresses on every trade, anomaly flags) and onchain pool reserves, a resolver can tell an organic death from a staged one — and refuse to pay the staged one, naming the wallet that did it.

## 3. Who it is for

| Party | What they want | What Lifeline gives them |
|---|---|---|
| **Holder (buyer)** | Keep the upside, cap the downside, especially when exiting is expensive | 24h cover on a token they hold; binary payout if it dies; no selling, no slippage |
| **Underwriter** | Yield on USDC from a risk they can see and size | Risk-tiered vaults that earn premiums, with published loss history, caps and worst-day stress |
| **Token creator** | A credible trust signal that isn't just marketing | A first-loss bond that pays holders if the token dies; a public "Bonded" badge; a "Survived" receipt and reputation when it lives |
| **Integrators** (prediction markets, launchpads, wallets) | Fair settlement of price-based outcomes on thin tokens; a protection button for users | The Fair Settle resolver API and the cover quote/buy flow as embeddable actions |

**Primary buyer persona:** someone holding $2k–$20k of a token in a pool with $20k–$300k of liquidity. Selling costs them more than a few days of cover. They are not gamblers looking for a lottery ticket — they are holders who want to sleep.

## 4. The product in one flow

1. **Pick a token** from your connected wallet (or paste a mint).
2. **See an instant quote**: "Cover $500 for 24h — premium $X." Plus, in plain English, why: token age, trading activity, holder concentration, recent creator activity, anomalous trades. If the token is uninsurable, Lifeline says so and why.
3. **Buy** with one wallet signature. Premium is paid in USDC; your tokens never move.
4. **Watch the policy**: countdown, current status, live risk signals.
5. **Settlement**: after the window closes (or immediately when a trigger fires), Fair Settle issues a verdict:
   - **PAYOUT** — the token died organically → cover is paid to you automatically.
   - **NO_EVENT** — the token survived → nothing happens; the premium goes to underwriters.
   - **REFUSE(code)** — the "death" looks manipulated → no payout, with the evidence (wallets, transactions, timestamps).
   - **DELAY** — data incomplete → retried, then resolved.
6. **Verify**: every verdict comes with a one-line command that recomputes it from scratch with your own data access.

## 5. Core components

### 5.1 Cover policies
- **Term:** 24 hours (short terms keep risk measurable and demonstrable; longer terms are a later extension).
- **Payout:** binary — the full cover amount on PAYOUT.
- **Eligible tokens:** age ≥ 7 days, sustained trading activity (3-day median daily volume ≥ $1k), long-tail tokens only (no stablecoins, bridged majors or tokenized stocks).
- **Cover size:** capped at the buyer's actual holdings value at purchase, and by per-wallet, per-token, per-vault and per-day exposure limits.
- **Death definition** (either trigger):
  - **Price trigger:** liquidity-weighted clean hourly close across the token's pools falls to ≤ 20% of the reference price (the clean close at purchase) within the window.
  - **Liquidity trigger:** the quote-side reserve of the token's main pools, read directly onchain, falls ≥ 90% versus purchase — catching LP-pull rugs that don't move the AMM price by themselves.

### 5.2 Pricing engine
- **Data foundation:** a large outcome-independent cohort of Solana pools (randomly sampled by creation time, alive and dead alike, ~10,000 pools), with hourly history. Crashes are counted as distinct events per pool, against exposure in pool-days — not as overlapping start points.
- **Base hazard:** a hierarchical Beta-binomial (empirical Bayes) model over buckets of **age × activity**, shrinking thin cells toward their marginals, producing a mean hazard and a 95% upper bound.
- **Premium = cover × [hazard × (1 + adverse-selection load) + capital charge] × signal multiplier**, with every constant public.
- **Live risk signals** (applied at quote time, reported separately from the historical model):
  - top-holder concentration (excluding labeled pools, exchanges, burn addresses)
  - creator and top-holder selling in recent hours (trade-level wallet addresses)
  - share of anomalous trades
  - onchain reserve drain of the main pools
  Signals raise the price or trigger a refusal; they never lower it below the base.
- **Refusal is a feature:** too young, too quiet, too uncertain (upper bound too high), a hard signal firing, or caps exhausted → no quote, with the reason.
- **Signed quotes:** every quote is signed by the pricing key, short-lived, and verified by the onchain program at purchase.

### 5.3 Fair Settle — the resolver
A deterministic engine that decides every policy. It:
- pulls every pool for the token and builds liquidity-weighted clean prices around the window;
- reads onchain pool reserves sampled throughout active policies;
- runs manipulation checks:
  - **dominant seller:** one wallet > 50% of sell volume in the crash window
  - **self-dealing:** the seller is the policy holder, or funded by them / the creator one hop away
  - **cross-pool divergence:** the crash appears in one pool but not the others
  - **spike-and-revert / bad prints:** isolated prints that revert on the next trade
  - **anomalous-only:** the trigger rests only on trades flagged anomalous
- returns **PAYOUT / NO_EVENT / REFUSE(code) / DELAY**, signed by the settler key.
- ships with **`verify`**: anyone can re-run the resolver for any policy with their own data access and get the same verdict and the same evidence.
- exposes a **public resolver API**, so prediction markets and launchpads can settle their own price-based outcomes on thin tokens with the same protections.

No LLM ever produces a number or a verdict. Language models, where used, only explain a verdict in plain English, citing the computed facts.

### 5.4 Underwriter vaults
- **Risk tiers** (e.g. Core: older, active tokens; Frontier: 7–30-day tokens) with separate pools and pricing.
- **Shares:** underwriters deposit USDC and receive vault shares; premiums accrue to the vault; payouts come from it.
- **Locked capital:** the part of a vault backing open cover cannot be withdrawn until those policies settle.
- **Correlated-crash protection:** the total cover a vault sells per day is capped as a share of its capital, plus per-token and per-sector limits — so a market-wide memecoin crash cannot drain a vault in one day.
- **Transparency for underwriters:** realized premium yield, loss ratio, exposure by token, and the worst historical day replayed against current exposure.

### 5.5 Creator bonds (first-loss)
- A creator locks USDC into a bond for their token — directly, or by routing a share of their launchpad creator fees into it.
- The bond is a **first-loss tranche**: if the token dies, claims are paid from the bond before touching underwriters.
- **Early protection:** during days 0–7, when buyer cover is not offered, the bond alone protects holders.
- **Payout to real holders only:** pro-rata to wallets whose positions come from actual buys, excluding creator-funded wallet clusters, with a per-wallet cap. Holder snapshot as a Merkle root of onchain balances.
- **Badge:** "Bonded: X% of market cap, Y days left" — turns red below ~2% coverage, so a tiny bond cannot buy a trust signal.
- **At expiry with no death:** the bond returns to the creator, a "Survived" receipt is issued, and the creator's track record grows.

### 5.6 Public forward book
From day one, Lifeline runs in the open:
- every live quote and policy is committed onchain at issue (our own quote data, never raw third-party data);
- every policy is settled automatically by Fair Settle;
- a public page shows **predicted vs realized** outcomes, calibration over time, and underwriter P&L.
This is the strongest evidence a risk product can offer: not a backtest, a live track record that cannot be edited after the fact.

### 5.7 Proof & transparency surfaces
- **Proof page:** out-of-sample calibration (fit on earlier data, tested on later data), Brier score, reliability diagram, simulated loss ratio of a policy book at Lifeline's prices, and every model constant.
- **Episodes gallery:** real historical crashes where naive last-price settlement would have paid a manipulator and Fair Settle refuses — each with wallets, transactions and timestamps. Real cases only; replays are labeled as replays.
- **Policy pages:** every verdict with its evidence and its `verify` command.

### 5.8 Distribution
- **Blink — "Insure this bag":** a Solana Action that shows a quote and lets anyone buy cover straight from a post on X or a Blink-aware wallet.
- **Bond badge card:** embeddable in launchpads, wallets and token pages.
- **Resolver API:** for prediction markets and launchpads.
- **Quote API:** for wallets and terminals that want a "Protect" button next to a holding.

## 6. Anti-abuse model

| Attack | Defense |
|---|---|
| Holder dumps their own bag to trigger a payout | Seller = policy holder → REFUSE; cover capped at holdings |
| Creator or insider buys cover, then rugs | Creators and top-40 holders are ineligible; one-hop funding links checked; creator selling signal refuses quotes |
| Whale spikes a thin pool down at the right minute | Liquidity-weighted clean closes across pools; dominant-seller, divergence and spike-and-revert checks |
| Buyer purchases cover only when they "know" | Adverse-selection load; live signals raise price or refuse; short terms |
| Market-wide crash drains underwriters | Per-day, per-token and per-sector exposure caps; worst-day stress published |
| Creator posts a token bond just for the badge | Badge shows coverage as % of market cap and turns red below threshold |
| Creator reclaims their own bond via sybil holders | Payout only to wallets with real buys; creator-funded clusters excluded; per-wallet caps |
| Trust in the settler | Deterministic rules, published rule versions, `verify` reproducibility, public forward book |

## 7. Onchain vs offchain

**Onchain (Solana program):** configuration and caps; vaults and underwriter shares; policies (buyer, token, cover, premium, window, tier, status, replay flag); creator bonds; signed-quote verification; settler-signed verdicts (verdict, refusal code, rule version, timestamps); payouts, claims, expiries; forward-book commitments of our own quotes.

**Offchain:** CoinGecko-derived prices, hazards and evidence — recomputable by anyone through `verify`. No CoinGecko numbers or hashes of CoinGecko responses are written onchain, in line with CoinGecko's API terms.

## 8. Data sources

| Source | Data | Used for |
|---|---|---|
| CoinGecko onchain — megafilter, new/trending pools | Pool discovery across Solana, alive and dead | Building the outcome-independent cohort; eligibility |
| CoinGecko onchain — pool OHLCV (hourly, minute, second) | Price and volume history since pool creation | Hazard model, calibration, reference prices, trigger evaluation, bad-print detection |
| CoinGecko onchain — pool & token trades (time-range) | Every trade with wallet address and anomaly flag | Dominant-seller and self-dealing checks, creator-selling signal, anomalous-trade share |
| CoinGecko onchain — top holders (with labels), holders chart | Concentration and holder dynamics | Eligibility (no top holders), concentration signal |
| CoinGecko onchain — token info / security metadata | Mint and freeze authority, flags | Refusal rules |
| CoinGecko — wallet trades / wallet PnL (Solana) | Per-wallet activity | Funding-link and real-buyer checks for bond payouts |
| Solana RPC | Pool reserves, token balances, transaction history | Liquidity trigger, holdings caps, holder snapshots, funding links |
| Solana program | Policies, vaults, bonds, verdicts | Custody and settlement |

All CoinGecko data shown in the app carries "Data by CoinGecko API" attribution.

## 9. Economics (illustrative)

- A 14-day-old token with healthy volume: hazard ≈ 0.7–1.3% per 24h → after loads, roughly **$1.5–$3 per $100** of daily cover.
- A holder covering $1,000 pays roughly $15–$30 for a day — less than the slippage of selling into a thin pool.
- Underwriters earn the load above the true loss rate; the protocol takes a small fee on premiums.
- Exact prices come from the live model, not from this table.

## 10. Why this is different

| Existing thing | What it does | What it doesn't do |
|---|---|---|
| Stop-losses / trigger orders | Sell when price crosses a level | Protect without selling; avoid slippage; handle LP pulls |
| Auto-sell bots (dev-dump sniping) | Race to sell first | Pay you anything if they lose the race |
| Rug-risk scores and death-probability tools | Estimate the odds | Let you act on the odds or get paid |
| Options/protection on majors | Hedge SOL/BTC | Cover long-tail tokens |
| Holder-written puts on any coin | Peer-to-peer options | Pooled underwriting, manipulation-resistant settlement, creator first-loss |
| DeFi smart-contract insurance | Cover protocol hacks | Cover token death |
| Signed-verdict lock/escrow tools | Release funds on a verdict | Price and pool token-death risk |

Lifeline is the combination: **priced risk + pooled capital + creator first-loss + manipulation-resistant, verifiable settlement**, for the assets nobody else covers.

## 11. Honest limitations

- **Thin history:** token deaths at these hazards are rare events; even a large cohort yields only dozens to low hundreds of crashes. Uncertainty is shown, thin cells are shrunk, and the model refuses rather than guesses.
- **Adverse selection:** buyers know when they're worried. Loads and live signals mitigate, the forward book measures it, nothing eliminates it.
- **Single settler:** verdicts are signed by one key. Determinism, public rules and `verify` make every verdict checkable, but it is still a trusted role until decentralized.
- **Data scope:** liquidity history is not available historically, so the liquidity trigger is priced conservatively and validated live.
- **Not regulated insurance:** framed and built as a parametric survival option; real-money deployment requires legal review.

## 12. Hackathon scope and path to mainnet

**In the hackathon build:** the Solana program runs on devnet with a test USDC mint; risk data is real mainnet data (CoinGecko + mainnet RPC). Policies on real tokens are bought, settled and paid on devnet; historical cases are shown as labeled replays; the forward book runs live from day one.

**Path to mainnet:** security audit of the program; conservative launch caps per vault and per token; multi-party or decentralized settlement; legal framing as an option product; launchpad and wallet integrations for creator bonds and the "Protect" button; longer cover terms once the forward book has enough history.
