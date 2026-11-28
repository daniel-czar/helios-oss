---
id: a64feeb8db9f4dd8
kind: kb
title: "Training Backfill Dataset Factsheet — 2218 pools, 72h, Sep–Dec 2025"
created: 2026-01-11
updated: 2026-11-28
domain: technical
subsystem: prediction_and_models
doc_role: reference
canon_status: current
summary: "Factsheet for the January 2026 training backfill dataset: 2218 pools (PumpSwap + Raydium V4/CPMM), 72h windows, Sep–Dec 2025 inception range."
tags: [training, dataset, backfill, factsheet, raydium, pumpswap]
projects: [project_helios]
code_paths:
  - helios/backfill/
links:
  - rel: see_also
    id: c69a5fd2bd214574
    note: "ENABLE_PIPELINE_WRITE_META behavior and tradeoffs"
---

# Training backfill dataset factsheet

The training backfill dataset was built in January 2026 by backfilling
72 hours of 15-second windows and swap events for 2218 pools (PumpSwap and
Raydium v4/CPMM) whose inception times fall between 2025‑09‑01 and
2025‑12‑17 (UTC). This page records what the dataset is, how it was sampled
and built, and where the data lives, for reviewers and maintainers.

It is a definition, not an implementation plan: it should only change when
a repair or erratum is applied, so the dataset definition stays stable.

## Release boundary

The following are private and withheld:

- the deduplicated, database-verified pool list;
- the manual scam/quality labels, their normalized join view and the QA
  summary;
- the five batch inputs and their per-run YAML summaries;
- the 87-pool truncation-repair input and run record.

The public release keeps the schemas, counts, selection semantics, repair
method and implementation needed to understand the dataset, without
row-level artifacts or private run identifiers.

## Composition

| Property | Value |
| :-- | :-- |
| Earliest inception | `2025-09-01T20:13:00+00:00` |
| Latest inception | `2025-12-17T23:15:00+00:00` |
| Observation window | 72 hours forward from inception (UTC) |

Counts across all 2218 pools:

| DEX (`dex_type`) | Pools |
| :-- | --: |
| `pumpswap` | `1468` |
| `raydium_cpmm` | `536` |
| `raydium_v4` | `214` |

| Inception month (UTC) | Pools |
| :-- | --: |
| `2025-09` | `17` |
| `2025-10` | `16` |
| `2025-11` | `81` |
| `2025-12` | `2104` |

### Batches and sources

Each batch CSV carries a `source` column for provenance, which also sets dedup
precedence when pool lists are merged:

| Batch | Pools | `source` | Primary origin |
|------:|------:|----------|----------------|
| 01 | 457 | withheld source A | BitQuery pool summaries (seed batch; “prefer this source on dedup”) |
| 02 | 481 | withheld source B | BitQuery OHLCV metadata sample (subset of a larger labeled population) |
| 03 | 480 | withheld source B | Same as Batch 02 |
| 04 | 500 | withheld source C | Resample from labeled population (filters + mix targets; dedup vs batches 1–3) |
| 05 | 300 | withheld source D | High-activity slice from labeled population (filters + per-dex hybrid selection; dedup vs batches 1–4) |

The labeled population behind the later resamples had 14,382 pools, from
which 1,000 were sampled. Its row-level population, sample and run records
are withheld.

### Batch CSV schema

Core columns, in every batch:

- `pool_address` (string; Solana pubkey)
- `dex_type` (one of `pumpswap|raydium_cpmm|raydium_v4`): the canonical AMM
  family label Helios backfill uses for decoder selection
- `t_inception_utc` (ISO-8601 UTC timestamp, with offset): the pool
  inception time used as the backfill anchor, written into
  `pools.created_time`
- `source` (16-hex dataset/source id)

Informational columns in some batches:

- `program_id` (Batch 01–03): a human-friendly program family label equal to
  `dex_type`, not an on-chain address
- `label`, `trade_count`, `unique_traders`, `volume_usd`, `day`
  (Batch 04–05; from the BitQuery labeled population)

## Backfill parameters

All runs used:

- `--minutes 4320` (72h from inception)
- `--concurrency 2` (pool-level)
- `BACKFILL_MAX_CONCURRENT_RPC=165`
- `BACKFILL_RPC_DELAY_MS=2`
- RPC provider: Helius mainnet (`https://mainnet.helius-rpc.com`)

`ENABLE_PIPELINE_WRITE_META`:

- Batch 01: `true` (unintentionally enabled by a runner bug at the time;
  fixed afterward)
