---
id: c69a5fd2bd214574
kind: kb
title: "ENABLE_PIPELINE_WRITE_META — Run-Provenance vs Performance Trade-offs"
created: 2026-01-08
updated: 2026-11-28
domain: technical
subsystem: observability_and_operations
doc_role: reference
canon_status: current
summary: "Provenance-vs-performance trade-offs for the optional pipeline_write_meta side-table. Doesn't change market data; changes how precisely we can attribute rows to a run/source."
tags: [provenance, observability, pipeline, write, tradeoff]
projects: [project_helios]
code_paths:
  - helios/database/pipeline.py
  - helios/config.py
links:
  - rel: see_also
    id: 3f8e2a7b94c64d12
    note: "KB: Helios backfill (how backfill writes/reads DB artifacts)"
---

# Pipeline write metadata

`ENABLE_PIPELINE_WRITE_META` controls whether Helios also writes per-row
provenance into `pipeline_write_meta` when it persists backfill or live
pipeline artifacts such as `volume_windows_15s` and `swap_transactions`. The
market data is the same either way. The flag changes how precisely you can
attribute a database row to a run or source, and it has a meaningful database
write cost.

It applies to pipeline and backfill writers that call the source-aware DAL
(`helios/database/pipeline.py`) with a `WriteContext` containing `source` and,
for backfill, `backfill_run_id`. This page is about write provenance and its
runtime and storage cost; RPC pacing is out of scope.

## The side table

`pipeline_write_meta` is keyed by `(table_name, key_hash)` and stores:

- `key_components`: the natural key components, such as `pool_id`,
  `window_start`, `signature`, `instruction_index`;
- `source`, for example `backfill` or `rpc`;
- `backfill_run_id`, when available;
- optional fields such as `price_provenance` and `lp_parsing_status`.

Natural keys:

| Table | Natural key |
| :-- | :-- |
| `volume_windows_15s` | `(pool_id, window_start)` |
| `swap_transactions` (event level) | `(signature, pool_id, instruction_index, inner_instruction_index)` |

## How it works

- **The flag.** Environment variable `ENABLE_PIPELINE_WRITE_META=true|false`,
  loaded in `helios/config.py` as `AppConfig.ENABLE_PIPELINE_WRITE_META`.
- **What is written.** When `ENABLE_PIPELINE_WRITE_META=true` and a
  `WriteContext` is present, the DAL writes `pipeline_write_meta` rows for `volume_windows_15s` and
  `swap_transactions`, keyed by their natural keys above, and for other
  tables that opt into meta.
- **Who reads it.** Two private scripts, not included in this distribution:
  - a backfill summarizer derives run window bounds from
    `pipeline_write_meta` (`backfill_run_id` + `pool_id`) and, if meta is
    absent, infers them from `pool_timeseries` and time-range aggregates;
  - a backfill analyzer uses `pipeline_write_meta` to fetch run-tagged
    windows and swaps deterministically.

## What it buys

Backfills often write into the same tables as the live collectors, so one
pool and time range can hold rows from different writers or runs. With meta
on, you can answer "which exact rows did run `<run_id>` write?" even when
other runs or the live pipeline wrote overlapping time ranges, instead of
relying on "pool + time range" heuristics. That gives:

- unambiguous run-level analysis;
- debugging of mixed-source data (some rows from live, some from backfill)
  without guessing;
- deterministic joins on "this run" in analysis tooling.

Meta adds no swap identifiers. `signature`, `pool_id` and the instruction
indices (`instruction_index`, `inner_instruction_index`) live in
`swap_transactions` either way, so disabling meta keeps your ability to debug
individual transactions; you lose only the "this row came from run `<id>`"
attribution. Meta is not required for correctness: the feature tables hold
the data, and meta adds attribution and auditability.

## What it costs

The performance impact can be large. Meta adds a write stream with row
counts roughly comparable to the number of persisted windows plus swaps. On
a representative 10-pool, 72-hour backfill
run (private run identifier withheld), total DB time in the logs was:

| Table | DB time |
| :-- | :-- |
| `pipeline_write_meta` | ~16 minutes |
| `swap_transactions` | ~22.6 minutes |
| `volume_windows_15s` | ~5.6 minutes |

Meta DB time was ~57% of the `(swap_transactions + volume_windows_15s)` DB
time. When a run is DB-bound, that can mean a meaningful wall-time increase.

## When to enable it

| Workflow | Meta | Why |
| :-- | :-- | :-- |
| Pure training backfill: purge the pools first (no overlapping rows), then one backfill pass per pool and time range | Off is usually fine | Export training data by `pool_id` + time range (and `collection_method='backfill'` for `pool_timeseries`); saves DB write volume and wall time |
| Mixed provenance: live and backfill rows on the same pool, backfill runs that touch overlapping windows, or re-runs without a purge | On; highly valuable | Slice the exact rows written by run `<run_id>` and avoid silent mixing |

For large backfills, keep meta on when you expect re-runs without a purge,
overlap with live data, or need strict run-level provenance for analysis or
audit. Consider turning it off once you are confident in correctness and your
workflow is "purge → backfill → export".

If you disable meta, prefer purge-first for clean experiments; otherwise
"pool + time range" queries can mix in older rows. Summary tools usually fall
back when meta is missing, but their results may become heuristic rather
than exact per run.
