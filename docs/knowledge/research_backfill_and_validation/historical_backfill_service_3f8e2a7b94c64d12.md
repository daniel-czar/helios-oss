---
id: 3f8e2a7b94c64d12
kind: kb
title: "Historical Backfill Service — Implementation Status & Operations Guide"
created: 2025-11-27
updated: 2026-05-04
domain: technical
subsystem: research_backfill_and_validation
doc_role: concept
canon_status: current
doc_status: final
summary: "Multi-AMM historical backfill service: supports Raydium V4/CPMM/CLMM, Meteora DAMM v2, Pumpswap; configurable rate limiting; SOL/USD historical price cache."
tags: [backfill, ml, training, multi-amm, rate-limiting]
projects: [project_helios]
code_paths:
  - helios/backfill/
---

# Historical Backfill Service: Implementation Status & Operations Guide

## Executive Summary

The historical backfill service is **fully implemented and validated**. It supports all 5 DEX types (Raydium V4, Raydium CPMM, Raydium CLMM, Meteora DAMM v2, Pumpswap) and includes configurable RPC rate limiting to work within Helius tier limits.

**Operational prerequisites for a production backfill:**
1. Curate an operator-reviewed pool CSV.
2. Select rate limits appropriate for the configured RPC provider.

The SOL/USD historical price cache is implemented and loads automatically from CoinGecko during backfill runs.

---

## 1. Architecture Overview

### 1.1 Decoder Pattern

The backfill service uses two decoder patterns:

| Pattern                 | Used By                       | Method                                                       |
| ----------------------- | ----------------------------- | ------------------------------------------------------------ |
| **Ray-log parsing**     | Raydium V4                    | Extracts swap amounts + reserves from `ray_log` instruction data |
| **Vault-delta parsing** | CPMM, CLMM, Meteora, Pumpswap | Computes swap amounts from pre/post token balance deltas     |

### 1.2 Vault-Delta Direction Inference

For vault-delta decoders, swap direction is inferred from the sign of the base vault delta:
```
base_delta = post_balance - pre_balance (for base vault)

If base_delta > 0:
  → Base flowed INTO pool
  → Trader SOLD base for quote
  → Direction: BASE_TO_QUOTE
  → input_token: "base", output_token: "quote"

If base_delta < 0:
  → Base flowed OUT of pool
  → Trader BOUGHT base with quote
  → Direction: QUOTE_TO_BASE
  → input_token: "quote", output_token: "base"
```

### 1.3 Price Derivation

Two-tier price derivation strategy:

1. **Primary (Raydium V4 only):** Reserves-based price from `pool_coin_after` / `pool_pc_after` in ray_log
2. **Fallback (all vault-delta decoders):** Swap-amount ratio: `price = |quote_delta| / |base_delta|` adjusted for decimals

---

## 2. File Inventory

### 2.1 Core Decoder Files

| File                                           | Description                                                  |
| ---------------------------------------------- | ------------------------------------------------------------ |
| `helios/backfill/decoders/vault_delta_base.py` | Base class with shared vault-delta parsing logic (~165 lines) |
| `helios/backfill/decoders/pumpswap.py`         | Pumpswap decoder (program: `pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA`) |
| `helios/backfill/decoders/raydium_cpmm.py`     | CPMM decoder (program: `CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C`) |
| `helios/backfill/decoders/raydium_clmm.py`     | CLMM decoder (program: `CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK`) |
| `helios/backfill/decoders/meteora_damm_v2.py`  | Meteora decoder (program: `cpamdpZCGKUy5JxQXB4dcpGPiikHawvSWAd6mEn1sGG`) |
| `helios/backfill/decoders/raydium_v4.py`       | Raydium V4 decoder (ray_log pattern, pre-existing)           |
| `helios/backfill/decoders/interfaces.py`       | SwapDecoder protocol                                         |

### 2.2 Infrastructure Files

| File                                   | Description                                                  |
| -------------------------------------- | ------------------------------------------------------------ |
| `helios/backfill/registry.py`          | Decoder registry with `make_decoder()` factory               |
| `helios/backfill/orchestrator.py`      | Main orchestrator with rate limiting, pool context resolution |
| `helios/backfill/main.py`              | CLI entrypoint with dry-run support                          |
| `helios/backfill/sol_usd_cache.py`     | CoinGecko SOL/USD price cache                                |
| `helios/backfill/__init__.py`          | Package marker                                               |
| `helios/backfill/decoders/__init__.py` | Package marker                                               |

### 2.3 Test Files

