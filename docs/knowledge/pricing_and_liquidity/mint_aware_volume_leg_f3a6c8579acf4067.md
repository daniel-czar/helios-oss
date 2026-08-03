---
id: f3a6c8579acf4067
kind: kb
title: "Mint-Aware Volume Leg Selection & Allowed Quote Filter"
created: 2025-12-05
updated: 2026-05-04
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
    heading: "3. Core Concepts & Model"
---

# Knowledge Base – Mint-Aware Volume Leg Selection & Allowed Quote Filter

## 0. Overview

**Summary (1–3 sentences):**
This KB explains how Helios now selects the canonical USD/SOL leg for swaps in a mint-aware way, and how the live RPC pipeline filters pools using a mint-level `ALLOWED_MONITOR_QUOTE_TOKENS` allow-list instead of hard-coding quote-side orientation. It captures the behaviour for all relevant pool orientations (memecoin/stable, stable/memecoin, SOL/memecoin) and documents which pools are monitored vs excluded.

**Scope:**
- Backfill: per-swap and per-window USD volume in `BackfillOrchestrator`.
- Live pipeline: `VolumeCollector._calculate_usd_value` and `PoolFetchStage` filtering.
- Base-currency mints: USDC, USDT, USD1, WSOL.

**Non-goals:**
- Does not change or document pool discovery behaviour (basic/enhanced).
- Does not cover TVL/liquidity computations beyond their usage of the same mint semantics.

---

## 1. Definitions & Terminology

- **Base-currency mint** — A mint we can safely convert directly to USD: one of `USDC`, `USDT`, `USD1`, or `WSOL`.
- **Memecoin** — Any non-base-currency token; treated as the speculative asset in a pool.
- **Canonical base-currency leg** — The side of a swap (base or quote) that carries the base-currency mint and whose raw amount is used to compute `volume_usd`.
- **Mint-aware filtering** — Filtering pools by inspecting both `token1_address` and `token2_address` for membership in `ALLOWED_MONITOR_QUOTE_TOKENS`, instead of assuming the base currency always sits on the quote side.
- **Dual-base pool** — A pool where both mints are base-currency mints (e.g., USDC/WSOL, USDC/USDT); currently treated as out-of-scope for monitoring.

---

## 2. Background & Context

- Historically, the live RPC volume path assumed that `quote_mint` was always the base-currency mint (USDC/USDT/WSOL), and used `input_token == "quote"` to infer which leg to convert to USD.
- For Raydium V4, we also had a direction inversion bug which made `SwapDirection` and `input_token` semantics misleading; this produced extreme USD volumes for some WSOL-quoted pools.
- Backfill parity work introduced `_detect_canonical_leg(base_mint, quote_mint)` in the backfill orchestrator to decouple mint detection from token ordering, but the live path still had quote-side assumptions.
- We also discovered that the `MONITOR_ONLY_ALLOWED_QUOTES` filter only inspected `token2_address` (quote), silently dropping valid pools where the base currency was on `token1_address` (e.g., USD1/PATRIOT CPMM).
- The current implementation fixes this by:
  - Introducing a shared `select_base_currency_leg` helper, and
  - Upgrading the pool filter to a mint-aware XOR predicate.

---

## 3. Core Concepts & Model

- **Base-currency set:**
  - `_STABLE_MINTS = {USDC, USDT, USD1}`
  - `_BASE_CURRENCY_MINTS = _STABLE_MINTS ∪ {WSOL}`

- **Mint-only leg detection:**
  - Given `(base_mint, quote_mint)`, we detect the canonical leg as:
    - Neither mint in `_BASE_CURRENCY_MINTS` → no leg (memecoin×memecoin).
    - Both mints in `_BASE_CURRENCY_MINTS` → ambiguous dual-base → no leg.
    - Exactly one mint in `_BASE_CURRENCY_MINTS` → leg is that mint, side is `"base"` or `"quote"` accordingly.

- **Direction semantics (user-perspective):**
  - `BASE_TO_QUOTE` → user sells base, receives quote.
  - `QUOTE_TO_BASE` → user sells quote, receives base.

