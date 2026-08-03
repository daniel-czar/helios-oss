---
id: f3477539f5de4630
kind: kb
title: "Potemkin Pool & Staircase Scheme — Coordinated Launch Patterns"
created: 2025-12-07
updated: 2026-05-04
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
    heading: "4. How It Works (Mechanics)"
  - id: 7d2e9f8c3a1b5604
    key: detection
    heading: "6. Detection Heuristics"
---

# Knowledge Base – Coordinated Launch Patterns

## 0. Overview

**Summary:**  
This KB documents two related but distinct coordinated token launch patterns observed on Solana AMMs. Both involve a single actor controlling token supply and liquidity to extract value from retail traders, but they differ in execution mechanics and timing.

| Pattern | Alias | Core Mechanism | Primary Tell |
|---------|-------|----------------|--------------|
| **Potemkin Pool** | — | Same-block whale buys drain supply at inception | `same_block_coordination`, `supply_drain` |
| **Staircase Scheme** | Pre-Load Pump | Pre-distribute tokens, then add liquidity post-launch | `post_inception_liquidity_add` |

**Scope:**  
Applies to Raydium V4 pools (primary observation) and potentially other AMMs. Relevant for ML training data curation and Helios pool filtering.

**Non-goals:**  
- Detecting all forms of wash trading or market manipulation  
- On-chain enforcement or reporting  
- Tracking actor wallet clusters beyond detection heuristics

---

## 1. Definitions & Terminology

### Shared Terms
- **Coordinated Launch** — Any pattern where a single actor controls both token supply and liquidity to manufacture organic appearance
- **Sybil Distribution** — Splitting holdings across many wallets (e.g., 40+ addresses at ~2.5% each) to pass holder concentration checks
- **Liquidity Theater** — The manufactured appearance of organic market interest

### Potemkin Pool Specific
- **Potemkin Pool** — Pattern where creator drains supply via same-block whale buys at inception; named after Potemkin villages (impressive facades hiding emptiness)
- **Same-Block Coordination** — Detection signal: Initialize2 + whale buy transactions occurring in the same Solana block
- **Supply Drain** — Detection signal: First N transactions drain >90% of tokens from pool

### Staircase Scheme Specific
- **Staircase Scheme** — Pattern where creator pre-distributes tokens before pool creation, then adds liquidity post-launch; named for characteristic stair-step price chart
- **Pre-Load Pump** — Alternative name; tokens "pre-loaded" to wallets before pool exists
- **Post-Inception Liquidity Add** — Detection signal: Large ADD transactions after pool creation from creator wallets

---

## 2. Background & Context

**Discovery:**  
Patterns identified during ML training data curation (December 2025). Manual investigation of high-liquidity Raydium V4 pools revealed two distinct coordination strategies, both traceable to single origin wallets.

**Investigation Method:**  
- Solscan transaction analysis (block-level timing)
- Wallet tracing via "funded by" chains
- Holder distribution analysis via Bubblemap/Solscan
- Cross-referencing token accounts to owner accounts
- Chart pattern analysis (price action signatures)

**Key Findings:**

| Pattern | Origin Traced To | Wallet Chain Depth | Obfuscation |
|---------|------------------|-------------------|-------------|
| Potemkin Pool (POLY) | Coinbase wallet (2022) | 4-6 intermediate wallets | None (no CEX mixing) |
| Staircase Scheme (RICHMAS) | Binance wallet (1.5yr ago) | 20-30 intermediate wallets | None (no CEX mixing) |

---

## 3. Core Concepts & Model

### The Three-Player Game (Both Patterns)

| Player | Capital at Risk | Information Edge | Target |
|--------|-----------------|------------------|--------|
| Creator | $100K+ real SOL | Full (knows distribution, timing) | Retail traders |
| Sophisticated Trader | Trade size only | On-chain analysis capability | Creator's liquidity |
| Retail | Their capital | None (sees "organic" chart) | Moon dreams |

### Economic Model

The creator runs a **memecoin-shaped yield farm**, not a lottery ticket:

| Revenue Stream | Mechanism |
|----------------|-----------|
| LP Fees | 0.25% on every swap, perpetual |
| Slow Extraction | Small sells across distributed wallets into organic volume |
| Viral Bonus | More volume = more fees + better exit liquidity |

### Why Deep Liquidity Limits Upside

```
Heavy liquidity + majority supply outside pool
    → High liquidity = low slippage per trade
    → Small price moves per retail buy
    → Looks "stable" (attracts more retail)
    → Creator can't moon (they ARE the supply)
    → Creator can't get rekt (they control extraction timing)
```

The "moonshot" scenario for them is **volume**, not price appreciation.

### The LP Economics Proof

**Critical insight:** There is NO rational retail/trader motivation to ADD liquidity to a memecoin post-inception.