- Batch 02–05: `false`

Per-run manifests and per-pool “creation_time_source=csv” were recorded in
each run’s `yaml/backfill_summary.yaml`; those summaries are withheld.

## Repairs and errata

### Helius truncation repair (87 pools)

- **Issue:** some high-volume pools had truncated 72h coverage because of a
  backfill transaction-fetch limitation (signature safety cap plus N+1
  per-signature `getTransaction`).
- **Fix (code):** prefer Helius
  `getTransactionsForAddress(transactionDetails="full")` with server-side
  blockTime filters, which avoids the signature cap and per-signature
  `getTransaction`. Fail fast if a page cap is exceeded, so truncation
  cannot be silent.
- **Repair:** the 87-pool input and repair-run identity are withheld. A
  pool-scoped purge-before-refill ran on 2026-01-14 UTC through a private
  pool-purge helper for those 87 pools, including their `pools` registry
  rows so that backfill could recreate them.

## Database tables

At suspension the dataset lived primarily in Postgres (Render), public
schema, in the tables below. A pool is a Solana AMM pool identified by `pool_address`,
which most tables call `pool_id`.

### `pools`

Pool metadata and the inception anchor used by backfill.

- **Primary key:** `pools.pool_address`
- **Inception fields:** `pools.created_time` (timestamp with time zone),
  `pools.initial_create_block_time` (bigint, optional)
- **Token mints:** `token1_address`, `token2_address`
- **Program family (on-chain):** `program_id`, the Solana program address

### `volume_windows_15s`

Canonical 15-second window aggregates per pool.

- **Primary key:** `(pool_id, window_start)`
- **Time bounds:** `window_start`, `window_end` (UTC timestamps)
- **Aggregates:** `swap_count`, `unique_traders`, `volume_base_raw`,
  `volume_quote_raw`, `volume_usd`, `buy_volume_usd`, `sell_volume_usd`
- **Price:** `closing_price` (NUMERIC; precision migrated to prevent false
  zeros on tiny prices)

### `swap_transactions`

One row per “pool hop” swap event.

- **Primary key:** `id`
- **Uniqueness constraint:** `(signature, pool_id, instruction_index, inner_instruction_index)`
- **Time/chain:** `slot`, `timestamp`
- **Identity:** `pool_id`, `signature`, `trader_wallet`
- **Amounts:** `input_amount_raw`, `output_amount_raw`, `input_token`,
  `output_token`
- **Derived:** `volume_usd`, `price_per_token` (NUMERIC; precision migrated
  to prevent false zeros on tiny prices)
- **Instruction addressing:** `instruction_index`, `inner_instruction_index`

### `unique_traders_windows`

Longer-window unique and new trader aggregates; the window type is stored
in the row.

- **Primary key:** `(pool_id, window_start, window_type)`
- **Counts:** `unique_traders_count`, `new_traders_count`

### Derived and ML-facing tables

These may be used downstream:

- `pool_grid_15s_ml`: dense grid representation keyed by
  `(dataset_id, pool_id, grid_ts)`.
- `pool_stage2_labels`: Stage-2 labels keyed by `(dataset_id, pool_id, t_entry)`.
- `pool_timeseries`: legacy/aux time series; unique key
  `(pool_address, timestamp)` plus per-15s fields (e.g., `tx_count_15s`,
  `volume_15s_usd`, reserves).

### Optional provenance table

`pipeline_write_meta` holds per-row provenance that attributes database
writes to a backfill run_id (heavy). For this dataset it exists mainly for
Batch 01, the only batch with meta enabled.

### Numeric precision (selected columns)

| Column | Type |
| :-- | :-- |
| `volume_windows_15s.closing_price` | `NUMERIC(38,18)` |
| `swap_transactions.price_per_token` | `NUMERIC(38,18)` |
| `pool_grid_15s_ml.price_last_swap` | `NUMERIC(38,18)` |
| `pool_grid_15s_ml.price_state` | `NUMERIC(38,18)` |
| `swap_transactions.volume_usd` | `NUMERIC(20,4)` |
| `volume_windows_15s.volume_usd` | `NUMERIC(20,4)` |

## Extraction

- **Pool set.** The private deduplicated pool-list artifact is the single
  source of truth for pool membership.
- **Time range.** The intended extraction window per pool is
  `[pools.created_time, pools.created_time + 72h)` in UTC. From
  `volume_windows_15s`, prefer
  `window_start >= pools.created_time AND window_start < pools.created_time + interval '72 hours'`.

