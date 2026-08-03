---
id: f361d96a95a74b96
kind: kb
title: "Reserve-Based Pricing for Volume (Raydium ray_log reserves)"
created: 2025-11-20
updated: 2026-05-04
domain: technical
subsystem: pricing_and_liquidity
doc_role: reference
canon_status: current
summary: "Volume-pricing logic derived from ray_log reserves: pricing formula, offsets, integration points."
tags: [pricing, volume, reserve, raydium, ray_log]
projects: [project_helios]
code_paths:
  - helios/calculators/
  - helios/pricing/
anchors:
  - id: 2d2a2f4e0b474c2b
    key: formula
    heading: "4.2 Pricing Formula"
---

# Knowledge Base – Reserve-Based Pricing for Volume

## 0. Overview

This KB explains how per‑swap **price** is optionally derived from Raydium post‑swap reserves (ray_log) and how that price is surfaced to the volume collector alongside the historical ratio‑based fallback (output_ui / input_ui). It focuses on price derivation; USD volume selection now uses a separate mint‑aware base‑currency leg helper documented elsewhere.

Scope: Applies to the volume tracking path only (VolumeCollector). It does not change trading decisions or prediction features. Default behavior is unchanged unless explicitly enabled via config for the reserves‑based pricing path.

Non‑goals: This KB does not define trading strategy, prediction models, or on‑chain decoding beyond reserves extraction. While the original motivation was Raydium (ray_log) reserves, the flag is implemented generically: any AMM decoder that populates `SwapTransaction.pool_coin_after` / `pool_pc_after` (e.g., CPMM/CLMM/Meteora/Pump.fun, V4 after the postTokenBalances fix) participates in reserves-based pricing when `VOLUME_PRICE_FROM_RESERVES` is enabled.

---

## 1. Definitions & Terminology
- Reserves price — Price computed from post‑swap pool reserves (quote/base) with decimal normalization.
- Ratio price — Price computed from the swap’s output/input UI amounts (only valid when output is quote).
- WSOL path — Pairs where quote mint is WSOL; SOL→USD conversion via price oracle is required.

---

## 2. Background & Context
- Previously, price per token was derived from swap output/input, which can be noisy during slippage.
- Raydium ray_log exposes post‑swap reserves: `pool_coin_after` (base), `pool_pc_after` (quote), allowing a more stable instantaneous price.
- We added an opt‑in flag to compute price from reserves and fall back to ratio when reserves are missing.

---

## 3. Core Concepts & Model
- Priority: reserves price (if enabled and available) → ratio price fallback.
- Default off: `VOLUME_PRICE_FROM_RESERVES=False` to preserve legacy behavior.
- Non‑disruptive: When enabled, this flag only affects `price_per_token`; USD volume uses a mint‑aware base‑currency leg helper (`select_base_currency_leg`) to decide which leg (USDC/USDT/USD1/WSOL) to convert to USD.
- Observability: Warn when reserves price differs from ratio price by >10% (sanity check).

---

## 4. How It Works (Mechanics)
- Reserves are parsed from ray_log in `RayLogParser` and propagated into `SwapTransaction` fields `pool_coin_after` (base) and `pool_pc_after` (quote).
- In `VolumeCollector._calculate_usd_value`:
  - If `config.VOLUME_PRICE_FROM_RESERVES` is True and both reserves > 0, compute reserves price.
  - Else, when output token is quote and input_ui > 0, use ratio price.
  - If both exist, emit a warning when they diverge by >10%.
  - USD volume:
    - Leg selection (which mint/side to convert) is handled by the mint‑aware helper; see `f3a6c8579acf4067_kb_mint_aware_volume_leg_and_quote_filter.md`.  
    - Reserves/ratio price no longer drive which leg is used for USD volume; they only affect `price_per_token` and any derived metrics that rely on it.

### 4.2 Pricing Formula (anchor: formula)
Let `B = pool_coin_after` (base), `Q = pool_pc_after` (quote), `db = base_decimals`, `dq = quote_decimals`.

price(base→quote) = (Q / 10^dq) / (B / 10^db) = Q × 10^(db − dq) / B

Example (SOL/USDC): B=1e9, Q=30e6, db=9, dq=6 ⇒ price=30 USDC per SOL.

---

## 5. Examples & Use Cases
- Stable quote (USDC): base input 0.5, reserves price=30 → USD=15.
- WSOL quote: reserves price=2 SOL/base, SOL/USD=100 → base input 0.5 → USD=100.

---

## 6. Pitfalls & Gotchas
- Zero/missing reserves: falls back to ratio; ensure output token is quote for correctness.
- Decimal extremes: mind scaling when db and dq differ significantly (e.g., 0 vs 18).
- Divergent prices: >10% difference triggers a warning; investigate decoder alignment or slippage.
- Raydium variants: Older/newer Raydium formats may differ; code uses defensive `getattr` and offsets covered in code evidence.

---

## 7. FAQ
- Q: Does this change behavior by default?  
  A: No. It is guarded by `VOLUME_PRICE_FROM_RESERVES=False` by default.

- Q: How do we enable it?  
  A: Set `VOLUME_PRICE_FROM_RESERVES=true` in the environment after validation in staging.

---

## 8. References
- Specs/Impl Plan: not distributed
- Code Evidence: not distributed
- Key files: `helios/collectors/volume_collector.py`, `helios/parsers/ray_log.py`, `helios/schemas/volume.py`