| File                                                         | Tests                         |
| ------------------------------------------------------------ | ----------------------------- |
| `tests/backfill/test_pumpswap_decoder.py`                    | 2 tests (direction + amounts) |
| `tests/backfill/test_vault_delta_decoders_cpmm_meteora_clmm.py` | 3 tests (CPMM, CLMM, Meteora) |

### 2.4 Fixture Boundary

The public regression fixtures retain only the protocol state required to test
decoder behavior. Raw capture names, token identities, and the private
selection corpus are intentionally withheld from this reference release.

---

## 3. Rate Limiting Configuration

### 3.1 Config Parameters

Added to `helios/config.py`:
```python
# Backfill RPC throttling (Developer tier-safe defaults)
self.BACKFILL_MAX_CONCURRENT_RPC = self._get_int_env_value("BACKFILL_MAX_CONCURRENT_RPC", 25)
self.BACKFILL_RPC_DELAY_MS = self._get_int_env_value("BACKFILL_RPC_DELAY_MS", 25)
```

### 3.2 Helius Tier Limits

| Tier         | Cost | Rate Limit  |
| ------------ | ---- | ----------- |
| Free         | $0   | 10 req/sec  |
| Developer    | $49  | 50 req/sec  |
| Business     | $499 | 200 req/sec |
| Professional | $999 | 500 req/sec |

### 3.3 Recommended Settings by Tier

| Tier                | `BACKFILL_MAX_CONCURRENT_RPC` | `BACKFILL_RPC_DELAY_MS` | Effective Rate   |
| ------------------- | ----------------------------- | ----------------------- | ---------------- |
| Developer ($49)     | 1                             | 100                     | ~10 req/sec      |
| Business ($499)     | 10                            | 20                      | ~40 req/sec      |
| Professional ($999) | 25                            | 10                      | ~100-150 req/sec |

### 3.4 Time Estimates for Full Backfill

Assumptions: 250 pools × 300 transactions average = 75,000 `getTransaction` calls

| Tier                | Settings | Estimated Time |
| ------------------- | -------- | -------------- |
| Developer ($49)     | 1/100    | ~2 hours       |
| Business ($499)     | 10/20    | ~30 minutes    |
| Professional ($999) | 25/10    | ~10-15 minutes |

---

## 4. Usage Guide

### 4.1 CSV Format
```csv
pool_address,creation_time,exit_multiple,dex_type
<pool-address-alpha>,2025-01-01T00:00:00Z,2.5,pumpswap
<pool-address-beta>,2025-01-02T00:00:00Z,3.2,raydium_cpmm
```

Valid `dex_type` values: `raydium_v4`, `raydium_cpmm`, `raydium_clmm`, `meteora`, `pumpswap`

### 4.2 Dry-Run (Validation Only, No DB Writes)
```bash
# Developer tier safe settings
BACKFILL_MAX_CONCURRENT_RPC=1 BACKFILL_RPC_DELAY_MS=100 \
python -m helios.backfill.main \
  --csv validation_pools.csv \
  --dry-run \
  --api-key "$HELIUS_API_KEY" \
  --rpc-url "$HELIUS_RPC_URL"
```

### 4.3 Production Backfill (Writes to DB)
```bash
# Ensure DATABASE_URL points to correct database
export DATABASE_URL="postgresql://..."

# Professional tier settings
BACKFILL_MAX_CONCURRENT_RPC=25 BACKFILL_RPC_DELAY_MS=10 \
python -m helios.backfill.main \
  --csv validation_pools.csv \
  --run-id "backfill_2025_11_27" \
  --minutes 45 \
  --api-key "$HELIUS_API_KEY" \
  --rpc-url "$HELIUS_RPC_URL"
```

### 4.4 CLI Arguments

| Argument        | Default    | Description                          |
| --------------- | ---------- | ------------------------------------ |
| `--csv`         | (required) | Path to operator-selected pool CSV   |
| `--dry-run`     | false      | Validate without persisting          |
| `--run-id`      | auto       | Provenance tag for this run          |
| `--minutes`     | 45         | Window duration to backfill per pool |
| `--concurrency` | 25         | Pool-level parallelism               |
| `--api-key`     | (from env) | Helius API key                       |
| `--rpc-url`     | mainnet    | Helius RPC endpoint                  |

---

## 5. Data Flow & Persistence

### 5.1 Tables Written

| Table                | Data                                                         |
| -------------------- | ------------------------------------------------------------ |
| `pool_timeseries`    | 15-second snapshots with price, volume, trader counts        |
| `volume_windows_15s` | Aggregated 15-second volume windows                          |
| `swap_transactions`  | Individual parsed swaps (if `store_swap_transactions` available) |

### 5.2 Provenance

