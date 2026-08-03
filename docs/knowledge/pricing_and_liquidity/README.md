---
id: 704bb1d4e47440bb
kind: index
title: "Pricing & Liquidity"
created: 2026-05-04
updated: 2026-05-04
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

## Charter

This lane owns the interpretation of pool state into prices and liquidity. It covers the SOL/USD reference oracle (CoinGecko + Raydium SOL/USDC canary), the fallback philosophy when primary feeds degrade, the unified PriceResolver, reserve semantics for Raydium V4 and friends, and the mint-aware logic for volume-leg selection.

If you need to know how a number on screen was *computed* — start here.

## Near-MECE seams

- **Looks adjacent but lives elsewhere — decoding raw pool bytes:** how reserves are pulled out of account data → see [`pipeline_and_discovery/`](../pipeline_and_discovery/README.md). This lane assumes reserves are already extracted; that lane extracts them.
- **Looks adjacent but lives elsewhere — liquidity-based trade gating:** the trade-time entry-liquidity floor → see [`trading_and_execution/`](../trading_and_execution/README.md). Computing liquidity is here; gating on it is there.

## Current pages

- `concept`: [Unified PriceResolver and Liquidity](unified_price_resolver_and_liquidity_575757058c6743ae.md) — shared resolver, WSOL and direct-USD quote paths.
- `concept`: [Central SOL/USD Price Feed with Canary Guard](sol_usd_price_feed_4d7a9f2c6e3b1580.md) — multi-protocol committee, divergence guard, circuit breaker.
- `concept`: [SOL/USD Fallback Philosophy](sol_usd_fallback_philosophy_1573a11808a84090.md) — fail-safe rationale: return `None` rather than degraded fallbacks.
- `reference`: [Multi-Pool SOL/USD Oracle TL;DR](multi_pool_sol_usd_oracle_tldr_9f0e5b3a2c1d4e78.md) — current-runtime TL;DR for the five-pool oracle, WSOL/USD1 lane.
- `reference`: [Raydium V4 Reserve Semantics](raydium_v4_reserve_semantics_831c3c440ae84aa6.md) — `ray_log` vs `postTokenBalances` reserve interpretation.
- `reference`: [Reserve-Based Pricing for Volume](reserve_based_pricing_f361d96a95a74b96.md) — pricing formula derived from `ray_log` reserves.
- `reference`: [Mint-Aware Volume Leg & Quote Filter](mint_aware_volume_leg_f3a6c8579acf4067.md) — volume-leg selection accounting for token ordering.

## Related architecture (non-wiki)

- [Architecture Overview](../../architecture/da3349d4a7994708_architecture_overview.md)

## Related runbooks

- *(no pricing-specific runbook today)*

## Code paths

- `helios/pricing/` — PriceResolver, SOL/USD feed
- `helios/calculators/` — reserve interpretation, liquidity computation

## Historical / superseded

- *(none currently — the pricing path has been continuously refined rather than replaced; see individual page lineage in `links` if needed)*

## Known gaps

- *(none flagged at Phase 1 scaffolding)*