- **Amount selection for the leg:**
  - When the base-currency leg is on the quote side:
    - `BASE_TO_QUOTE` → `amount_raw = output_amount_raw` (user receives the quote leg).
    - `QUOTE_TO_BASE` → `amount_raw = input_amount_raw` (user pays the quote leg).
  - When the base-currency leg is on the base side:
    - `BASE_TO_QUOTE` → `amount_raw = input_amount_raw` (user pays the base leg).
    - `QUOTE_TO_BASE` → `amount_raw = output_amount_raw` (user receives the base leg).

- **Filter predicate (XOR):**
  - `in1 = token1_address in ALLOWED_MONITOR_QUOTE_TOKENS`
  - `in2 = token2_address in ALLOWED_MONITOR_QUOTE_TOKENS`
  - Pool is eligible iff `in1 ^ in2` (exactly one side is a base-currency mint).

---

## 4. How It Works (Mechanics)

### 4.1 Shared helper: `select_base_currency_leg`

- **Location:** `helios/utils/pricing_leg.py`
- **Signature:**

  ```python
  def select_base_currency_leg(
      base_mint: str,
      quote_mint: str,
      direction: SwapDirection,
      input_amount_raw: int,
      output_amount_raw: int,
  ) -> Optional[BaseCurrencyLeg]
  ```

- **Behaviour:**
  1. Calls `_detect_base_currency_side(base_mint, quote_mint)` to find `(mint, side)` where `side ∈ {"base","quote"}` and `mint ∈ {USDC, USDT, USD1, WSOL}`.
  2. If no leg or ambiguous dual-base pool → returns `None`.
  3. Applies direction-aware mapping described in §3 to choose `amount_raw`.
  4. Sets `decimals = 6` for stables, `9` for WSOL.
  5. Returns `BaseCurrencyLeg(mint, side, amount_raw, decimals)`.

### 4.2 Backfill path

- **Per-swap USD volume:**
  - In `BackfillOrchestrator._process_row(...)` (`helios/backfill/orchestrator.py`), we now compute `s.volume_usd` as:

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
            sol_price = self._sol_prices.get_price(s.timestamp)
            if sol_price is not None:
                amount_ui = Decimal(leg.amount_raw) / Decimal(10 ** leg.decimals)
                volume_usd = amount_ui * sol_price
    ```

- **Window aggregation:**
  - `VolumeCalculator.process_swap` updates each `VolumeWindow`:

    ```python
    if swap.direction == SwapDirection.BASE_TO_QUOTE:
        window.volume_base_raw += swap.input_amount_raw
        window.sell_volume_usd += swap.volume_usd or Decimal(0)
    else:
        window.volume_quote_raw += swap.input_amount_raw
        window.buy_volume_usd += swap.volume_usd or Decimal(0)

    window.volume_usd += swap.volume_usd or Decimal(0)
    ```

  - So `window.volume_usd` is the sum of per-swap USD volumes in that 15s window.

- **Window-level USD for `pool_timeseries`:**
  - `_compute_volume_usd(window, ts)` now simply returns `window.volume_usd` as a `Decimal`, ensuring the timeseries uses the same leg semantics as the per-swap aggregation.

### 4.3 Live path: `VolumeCollector._calculate_usd_value`

- **Location:** `helios/collectors/volume_collector.py`
- **Flow:**
  1. Optionally computes `price_from_reserves` (reserve-based) and `ratio_price` (output/input UI) for `price_per_token`.
  2. Selects `chosen_price = price_from_reserves or ratio_price` purely for `price_per_token`.
  3. Calls `select_base_currency_leg(...)` to obtain the leg.
  4. Computes USD volume:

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
             usd = await self.price_oracle.lamports_to_usd(leg.amount_raw)
     ```

  5. Stores:

     ```python
     swap.price_per_token = chosen_price
     swap.volume_usd = usd if usd is not None else Decimal(0)
     ```

### 4.4 Live pool filter: `PoolFetchStage`

