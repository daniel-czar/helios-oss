---
id: 3f8e2a7b94c64d12
kind: kb
title: "Historical Backfill Service — Implementation Status & Operations Guide"
created: 2025-11-27
updated: 2026-11-28
domain: technical
subsystem: research_backfill_and_validation
doc_role: concept
canon_status: current
doc_status: final
summary: "Multi-AMM historical backfill service: supports Raydium V4/CPMM/CLMM, Meteora DAMM v2, Pumpswap; configurable rate limiting; SOL/USD prices from the sol_usd_historical table."
tags: [backfill, ml, training, multi-amm, rate-limiting]
projects: [project_helios]
code_paths:
  - helios/backfill/
---

# Historical backfill service

The historical backfill service decodes past swaps for operator-selected
pools and writes them to the database as 15-second snapshots, volume windows
and parsed swaps. It supports all 5 DEX types (Raydium V4, Raydium CPMM,
Raydium CLMM, Meteora DAMM v2 and Pumpswap) and has configurable RPC rate
limiting to stay within Helius tier limits. SOL/USD prices come from the
`sol_usd_historical` table through `HistoricalSOLUSDProvider`. The service is implemented
and validated; see [Validation](#validation).

## Before a production run

- Curate an operator-reviewed pool CSV.
- Confirm the destination database and the provenance label.
- Select an RPC capacity profile (rate limits) that suits the configured RPC
  provider and the requested run; see [Rate limiting](#rate-limiting).

> [!WARNING]
> Unlike the live pipeline, backfill does not check for open positions. Run it
> only against an isolated research/test destination, or after independently
> proving that downstream prediction and trading consumers are disabled. It is
> not safe to infer isolation from the backfill code path itself.

## How decoding works

Two decoder patterns are in use:

| Pattern | Used by | Method |
| :-- | :-- | :-- |
| **Ray-log parsing** | Raydium V4 | Extracts swap amounts + reserves from `ray_log` instruction data |
| **Vault-delta parsing** | CPMM, CLMM, Meteora, Pumpswap | Computes swap amounts from pre/post token balance deltas |

Vault-delta decoders infer the swap direction from the sign of the base vault
delta:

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

Price derivation has two tiers:

1. **Primary (Raydium V4 only):** the reserves-based price from
   `pool_coin_after` / `pool_pc_after` in ray_log.
2. **Fallback (all vault-delta decoders):** the swap-amount ratio,
   `price = |quote_delta| / |base_delta|`, adjusted for decimals.

## Files

| File | Description |
| :-- | :-- |
| `helios/backfill/decoders/vault_delta_base.py` | Base class with shared vault-delta parsing logic |
| `helios/backfill/decoders/pumpswap.py` | Pumpswap decoder (program: `pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA`) |
| `helios/backfill/decoders/raydium_cpmm.py` | CPMM decoder (program: `CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C`) |
| `helios/backfill/decoders/raydium_clmm.py` | CLMM decoder (program: `CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK`) |
| `helios/backfill/decoders/meteora_damm_v2.py` | Meteora decoder (program: `cpamdpZCGKUy5JxQXB4dcpGPiikHawvSWAd6mEn1sGG`) |
| `helios/backfill/decoders/raydium_v4.py` | Raydium V4 decoder (ray_log pattern, pre-existing) |
| `helios/backfill/decoders/interfaces.py` | SwapDecoder protocol |
| `helios/backfill/registry.py` | Decoder registry with `make_decoder()` factory |
| `helios/backfill/orchestrator.py` | Main orchestrator with rate limiting, pool context resolution |
| `helios/backfill/main.py` | CLI entrypoint with dry-run support |
| `helios/backfill/historical_sol_usd_provider.py` | SOL/USD price lookup backed by the `sol_usd_historical` table |
| `helios/backfill/sol_usd_cache.py` | CoinGecko SOL/USD price cache (no module in `helios/` imports it) |
| `helios/backfill/__init__.py` | Package marker |
| `helios/backfill/decoders/__init__.py` | Package marker |

The public regression fixtures keep only the protocol state needed to test
decoder behaviour. Raw capture names, token identities and the private
selection corpus are withheld from this reference release.

## Rate limiting

`BackfillOrchestrator` reads two environment variables:
`BACKFILL_MAX_CONCURRENT_RPC` (default 25) and `BACKFILL_RPC_DELAY_MS`
(default 25). The attributes of the same names in `helios/config.py` are
fixed constants that the backfill does not read.

The 25/25 defaults produced 429s on the Developer tier in
a dry run (see [Validation](#validation)). The recommended per-tier settings:

| Tier | Cost | Helius rate limit | `BACKFILL_MAX_CONCURRENT_RPC` | `BACKFILL_RPC_DELAY_MS` | Effective rate | Full backfill |
| :-- | :-- | :-- | :-- | :-- | :-- | :-- |
| Free | $0 | 10 req/sec | | | | |
| Developer | $49 | 50 req/sec | 1 | 100 | ~10 req/sec | ~2 hours |
| Business | $499 | 200 req/sec | 10 | 20 | ~40 req/sec | ~30 minutes |
| Professional | $999 | 500 req/sec | 25 | 10 | ~100-150 req/sec | ~10-15 minutes |

The full-backfill times assume 250 pools × 300 transactions on average, which
is 75,000 `getTransaction` calls.

## Usage

The pool CSV:

```csv
pool_address,dex_type,t_inception_utc
<pool-address-alpha>,pumpswap,2025-01-01T00:00:00Z
<pool-address-beta>,raydium_cpmm,2025-01-02T00:00:00Z
```

The orchestrator reads only `pool_address`, `dex_type` and the inception time.
It takes the inception time from the first non-empty column among
`t_inception_utc`, `inception_time`, `inception_time_utc`, `inception`,
`approx_inception`, `created_time`, `created_time_utc`, `creation_time` and
`creation_time_utc`. Other columns are ignored.

Valid `dex_type` values: `raydium_v4`, `raydium_cpmm`, `raydium_clmm`,
`meteora`, `pumpswap`.

Dry run, which validates without writing to the database:

```bash
# Developer tier safe settings
BACKFILL_MAX_CONCURRENT_RPC=1 BACKFILL_RPC_DELAY_MS=100 \
python -m helios.backfill.main \
  --csv validation_pools.csv \
  --dry-run \
  --api-key "$HELIUS_API_KEY" \
  --rpc-url "$HELIUS_RPC_URL"
```

Production backfill, which writes to the database:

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

| Argument | Default | Description |
| :-- | :-- | :-- |
| `--csv` | (required) | Path to operator-selected pool CSV |
| `--dry-run` | false | Validate without persisting |
| `--run-id` | none | Provenance tag on the run's `WriteContext`. Only `pipeline_write_meta` stores it, and the CLI builds its `PipelineDataAccess` without write-meta, so the tag is not stored. |
| `--minutes` | 45 | Window duration to backfill per pool |
| `--concurrency` | 25 | Pool-level parallelism |
| `--incremental-window-flush` / `--no-incremental-window-flush` | on | Persist closed 15-second windows and timeseries rows during the run (recommended for `--minutes` above 1440) |
| `--window-flush-batch-size` | 500 | Rows per incremental flush |
| `--api-key` | empty | Helius API key (optional if the RPC URL carries it) |
| `--rpc-url` | `https://mainnet.helius-rpc.com` | Helius RPC endpoint |

## Data flow and persistence

| Table | Data |
| :-- | :-- |
| `pool_timeseries` | 15-second snapshots with price, volume, trader counts |
| `volume_windows_15s` | Aggregated 15-second volume windows |
| `swap_transactions` | Individual parsed swaps (if `store_swap_transactions` available) |

Every write passes provenance in a `WriteContext`; `pool_timeseries` keeps
the source as `collection_method`:

```python
WriteContext(
    source=DataSource.BACKFILL,
    backfill_run_id="backfill_2025_11_27",
    price_provenance="BITQUERY_DEX",
    lp_parsing_status="SWAP_ONLY"
)
```

`price_provenance` is `"BITQUERY_DEX"` when the orchestrator has a
`HistoricalSOLUSDProvider` and `"NONE"` otherwise. The provider reads
minute-level SOL/USD prices from the `sol_usd_historical` table. Before
processing, the orchestrator prefetches the price range for the pool window.
Without a provider, or without a price for a swap, the SOL-leg USD fields are
`None`.

## USD volume and liquidity

USD conversion needs a canonical base-currency leg (USDC, USDT, USD1 or WSOL)
on either the base or the quote side, and, for SOL-leg pools, a loaded SOL/USD
cache. For each swap, the backfill orchestrator uses a shared helper that:

1. detects which side, base or quote, carries a base-currency mint;
2. maps `SwapDirection` and the raw amounts (`input_amount_raw`,
   `output_amount_raw`) to that leg's amount;
3. converts the leg to USD: for stables (USDC/USDT/USD1) the leg UI amount is
   already USD; WSOL lamports are converted through the SOL/USD cache.

Window-level `volume_15s_usd` is the sum of the per-swap USD volumes in that
window. `_compute_volume_usd` reads this aggregated window field instead of
recomputing from quote volumes only. Pools without a base-currency leg (e.g.
memecoin×memecoin) or with ambiguous dual-base legs (e.g. USDC/WSOL) have
`volume_usd` left as `None`/0 for backfill purposes.

Liquidity uses the same canonical leg:

- Post-swap reserves (`pool_coin_after`, `pool_pc_after`) are converted to UI
  amounts using token decimals.
- A mint-level helper selects which side is the USD/SOL leg; TVL is
  approximated as `2 × leg_reserve` in leg units.
- For stables, `liquidity_usd = tvl_leg`. For WSOL,
  `liquidity_usd = tvl_leg × SOL_USD_price`.

Pools without a canonical base-currency leg are excluded from the
`liquidity_usd` calculation (left as `NULL`), and an internal counter tracks
missing and unsupported cases for diagnostics.

## Known limitations

- **CLMM mint decoding.** The CLMM decoder reads the mints directly from the
  pool account bytes at offsets 73/105 rather than through a layout struct. If the
  CLMM layout changes, `_resolve_pool_context` in the orchestrator must be
  updated.
- **No position safety check.** See the warning under
  [Before a production run](#before-a-production-run).

## Validation

Run the backfill unit tests:

```bash
# Run unit tests
pytest tests/backfill/ -v
```

The decoder tests live in two files:

| File | Tests |
| :-- | :-- |
| `tests/backfill/test_pumpswap_decoder.py` | 2 tests (direction + amounts) |
| `tests/backfill/test_vault_delta_decoders_cpmm_meteora_clmm.py` | 3 tests (CPMM, CLMM, Meteora) |

Recorded result:

```
5 tests passed ✅
- test_pumpswap_parse_swap_matches_vault_deltas
- test_pumpswap_direction_inferred_from_base_delta_sign  
- test_cpmm_vault_delta_direction_and_amounts
- test_meteora_vault_delta_parsing
- test_clmm_vault_delta_parsing
```

Dry-run validation:

| Configuration | Result |
| :-- | :-- |
| Default (25/25) | ❌ 429s on Developer tier |
| Conservative (1/100) | ✅ No 429s, clean completion |

## Related documents

- ADR-121: Unified Pricing & Liquidity. After the 2026-04 numbering cleanup
  this still points to the active unified pricing/liquidity ADR; the old
  token-age `ADR-121` was renumbered to `ADR-158`.
- Engineering Primer: [`docs/architecture/536ea7cf2baf447f_engineering_primer.md`](../../architecture/536ea7cf2baf447f_engineering_primer.md)
