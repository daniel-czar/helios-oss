---
id: f3a6c8579acf4067
kind: kb
title: "Mint-Aware Volume Leg Selection & Allowed Quote Filter"
created: 2025-12-05
updated: 2026-12-01
domain: technical
subsystem: pricing_and_liquidity
doc_role: reference
canon_status: current
summary: "Volume-leg selection rules and quote-filter logic that account for mint identity (WSOL/USDC/USD1) and token ordering."
tags: [volume, leg, quote, filter, wsol, usdc, mint]
projects: [project_helios]
code_paths:
  - helios/calculators/
  - helios/pricing/
anchors:
  - id: f3a6c8579acf4067_model
    key: model
    heading: "Model"
---

# Mint-aware volume leg selection and allowed-quote filter

Helios selects the canonical USD/SOL leg of a swap by mint identity rather
than by token order. The live RPC pipeline likewise filters pools with a
mint-level allow-list, `ALLOWED_MONITOR_QUOTE_TOKENS`, instead of
hard-coding which side holds the quote. This page covers the behaviour for
every relevant pool orientation (memecoin/stable, stable/memecoin,
SOL/memecoin) and which pools are monitored or excluded.

It applies to:

- backfill: per-swap and per-window USD volume in `BackfillOrchestrator`;
- the live pipeline: `VolumeCollector._calculate_usd_value` and
  `PoolFetchStage` filtering;
- the base-currency mints USDC, USDT, USD1 and WSOL.

Out of scope: pool discovery behaviour (basic/enhanced), and TVL/liquidity
computations beyond their use of the same mint semantics. TVL logic in the
backfill and pipeline already uses similar "which mint is the pricing leg?"
semantics, but the leg helper is used only for volume: TVL remains based on
both reserves, converted into leg units, then USD.

## Why mint-aware

The live RPC volume path used to assume that `quote_mint` was always the
base-currency mint (USDC/USDT/WSOL) and used `input_token == "quote"` to
infer which leg to convert to USD. For Raydium V4, a direction inversion bug
also made `SwapDirection` and `input_token` semantics misleading, which
produced extreme USD volumes for some WSOL-quoted pools. Backfill parity work
introduced `_detect_canonical_leg(base_mint, quote_mint)` in the backfill
orchestrator to decouple mint detection from token ordering, but the live
path kept its quote-side assumptions.

The `MONITOR_ONLY_ALLOWED_QUOTES` filter, for its part, inspected only
`token2_address` (quote). It silently dropped valid pools whose base currency
sat on `token1_address`, such as USD1/PATRIOT CPMM.

The current implementation replaces the quote-side assumptions with a shared
`select_base_currency_leg` helper and upgrades the
`MONITOR_ONLY_ALLOWED_QUOTES` filter to a mint-aware XOR predicate that
inspects both `token1_address` and `token2_address` for membership in
`ALLOWED_MONITOR_QUOTE_TOKENS`.

## Model

A *base-currency mint* is one Helios can safely convert directly to USD:
`USDC`, `USDT`, `USD1` or `WSOL`. Any other token is a *memecoin*, treated as
the speculative asset in a pool. The *canonical base-currency leg* is the
side of a swap (base or quote) that carries the base-currency mint; its raw
amount is used to compute `volume_usd`.

- `_STABLE_MINTS = {USDC, USDT, USD1}`
- `_BASE_CURRENCY_MINTS = _STABLE_MINTS ∪ {WSOL}`

**Leg detection** is mint-only. Given `(base_mint, quote_mint)`:

- neither mint in `_BASE_CURRENCY_MINTS` → no leg (memecoin×memecoin);
- one stable mint and WSOL → the stable mint is the leg;
- two stable mints → ambiguous *dual-base* pool → no leg;
- exactly one mint in `_BASE_CURRENCY_MINTS` → the leg is that mint, with
  side `"base"` or `"quote"` accordingly.

**Direction** is user-perspective: `BASE_TO_QUOTE` means the user sells base
and receives quote; `QUOTE_TO_BASE` means the user sells quote and receives
base.

