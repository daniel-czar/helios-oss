---
id: f3477539f5de4630
kind: kb
title: "Potemkin Pool & Staircase Scheme — Coordinated Launch Patterns"
created: 2025-12-07
updated: 2026-11-28
domain: technical
subsystem: safety_and_quality_controls
doc_role: concept
canon_status: current
summary: "Concrete adversarial launch patterns: Potemkin Pool (high but unrealizable liquidity) and the Staircase scheme. Currently academic-only for trading; needs migration into a scam-classification master document."
tags: [scam, potemkin, staircase, coordinated, launch, detection]
projects: [project_helios]
code_paths:
  - helios/labeller/
  - helios/scam_gate/
anchors:
  - id: 8a3f5c2d1b9e4f07
    key: mechanics
    heading: "How the patterns work"
  - id: 7d2e9f8c3a1b5604
    key: detection
    heading: "Detection heuristics"
---

# Potemkin Pool and Staircase Scheme

This page describes two related but distinct coordinated token launch
patterns observed on Solana AMMs. In both, a single actor controls the token
supply and the liquidity to extract value from retail traders; they differ in
execution mechanics and timing.

| Pattern | Alias | Core mechanism | Primary tell |
| :-- | :-- | :-- | :-- |
| **Potemkin Pool** | — | Same-block whale buys drain supply at inception | `same_block_coordination`, `supply_drain` |
| **Staircase Scheme** | Pre-Load Pump | Pre-distribute tokens, then add liquidity post-launch | `post_inception_lp_add` |

The patterns were observed mainly on Raydium V4 pools and may occur on other
AMMs. They matter for ML training-data curation and Helios pool filtering.
Out of scope: detecting every form of wash trading or market manipulation;
on-chain enforcement or reporting; tracking actor wallet clusters beyond the
detection heuristics.

## Terms

- **Coordinated launch**: any pattern where a single actor controls both
  token supply and liquidity to manufacture an organic appearance.
- **Sybil distribution**: splitting holdings across many wallets to pass
  holder-concentration checks (Potemkin step 5 below).
- **Liquidity theater**: the manufactured appearance of organic market
  interest.
- **Potemkin Pool**: named after Potemkin villages, impressive facades that
  hide emptiness.
- **Staircase Scheme**: named after its stair-step price chart. Its
  alternative name, **Pre-Load Pump**, refers to tokens "pre-loaded" to
  wallets before the pool exists.

## How the patterns were found

Both patterns surfaced in December 2025 during ML training-data curation:
manual investigation of high-liquidity Raydium V4 pools revealed two
distinct coordination strategies, each traceable to a single origin wallet.
The investigation combined block-level transaction timing and wallet tracing
through "funded by" chains (Solscan Pro), holder-distribution analysis
(Bubblemap, Solscan), cross-referencing of token accounts to owner accounts,
and chart-pattern analysis of price-action signatures (DEXTools).

| Pattern | Origin traced to | Wallet chain depth | Obfuscation |
| :-- | :-- | :-- | :-- |
| Potemkin Pool (POLY) | Coinbase wallet (2022) | 4-6 intermediate wallets | None (no CEX mixing) |
| Staircase Scheme (RICHMAS) | Binance wallet (1.5yr ago) | 20-30 intermediate wallets | None (no CEX mixing) |

How common the patterns are is unknown: they were identified in Raydium V4
during manual curation, and measuring systematic prevalence requires database
analysis.

## The economics

Both patterns are a three-player game:

| Player | Capital at risk | Information edge | Target |
| :-- | :-- | :-- | :-- |
| Creator | $100K+ real SOL | Full (knows distribution, timing) | Retail traders |
| Sophisticated trader | Trade size only | On-chain analysis capability | Creator's liquidity |
| Retail | Their capital | None (sees "organic" chart) | Moon dreams |

The creator runs a **memecoin-shaped yield farm**, not a lottery ticket:

| Revenue stream | Mechanism |
| :-- | :-- |
| LP fees | 0.25% on every swap, perpetual |
| Slow extraction | Small sells across distributed wallets into organic volume |
| Viral bonus | More volume = more fees + better exit liquidity |