| Scenario | LP Outcome | vs. Just Holding Token |
|----------|-----------|------------------------|
| Token 10x | IL eats gains; AMM sells into pump | You'd have 10x |
| Token dumps 90% | IL amplifies loss | Only lose token portion |
| Flat | Collect tiny fees (~0.25%) | No fees, but no IL |

**Therefore:** Large post-launch liquidity additions from non-exchange wallets ≈ Insider Activity

The only entity who benefits from adding $77K of liquidity to a memecoin is someone who:
- Created the tokens for free (so IL on token side is meaningless)
- Wants to attract bigger fish (deep liquidity = "safe" signal)
- Plans to extract via selling from other wallets

---

## 4. How It Works (Mechanics)

### Pattern A: Potemkin Pool

**Launch Sequence:**

| Step | Action | Example Values |
|------|--------|----------------|
| 1 | Create pool with minimal liquidity | 0.1 SOL (~$26) + 100B tokens |
| 2 | Whale Buy #1 (same block) | 367 SOL → drains 99.97% of tokens |
| 3 | Whale Buy #2 (same block) | 200 SOL → gets crumbs (price already pumped) |
| 4 | Whale Buy #3 (same block) | 192 SOL → gets crumbs |
| 5 | Distribute tokens | Split across 40+ wallets at ~2.5% each |
| 6 | Wait for retail | Organic trading develops |
| 7 | Extract slowly | Sell small amounts across wallets into volume |

**Wallet Structure:**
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

**Chart Signature:** Immediate pump at inception, then relatively flat/stable trading.

---

### Pattern B: Staircase Scheme (Pre-Load Pump)

**Launch Sequence:**

| Step | Action | Example Values |
|------|--------|----------------|
| 1 | Create token | 1B supply |
| 2 | Distribute tokens via SPL transfers | Send to 30+ wallets (NOT via AMM) |
| 3 | Create pool with moderate liquidity | $7,948 (30 SOL) |
| 4 | Organic snipers buy | Tiny amounts ($0.01-$6) |
| 5 | Add more liquidity (creator) | $77K, then $25K, then $50K... |
| 6 | Pre-distributed wallets sell | Gradual extraction into organic demand |
| 7 | Repeat liquidity adds as needed | Maintain deep pool for extraction |

**Key Difference:** Tokens never flow through the pool at inception — they're distributed BEFORE the pool exists via direct SPL transfers.

**Chart Signature:** Characteristic "staircase" pattern — micro steps of sustainable price increase with very low volatility despite volume. Deep liquidity dampens all price movement.

**Wallet Structure:**
```
Origin Wallet (Binance 1.5yr ago)
    ├── 20-30 intermediate wallets (deep rotation)
    │   ├── Token Creator wallet → mints token
    │   ├── Distribution wallets → receive tokens via SPL transfer
    │   └── LP Provider wallets → add liquidity post-launch
    │
    └── 30+ holder wallets (pre-loaded)
        ├── Ready to sell into organic demand
        └── Extraction happens gradually
```

---

## 5. AMM Mechanics Deep Dive

### Potemkin Pool Extraction Example

**Initial state after setup:**
- Pool: ~759 SOL + ~13.2M tokens remaining
- Creator wallets: ~99.99B tokens (distributed)

**Retail buys 1 SOL:**
```
k = 759 × 13,200,000 ≈ 10B (constant product)
New SOL = 760 → New tokens = k/760 = 13,182,631
Retail receives: ~17,400 tokens
```

**Creator sells 0.1% of holdings (100M tokens):**
```
Before: 760 SOL, 13.2M tokens
After: 88.5 SOL, 113.2M tokens
Creator extracts: 671.5 SOL
Retail's 17,400 tokens now worth: 0.014 SOL (-98.6%)
```

The creator only sold 0.1% of their holdings to extract 88% of the pool's SOL.

### Staircase Scheme Dynamics

Deep liquidity ($270K in RICHMAS example) means:
- Large buys barely move price (low slippage = "safe" appearance)
- Sellers (pre-loaded wallets) can extract without crashing price
- Stair-step pattern emerges: buy pressure nudges up, sell pressure absorbed

---

## 6. Detection Heuristics

### For Potemkin Pool

#### Primary: Same-Block Coordination (`same_block_coordination`)

**Signal:** Initialize2 transaction and whale buy transaction(s) share the same block number.

**Rationale:**  
- Organic snipers race to be in the NEXT block, not the same block
- Same-block requires pre-knowledge of pool address OR atomic Jito bundle
- Impossible for independent actors to achieve

**Implementation:**  
Compare block number of Initialize2 with block numbers of first N buy transactions. If any match with value > threshold → flag.

#### Secondary: Supply Drain (`supply_drain`)

