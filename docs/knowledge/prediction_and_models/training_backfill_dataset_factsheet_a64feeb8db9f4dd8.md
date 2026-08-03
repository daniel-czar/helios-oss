---
id: a64feeb8db9f4dd8
kind: kb
title: "Training Backfill Dataset Factsheet — 2218 pools, 72h, Sep–Dec 2025"
created: 2026-01-11
updated: 2026-08-03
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

# Knowledge Base – Training Backfill Dataset Factsheet (2218 pools, 72h, Sep–Dec 2025)

## 0. Overview

**Summary:** This document is the factsheet for the “training backfill dataset” created in January 2026 by backfilling 72 hours of 15s windows + swap events for 2218 pools (PumpSwap + Raydium v4/CPMM), with pool inception times between 2025‑09‑01 and 2025‑12‑17 (UTC).

**Audience:** Peer reviewers, LLMs, and future maintainers who need to understand what the dataset is, how it was sampled/constructed, and where the data lives (files + DB tables).

**Non-goals:** This is not an implementation plan. It should only change when we apply a repair/errata to keep the dataset definition stable.

---

## 1. Definitions & Terminology
- **Pool** — A Solana AMM pool identified by `pool_address` (also used as `pool_id` in most DB tables).
- **Inception time** — The pool creation timestamp used as the backfill anchor (`t_inception_utc` in batch CSVs; written into `pools.created_time`).
- **72h backfill** — `--minutes 4320` starting at inception time (UTC).
- **DEX type (`dex_type`)** — Canonical AMM family label used by Helios backfill for decoder selection:
  - `pumpswap`
  - `raydium_cpmm`
  - `raydium_v4`
- **Program label (`program_id` in batch CSVs)** — Human-friendly program family label (not a Solana program address). For this dataset it matches `dex_type`.
- **15s windows** — `volume_windows_15s` rows keyed by `(pool_id, window_start)`.
- **Swap event** — A single “pool hop” swap persisted to `swap_transactions`, keyed by the uniqueness constraint `(signature, pool_id, instruction_index, inner_instruction_index)`.

---

## 2. Dataset Location (Files)

**Private evidence boundary:**

- The deduplicated, database-verified pool list is withheld.
- Manual scam/quality labels, their normalized join view, and QA summary are
  withheld.
- Five batch inputs and their per-run YAML summaries are withheld.
- The 87-pool truncation-repair input and run record are withheld.

The public release preserves the schemas, counts, selection semantics, repair
method, and implementation required to understand the dataset without
publishing row-level artifacts or private run identifiers.

---

## 3. Dataset Composition (Sampling + Filters)

### 3.1 Time range
- **Earliest inception:** `2025-09-01T20:13:00+00:00`
- **Latest inception:** `2025-12-17T23:15:00+00:00`
- **Backfill observation window:** 72 hours forward from inception (UTC)

### 3.2 DEX coverage (counts across all 2218 pools)
- `pumpswap`: `1468`
- `raydium_cpmm`: `536`
- `raydium_v4`: `214`

### 3.3 Inception month distribution (UTC; counts across all 2218 pools)
- `2025-09`: `17`
- `2025-10`: `16`
- `2025-11`: `81`
- `2025-12`: `2104`

### 3.4 Batches & sources

Batch CSVs are annotated with a `source` column used for provenance (and for dedup precedence when merging pool lists):

| Batch | Pools | `source` | Primary origin |
|------:|------:|----------|----------------|
| 01 | 457 | withheld source A | BitQuery pool summaries (seed batch; “prefer this source on dedup”) |
| 02 | 481 | withheld source B | BitQuery OHLCV metadata sample (subset of a larger labeled population) |
| 03 | 480 | withheld source B | Same as Batch 02 |
| 04 | 500 | withheld source C | Resample from labeled population (filters + mix targets; dedup vs batches 1–3) |
| 05 | 300 | withheld source D | High-activity slice from labeled population (filters + per-dex hybrid selection; dedup vs batches 1–4) |

**Trace for the labeled population feeding the later resamples:**
- Population size: 14,382
- Sample size: 1,000
- Row-level population, sample, and run records are withheld.

### 3.5 Input batch CSV schema

All batch files share these core columns:
- `pool_address` (string; Solana pubkey)
- `dex_type` (one of `pumpswap|raydium_cpmm|raydium_v4`)
- `t_inception_utc` (ISO-8601 UTC timestamp, with offset)
- `source` (16-hex dataset/source id)

Some batches include additional informational columns:
- `program_id` (Batch 01–03; equals the canonical program family label, not an on-chain address)
- `label`, `trade_count`, `unique_traders`, `volume_usd`, `day` (Batch 04–05; from BitQuery labeled population)

---

## 4. Backfill Execution Parameters (Repro Context)

All runs for this dataset used:
- `--minutes 4320` (72h)
- `--concurrency 2` (pool-level)
- `BACKFILL_MAX_CONCURRENT_RPC=165`
- `BACKFILL_RPC_DELAY_MS=2`
- RPC provider: Helius mainnet (`https://mainnet.helius-rpc.com`)

---

## 7. Repairs / Errata

### 7.1 Helius truncation repair (87 pools)

**Issue:** Some high-volume pools had truncated 72h coverage due to a backfill transaction-fetch limitation (signature safety cap + N+1 per-signature `getTransaction`).