**Amount selection** for the leg:

| Leg side | `BASE_TO_QUOTE` | `QUOTE_TO_BASE` |
| :-- | :-- | :-- |
| quote | `amount_raw = output_amount_raw` (user receives the quote leg) | `amount_raw = input_amount_raw` (user pays the quote leg) |
| base | `amount_raw = input_amount_raw` (user pays the base leg) | `amount_raw = output_amount_raw` (user receives the base leg) |

The selected `input_amount_raw` or `output_amount_raw` is a raw stable
amount (for example USDC) for a stable leg, and lamports for a WSOL leg,
which is converted through lamports→USD.

**Filter predicate (XOR):**

- `in1 = token1_address in ALLOWED_MONITOR_QUOTE_TOKENS`
- `in2 = token2_address in ALLOWED_MONITOR_QUOTE_TOKENS`
- A pool flagged `is_reference_pool` always passes. Any other pool is
  eligible iff `in1 ^ in2`: exactly one side is a base-currency mint.

## Shared helper

`select_base_currency_leg` lives in `helios/utils/pricing_leg.py`:

```python
def select_base_currency_leg(
    base_mint: str,
    quote_mint: str,
    direction: SwapDirection,
    input_amount_raw: int,
    output_amount_raw: int,
) -> Optional[BaseCurrencyLeg]
```

It:

1. calls `_detect_base_currency_side(base_mint, quote_mint)` to find
   `(mint, side)`, where `side ∈ {"base","quote"}` and
   `mint ∈ {USDC, USDT, USD1, WSOL}`;
2. returns `None` if there is no leg or both sides are stable mints (for a
   stable/WSOL pool it takes the stable leg);
3. applies the direction-aware amount selection above to choose
   `amount_raw`;
4. sets `decimals = 6` for stables, `9` for WSOL;
5. returns `BaseCurrencyLeg(mint, side, amount_raw, decimals)`.

## Backfill path

**Per-swap USD volume.** `BackfillOrchestrator._process_row(...)`
(`helios/backfill/orchestrator.py`) computes `s.volume_usd` as:

```python
leg = select_base_currency_leg(
    base_mint=s.base_mint,
    quote_mint=s.quote_mint,
    direction=s.direction,
    input_amount_raw=s.input_amount_raw,
    output_amount_raw=s.output_amount_raw,
)

if leg is not None:
    if leg.mint in (USDC_MINT_ADDRESS, USDT_MINT_ADDRESS, USD1_MINT_ADDRESS):
        amount_ui = Decimal(leg.amount_raw) / Decimal(10 ** leg.decimals)
        volume_usd = amount_ui
    elif leg.mint == WSOL_MINT_ADDRESS:
        sol_price = await self._sol_usd_provider.get(s.timestamp)
        if sol_price is not None:
            amount_ui = Decimal(leg.amount_raw) / Decimal(10 ** leg.decimals)
            volume_usd = amount_ui * sol_price
```

**Window aggregation.** `VolumeCalculator.process_swap` updates each
`VolumeWindow`:

```python
if swap.direction == SwapDirection.BASE_TO_QUOTE:
    window.volume_base_raw += swap.input_amount_raw
    window.sell_volume_usd += swap.volume_usd or Decimal(0)
else:
    window.volume_quote_raw += swap.input_amount_raw
    window.buy_volume_usd += swap.volume_usd or Decimal(0)

window.volume_usd += swap.volume_usd or Decimal(0)
```

So `window.volume_usd` is the sum of per-swap USD volumes in that 15s window.

**Window-level USD for `pool_timeseries`.** `_compute_volume_usd(window, ts)`
returns `window.volume_usd` as a `Decimal`, so the timeseries uses the same
leg semantics as the per-swap aggregation.

## Live path

`VolumeCollector._calculate_usd_value` (`helios/collectors/volume_collector.py`):

