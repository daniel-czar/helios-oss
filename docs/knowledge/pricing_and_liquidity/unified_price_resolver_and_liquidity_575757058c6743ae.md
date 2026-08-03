---
id: 575757058c6743ae
alias: "garbage hood diamond smooth shop cart"
kind: kb
title: "Unified PriceResolver and Market-Data Liquidity"
created: 2025-11-22
updated: 2026-05-04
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

# Overview

This KB documents the canonical runtime path for deriving USD prices and `liquidity_usd` from `pool_timeseries`. The shared surface now covers WS1 direct-USD quotes (`USDC`, `USD1`) plus `WSOL`, and downstream consumers such as the trading price monitor read through the same resolver.

# How It Works

- Trading read path
  - `PriceResolver.get_token_price_usd(pool_address, token_mint)`:
    - loads the latest `pool_timeseries` snapshot for the pool
    - enforces freshness TTL
    - identifies whether `token_mint` is `token1` or `token2`
    - selects the matching pool-side quote mint
    - returns direct USD for WS1 direct-USD quotes (`USDC`, `USD1`)
    - converts via `PriceOracle.get_best_effort_sol_usd()` for `WSOL` quotes
    - returns `None` for unsupported quote mints

- Trading consumer parity
  - `PriceMonitorTask` uses the same `PriceResolver` path for exit pricing.
  - There is no USD1-specific price-monitor workaround; the consumer reads the shared resolver output.

- Orchestrator write path
  - `SnapshotStage._to_timeseries_row()` calls `PriceResolver.calculate_usd_metrics(...)`.
  - For WS1 direct-USD quotes, `liquidity_usd = tvl_quote`.
  - For `WSOL` quotes, `liquidity_usd = tvl_quote * sol_price` when a fresh canary price is available.
  - Otherwise `liquidity_usd` remains `NULL`.

- Orientation note
  - The read-time resolver is orientation-aware for both pool orientations.
  - The snapshot-stage write path still relies on the canonical pool insertion invariant that `token1=base` and `token2=quote`.
  - In the live WS1 path, that invariant is enforced upstream by pool discovery/persistence, so direct-USD liquidity does not require extra per-DEX branching in `SnapshotStage`.

# Data Model

- `pool_timeseries` fields used by the resolver:
  - `timestamp`
  - `token1_price_vs_token2`
  - `token2_price_vs_token1`
  - `liquidity_usd`

- Pool metadata used to interpret the snapshot:
  - `pools.token1_address`
  - `pools.token2_address`

- Token metadata prerequisite:
  - token decimals must be available through the canonical RPC pipeline mint-decimals persistence flow

# Configuration

- `LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS`
  - default freshness TTL for resolver reads when `SOL_QUOTE_FRESHNESS_THRESHOLD` is absent

- `SOL_QUOTE_FRESHNESS_THRESHOLD`
  - optional override used by the resolver for live read freshness checks

- `ENABLE_TOKEN_TIMESERIES_READ`
  - deprecated compatibility residue; it does not change the canonical runtime pricing path

# Failure Modes & Handling

- Unsupported quote mint
  - resolver returns `None`
  - orchestrator leaves `liquidity_usd` as `NULL`

- Stale snapshot
  - resolver returns `None`

- Missing SOL/USD canary for a `WSOL` quote
  - resolver returns `None`
  - orchestrator leaves `liquidity_usd` as `NULL`

- Missing decimals
  - may block correct interpretation until canonical decimals persistence has filled the tokens table

# Examples

- Direct-USD pool price
  - input: `token1=ABC`, `token2=USD1`, `token1_price_vs_token2 = 1.25`
  - output: `price_usd = 1.25`

- Direct-USD liquidity
  - input: `quote_mint = USD1`, `tvl_quote = 75000`
  - output: `liquidity_usd = 75000`

- WSOL pool price
  - input: `token1=WSOL`, `token2=DEF`, `token2_price_vs_token1 = 2.0`, `SOL/USD = 150`
  - output: `price_usd (DEF) = 300`

# Code Anchors

- Resolver: `helios/pricing/price_resolver.py`
- Orchestrator boundary: `helios/orchestrator/pipeline/stages/snapshot_stage.py`
- Trading monitor consumer: `helios/trading/tasks/monitor.py`
- Pool insertion invariant: `helios/collectors/pool_discovery_enhanced.py`

# Testing Strategy

- Resolver unit tests cover:
  - direct USD passthrough for `USDC`
  - direct USD passthrough for `USD1`
  - WSOL conversion through the oracle
  - both pool orientations on the read path
  - stale and unsupported cases

- Snapshot-stage tests cover:
  - direct-USD `liquidity_usd` population for USD1
  - the documented `token2=quote` invariant at the write boundary

- Trading monitor integration tests cover:
  - `PriceMonitorTask` using the shared resolver for a USD1-quoted pool without invoking the SOL oracle

# Migration Notes

- Live exit pricing is `PriceResolver`-only in the canonical runtime.
- WS1 direct-USD semantics are intentionally narrower than the broader quote-token lists used elsewhere.
- No schema migration is required for this parity surface; the behavior change is in resolver and snapshot semantics.

# Operational Notes

- Keep the canary fresh to maximize `WSOL` coverage.
- For direct-USD quotes, the resolver does not need a SOL/USD oracle value.
- A representative USD1-quoted pool with non-null `pool_timeseries.liquidity_usd` is the main proof that WS1 market-data parity is behaving as intended.