## Pitfalls

- **Batch CSV `program_id` is not a Solana program address.** In the
  database, `pools.program_id` is the on-chain program id (address); in
  batch CSVs, `program_id` (when present) is only the program family label.
- **Meta is mostly disabled.** With `ENABLE_PIPELINE_WRITE_META=false`, there
  is no per-row attribution to `backfill_run_id`. The dataset is still clean
  because the database was purged and preflighted and the pool set is pinned
  by the exported pool list.
- **Swap uniqueness is per pool hop.** One signature can correctly produce
  several `swap_transactions` rows for different pools, distinguished by
  instruction indices.

## References

- Backfill plan and per-batch metrics: not distributed
- ENABLE_PIPELINE_WRITE_META behavior: @doc[c69a5fd2bd214574]

## Appendix: table schemas

Full column lists for the primary tables, as of 2026-01-11.

### `pools` (33 columns)
`pool_address`, `program_id`, `token1_address`, `token1_account`, `token2_address`, `token2_account`, `created_time`, `status`, `status_changed_at`, `potentially_established`, `creator`, `lp_token_address`, `initial_create_tx_hash`, `initial_create_block_time`, `created_at`, `updated_at`, `last_collection_ts`, `is_reference_pool`, `manual_inactive`, `reaped_at`, `reaped_reason`, `reaped_meta`, `label_same_block_coordination`, `label_supply_drain`, `label_supply_outside_pool`, `label_high_initial_liquidity`, `label_post_inception_lp_add`, `labels_evaluated_at`, `labels_meta`, `coordinated_pattern`, `coordinated_reason`, `coordinated_detected_at`, `coordinated_meta`

### `volume_windows_15s` (12 columns)
`pool_id`, `window_start`, `window_end`, `swap_count`, `unique_traders`, `volume_base_raw`, `volume_quote_raw`, `volume_usd`, `buy_volume_usd`, `sell_volume_usd`, `closing_price`, `created_at`

### `swap_transactions` (20 columns)
`id`, `signature`, `pool_id`, `slot`, `timestamp`, `instruction_type`, `direction`, `input_amount_raw`, `output_amount_raw`, `input_token`, `output_token`, `volume_usd`, `price_per_token`, `trader_wallet`, `fee_amount`, `created_at`, `base_reserve_after_raw`, `quote_reserve_after_raw`, `instruction_index`, `inner_instruction_index`

### `unique_traders_windows` (10 columns)
`pool_id`, `window_start`, `window_end`, `window_type`, `unique_traders_count`, `new_traders_count`, `processed_transactions`, `top_traders`, `created_at`, `updated_at`

### `pool_timeseries` (21 columns)
`id`, `pool_address`, `timestamp`, `token1_price_vs_token2`, `token2_price_vs_token1`, `liquidity_usd`, `volume_24h`, `transaction_count_24h`, `lifecycle_stage`, `created_at`, `slot`, `tx_count_15s`, `unique_traders_15s`, `base_reserve_raw`, `quote_reserve_raw`, `collection_method`, `volume_15s_usd`, `buy_volume_15s_usd`, `sell_volume_15s_usd`, `unique_traders_24h`, `new_traders_15s`

### `pool_grid_15s_ml` (24 columns)
`dataset_id`, `pool_id`, `grid_ts`, `source_mode`, `has_swap`, `is_imputed_no_swap`, `swap_count_15s`, `price_last_swap`, `price_state`, `price_source`, `liquidity_usd`, `liquidity_source`, `volume_15s_usd`, `buy_volume_15s_usd`, `sell_volume_15s_usd`, `tx_count_15s`, `unique_traders_15s`, `seconds_since_last_swap`, `seconds_since_last_state_update`, `last_swap_ts`, `state_ts`, `quality_flags`, `created_at`, `updated_at`

### `pool_stage2_labels` (18 columns)
`dataset_id`, `pool_id`, `created_time`, `t_entry`, `t_horizon`, `baseline_price_state`, `baseline_price_source`, `stop_loss_pct`, `stop_loss_hit`, `stop_loss_hit_ts`, `stop_loss_hit_signature`, `max_multiple`, `max_multiple_ts`, `max_multiple_signature`, `label`, `label_meta`, `created_at`, `updated_at`

### `pipeline_write_meta` (9 columns)
`table_name`, `key_hash`, `key_components`, `source`, `backfill_run_id`, `price_provenance`, `lp_parsing_status`, `created_at`, `updated_at`