- **Location:** `helios/orchestrator/pipeline/stages/pool_fetch_stage.py`
- **Key logic:**

  ```python
  if self._filter_enabled and self._allowed_quotes:
      allowed = self._allowed_quotes

      def _is_eligible(p: PoolRecord) -> bool:
          """Return True when exactly one side is an allowed base-currency mint.

          Empty or missing token addresses are treated as non-allowed, so the
          predicate naturally excludes pools where we do not know one side.
          """
          t1 = p.token1_address or ""
          t2 = p.token2_address or ""
          in1 = t1 in allowed
          in2 = t2 in allowed
          # XOR: include only memecoin↔base-currency pools, exclude base↔base
          # and memecoin↔memecoin pairs.
          return in1 ^ in2

      pools_allowed = [p for p in pools if _is_eligible(p)]
  ```

- With `ALLOWED_MONITOR_QUOTE_TOKENS_DEFAULT = [USDC, WSOL, USD1]`, this makes the live monitor set consistent with the intended production quote universe while preserving the backfill helper’s broader mint-level semantics.

---

## 5. Examples & Use Cases

### 5.1 Filter semantics: who is monitored?

Assume `ALLOWED_MONITOR_QUOTE_TOKENS = {USDC, WSOL, USD1}`.

| Pool tokens (token1/token2) | Example mint pair                | `in1` | `in2` | XOR (`in1 ^ in2`) | Monitored? | Notes                                     |
|-----------------------------|----------------------------------|:-----:|:-----:|:-----------------:|:----------:|-------------------------------------------|
| MEME / USDC                 | `PATRIOT / USDC`                 |  F    |  T    |        T          |     ✅      | Classic memecoin-quoted-by-stable.        |
| USDC / MEME                 | `USD1 / PATRIOT` (CPMM variant) |  T    |  F    |        T          |     ✅      | Stable as base, memecoin as quote.        |
| MEME / WSOL                 | `PRIX / WSOL`                    |  F    |  T    |        T          |     ✅      | WSOL on quote side.                       |
| WSOL / MEME                 | `WSOL / VINE`                    |  T    |  F    |        T          |     ✅      | WSOL on base side.                        |
| MEME / MEME                 | `FREDWICK7 / Omanyte`            |  F    |  F    |        F          |     ❌      | Memecoin×memecoin; out-of-scope forever.  |
| USDC / WSOL                 | `USDC / WSOL`                    |  T    |  T    |        F          |     ❌      | Dual-base pool; currently excluded.       |
| USDC / USDT                 | `USDC / USDT`                    |  T    |  T    |        F          |     ❌      | Dual-stable; currently excluded.          |
| Unknown / USDC              | `RANDOM / USDC`                  |  F    |  T    |        T          |     ✅      | Treated as memecoin×stable.              |
| Unknown / Unknown           | `RANDOM / RANDOM2`               |  F    |  F    |        F          |     ❌      | No base-currency leg.                     |


### 5.2 Volume leg semantics: who contributes to `volume_usd`?

Given a pool that passes the filter (exactly one base-currency leg), the canonical leg and amount selection behaves as follows:

| Pool orientation        | Direction            | Economic story                              | Leg side | Leg mint | `amount_raw`                       | Used for `volume_usd`? |
|-------------------------|----------------------|---------------------------------------------|----------|----------|------------------------------------|-------------------------|
| MEME / USDC             | BASE_TO_QUOTE        | User sells MEME for USDC                    | quote    | USDC     | `output_amount_raw` (USDC)         | ✅                       |
| MEME / USDC             | QUOTE_TO_BASE        | User buys MEME with USDC                    | quote    | USDC     | `input_amount_raw` (USDC)          | ✅                       |
| USDC / MEME             | BASE_TO_QUOTE        | User sells USDC for MEME                    | base     | USDC     | `input_amount_raw` (USDC)          | ✅                       |
| USDC / MEME             | QUOTE_TO_BASE        | User buys USDC with MEME                    | base     | USDC     | `output_amount_raw` (USDC)         | ✅                       |
| MEME / WSOL             | BASE_TO_QUOTE        | User sells MEME for WSOL                    | quote    | WSOL     | `output_amount_raw` (lamports)     | ✅ (via lamports→USD)   |
| MEME / WSOL             | QUOTE_TO_BASE        | User buys MEME with WSOL                    | quote    | WSOL     | `input_amount_raw` (lamports)      | ✅                       |
| WSOL / MEME             | BASE_TO_QUOTE        | User sells WSOL for MEME                    | base     | WSOL     | `input_amount_raw` (lamports)      | ✅                       |
| WSOL / MEME             | QUOTE_TO_BASE        | User buys WSOL with MEME                    | base     | WSOL     | `output_amount_raw` (lamports)     | ✅                       |
| MEME / MEME             | any                  | Memecoin ↔ memecoin                         | —        | —        | —                                  | ❌ (no leg)             |
| USDC / WSOL             | any                  | Base×base (stable↔SOL)                      | —        | —        | —                                  | ❌ (ambiguous dual-base)|