**Fix (code):**
- Prefer Helius `getTransactionsForAddress(transactionDetails="full")` with
  server-side blockTime filters; avoid the signature cap and per-signature
  `getTransaction`. Fail fast if a page cap is exceeded so truncation cannot be
  silent.

**Repair execution:**
- The 87-pool input and repair-run identity are withheld.
- Purge-before-refill (pool-scoped): executed on 2026-01-14 UTC via a
  private pool-purge helper for those 87 pools (including the `pools` registry
  rows so they could be recreated by backfill).


`ENABLE_PIPELINE_WRITE_META`:
- Batch 01: `true` (unintentionally enabled due to a runner bug at the time; fixed afterward)
- Batch 02–05: `false`

Per-run manifests and per-pool “creation_time_source=csv” are recorded in each run’s `yaml/backfill_summary.yaml`.

---

## 5. Data Included (DB Tables + Key Fields)

This dataset primarily lives in Postgres (Render) under these tables (public schema). The dataset’s pool identifier is `pool_address` / `pool_id` depending on table.

### 5.1 `pools`
Pool metadata and the inception anchor used by backfill.
- **Primary key:** `pools.pool_address`
- **Inception fields:** `pools.created_time` (timestamp with time zone), `pools.initial_create_block_time` (bigint, optional)
- **Token mints:** `token1_address`, `token2_address`
- **Program family (on-chain):** `program_id` (this is the Solana program address in DB; do not confuse with the batch CSV `program_id` label)

### 5.2 `volume_windows_15s`
Canonical 15-second “window” aggregates per pool.
- **Primary key:** `(pool_id, window_start)`
- **Time bounds:** `window_start`, `window_end` (UTC timestamps)
- **Aggregates:** `swap_count`, `unique_traders`, `volume_base_raw`, `volume_quote_raw`, `volume_usd`, `buy_volume_usd`, `sell_volume_usd`
- **Price:** `closing_price` (NUMERIC; precision migrated to prevent false zeros on tiny prices)

### 5.3 `swap_transactions`
Per-swap “pool hop” events (may include multiple rows per signature if the transaction hits multiple pools).
- **Primary key:** `id`
- **Uniqueness constraint:** `(signature, pool_id, instruction_index, inner_instruction_index)`
- **Time/chain:** `slot`, `timestamp`
- **Identity:** `pool_id`, `signature`, `trader_wallet`
- **Amounts:** `input_amount_raw`, `output_amount_raw`, `input_token`, `output_token`
- **Derived:** `volume_usd`, `price_per_token` (NUMERIC; precision migrated to prevent false zeros on tiny prices)
- **Instruction addressing:** `instruction_index`, `inner_instruction_index`

### 5.4 `unique_traders_windows`
Longer-window unique/new trader aggregates (window types are stored in-row).
- **Primary key:** `(pool_id, window_start, window_type)`
- **Counts:** `unique_traders_count`, `new_traders_count`

### 5.5 Derived / ML-facing tables (may be used downstream)
- `pool_grid_15s_ml`: Dense grid representation keyed by `(dataset_id, pool_id, grid_ts)`.
- `pool_stage2_labels`: Stage-2 labels keyed by `(dataset_id, pool_id, t_entry)`.
- `pool_timeseries`: Legacy/aux time series; unique key `(pool_address, timestamp)` plus per-15s fields (e.g., `tx_count_15s`, `volume_15s_usd`, reserves).

### 5.6 Optional provenance table
- `pipeline_write_meta`: Per-row provenance used to attribute DB writes to a backfill run_id (heavy). For this dataset it exists primarily for Batch 01 due to meta being enabled then.

### 5.7 Numeric precision snapshot (selected columns)
- `volume_windows_15s.closing_price`: `NUMERIC(38,18)`
- `swap_transactions.price_per_token`: `NUMERIC(38,18)`
- `pool_grid_15s_ml.price_last_swap`: `NUMERIC(38,18)`
- `pool_grid_15s_ml.price_state`: `NUMERIC(38,18)`
- `swap_transactions.volume_usd`: `NUMERIC(20,4)`
- `volume_windows_15s.volume_usd`: `NUMERIC(20,4)`

---

## 6. Practical Extraction Notes

### 6.1 Canonical pool set
Use the private deduplicated pool-list artifact as the single source of truth
for pool membership.

### 6.2 Time-range selection
The intended extraction window per pool is:
- `[pools.created_time, pools.created_time + 72h)` in UTC

If extracting from `volume_windows_15s`, prefer:
- `window_start >= pools.created_time AND window_start < pools.created_time + interval '72 hours'`

---

## 7. Pitfalls & Gotchas

- **Batch CSV `program_id` is not a Solana program address.** In the DB, `pools.program_id` is the on-chain program id (address); in batch CSVs, `program_id` (when present) is just the program family label.
- **Meta is mostly disabled.** With `ENABLE_PIPELINE_WRITE_META=false`, there is no per-row attribution to `backfill_run_id`. This dataset is still clean because the DB was purged/preflighted and the pool set is pinned by the exported pool list.
- **Swap uniqueness is per pool hop.** A single signature can (correctly) produce multiple `swap_transactions` rows for different pools, distinguished by instruction indices.

---

## 8. References
- Backfill plan + per-batch metrics: not distributed
- ENABLE_PIPELINE_WRITE_META behavior: @doc[c69a5fd2bd214574]

---

## Appendix A. Table schemas (column lists; snapshot 2026-01-11)

These are the full column lists (as of 2026-01-11) for the primary tables involved.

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
