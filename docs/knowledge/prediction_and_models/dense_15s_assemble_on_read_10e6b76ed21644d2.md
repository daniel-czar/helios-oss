---
id: 10e6b76ed21644d2
kind: kb
title: "Dense 15s ML Frame — Option B Assemble-on-Read vs Option A Persisted Grid"
created: 2026-01-20
updated: 2026-05-04
domain: technical
subsystem: prediction_and_models
doc_role: concept
canon_status: current
summary: "Why dense 15s ML frames are assembled on read from base tables (Option B) rather than persisted as a canonical grid (Option A)."
tags: [ml, dense, 15s, training, parity, assemble]
projects: [project_helios]
code_paths:
  - helios/prediction/
  - helios/database/pipeline.py
anchors:
  - id: 10e6b76ed21644d2
    key: decision
    heading: "3. Why We Chose Option B (Assemble-on-Read)"
---

# Knowledge Base – Dense 15s ML frame: Option B assemble-on-read vs Option A persisted grid

## 0. Overview

**Summary (1–3 sentences):**
This KB explains two ways to serve/train a dense 15-second ML frame for pools: Option B (**assemble-on-read** from base tables) and Option A (**persist a canonical grid table**). We chose Option B to stabilize the contract quickly with minimal production write-path risk, while keeping a clear promotion path to Option A if needed.

**Scope (if applicable/optional)::**
Dense 15s “last X rows” serving/training parity for non-CLMM pools, using `pool_timeseries` + `volume_windows_15s` (and explicitly excluding swap-level joins for now).

**Non‑goals (optional):**
- Defining the final feature vector / model artifacts (post-Solscan retrain work).
- Joining `swap_transactions` into the dense frame at serving time (per-row joins are where perf/ops risk creeps in first).
- Adding swap-level feature pre-aggregates in this iteration; if/when models require swap-level signals, prefer bounded window pre-aggregates (per pool + window) rather than joining raw swaps into each dense 15s row.

---

## 1. Definitions & Terminology

- Dense 15s frame — A fixed-length window (canonical default: `X=60` rows = 15 minutes) sampled on a 15-second grid, including explicit missingness/imputation semantics.
- Assemble-on-read — Construct the dense frame at query time from base tables via a shared SQL query (Option B).
- Persisted grid — Write the dense frame into a dedicated table during pipeline/backfill, then read directly for serving/training (Option A).
- As-of join — Join each grid timestamp to the latest available state row at or before that timestamp (LATERAL/ORDER BY DESC/LIMIT 1).
- CLMM exclusion — Concentrated-liquidity pools are excluded from this iteration; candidate selection denies known CLMM program IDs.

---

## 2. Background & Context

- We need an RPC-native, dense 15s serving/training representation because Solscan-era model artifacts are obsolete and the prediction layer will be retrained.
- The system already persists base signals into `pool_timeseries` (state snapshots + enriched 15s activity columns) and `volume_windows_15s` (swap-driven 15s windows).
- A table named `pool_grid_15s_ml` exists in the schema, but “persisted grid as canonical” is not the lowest-risk path while the contract is still evolving.

---

## 3. Why We Chose Option B (Assemble-on-Read)

### 3.1 Why this wins (operational + correctness)

- Lower operational risk during contract stabilization. The dense 15s contract is new and will likely evolve during initial retraining. Option B allows rapid iteration on semantics (change the shared SQL) without schema migrations or production write-path changes.
- No write amplification in production. The RPC pipeline already has sampling, reaper, labeller, and volume tracking. Adding another mandatory write path increases failure surface; Option B keeps the pipeline simple.
- Parity is enforced by code identity, not hope. If training ETL and serving use the exact same SQL query (or a shared Python function wrapping that query), drift is structurally impossible. Option A’s parity depends on manual synchronization of multiple writers (live pipeline vs backfill vs any ad-hoc rebuilds).
- LATERAL join performance is likely acceptable. For `X=60` rows and a well-indexed `pool_timeseries`, the query is effectively `O(60)` index seeks per pool plus a small scan on `volume_windows_15s`. We validated that the as-of join uses an index in staging via `EXPLAIN (ANALYZE, BUFFERS)`.
- Path to Option A remains open. If serving performance becomes a bottleneck after deployment, the assembler logic can be “promoted” to a live writer. The work done for Option B (contract, assembler SQL, parity tests, query perf validation) transfers directly.

#### 3.1.1 Empirical validation query (staging)

We validated index usage and bounded execution time with an
`EXPLAIN (ANALYZE, BUFFERS)` run on an operator-selected pool whose identity is
withheld from this reference release:
- Pool: `<operator-selected-pool>`
- Parameters: `rows=60`, `pt_lookback_hours=6`

Command/query (safe to re-run; adjust `statement_timeout` as needed):

