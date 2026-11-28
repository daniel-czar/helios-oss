---
id: 575757058c6743ae
alias: "garbage hood diamond smooth shop cart"
kind: kb
title: "Unified PriceResolver and Market-Data Liquidity"
created: 2025-11-22
updated: 2026-11-28
domain: technical
subsystem: pricing_and_liquidity
doc_role: concept
canon_status: current
summary: "Current-runtime guide to the shared resolver and liquidity path for WS1 direct-USD quotes (USDC/USD1) and WSOL quotes."
tags: [pricing, liquidity, resolver, sol, usdc, usd1]
projects: [project_helios]
code_paths:
  - helios/pricing/
  - helios/calculators/
links:
  - rel: kb
    id: 2fb4eabb4f384a46
    note: "KB — Persist Mint Decimals in RPC Pipeline"
---

# Unified PriceResolver and market-data liquidity

`PriceResolver` is the canonical runtime path for deriving USD prices and
`liquidity_usd` from `pool_timeseries`. It covers WS1 direct-USD quotes
(`USDC`, `USD1`) and `WSOL` quotes, and downstream consumers such as the
trading price monitor read through it.

## Read path

`PriceResolver.get_token_price_usd(pool_address, token_mint)`:

1. loads the latest `pool_timeseries` snapshot for the pool;
2. enforces the freshness TTL;
3. identifies whether `token_mint` is `token1` or `token2` and selects the
   matching pool-side quote mint;
4. returns direct USD for a WS1 direct-USD quote (`USDC`, `USD1`), converts
   through `PriceOracle.get_best_effort_sol_usd()` for a `WSOL` quote, and
   returns `None` for any other quote mint.

The read path is orientation-aware for both pool orientations.

`PriceMonitorTask` uses the same `PriceResolver` path for exit pricing, and
live exit pricing is `PriceResolver`-only in the canonical runtime. There is
no USD1-specific price-monitor workaround.

## Write path

`SnapshotStage._to_timeseries_row()` calls
`PriceResolver.calculate_usd_metrics(...)`:

| Quote | `liquidity_usd` |
| :-- | :-- |
| WS1 direct-USD (`USDC`, `USD1`) | `liquidity_usd = tvl_quote` |
| `WSOL` | `liquidity_usd = tvl_quote * sol_price` when a fresh canary price is available |
| anything else | `NULL` |

With `SNAPSHOT_LIQUIDITY_USE_RESOLVED_QUOTE_MINT` (default true), the write
path values each pool on its resolved settlement side (`settlement_mint`,
`settlement_side`, pair-role version 1), converting the reserves into that
side when it is `token1`. A pool without v1 pair roles gets `NULL`
`liquidity_usd`; reference pools keep the `token2` path. With the flag off,
the write path relies on the canonical pool insertion invariant that
`token1=base` and `token2=quote`, which pool discovery and persistence
enforce upstream.

## Data model

- `pool_timeseries` fields read by the resolver: `timestamp`,
  `token1_price_vs_token2`, `token2_price_vs_token1`, `liquidity_usd`.
- Pool metadata that interprets the snapshot: `pools.token1_address`,
  `pools.token2_address`.
- Token decimals must be available through the canonical RPC pipeline
  mint-decimals persistence flow.

## Configuration

| Setting | Meaning |
| :-- | :-- |
| `SOL_QUOTE_FRESHNESS_THRESHOLD` | First config attribute the resolver reads for its freshness TTL; it is missing from `AppConfig`. |
| `LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS` | Second config attribute the resolver reads; `AppConfig` does not define it either, so resolver reads use a hard-coded 60 s unless the caller passes `freshness_ttl_seconds`. The resolver does not read the constant of this name in `helios/constants.py` (300); the price monitor uses that constant for its own cache. |
| `ENABLE_TOKEN_TIMESERIES_READ` | Deprecated compatibility residue; it does not change the canonical runtime pricing path. |

## Failure modes

| Case | Resolver | Orchestrator |
| :-- | :-- | :-- |
| Unsupported quote mint | returns `None` | leaves `liquidity_usd` as `NULL` |
| Stale snapshot | returns `None` | |
| Missing SOL/USD canary for a `WSOL` quote | returns `None` | leaves `liquidity_usd` as `NULL` |

Missing decimals may block correct interpretation until the canonical
decimals persistence has filled the tokens table.

## Examples

| Case | Input | Output |
| :-- | :-- | :-- |
| Direct-USD pool price | `token1=ABC`, `token2=USD1`, `token1_price_vs_token2 = 1.25` | `price_usd = 1.25` |
| Direct-USD liquidity | `quote_mint = USD1`, `tvl_quote = 75000` | `liquidity_usd = 75000` |
| WSOL pool price | `token1=WSOL`, `token2=DEF`, `token2_price_vs_token1 = 2.0`, `SOL/USD = 150` | `price_usd (DEF) = 300` |

## Operation

- Keep the canary fresh to maximise `WSOL` coverage. Direct-USD quotes need
  no SOL/USD oracle value.
- The main proof that WS1 market-data parity behaves as intended is a
  representative USD1-quoted pool with non-null
  `pool_timeseries.liquidity_usd`.
- WS1 direct-USD semantics are intentionally narrower than the broader
  quote-token lists used elsewhere.
- The behaviour change is in resolver and snapshot semantics; it needs no
  schema migration.

## Tests

- Resolver unit tests: direct USD passthrough for `USDC` and for `USD1`, WSOL
  conversion through the oracle, both pool orientations on the read path, and
  stale and unsupported cases.
- Snapshot-stage tests: direct-USD `liquidity_usd` population for USD1, and
  the documented `token2=quote` invariant at the write boundary.
- Trading monitor integration tests: `PriceMonitorTask` uses the shared
  resolver for a USD1-quoted pool without invoking the SOL oracle.

## Code

- Resolver: `helios/pricing/price_resolver.py`
- Orchestrator boundary: `helios/orchestrator/pipeline/stages/snapshot_stage.py`
- Trading monitor consumer: `helios/trading/tasks/monitor.py`
- Pool insertion invariant: `helios/collectors/pool_discovery_enhanced.py`