Deep liquidity limits the creator's upside. With heavy liquidity and most of
the supply outside the pool, each trade has low slippage and each retail buy
moves the price only a little, so the pool looks "stable" and attracts more
retail. The creator cannot moon, because they are the supply, and cannot get
rekt, because they control the timing of extraction. Their "moonshot" is
**volume**, not price appreciation.

### Why only insiders add liquidity

There is no rational retail or trader motivation to add liquidity to a
memecoin after inception:

| Scenario | LP outcome | vs. just holding the token |
| :-- | :-- | :-- |
| Token 10x | IL eats gains; AMM sells into pump | You'd have 10x |
| Token dumps 90% | IL amplifies loss | Only lose token portion |
| Flat | Collect tiny fees (~0.25%) | No fees, but no IL |

Large post-launch liquidity additions from non-exchange wallets therefore
indicate insider activity. The only party who benefits from adding $77K of
liquidity to a memecoin is one who:

- created the tokens for free, so impermanent loss on the token side is
  meaningless;
- wants to attract bigger fish, because deep liquidity reads as "safe";
- plans to extract by selling from other wallets.

## How the patterns work

The example values come from two pools in the private labelled corpus; their
addresses are withheld.

### Potemkin Pool

Example: token POLY (100B supply). Initialize2 and 3 whale buys landed in the
same block: initial LP $26, whale buys ~$100K.

| Step | Action | Example values |
| :-- | :-- | :-- |
| 1 | Create pool with minimal liquidity | 0.1 SOL (~$26) + 100B tokens |
| 2 | Whale Buy #1 (same block) | 367 SOL → drains 99.97% of tokens |
| 3 | Whale Buy #2 (same block) | 200 SOL → gets crumbs (price already pumped) |
| 4 | Whale Buy #3 (same block) | 192 SOL → gets crumbs |
| 5 | Distribute tokens | Split across 40+ wallets at ~2.5% each |
| 6 | Wait for retail | Organic trading develops |
| 7 | Extract slowly | Sell small amounts across wallets into volume |

```
Origin Wallet (Coinbase 2022)
    ├── 4-6 intermediate wallets (rotation)
    │   ├── Liquidity Provider wallet → adds $26 LP
    │   ├── Whale Wallet A → buys $48K
    │   ├── Whale Wallet B → buys $26K
    │   └── Whale Wallet C → buys $25K
    │
    └── 40+ holder wallets (distribution)
        ├── Holder #1: 2.50%
        ├── Holder #2: 2.49%
        └── ... (suspiciously uniform)
```

The chart shows an immediate pump at inception, then relatively flat, stable
trading.

**Extraction example.** After setup the pool holds ~759 SOL and ~13.2M
tokens; the creator wallets hold ~99.99B tokens. A retail buy of 1 SOL:

```
k = 759 × 13,200,000 ≈ 10B (constant product)
New SOL = 760 → New tokens = k/760 = 13,182,631
Retail receives: ~17,400 tokens
```

The creator then sells 0.1% of their holdings (100M tokens):

```
Before: 760 SOL, 13.2M tokens
After: 88.5 SOL, 113.2M tokens
Creator extracts: 671.5 SOL
Retail's 17,400 tokens now worth: 0.014 SOL (-98.6%)
```

Selling 0.1% of their holdings extracts 88% of the pool's SOL.

### Staircase Scheme (Pre-Load Pump)

Example: token RICHMAS (1B supply), initial LP ~$8K, liquidity $269K at
observation.

| Step | Action | Example values |
| :-- | :-- | :-- |
| 1 | Create token | 1B supply |
| 2 | Distribute tokens via SPL transfers | Send to 30+ wallets (NOT via AMM) |
| 3 | Create pool with moderate liquidity | $7,948 (30 SOL) |
| 4 | Organic snipers buy | Tiny amounts ($0.01-$6) |
| 5 | Add more liquidity (creator) | $77K, then $25K, then $50K, then $55K... |
| 6 | Pre-distributed wallets sell | Gradual extraction into organic demand |
| 7 | Repeat liquidity adds as needed | Maintain deep pool for extraction |