All writes include provenance via `WriteContext`:
```python
WriteContext(
    source=DataSource.BACKFILL,
    backfill_run_id="backfill_2025_11_27",
    price_provenance="COINGECKO_HOURLY",
    lp_parsing_status="SWAP_ONLY"
)
```

### 5.3 SOL/USD Price Cache

- **Source:** CoinGecko API (hourly granularity)
- **Auto-loading:** Orchestrator scans pool creation times, determines date range, fetches prices before processing
- **Fallback:** If CoinGecko unavailable, USD fields will be `None`
- **Requirement:** `COINGECKO_API_KEY` must be set

---

## 6. Validation Status

### 6.1 Test Results
```
5 tests passed ✅
- test_pumpswap_parse_swap_matches_vault_deltas
- test_pumpswap_direction_inferred_from_base_delta_sign  
- test_cpmm_vault_delta_direction_and_amounts
- test_meteora_vault_delta_parsing
- test_clmm_vault_delta_parsing
```

### 6.2 Dry-Run Validation

| Configuration        | Result                      |
| -------------------- | --------------------------- |
| Default (25/25)      | ❌ 429s on Developer tier    |
| Conservative (1/100) | ✅ No 429s, clean completion |

---

## 7. Known Limitations & Notes

### 7.1 CLMM Mint Decoding

CLMM decoder extracts mints directly from pool account bytes at offsets 73/105 rather than via layout struct. If CLMM layout changes, `_resolve_pool_context` in orchestrator must be updated.

### 7.2 USD Volume Fields

USD conversion now depends on:
- SOL/USD cache being loaded (CoinGecko) for SOL‑leg pools.
- The presence of a canonical base‑currency leg (USDC/USDT/USD1/WSOL) on either the base or quote side.

Details:
- For each swap, the backfill orchestrator uses a shared helper to:
  - Detect which side (base or quote) carries a base‑currency mint (USDC/USDT/USD1/WSOL).  
  - Map `SwapDirection` and raw amounts (`input_amount_raw`, `output_amount_raw`) to the correct leg amount.  
  - Convert that leg to USD:
    - Stables (USDC/USDT/USD1): leg UI amount is already USD.  
    - WSOL: leg lamports converted via SOL/USD cache.  
- Window‑level `volume_15s_usd` is the sum of per‑swap USD volumes in that window; `_compute_volume_usd` now reads the aggregated window field instead of recomputing from quote volumes only.

Pools without a base‑currency leg (e.g., memecoin×memecoin) or with ambiguous dual‑base legs (e.g., USDC/WSOL) will have `volume_usd` left as `None`/0 for backfill purposes.

### 7.3 Liquidity Calculation

Current implementation identifies a canonical base‑currency leg for TVL as well:
- Post‑swap reserves (`pool_coin_after`, `pool_pc_after`) are converted to UI amounts using token decimals.  
- A mint‑level helper selects which side (base or quote) is the USD/SOL leg (USDC/USDT/USD1/WSOL); TVL is approximated as `2 × leg_reserve` in leg units.  
- For stables (USDC/USDT/USD1), `liquidity_usd = tvl_leg`.  
- For WSOL, `liquidity_usd = tvl_leg × SOL_USD_price`.

Pools without a canonical base‑currency leg are excluded from `liquidity_usd` calculation (left as `NULL`), and an internal counter tracks missing/unsupported cases for diagnostics.

### 7.4 No Position Safety Check

Unlike the live pipeline, backfill does not check for open positions. Run it
only against an isolated research/test destination, or after independently
proving that downstream prediction and trading consumers are disabled. It is
not safe to infer isolation from the backfill code path itself.

---

## 8. Operational Prerequisites

- Curate an operator-reviewed pool CSV.
- Confirm the destination database and provenance label.
- Select an RPC capacity profile suitable for the requested run.

---

## 9. Quick Reference Commands
```bash
# Run unit tests
pytest tests/backfill/ -v

# Dry-run single pool (Developer tier)
BACKFILL_MAX_CONCURRENT_RPC=1 BACKFILL_RPC_DELAY_MS=100 \
python -m helios.backfill.main --csv test.csv --dry-run

# Production backfill (Professional tier)
BACKFILL_MAX_CONCURRENT_RPC=25 BACKFILL_RPC_DELAY_MS=10 \
python -m helios.backfill.main --csv validation_pools.csv --run-id "prod_run_001"
```

---

## 10. Related Documents

- ADR-121: Unified Pricing & Liquidity
  - note: after the 2026-04 numbering cleanup, this still points to the active unified pricing/liquidity ADR; the old token-age `ADR-121` was renumbered to `ADR-158`
- Engineering Primer: [`docs/architecture/536ea7cf2baf447f_engineering_primer.md`](../../architecture/536ea7cf2baf447f_engineering_primer.md)
