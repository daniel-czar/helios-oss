---
id: 704bb1d4e47440bb
kind: index
title: "Pricing & Liquidity"
created: 2026-05-04
updated: 2026-12-01
domain: technical
subsystem: pricing_and_liquidity
doc_role: index
canon_status: current
doc_status: final
summary: "SOL/USD oracle and fallback, unified price resolver, reserve semantics, mint-aware volume legs."
tags: [pricing, liquidity, oracle, sol, raydium, reserve]
projects: [project_helios]
code_paths:
  - helios/pricing/
  - helios/calculators/
---

# Pricing & Liquidity

This lane explains how pool state becomes prices and liquidity: the SOL/USD
reference oracle, a committee of five on-chain pools across Raydium, Meteora
and Orca (four SOL/USDC, one WSOL/USD1); the fallback philosophy when price
data is missing; the unified PriceResolver; Raydium V4 reserve semantics; and
mint-aware volume-leg selection. Start here to learn how a number on screen
was *computed*.

## Pages

| Page | Role | What it answers |
| :-- | :-- | :-- |
| [Unified PriceResolver and Liquidity](unified_price_resolver_and_liquidity_575757058c6743ae.md) | `concept` | How the shared resolver derives USD prices and `liquidity_usd` for WSOL and direct-USD quotes. |
| [Central SOL/USD Price Feed](sol_usd_price_feed_4d7a9f2c6e3b1580.md) | `concept` | The multi-protocol committee, the ops loop that records its state, and the manual trading pause. |
| [SOL/USD Fallback Philosophy](sol_usd_fallback_philosophy_1573a11808a84090.md) | `concept` | Why the feed returns `None` rather than a degraded fallback, and how each service fails safe. |
| [Multi-Pool SOL/USD Oracle TL;DR](multi_pool_sol_usd_oracle_tldr_9f0e5b3a2c1d4e78.md) | `reference` | The short model of the five-pool oracle and its WSOL/USD1 lane, and what operators verify. |
| [Raydium V4 Reserve Semantics](raydium_v4_reserve_semantics_831c3c440ae84aa6.md) | `reference` | Which swap fields come from vault balance deltas, `ray_log` and `postTokenBalances`. |
| [Reserve-Based Pricing for Volume](reserve_based_pricing_f361d96a95a74b96.md) | `reference` | How `VOLUME_PRICE_FROM_RESERVES` prices volume from post-swap reserves. |
| [Mint-Aware Volume Leg & Quote Filter](mint_aware_volume_leg_f3a6c8579acf4067.md) | `reference` | Choosing a swap's volume leg by mint, not token order, and the quote-token allow-list. |

No page here is historical: the pricing path was refined rather than
replaced, and each page's `links` frontmatter records its lineage.

## Lives elsewhere

| Topic | Lane |
| :-- | :-- |
| Extracting reserves from raw pool account data | [`pipeline_and_discovery/`](../pipeline_and_discovery/README.md). This lane assumes the reserves are already extracted. |
| The trade-time entry-liquidity floor | [`trading_and_execution/`](../trading_and_execution/README.md). Computing liquidity is here; gating on it is there. |

## Related architecture

- [Architecture Overview](../../architecture/da3349d4a7994708_architecture_overview.md)

## Code

- `helios/pricing/` — PriceResolver, SOL/USD feed
- `helios/calculators/` — reserve interpretation, liquidity computation
