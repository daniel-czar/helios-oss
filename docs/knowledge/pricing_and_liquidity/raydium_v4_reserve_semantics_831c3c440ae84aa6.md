---
id: 831c3c440ae84aa6
kind: kb
title: "Raydium V4 Reserve Semantics — ray_log vs postTokenBalances"
created: 2025-12-05
updated: 2026-11-28
domain: technical
subsystem: pricing_and_liquidity
doc_role: reference
canon_status: current
summary: "Reserve interpretation details for Raydium V4: ray_log fields vs Solana transaction-meta postTokenBalances; correctness implications."
tags: [raydium, reserve, ray_log, pricing, decoder]
projects: [project_helios]
code_paths:
  - helios/decoders/
  - helios/pricing/
  - helios/calculators/
---

# Raydium V4 reserve semantics

Raydium V4 exposes swap data in two places: a `ray_log` entry in the program
logs, and the standard Solana transaction metadata
(`meta.preTokenBalances` / `meta.postTokenBalances`). Empirical validation
against Solscan showed that the **`ray_log` reserves are pre-swap**, while
`postTokenBalances` holds the true post-swap vault balances.

The V4 decoder therefore takes direction (`SwapDirection`) and trader-side
amounts (`input_amount_raw` / `output_amount_raw`) from `ray_log`, and pool
reserves (`pool_coin_after` / `pool_pc_after`) from `postTokenBalances`. The
difference matters for TVL and reserve-based pricing, and for backfill parity
and ML training data built on historical liquidity.

## ray_log: instruction level, pool perspective

`RayLogParser.parse_swap_log` (`helios/parsers/ray_log.py:23-64`) yields:

- `direction`, in pool perspective, remapped to the user perspective;
- `amount_in`, `out_amount` (or `deduct_in`, `amount_out_requested`);
- `pool_coin_after`, `pool_pc_after`, documented as "Base/Quote reserves
  after swap" in `SwapLogEntry` (`helios/schemas/volume.py:34-60`).

Direction and trader amounts are **correct** once `raw_direction` is
remapped to `SwapDirection`. `pool_coin_after` / `pool_pc_after` are the
**pre-swap** reserves of the V4 pool. For example, in a FIGHT/WSOL BUY
(`3SFMk65…`), Solscan shows the pool's FIGHT balance as
`16,805,759.712224 → 13,999,329.135281`, and the ray_log-derived
`pool_coin_after_ui` was `16,805,759.712224`, the "before" value.

## postTokenBalances: transaction level, account perspective

`getTransaction` returns `meta.preTokenBalances` and
`meta.postTokenBalances`. `preTokenBalances` holds the balances **before**
the transaction and `postTokenBalances` the balances **after** it. Each entry
has `accountIndex`, an index into `transaction.message.accountKeys`, and
`mint`, `uiTokenAmount.amount` and `uiTokenAmount.decimals`. Filtered to the
pool vault accounts (`base_vault`, `quote_vault`), the post balances are the
true post-swap reserves.

## How the decoder reads reserves

Before the fix, `RaydiumV4SwapDecoder.parse_swap`
(`helios/backfill/decoders/raydium_v4.py`) extracted the swap from `ray_log`
through `RayLogParser` and set `SwapTransaction.pool_coin_after` /
`pool_pc_after` directly from `entry.pool_coin_after` /
`entry.pool_pc_after`. The reserves were therefore pre-swap, which caused TVL
mismatches against Solscan.

The decoder now accepts the vault addresses and reads reserves from
`meta.postTokenBalances`:

- `RaydiumV4SwapDecoder.__init__(..., base_vault: str, quote_vault: str)`
  (`helios/backfill/decoders/raydium_v4.py:16-35`).
- For `dex_type == "raydium_v4"`, `helios/backfill/registry.py:30-49` passes
  `base_vault` / `quote_vault` from pool state into the decoder.
- `parse_swap` (`helios/backfill/decoders/raydium_v4.py:41-82`) still takes
  direction and amounts from `ray_log`:
  `RayLogParser.get_actual_amounts(entry)` → `input_amount_raw` /
  `output_amount_raw`, and `RayLogParser.get_direction_tokens(entry.direction)`
  → `input_token` / `output_token`. After it builds the `SwapTransaction`, it
  calls `get_post_swap_reserves` and populates the reserves.

`get_post_swap_reserves` (`helios/backfill/decoders/raydium_v4.py:84-114`):

1. Reads `meta.postTokenBalances`.
2. Gets `accountKeys` via `_get_account_keys` (`raydium_v4.py:116-128`).
3. For each `bal` in `postTokenBalances`, resolves
   `pubkey = accountKeys[bal.accountIndex]`. If `pubkey == base_vault`, it
   sets `base_post = uiTokenAmount.amount`; if `pubkey == quote_vault`, it
   sets `quote_post = uiTokenAmount.amount`.
4. Returns `(base_post, quote_post)` if both are found, otherwise `None`.

The reserves are stored in raw units as
`SwapTransaction.pool_coin_after = base_post` and
`SwapTransaction.pool_pc_after = quote_post`.

## Validation evidence

A neutral public-mainnet decoder fixture verifies that post-token balances
are resolved by vault pubkey, converted with the correct mint decimals, and
kept separate from temporary user wrapped-SOL account balances. This document
omits the exact transaction and capture identifiers on purpose; the
reproducible protocol bytes remain in the decoder test fixtures.

## Why it matters

TVL and reserve-based pricing depend on **post-swap** pool reserves. For a
single swap, any TVL snapshot or price estimate should use the reserves
*after* the trade. For windows, the last swap's reserves in a 15s bucket are the closing
liquidity state. With pre-swap reserves, TVL appears stale or shifted by one
event, and prices based on them can be materially wrong for large trades.

Reading `postTokenBalances` keyed by vault pubkeys aligns V4 with the
CPMM/CLMM/Meteora/Pump.fun decoders, which already use this pattern, and makes
reserve-based metrics and backfill outputs reflect the same semantics as
Solscan and other explorers.

## Rules

Reuse this pattern for any future V4 decoder work and for new reserve-based
metrics involving Raydium V4 AMMs:

- **Do** use `ray_log` for **direction and trader amounts** in V4.
- **Do** use `meta.postTokenBalances` (plus `accountKeys`) and **vault
  pubkeys** for post-swap reserves.
- **Do** treat pool vault balances, not user ATAs, as the source of truth for
  TVL.
- **Do not** use ray_log `pool_coin_after` / `pool_pc_after` as post-swap
  reserves for V4.
- **Do not** infer reserves solely from user-facing SOL Balance Change rows,
  which mix pool and user ATAs.