---

## 6. Pitfalls & Gotchas

- **Dual-base pools are excluded by design:**
  - The XOR filter and leg helper both return “no leg” for USDC/WSOL and USDC/USDT pools. These are currently out-of-scope for monitoring; if we ever want to support them, we’ll need a separate policy and likely a different helper contract.

- **Memecoin×memecoin pools remain out-of-scope:**
  - Even though the helper could, in theory, compute volumes using cross-rates, our high-level policy is to **never** monitor or act on memecoin×memecoin pools. Backfill CSVs and discovery logic should avoid them as well.

- **Direction semantics must be user-perspective:**
  - The helper assumes `SwapDirection.BASE_TO_QUOTE` and `QUOTE_TO_BASE` have the user-centric meaning fixed in the Raydium V4 parser. If another decoder accidentally passes pool-perspective semantics, the amount mapping will be inverted again.

- **USD1 must remain in the allow-list:**
  - The default `ALLOWED_MONITOR_QUOTE_TOKENS_DEFAULT` includes USD1. If environment configuration removes USD1, USD1-based pools (like USD1/PATRIOT) will be filtered out, even though the helper itself still knows how to price them.

---

## 7. FAQ

- **Q: Why do we exclude dual-base pools (e.g., USDC/WSOL)?**
  **A:** Because they are ambiguous for our current strategy: both sides are base-currency mints, so there is no obvious “memecoin leg” or single leg to use for volume/TVL in our memecoin-centric trading model. The helper and filter treat them as ambiguous and return `None`/exclude; if we ever want to trade these, we should design a separate policy and tests.

- **Q: Does this change how TVL/liquidity is computed?**
  **A:** Only indirectly. TVL logic in the backfill and pipeline already uses similar “which mint is the pricing leg?” semantics. The leg helper is currently used only for volume; TVL remains based on both reserves, converted into leg units, then USD.

- **Q: What happens if both tokens are base-currency mints but we still want to monitor the pool?**
  **A:** Right now the filter will drop that pool, and the helper will return `None`. To support this, we’d need a new predicate (e.g., explicitly allow dual-base pools via a separate config) and an updated helper contract that can pick a preferred leg or treat both symmetrically.

- **Q: Is backfill behaviour now identical to live for USD volume?**
  **A:** Yes, for any pool that passes the filter and uses the same decoded swap data, both backfill and live paths use `select_base_currency_leg` to identify the USD/SOL leg and compute per-swap USD volume. Backfill then aggregates per window, while live aggregates in-memory via `VolumeCalculator`.

- **Q: Do we ever use `input_token`/`output_token` to decide USD volume now?**
  **A:** No. `input_token`/`output_token` are still useful for diagnostics and some pricing heuristics, but USD volume is based solely on mint membership + `SwapDirection` + raw amounts. This removes the dependency on decoder-specific token labelling.

---

## 8. References

- Trackers/specs:
  - Private issue record (not distributed) — allowed quote-filter orientation.
  - Private issue record (not distributed) — WSOL-quoted volume-leg
    misclassification.

- Code:
  - `helios/utils/pricing_leg.py`
  - `helios/backfill/orchestrator.py`
  - `helios/collectors/volume_collector.py`
  - `helios/orchestrator/pipeline/stages/pool_fetch_stage.py`

- Related KBs:
  - `2d548152c3f74999_kb_RPC Ingestion & Filters.md`
  - `f361d96a95a74b96_kb_reserve_based_pricing.md`
  - `575757058c6743ae_kb_unified_price_resolver_and_liquidity.md`