1. Calls `select_base_currency_leg(...)` to obtain the leg.
2. Computes USD volume:

   ```python
   leg = select_base_currency_leg(
       base_mint=swap.base_mint,
       quote_mint=swap.quote_mint,
       direction=swap.direction,
       input_amount_raw=swap.input_amount_raw,
       output_amount_raw=swap.output_amount_raw,
   )

   if leg is not None:
       if leg.mint in (USDC_MINT_ADDRESS, USDT_MINT_ADDRESS, USD1_MINT_ADDRESS):
           amount_ui = Decimal(leg.amount_raw) / Decimal(10 ** leg.decimals)
           usd = amount_ui
       elif leg.mint == WSOL_MINT_ADDRESS:
           sol_usd = await self.price_oracle.get_best_effort_sol_usd()
           if sol_usd is not None:
               amount_sol = Decimal(leg.amount_raw) / Decimal(10 ** leg.decimals)
               usd = amount_sol * sol_usd
   ```

   A WSOL leg is priced only with a live SOL/USD quote from the oracle. When
   the oracle has none, `usd` stays `None`.

3. Takes `price_per_token` from `calculate_swap_price(...)`
   (`helios/utils/swap_pricing.py`).
4. Stores:

   ```python
   swap.price_per_token = pricing.price
   if usd is None:
       self._mark_swap_unpriced(swap, "base_currency_leg_unpriced")
   else:
       swap.volume_usd = usd
   ```

   A swap with no leg, a WSOL leg without a live SOL/USD price, or pricing
   that raises an exception is marked unpriced: it gets `volume_usd = None`
   and `is_valid = False`. `VolumeCollector._process_batch` drops it before
   `VolumeCalculator.process_swap`, which also skips any swap without
   `volume_usd`. An unpriced swap therefore does not advance the pool's 15 s
   volume window. `PersistenceStage` writes zero 15 s volume to
   `pool_timeseries` when the calculator's window is not the cycle's window,
   so during a SOL/USD outage the snapshots of a WSOL-quoted pool carry zero
   15 s volume.

For any pool that passes the filter and uses the same decoded swap data,
backfill and live choose the same leg and amount through
`select_base_currency_leg`. Only the source of the SOL/USD price for a WSOL
leg differs: backfill reads `sol_usd_historical`, live uses the oracle, and
both leave `volume_usd` as `None` when they have no price. Backfill then
aggregates per window, while live aggregates in memory via
`VolumeCalculator`. The leg and amount depend only
on mint membership, `SwapDirection` and raw amounts, never on `input_token` /
`output_token`; this removes the dependency on decoder-specific token
labelling. Those two fields remain useful for diagnostics and some pricing
heuristics.

## Live pool filter

`PoolFetchStage` (`helios/orchestrator/pipeline/stages/pool_fetch_stage.py`):

```python
if self._filter_enabled and self._allowed_quotes:
    allowed = self._allowed_quotes

    def _is_eligible(p: PoolRecord) -> bool:
        """Return True when exactly one side is an allowed base-currency mint.

        Empty or missing token addresses are treated as non-allowed, so the
        predicate naturally excludes pools where we do not know one side.
        """
        if p.is_reference_pool:
            return True  # oracle/reference pools bypass the XOR rule

        t1 = p.token1_address or ""
        t2 = p.token2_address or ""
        in1 = t1 in allowed
        in2 = t2 in allowed
        # XOR: include only memecoin↔base-currency pools, exclude base↔base
        # and memecoin↔memecoin pairs.
        return in1 ^ in2

    pools_allowed = [p for p in pools if _is_eligible(p)]
```

With `ALLOWED_MONITOR_QUOTE_TOKENS_DEFAULT = [USDC, WSOL, USD1]`, the live
monitor set matches the intended production quote universe, while the
backfill helper keeps its broader mint-level semantics.

## Which pools are monitored

With `ALLOWED_MONITOR_QUOTE_TOKENS = {USDC, WSOL, USD1}`:

| Pool tokens (token1/token2) | Example mint pair | `in1` | `in2` | XOR (`in1 ^ in2`) | Monitored | Notes |
| :-- | :-- | :-: | :-: | :-: | :-: | :-- |
| MEME / USDC | `PATRIOT / USDC` | F | T | T | yes | Classic memecoin-quoted-by-stable. |
| USDC / MEME | `USD1 / PATRIOT` (CPMM variant) | T | F | T | yes | Stable as base, memecoin as quote. |
| MEME / WSOL | `PRIX / WSOL` | F | T | T | yes | WSOL on quote side. |
| WSOL / MEME | `WSOL / VINE` | T | F | T | yes | WSOL on base side. |
| MEME / MEME | `FREDWICK7 / Omanyte` | F | F | F | no | Memecoin×memecoin; out of scope forever. |
| USDC / WSOL | `USDC / WSOL` | T | T | F | no | Dual-base pool; excluded unless flagged `is_reference_pool` (SOL/USD oracle committee). |
| USDC / USDT | `USDC / USDT` | T | F | T | yes | Dual-stable. USDT is not in the allow-list, so the filter passes the pool; the leg helper finds no leg. |
| Unknown / USDC | `RANDOM / USDC` | F | T | T | yes | Treated as memecoin×stable. |
| Unknown / Unknown | `RANDOM / RANDOM2` | F | F | F | no | No base-currency leg. |

## Pitfalls

- **Stable-stable pools get no leg by design.** The leg helper returns "no
  leg" for pools such as USDC/USDT, and takes the stable leg of a stable/WSOL
  pool such as USDC/WSOL; the backfill `liquidity_usd` path
  (`BackfillOrchestrator._detect_canonical_leg`) still finds no leg for a
  stable/WSOL pool. The XOR filter excludes USDC/WSOL, whose two sides are
  both on the allow-list; USDC/USDT passes the filter under the default
  allow-list but contributes no leg.
  By policy, dual-base pools are out of scope for monitoring, except the
  oracle committee pools flagged `is_reference_pool`; under the default
  allow-list the XOR filter enforces this only for USDC/WSOL.
  Such pools are ambiguous for the current strategy: both sides are
  base-currency mints, so there is no memecoin leg in the memecoin-centric
  trading model. Supporting them would need a separate policy and tests: a
  new predicate (for example, explicitly allowing dual-base pools through a
  separate config) and a leg rule for stable-stable pairs.
- **Memecoin×memecoin pools stay out of scope.** The helper could in theory
  compute their volumes from cross-rates, but the high-level policy is to
  **never** monitor or act on memecoin×memecoin pools. Backfill CSVs and
  discovery logic should avoid them as well.
- **Direction semantics must be user-perspective.** The helper assumes
  `SwapDirection.BASE_TO_QUOTE` and `QUOTE_TO_BASE` have the user-centric
  meaning fixed in the Raydium V4 parser. If another decoder accidentally
  passes pool-perspective semantics, the amount mapping is inverted again.
- **USD1 must remain in the allow-list.** The default
  `ALLOWED_MONITOR_QUOTE_TOKENS_DEFAULT` includes USD1. If environment
  configuration removes it, USD1-based pools such as USD1/PATRIOT are
  filtered out, even though the helper still knows how to price them.

## References

- Private issue records (not distributed): allowed quote-filter orientation;
  WSOL-quoted volume-leg misclassification.
- Code:
  - `helios/utils/pricing_leg.py`
  - `helios/utils/swap_pricing.py`
  - `helios/backfill/orchestrator.py`
  - `helios/collectors/volume_collector.py`
  - `helios/orchestrator/pipeline/stages/pool_fetch_stage.py`
- Related KBs:
  - [RPC Ingestion & Filters](../pipeline_and_discovery/rpc_ingestion_and_filters_2d548152c3f74999.md)
  - [Reserve-Based Pricing](reserve_based_pricing_f361d96a95a74b96.md)
  - [Unified Price Resolver and Liquidity](unified_price_resolver_and_liquidity_575757058c6743ae.md)