**Signal:** First N transactions drain >90% of pool tokens to buyer wallets.

**Rationale:**  
- Required for supply control; creator MUST drain to execute the scheme
- Cannot be evaded even if they split across multiple blocks
- Game-theoretically unavoidable

**Implementation:**  
Sum token amounts in first N swaps; compare to initial pool token balance. If ratio > 0.90 → flag.

---

### For Staircase Scheme

#### Primary: Post-Inception Liquidity Add (`post_inception_liquidity_add`)

**Signal:** Large ADD (liquidity provision) transactions occurring after pool creation, from non-exchange wallets.

**Rationale:**  
- No rational trader/retail adds LP to a memecoin (loss/loss payoff matrix)
- Only creators benefit (tokens cost $0, need liquidity to enable extraction)
- This is "skin in the game" behavioral signal — required for scheme to work
- Cannot be distinguished from legit airdrops via on-chain token analysis, but LP behavior IS distinguishable

**Implementation:**  
```
IF pool_age > STAIRCASE_MIN_POOL_AGE (default: 5 minutes)
AND SUM(ADD transactions) > STAIRCASE_LP_THRESHOLD_USD (default: $10,000)
AND ADD wallet NOT IN known_exchange_wallets
THEN flag 'post_inception_liquidity_add'
```

---

### Detection Matrix (All Patterns)

| Heuristic | Catches | Pattern | Evadable By | False Positive Risk |
|-----------|---------|---------|-------------|---------------------|
| `same_block_coordination` | Coordination mechanism | Potemkin | Splitting across blocks | Very low |
| `supply_drain` | Economic outcome | Potemkin | Cannot evade | Low |
| `post_inception_liquidity_add` | Behavioral signal | Staircase | Cannot evade | Low |

**Key insight:** `post_inception_liquidity_add` catches what on-chain token forensics cannot. You cannot distinguish a scam pre-distribution from a legitimate airdrop by looking at token transfers. But you CAN distinguish by looking at LP behavior — legitimate projects don't add $77K of liquidity in tranches after launch.

---

## 7. Pitfalls & Gotchas

### Both Patterns
- **Not traditional rugs:** These pools don't dump liquidity; they extract slowly. Charts look "healthy."
- **Pass standard checks:** Non-freezable, non-mintable, "safe" metadata, organic-looking holder distribution
- **Sophisticated but traceable:** Wallet rotation without CEX breaks; suggests tax compliance or operational convenience over anonymity
- **Attractive nuisance for Helios:** High liquidity + stable price might appear as "quality" signal to naive filters
- **Limited upside even if "successful":** Deep liquidity dampens price moves; wrong archetype for moonshot strategy

### Staircase Scheme Specific
- **Escapes Potemkin heuristics:** No same-block buys, no supply drain — tokens distributed before pool exists
- **Requires behavioral detection:** LP adds are the only reliable signal
- **Looks more organic:** Chart has natural price discovery appearance, just suspiciously stable

---

## 8. FAQ

**Q: Is this illegal?**  
A: Unclear. It's market manipulation in TradFi terms, but enforcement in DeFi is minimal. Not Helios's concern regardless.

**Q: Could Helios profit from these pools?**  
A: Theoretically yes (arbitrage the manufactured momentum), but risk-adjusted returns are poor vs. organic moonshots. Information asymmetry favors the creator.

**Q: Why don't they hide their tracks better?**  
A: Likely tax compliance (need traceable cost basis) or operational convenience. Sophisticated enough to coordinate, not sophisticated enough (or motivated enough) to use CEX mixing.

**Q: How common are these patterns?**  
A: Unknown. Identified in Raydium V4 during manual curation; systematic prevalence requires database analysis.

**Q: Why is LP addition the reliable signal for Staircase?**  
A: It's the only action that is **behaviorally irrational** for anyone except the creator. Token distribution before pool creation is indistinguishable from legitimate airdrops. But adding $50K LP to a memecoin 30 minutes after launch? No rational actor does that.

---

## 9. References

### Potemkin Pool Example
- Pool: (address withheld — part of the private labeled corpus)
- Block behavior: Initialize2 + 3 whale buys in the same block
- Token: POLY (100B supply)
- Initial LP: $26 → Whale buys: ~$100K same block

### Staircase Scheme Example
- Pool: (address withheld — part of the private labeled corpus)
- Token: RICHMAS (1B supply)
- Initial LP: ~$8K → Post-inception adds: $77K, $25K, $50K, $55K...
- Liquidity at observation: $269K
- Chart: Characteristic staircase pattern

### Tools Used
- Solscan Pro (transaction/wallet tracing)
- Bubblemap (holder distribution)
- DEXTools (chart analysis)

### Related Documents
- Spec: not distributed — "Coordinated Launch Pattern Detection Filters"