Unlike the Potemkin Pool, the tokens never flow through the pool at
inception: direct SPL transfers distribute them before the pool exists. The
origin wallet funds 20-30 intermediate wallets (deep rotation): a token
creator wallet that mints the token, distribution wallets that receive it by
SPL transfer, and LP provider wallets that add liquidity after launch. The
30+ pre-loaded holder wallets then sell gradually into organic demand.

Deep liquidity lets the pre-loaded wallets sell without crashing the price:
buy pressure nudges it up and sell pressure is absorbed. The result is the
characteristic staircase chart, micro steps of sustainable price increase
with very low volatility despite volume.

## Detection heuristics

None of the three heuristics below is built: `helios/labeller/__init__.py`
declares them, but the labeller leaves their labels NULL until swap data
(phase 2) and DEPOSIT capture (phase 3) exist (@doc[c8a9b2d4e6f74521]).

### Same-block coordination (Potemkin, primary)

`same_block_coordination`: the Initialize2 transaction and one or more whale
buys share the same block number.

- Organic snipers race to be in the NEXT block, not the same block.
- A same-block buy requires prior knowledge of the pool address or an atomic
  Jito bundle, which independent actors cannot achieve.

Implementation: compare the block number of Initialize2 with the block
numbers of the first N buy transactions. If any match with value > threshold,
flag.

### Supply drain (Potemkin, secondary)

`supply_drain`: the first N transactions drain >90% of the pool's tokens to
buyer wallets.

- The creator MUST drain the supply to control it and run the scheme.
- Splitting the buys across blocks does not evade it; it is
  game-theoretically unavoidable.

Implementation: sum the token amounts in the first N swaps and compare with
the initial pool token balance. If the ratio > 0.90, flag.

### Post-inception liquidity add (Staircase, primary)

`post_inception_lp_add`: large ADD (liquidity provision) transactions
after pool creation from non-exchange wallets; in the scheme these are the
creator's wallets. The LP economics above make such adds irrational for
anyone but the creator, and the scheme cannot work without them: they are its
"skin in the game" behavioral signal. Pre-distribution before pool creation
cannot be told apart from a legitimate airdrop by on-chain token analysis,
but LP behavior can: legitimate projects do not add $77K of liquidity in
tranches after launch, and no rational actor adds $50K LP to a memecoin 30
minutes after launch.

```
IF ADD time > pool creation + grace_period_seconds (120)
AND any single ADD > single_add_threshold_usd ($5,000)
THEN flag 'post_inception_lp_add'
```

### Detection matrix

| Heuristic | Catches | Pattern | Evadable by | False-positive risk |
| :-- | :-- | :-- | :-- | :-- |
| `same_block_coordination` | Coordination mechanism | Potemkin | Splitting across blocks | Very low |
| `supply_drain` | Economic outcome | Potemkin | Cannot evade | Low |
| `post_inception_lp_add` | Behavioral signal | Staircase | Cannot evade | Low |

## Pitfalls

- **Not traditional rugs.** These pools do not pull liquidity; they extract
  slowly, and the charts look "healthy".
- **They pass standard checks:** non-freezable, non-mintable, "safe"
  metadata, an organic-looking holder distribution.
- **Sophisticated but traceable.** The wallet rotation has no CEX breaks,
  which suggests tax compliance (a traceable cost basis) or operational
  convenience over anonymity: the actors are sophisticated enough to
  coordinate, not sophisticated or motivated enough to use CEX mixing.
- **Attractive nuisance for Helios.** High liquidity and a stable price might
  look like a "quality" signal to naive filters.
- **Limited upside even if "successful".** Deep liquidity dampens price
  moves; these pools are the wrong archetype for a moonshot strategy. Helios
  could in theory profit by arbitraging the manufactured momentum, but
  risk-adjusted returns are poor against organic moonshots, and the
  information asymmetry favors the creator.
- **The Staircase Scheme escapes the Potemkin heuristics.** It has no
  same-block buys and no supply drain, because the tokens are distributed
  before the pool exists. Only behavioral detection works: LP adds are the
  only reliable signal. Its chart also looks more organic, with natural price
  discovery, only suspiciously stable.
- **Legality.** Unclear: in TradFi terms this is market manipulation, but
  enforcement in DeFi is minimal. It is not Helios's concern either way.

## References

- Specification: "Coordinated Launch Pattern Detection Filters" (not
  distributed).