```sql
SET statement_timeout = '10s';

EXPLAIN (ANALYZE, BUFFERS)
WITH args AS (
  SELECT
    '<pool-address>'::text AS pool_id,
    to_timestamp(
      floor(extract(epoch from ((SELECT created_time FROM pools WHERE pool_address = '<pool-address>' LIMIT 1) + interval '15 minutes')) / 15) * 15
    ) AS grid_ts_end,
    60::int AS rows,
    6::int AS pt_lookback_hours
),
grid AS (
  SELECT gs AS grid_ts, (gs - INTERVAL '15 seconds') AS window_start
  FROM args,
  generate_series(
    args.grid_ts_end - ((args.rows - 1) * INTERVAL '15 seconds'),
    args.grid_ts_end,
    INTERVAL '15 seconds'
  ) gs
),
vw AS (
  SELECT w.*
  FROM volume_windows_15s w, args
  WHERE w.pool_id = args.pool_id
    AND w.window_start >= (args.grid_ts_end - ((args.rows - 1) * INTERVAL '15 seconds')) - INTERVAL '15 seconds'
    AND w.window_start <= (args.grid_ts_end - INTERVAL '15 seconds')
),
pt AS (
  SELECT pt.*
  FROM pool_timeseries pt, args
  WHERE pt.pool_address = args.pool_id
    AND pt.timestamp <= args.grid_ts_end
    AND pt.timestamp >= (args.grid_ts_end - (args.pt_lookback_hours * INTERVAL '1 hour'))
)
SELECT g.grid_ts
FROM args
JOIN grid g ON TRUE
LEFT JOIN vw v ON v.window_start = g.window_start
LEFT JOIN LATERAL (
  SELECT *
  FROM pt
  WHERE pt.timestamp <= g.grid_ts
  ORDER BY pt.timestamp DESC
  LIMIT 1
) ptx ON TRUE;
```

Key evidence from the plan (abridged):
- `Index Scan using idx_pool_timeseries_pool_addr_ts_desc on pool_timeseries pt` (as-of join)
- `Index Scan using volume_windows_15s_pkey on volume_windows_15s w` (window join)

### 3.2 Implementation artifacts (Option B)

- Canonical SQL + time alignment helper: `helios/database/dense_15s_frame.py`
- DAL entrypoint: `PredictionDataAccess.get_dense_15s_base_frame()` in `helios/database/prediction.py`
- Shadow fetch helper (artifact-free, testable): `helios/prediction/dense_frame_shadow.py`
- CLMM exclusion gates (serving candidates): `helios/config.py` + `helios/database/prediction.py`
- Index migration (if missing): `scripts/migrations/versions/dense_frame_pool_ts_idx_20260120.py`

---

## 4. How Option B Works (Mechanics)

- Inputs: `pool_id`, `grid_ts_end` (aligned to 15s boundary), `rows=X` (default 60), `pt_lookback_hours` (default 6).
- Build `grid_ts` series from `grid_ts_end-(X-1)*15s` … `grid_ts_end`.
- Join `volume_windows_15s` on `window_start = grid_ts - 15s`.
- Join `pool_timeseries` using an as-of LATERAL join (latest row where `timestamp <= grid_ts`).
- Emit explicit staleness and missingness:
  - `state_ts`, `seconds_since_last_state_update`
  - `quality_flags` (JSONB sources for key fields)
  - `has_swap` and `is_imputed_no_swap` derived from the chosen swap-count proxy chain

Shadow mode:
- Prediction can fire a best-effort “dense frame shadow fetch” (feature-flagged) to validate DB readiness without affecting inference outputs.

---

## 5. Option A Outline (Persisted Grid) + When to Promote

### 5.1 What Option A is

Option A defines a canonical stored table (typically `pool_grid_15s_ml`) as the primary source for training and serving. The pipeline (live) and backfill (historical) writers must populate it continuously and correctly.

### 5.2 Why/when we would likely pursue Option A

- Serving performance becomes a bottleneck (p95 query latency, concurrency load, DB CPU) even with proper indexing.
- We need a stable precomputed grid for downstream consumers (analytics, batch training, feature stores) that cannot afford on-demand assembly cost.
- We want strict operational guarantees around “dense rows always present” independent of base table sparsity/sampling behavior.

### 5.3 Why Option A is higher risk earlier

- It introduces an additional production write path (more moving parts; more failure modes).
- It requires long-term discipline to keep writers in sync with evolving contract semantics.
- Backfill and live pipeline may diverge unless parity testing is continuously enforced.

### 5.4 Migration path from Option B → Option A

Promotion strategy:
- Keep Option B SQL as the single source of truth.
- Add a periodic writer (or pipeline stage) that materializes the exact assembled rows into `pool_grid_15s_ml`.
- Maintain parity tests that compare:
  - `pool_grid_15s_ml` stored rows vs Option B assembled rows for same `(pool_id, grid_ts)` pairs.

---

## 6. Pitfalls & Gotchas

- Indexing: as-of LATERAL joins require a composite index on `pool_timeseries(pool_address, timestamp DESC)`; otherwise performance can degrade on larger pools.
- Time alignment: the frame is only meaningful if `grid_ts_end` is snapped to a 15s boundary.
- JSONB `quality_flags`: treat as a key/value bag (do not rely on key order for equality).
- Don’t pull `swap_transactions` into serving per-row joins by default; introduce swap-level pre-aggregates only if models explicitly require those signals.

---

## 7. References

- RFC: not distributed
- Option B plan: not distributed
- Option A plan: not distributed
- Trace report: not distributed
- Review resolution: not distributed
- Retro: not distributed
- Index migration: `scripts/migrations/versions/dense_frame_pool_ts_idx_20260120.py`
