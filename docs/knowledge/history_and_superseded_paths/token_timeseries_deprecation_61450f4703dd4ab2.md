---
id: 61450f4703dd4ab2
kind: kb
title: "Token Timeseries Deprecation — Why It Existed and Why We Don't Need It (historical)"
created: 2025-11-22
updated: 2026-11-28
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
    heading: "Why the original architecture made sense"
  - id: 61450f4703dd4ab2-BREAK
    key: breakdown
    heading: "Why it broke down for memecoins"
  - id: 61450f4703dd4ab2-MENTAL
    key: mental-model
    heading: "The mental model shift"
---

# Token timeseries deprecation

Helios originally kept token-wide metrics in `token_timeseries` alongside
the pool-specific `pool_timeseries`. The split followed the Solscan API's
data model. This page records why it made sense then, and why it became
unnecessary and counterproductive once Helios worked from raw RPC data and
traded only fresh memecoins: newly launched tokens, under 7 days old, with a
single liquidity pool. The implementation of the deprecation and the
retraining of ML models are out of scope.

## Background

Helios first collected data through the Solscan Pro API, which provided two
data types:

1. **Market/pool data** (`market_info`, `market_volume`): metrics specific to
   one liquidity pool, such as reserves, volume and unique traders.
2. **Token metadata** (`token_meta`): metrics aggregated across all pools and
   holders of a token, such as holder count, canonical price and market cap.

That API structure led to two tables: `pool_timeseries` for pool-specific
data and `token_timeseries` for token-wide aggregates. The migration to RPC
raised the question whether Helios still needed both.

## Why the original architecture made sense

**Solscan did expensive aggregation for us.** Its `token_meta` endpoint
returned pre-computed values:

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

A holder count alone requires enumerating all token accounts on-chain,
filtering for positive balances, deduplicating by owner address and counting
unique owners.

**It matched the traditional finance model.** Security-level data (AAPL's
overall market cap and total volume) sits apart from exchange-level data
(AAPL on NYSE versus NASDAQ: exchange-specific volume, bid/ask). That made
sense for tokens that might trade on several DEXs.

**It separated concerns.** `token_timeseries` carried holder growth, the
overall price trend and market cap evolution; `pool_timeseries` carried
pool-specific liquidity, transaction count and local price. Joining the two
enriched pool data with token-wide context.

## Why it broke down for memecoins

**A fresh memecoin has one pool.** For the first 24-48 hours it trades in a
single Raydium pool. If it succeeds it may gain more pools later; if it fails
it dies in that pool. Under the fresh-tokens-only invariant, **the pool is the
token's entire market**.

**Holder count was the wrong signal.** Solscan's `holder: 34` counted every
address holding any amount, including dust, dead wallets and forgotten
positions. What matters for a fresh memecoin is `unique_traders_24h: 28`,
the participants active in the last 24 hours, because it shows current
attention. For tokens under 7 days old, holder count ≈ cumulative unique
traders.

**Raw RPC data has no aggregates.** A token account (165 bytes) holds only
mint, owner and amount; a mint account (82 bytes) holds only supply, decimals
and authorities. There are no holder counts, USD prices or market caps.
Replicating `token_meta` would have meant:

1. calling `getProgramAccounts` for all token accounts (expensive);
2. filtering and deduplicating them (memory-intensive);
3. calculating weighted average prices (complex);
4. all for data the ML models did not use.

## What the deprecation gave up

| Solscan Field | Usage in ML | Replacement | Impact |
|---------------|-------------|-------------|---------|
| `holder` | Feature | `unique_traders_24h` | Better signal |
| `price` | Feature | Pool reserves ratio | More accurate |
| `market_cap` | None | Not needed | No impact |
| `volume_24h` | None | Pool volume sufficient | No impact |
| `created_time` | Gating | Token age verification | Already have |
| `metadata` | Display | Not needed for ML | No impact |
| `supply` | None | Available if needed | No impact |

Helios used `token_timeseries` for exactly two things. **Price** was better
derived from pool reserves, which are more accurate and real-time. **Holder
count** was better replaced by unique traders, the more relevant signal.
Everything else was stored but unused.

## The mental model shift

Old model (Solscan-influenced):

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

New model (reality-based, for fresh memecoins):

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

For fresh memecoins with single pools, the pool is the token's market. This
is not a simplification: it is more accurate than keeping an artificial
separation between token and pool metrics that measure the same thing.

## Objections considered

- **A token listed on several DEXs later.** By then it was no longer fresh
  (under 7 days old) and fell outside the trading window; the ML models cared
  only about the first hours and days.
- **Lost holder-growth patterns.** Holder growth could be derived from
  cumulative unique traders if needed; the models did not use it.
- **Comparing tokens across pools.** Production quote filtering
  (USDC/USD1/SOL) already made prices comparable, with no need for complex
  normalization.
- **Token-level metrics becoming important later.** They could be aggregated
  from pool data. Empirically, pool-level signals were sufficient for
  moonshot detection.

## References

- RFC: not distributed "Token Timeseries Strategy"
- Proto-Spec: not distributed "Token Timeseries Strategy Implementation"
- Code Evidence: not distributed "Token Timeseries Code Analysis"
- ML Data Documentation: "Project Helios: Data Asset Documentation & User Guide"
- Solscan API samples: `market_info_*.json`, `token_meta_*.json`
- RPC Schema Discovery: `token_schema_discovery_report.md`, `dex_schema_discovery_report.md`
