---
id: 61450f4703dd4ab2
kind: kb
title: "Token Timeseries Deprecation — Why It Existed and Why We Don't Need It (historical)"
created: 2025-11-22
updated: 2026-05-04
domain: technical
subsystem: history_and_superseded_paths
doc_role: concept
canon_status: historical
doc_status: final
summary: "The deprecated `token_timeseries` table: why the original architecture made sense, why it broke down under RPC/Helius, why the deprecation."
tags: [history, deprecation, token_timeseries, schema, rpc, helius]
projects: [project_helios]
anchors:
  - id: 61450f4703dd4ab2-ARCH
    key: architecture
    heading: "3. Why the Original Architecture Made Sense"
  - id: 61450f4703dd4ab2-BREAK
    key: breakdown
    heading: "4. Why It Breaks Down for Memecoins"
  - id: 61450f4703dd4ab2-MENTAL
    key: mental-model
    heading: "6. The Mental Model Shift"
---

# Knowledge Base – Token Timeseries Deprecation Rationale

## 0. Overview

**Summary:**  
This KB documents why Project Helios originally had separate token_timeseries alongside pool_timeseries (due to Solscan API's data model), and why this separation is unnecessary and counterproductive when working with raw RPC data for fresh memecoin trading.

**Scope:**  
Historical architectural decision analysis, Solscan vs RPC data models, and the conceptual shift in understanding token-pool relationships for fresh memecoins.

**Non-goals:**  
Implementation details of the deprecation; ML model retraining specifics.

---

## 1. Definitions & Terminology
- **Token-level data** — Aggregated metrics across all pools/holders for a token (holder count, canonical price, market cap)
- **Pool-level data** — Metrics specific to a single liquidity pool (reserves, volume, unique traders)
- **Fresh memecoins** — Newly launched tokens (<7 days old) with single liquidity pools
- **Pre-aggregated API** — Service that provides computed/indexed data (Solscan)
- **Raw on-chain data** — Direct blockchain state without aggregation (RPC)

---

## 2. Background & Context

Project Helios initially used Solscan Pro API for data collection, which provided two distinct data types:
1. **Market/Pool data** (`market_info`, `market_volume`) — pool-specific metrics
2. **Token metadata** (`token_meta`) — token-wide aggregated metrics

This API structure naturally led to a dual-table architecture:
- `pool_timeseries` for pool-specific data
- `token_timeseries` for token-wide aggregates

When migrating to RPC, the question arose: do we still need both?

---

## 3. Why the Original Architecture Made Sense

### Solscan's Pre-Aggregated Convenience

Solscan's `token_meta` endpoint provided:
```json
{
  "holder": 34,           // Aggregated holder count across chain
  "price": 1.674e-08,     // Canonical USD price (likely volume-weighted)
  "market_cap": 16.74,    // Calculated market cap
  "supply": "950200998",  // Current supply
  "created_time": 174775, // Token creation timestamp
  "volume_24h": 1234,     // Aggregated volume across all pools
  // Plus metadata, authorities, etc.
}
```

**This was expensive computation done for us!** Calculating holder count requires:
- Enumerating all token accounts on-chain
- Filtering for positive balances
- Deduplicating by owner address
- Counting unique owners

### The Traditional Finance Mental Model

The dual-table structure mirrored traditional markets:
- **Security-level data**: AAPL's overall metrics (market cap, total volume)
- **Exchange-level data**: AAPL on NYSE vs NASDAQ (exchange-specific volume, bid/ask)

This made intuitive sense when thinking about tokens that might trade on multiple DEXs.

### Logical Separation of Concerns

With Solscan's data model:
- `token_timeseries`: holder growth, overall price trend, market cap evolution
- `pool_timeseries`: pool-specific liquidity, transaction count, local price

The join between these tables enriched pool data with token-wide context.

---

## 4. Why It Breaks Down for Memecoins

### The Single Pool Reality

Fresh memecoins have ONE defining characteristic:
- **First 24-48 hours**: Single Raydium pool only
- **If successful**: Maybe additional pools later
- **If failing**: Dead in the single pool

**For our invariant (fresh tokens only), pool IS the token's entire market.**

### The Holder Count Illusion

What Solscan gave us:
- `holder: 34` — Total addresses holding any amount

What actually matters for fresh memecoins:
- `unique_traders_24h: 28` — Active participants in last 24h

Why unique traders is better:
- Holders includes dust amounts, dead wallets, forgotten positions
- Unique traders shows actual current attention/activity
- For fresh tokens (<7 days), holder count ≈ cumulative unique traders

### Raw RPC Reality Check

When we fetch on-chain data directly:
- **Token Account** (165 bytes): Just mint, owner, amount
- **Mint Account** (82 bytes): Just supply, decimals, authorities
- **No aggregations!** No holder counts, no USD prices, no market caps

To replicate Solscan's token_meta, we'd need to:
1. Call `getProgramAccounts` for all token accounts (expensive!)
2. Filter and deduplicate (memory intensive!)
3. Calculate weighted average prices (complex!)
4. All for data we don't actually use in ML models

---

## 5. What We're "Losing" (And Why It Doesn't Matter)

| Solscan Field | Usage in ML | Replacement | Impact |
|---------------|-------------|-------------|---------|
| `holder` | Feature | `unique_traders_24h` | Better signal |
| `price` | Feature | Pool reserves ratio | More accurate |
| `market_cap` | None | Not needed | No impact |
| `volume_24h` | None | Pool volume sufficient | No impact |
| `created_time` | Gating | Token age verification | Already have |
| `metadata` | Display | Not needed for ML | No impact |
| `supply` | None | Available if needed | No impact |

### The Key Insight

**We were using token_timeseries for exactly TWO things:**
1. **Price** — Better derived from pool reserves (more accurate, real-time)
2. **Holder count** — Better replaced with unique_traders (more relevant signal)

Everything else was noise we were storing but not using.

---

## 6. The Mental Model Shift

### Old Model (Solscan-Influenced)
```
Token (global entity)
  ├── Has multiple pools (potentially)
  ├── Has aggregate metrics (holders, market cap)
  └── Exists independently of pools

Pool (trading venue)
  ├── One of many venues for the token
  ├── Local price discovery
  └── Subset of token's total activity
```

### New Model (Reality-Based for Fresh Memecoins)
```
Pool (the entire market)
  ├── IS the token's market (only venue)
  ├── Contains all relevant metrics
  └── Token only exists meaningfully through this pool

Token (just on-chain metadata)
  ├── Static account data (supply, decimals)
  ├── No meaningful metrics outside pool context
  └── For fresh tokens: pool_metrics = token_metrics
```

### The Conceptual Breakthrough

**"For fresh memecoins with single pools, pool IS the token's market"**

This isn't a compromise or simplification — it's actually MORE accurate than trying to maintain artificial separation between token and pool metrics when they're measuring the same thing.

---

## 7. FAQ

**Q: What if a token gets listed on multiple DEXs later?**  
A: By then it's no longer "fresh" (<7 days old) and outside our trading window. Our ML models only care about the first hours/days.

**Q: Don't we lose historical holder growth patterns?**  
A: For fresh tokens, holder growth ≈ cumulative unique traders. We can derive this if needed, but current models don't use it.

**Q: What about comparing tokens across different pools?**  
A: With the current production quote filtering (USDC/USD1/SOL), prices are already comparable. No need for complex normalization.

**Q: Could token-level metrics become important later?**  
A: If needed, we can aggregate from pool data. But empirically, pool-level signals are sufficient for moonshot detection.

---

## 8. References

- RFC: not distributed "Token Timeseries Strategy"
- Proto-Spec: not distributed "Token Timeseries Strategy Implementation"
- Code Evidence: not distributed "Token Timeseries Code Analysis"
- ML Data Documentation: "Project Helios: Data Asset Documentation & User Guide"
- Solscan API samples: `market_info_*.json`, `token_meta_*.json`
- RPC Schema Discovery: `token_schema_discovery_report.md`, `dex_schema_discovery_report.md`
