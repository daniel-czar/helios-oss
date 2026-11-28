---
id: f361d96a95a74b96
kind: kb
title: "Reserve-Based Pricing for Volume (Raydium ray_log reserves)"
created: 2025-11-20
updated: 2026-11-28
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
    heading: "Pricing formula"
---

# Reserve-based pricing for volume

With `VOLUME_PRICE_FROM_RESERVES` enabled, the volume collector derives each
swap's `price_per_token` from the pool's post-swap reserves instead of from
the swap's own output and input amounts. The flag applies only to the volume
tracking path (`VolumeCollector`) and only to `price_per_token`: trading
decisions and prediction features do not change, and USD volume comes from a
separate mint-aware base-currency leg helper, documented in
[Mint-Aware Volume Leg](mint_aware_volume_leg_f3a6c8579acf4067.md).

The flag is off by default (`VOLUME_PRICE_FROM_RESERVES=False`): the ratio
price then comes first, and the reserves price is only a fallback (see How it
works).

Out of scope: trading strategy, prediction models, and on-chain decoding
beyond reserve extraction.

## Why reserves

The historical ratio price, output UI amount over input UI amount
(`output_ui / input_ui`), is noisy when a swap suffers slippage. Raydium
`ray_log` exposes reserves, `pool_coin_after` (base) and `pool_pc_after`
(quote), which give a more stable instantaneous price; for V4 these turned
out to be pre-swap values. The
flag was added as an opt-in that falls back to the ratio price when reserves
are missing.

Raydium `ray_log` was the motivation, but the flag is generic: any AMM decoder
that populates `SwapTransaction.pool_coin_after` and `pool_pc_after` takes
part, for example CPMM, CLMM, Meteora and Pump.fun, and Raydium V4 after the
`postTokenBalances` fix.

## How it works

The collector reads post-swap reserves from `meta.postTokenBalances` by vault
pubkey (`VOLUME_RESERVES_FROM_POSTTOKENBALANCES`, default true), otherwise
the `ray_log` reserves through `RayLogParser` (pre-swap for V4), into the
`SwapTransaction` fields `pool_coin_after` (base) and `pool_pc_after` (quote).
`VolumeCollector._calculate_usd_value` then chooses the price through
`calculate_swap_price` (`helios/utils/swap_pricing.py`):

1. If `config.VOLUME_PRICE_FROM_RESERVES` is true and both reserves are
   greater than 0, it uses the reserves price.
2. Otherwise it uses the ratio price, quote per base from the swap's input
   and output amounts in either direction. When the base-currency leg is
   below `VOLUME_RATIO_PRICE_MIN_USD` (default 1, stable leg) or
   `VOLUME_RATIO_PRICE_MIN_SOL` (default 0.01, WSOL leg), it falls back to
   the reserves price, if any.
3. When no ratio price can be formed, it falls back to the reserves price, if
   any.

The chosen price sets `price_per_token` and any derived metric that relies on
it. It does not decide which leg is converted to USD: the mint-aware helper
`select_base_currency_leg` picks the USDC, USDT, USD1 or WSOL leg. For pairs
whose quote mint is WSOL, the USD conversion needs SOL/USD from the price
oracle.

## Pricing formula

The reserves price is quote over base, normalised for decimals. Let
`B = pool_coin_after` (base), `Q = pool_pc_after` (quote),
`db = base_decimals` and `dq = quote_decimals`:

price(base→quote) = (Q / 10^dq) / (B / 10^db) = Q × 10^(db − dq) / B

Example (SOL/USDC): B=1e9, Q=30e6, db=9, dq=6 ⇒ price=30 USDC per SOL.

## Configuration

To enable reserve-based pricing, validate it in staging, then set
`VOLUME_PRICE_FROM_RESERVES=true` in the environment.

## Pitfalls

- **Zero or missing reserves.** The collector falls back to the ratio price,
  which it drops for dust-sized swaps (see step 2 above).
- **Decimal extremes.** Mind the scaling when `db` and `dq` differ widely, for
  example 0 against 18.
- **Raydium variants.** Older and newer Raydium formats can differ. The code
  uses defensive `getattr` calls and the offsets covered in the code evidence.

## References

- Specification, implementation plan and code evidence: not distributed.
- Code: `helios/collectors/volume_collector.py`, `helios/utils/swap_pricing.py`,
  `helios/parsers/ray_log.py`, `helios/schemas/volume.py`
