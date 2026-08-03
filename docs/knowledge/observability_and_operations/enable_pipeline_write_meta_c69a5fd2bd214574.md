---
id: c69a5fd2bd214574
kind: kb
title: "ENABLE_PIPELINE_WRITE_META — Run-Provenance vs Performance Trade-offs"
created: 2026-01-08
updated: 2026-08-03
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

# Knowledge Base – ENABLE_PIPELINE_WRITE_META: Run-Provenance vs Performance Tradeoffs

## 0. Overview

**Summary (1–3 sentences):**  
`ENABLE_PIPELINE_WRITE_META` controls whether Helios also writes per-row provenance into `pipeline_write_meta` when persisting backfill/live pipeline artifacts (e.g., `volume_windows_15s`, `swap_transactions`). It does **not** change the market data itself; it changes how precisely we can attribute DB rows to a specific run/source, at a meaningful DB write cost.

**Scope (if applicable/optional)::**  
Applies to pipeline/backfill writers that call into the source-aware DAL (`helios/database/pipeline.py`) with a `WriteContext` containing `source` and (for backfill) `backfill_run_id`.

**Non‑goals (optional):**  
This KB is not a performance tuning guide for RPC pacing; it is about DB write provenance and the runtime/storage tradeoffs.

---

## 1. Definitions & Terminology
- `pipeline_write_meta` — a side-meta table keyed by `(table_name, key_hash)` that stores:
  - `key_components` (natural key components like `pool_id`, `window_start`, `signature`, `instruction_index`)
  - `source` (e.g., `backfill`, `rpc`)
  - `backfill_run_id` (when available)
  - optional fields like `price_provenance`, `lp_parsing_status`
- **Run attribution** — the ability to answer “which exact DB rows were written by run `<run_id>`?” even if other runs/live pipeline also wrote overlapping time ranges.
- **Natural keys** (examples):
  - `volume_windows_15s`: `(pool_id, window_start)`
  - `swap_transactions` (event-level): `(signature, pool_id, instruction_index, inner_instruction_index)`

---

## 2. Background & Context
- Backfills often write data into the same tables used by live collectors. Over time, this can create overlap (same pool, same time range, different writer/run).
- For debugging and reproducibility, it’s valuable to be able to slice exactly “rows written by this run” rather than relying on “pool + time range” heuristics.
- `pipeline_write_meta` provides that exact attribution, at the cost of additional DB writes.

---

## 3. Core Concepts & Model

### 3.1 What You Gain When Enabled
When `ENABLE_PIPELINE_WRITE_META=true`, each persisted row can have a corresponding `pipeline_write_meta` row that records:
- the natural key (`key_components`)
- the provenance (`source`, `backfill_run_id`, etc.)

This enables:
- unambiguous run-level analysis (“show me exactly what run X wrote”)
- mixed-source debugging (some rows from live, some from backfill) without guessing
- deterministic joins in analysis tooling for “this run” even when the DB contains other overlapping rows

### 3.2 What You Do *Not* Gain
You do **not** gain extra swap identifiers for training/debugging:
- `signature`, `pool_id`, and instruction indices (`instruction_index`, `inner_instruction_index`) live in `swap_transactions` regardless of meta.
- Meta only adds run/source attribution for those rows.

---

## 4. How It Works (Mechanics)

### 4.1 Where the Flag Comes From
- Env var: `ENABLE_PIPELINE_WRITE_META=true|false`
- Loaded in `helios/config.py` as `AppConfig.ENABLE_PIPELINE_WRITE_META`.

### 4.2 What Gets Written
When enabled and a `WriteContext` is present, the DAL writes into:
- `pipeline_write_meta` for `volume_windows_15s` (keyed by `pool_id`, `window_start`)
- `pipeline_write_meta` for `swap_transactions` (keyed by `signature`, `pool_id`, `instruction_index`, `inner_instruction_index`)
- (and other tables that opt into meta)

### 4.3 How Scripts Use It
- A private backfill summarizer (not included in this distribution):
  - preferred: derive run window bounds from `pipeline_write_meta` (`backfill_run_id` + `pool_id`)
  - fallback: infer from `pool_timeseries` / time-range aggregates if meta is absent
- A private backfill analyzer (not included in this distribution):
  - uses `pipeline_write_meta` to fetch run-tagged windows/swaps deterministically

---

## 5. Examples & Use Cases

### Example A — “Pure training backfill” (purge-first, single writer)
Scenario:
- You purge the pool(s) first (no overlapping rows).
- You run one backfill pass per pool/time range.

Outcome:
- Disabling meta is usually fine; you can export training data by `pool_id` + time range (and `collection_method='backfill'` for `pool_timeseries`).
- You save DB write volume and wall time.

### Example B — “Mixed provenance” (live + backfill overlap)
Scenario:
- A pool has some rows from live collection and some from backfill.
- Multiple backfill runs touch overlapping windows, or you re-run without purging.

Outcome:
- Meta is highly valuable: you can slice “exact rows written by run `<run_id>`” and avoid silent mixing.

---

## 6. Pitfalls & Gotchas
- **Performance impact can be large.** Meta effectively adds an additional write stream with row counts roughly comparable to the number of persisted windows + swaps.
  - Measured on a representative 10-pool, 72-hour backfill run (private run
    identifier withheld): total DB time in logs showed `pipeline_write_meta`
    taking ~16 minutes vs `swap_transactions` ~22.6 minutes and
    `volume_windows_15s` ~5.6 minutes.
  - In that run, meta DB time was ~57% of `(swap_transactions + volume_windows_15s)` DB time, which can translate to a meaningful wall-time increase if DB-bound.
- **Meta is not required for correctness.** The feature tables still hold the data; meta is about attribution/auditability.
- **If you disable meta, prefer purge-first for clean experiments.** Otherwise, “pool + time range” queries can inadvertently mix older rows.
- **Summaries can degrade gracefully.** Tools usually have fallbacks when meta is missing, but the results may become heuristic rather than exact-per-run.

---

## 7. FAQ (optional)
- Q: Does disabling meta remove my ability to debug weird transactions?  
  A: No. `swap_transactions` still contains `signature`, `pool_id`, and instruction indices. You lose only “this row came from run `<id>`” attribution.

- Q: When should I keep it enabled for large backfills?  
  A: Keep it on when you expect re-runs without purge, overlap with live, or you want strict run-level provenance for analysis/audit. Consider turning it off once you’re confident in correctness and your workflow is “purge → backfill → export”.

---

## 8. References
- Tables:
  - `pipeline_write_meta`
  - `swap_transactions`
  - `volume_windows_15s`
- Scripts:
  - `<private-backfill-summarizer>`
  - `<private-backfill-analyzer>`
