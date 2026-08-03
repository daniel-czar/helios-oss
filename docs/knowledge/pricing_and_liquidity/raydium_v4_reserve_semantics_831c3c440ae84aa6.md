---
id: 831c3c440ae84aa6
kind: kb
title: "Raydium V4 Reserve Semantics — ray_log vs postTokenBalances"
created: 2025-12-05
updated: 2026-08-03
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

## Context & Why

Raydium V4 exposes swap metadata via a `ray_log` entry in program logs and via standard Solana transaction metadata (`meta.preTokenBalances` / `meta.postTokenBalances`). Historically we used ray_log for:

- Direction (`SwapDirection`).
- Trader-side amounts (`input_amount_raw` / `output_amount_raw`).
- Pool reserves (`pool_coin_after` / `pool_pc_after`).

Empirical validation against Solscan showed that **ray_log reserves are pre-swap**, while `postTokenBalances` reflect true post-swap vault balances. This is critical for:

- TVL and reserve-based pricing.
- Backfill parity and ML training data based on historical liquidity.

This KB captures the semantics and the fix so we don’t regress or re-learn this later.

## Semantics: ray_log vs postTokenBalances

### ray_log (instruction-level, pool perspective)

- Parsed by `RayLogParser.parse_swap_log`:
  - `helios/parsers/ray_log.py:23-64`
  - Fields:
    - `direction` (pool perspective, remapped to user perspective).
    - `amount_in`, `out_amount` (or `deduct_in`, `amount_out_requested`).
    - `pool_coin_after`, `pool_pc_after` (documented as “Base/Quote reserves after swap” in `SwapLogEntry`, `helios/schemas/volume.py:34-60`).
- Actual behavior (from Solscan validation):
  - Direction and trader amounts are **correct** once we remap `raw_direction` → `SwapDirection`.
  - `pool_coin_after` / `pool_pc_after` are **pre-swap** reserves for the V4 pool.
    - Example: FIGHT/WSOL BUY (`3SFMk65…`):
      - Solscan pool FIGHT: `16,805,759.712224 → 13,999,329.135281`.
      - Ray_log-derived `pool_coin_after_ui` was `16,805,759.712224` (the “before” value).

### postTokenBalances (transaction-level, account perspective)

- Exposed by `meta.preTokenBalances` / `meta.postTokenBalances` in `getTransaction`:
  - Each entry has:
    - `accountIndex` → index into `transaction.message.accountKeys`.
    - `mint`, `uiTokenAmount.amount`, `uiTokenAmount.decimals`.
- Semantics:
  - `preTokenBalances` = balances **before** the transaction.
  - `postTokenBalances` = balances **after** the transaction.
  - When filtered to pool vault accounts (`base_vault`, `quote_vault`), this gives us true post-swap reserves.

## Implementation: How Helios Now Uses These

### Before: V4 decoder used ray_log reserves

- `RaydiumV4SwapDecoder.parse_swap` previously:
  - Extracted swap details from ray_log via `RayLogParser`.
  - Set `SwapTransaction.pool_coin_after` / `pool_pc_after` directly from `entry.pool_coin_after` / `entry.pool_pc_after`:
    - `helios/backfill/decoders/raydium_v4.py` (pre-fix).
- Outcome:
  - Direction and trader amounts were correct.
  - Reserves were pre-swap, causing TVL mismatches vs Solscan.

### After: V4 decoder uses postTokenBalances keyed by vaults

- Decoder now accepts vault addresses and reads reserves from `meta.postTokenBalances`:
  - `helios/backfill/decoders/raydium_v4.py:16-35`:
    - `RaydiumV4SwapDecoder.__init__(..., base_vault: str, quote_vault: str)`.
  - `helios/backfill/registry.py:30-49`:
    - For `dex_type == "raydium_v4"`, we pass `base_vault` / `quote_vault` from pool state into the decoder.
- In `parse_swap`:
  - Direction and amounts are still ray_log-based:
    - `RayLogParser.get_actual_amounts(entry)` → `input_amount_raw` / `output_amount_raw`.
    - `RayLogParser.get_direction_tokens(entry.direction)` → `input_token` / `output_token`.
  - After building the `SwapTransaction`, we call `get_post_swap_reserves` and populate reserves:
    - `helios/backfill/decoders/raydium_v4.py:41-82`.

- `get_post_swap_reserves`:
  - `helios/backfill/decoders/raydium_v4.py:84-114`
  - Logic:
    1. Read `meta.postTokenBalances`.
    2. Get `accountKeys` via `_get_account_keys` (`raydium_v4.py:116-128`).
    3. For each `bal` in `postTokenBalances`:
       - Resolve `pubkey = accountKeys[bal.accountIndex]`.
       - If `pubkey == base_vault`: `base_post = uiTokenAmount.amount`.
       - If `pubkey == quote_vault`: `quote_post = uiTokenAmount.amount`.
    4. Return `(base_post, quote_post)` if both found; otherwise `None`.
  - Reserves stored as:
    - `SwapTransaction.pool_coin_after = base_post` (raw units).
    - `SwapTransaction.pool_pc_after = quote_post` (raw units).

### Validation evidence after the fix

A neutral public-mainnet decoder fixture verifies that post-token balances are
resolved by vault pubkey, converted with the correct mint decimals, and kept
separate from temporary user wrapped-SOL account balances. Exact transaction
and capture identifiers are intentionally omitted from this human-facing
document; the reproducible protocol bytes remain in the decoder test fixtures.

## Why It Matters (TVL & Pricing)

- TVL and reserve-based pricing depend on **post-swap** pool reserves:
  - For a single swap: any TVL snapshot or price estimation should use reserves *after* the trade.
  - For windows: the last swap’s reserves in a 15s bucket are used as the closing liquidity state.
- If reserves are pre-swap:
  - TVL appears stale or shifted by one event.
  - Prices based on pre-swap reserves can be materially wrong for large trades.
- Using `postTokenBalances` keyed by vault pubkeys:
  - Aligns V4 with CPMM/CLMM/Meteora/Pump.fun decoders (which already use this pattern).
  - Ensures reserve-based metrics and backfill outputs reflect the same semantics as Solscan and other explorers.

## Takeaways / Guidelines

- **Do:**
  - Use ray_log for **direction and trader amounts** in V4.
  - Use `meta.postTokenBalances` (plus `accountKeys`) and **vault pubkeys** for post-swap reserves.
  - Treat pool vault balances (not user ATAs) as the source of truth for TVL.

- **Do not:**
  - Use ray_log `pool_coin_after` / `pool_pc_after` as post-swap reserves for V4.
  - Infer reserves solely from user-facing SOL Balance Change rows (mix of pool and user ATAs).

- This pattern should be reused for any future V4 decoder work or new reserve-based metrics involving Raydium V4 AMMs.
