---
id: 10e6b76ed21644d2
kind: kb
title: "Dense 15s ML Frame — Option B Assemble-on-Read vs Option A Persisted Grid"
created: 2026-01-20
updated: 2026-11-28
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
    heading: "Why Option B"
---

# Dense 15 s ML frame: assemble on read

A dense 15-second frame is a fixed-length window of pool rows on a
15-second grid, with explicit missingness and imputation semantics. The
canonical default is `X=60` rows, or 15 minutes. There are two ways to serve
and train it:

- **Option B, assemble on read** (chosen): build the frame at query time
  from base tables through one shared SQL query.
- **Option A, persisted grid** (the promotion path): write the frame into a dedicated
  table during pipeline and backfill runs, then read it directly.

Helios uses Option B. It stabilises the contract quickly with minimal
production write-path risk and keeps a clear promotion path to Option A.

**Scope:** dense 15 s "last X rows" serving/training parity for non-CLMM
pools, using `pool_timeseries` + `volume_windows_15s`. Concentrated-liquidity
(CLMM) pools are excluded: candidate selection denies known CLMM program IDs.

**Out of scope:**

- the final feature vector and model artifacts (post-Solscan retrain work);
- joining `swap_transactions` into the frame at serving time, because
  per-row joins are where performance and operational risk creeps in first;
- swap-level feature pre-aggregates in this iteration. If models later need
  swap-level signals, prefer bounded per-pool, per-window pre-aggregates over
  joining raw swaps into each dense 15 s row.

## Background

Solscan-era model artifacts are obsolete and the prediction layer will be
retrained, so Helios needs an RPC-native, dense 15 s serving and training
representation. The base signals are already persisted in `pool_timeseries`
(state snapshots plus enriched 15 s activity columns) and
`volume_windows_15s` (swap-driven 15 s windows). A table named
`pool_grid_15s_ml` exists in the schema, but making a persisted grid
canonical is not the lowest-risk path while the contract is still evolving.

## Why Option B

- **Lower operational risk while the contract stabilises.** The dense 15 s
  contract is new and will likely change during the first retraining.
  Option B iterates on semantics by changing the shared SQL, with no schema
  migrations or production write-path changes.
- **No write amplification in production.** The RPC pipeline already runs
  sampling, the reaper, the labeller and volume tracking. Another mandatory
  write path widens the failure surface; Option B keeps the pipeline simple.
- **Parity by code identity.** When training ETL and serving use the same SQL
  query, or one shared Python function wrapping it, drift is structurally
  impossible. Option A's parity depends on manually keeping several writers
  in sync: the live pipeline, backfill and any ad-hoc rebuilds.
- **Acceptable LATERAL join cost.** For `X=60` rows and a well-indexed
  `pool_timeseries`, the query is in effect `O(60)` index seeks per pool
  plus a small scan on `volume_windows_15s`.
- **Option A stays open.** If serving performance becomes a bottleneck after
  deployment, the assembler logic can be promoted to a live writer. The
  Option B work (contract, assembler SQL, parity tests, query performance
  validation) transfers directly.

### Staging validation

An `EXPLAIN (ANALYZE, BUFFERS)` run in staging confirmed index use and
bounded execution time, on an operator-selected pool whose identity is
withheld from this reference release:

- Pool: `<operator-selected-pool>`
- Parameters: `rows=60`, `pt_lookback_hours=6`

The query is safe to re-run; adjust `statement_timeout` as needed:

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

## How Option B works

1. Inputs: `pool_id`, `grid_ts_end` (aligned to a 15 s boundary), `rows=X`
   (default 60) and `pt_lookback_hours` (default 6).
2. Build the `grid_ts` series from `grid_ts_end-(X-1)*15s` to `grid_ts_end`.
3. Join `volume_windows_15s` on `window_start = grid_ts - 15s`.
4. Join `pool_timeseries` with an as-of LATERAL join: the latest row where
   `timestamp <= grid_ts` (ORDER BY DESC, LIMIT 1).
5. Emit explicit staleness and missingness:
   - `state_ts`, `seconds_since_last_state_update`;
   - `quality_flags` (JSONB sources for key fields);
   - `has_swap` and `is_imputed_no_swap`, derived from the chosen swap-count
     proxy chain.

In shadow mode, prediction can fire a best-effort, feature-flagged "dense
frame shadow fetch" to check database readiness without affecting inference
outputs.

Implementation:

- Canonical SQL and time-alignment helper: `helios/database/dense_15s_frame.py`
- DAL entry point: `PredictionDataAccess.get_dense_15s_base_frame()` in
  `helios/database/prediction.py`
- Shadow fetch helper (artifact-free, testable):
  `helios/prediction/dense_frame_shadow.py`
- CLMM exclusion gates for serving candidates: `helios/config.py` +
  `helios/database/prediction.py`
- Index migration (if missing):
  `scripts/migrations/versions/dense_frame_pool_ts_idx_20260120.py`

## Option A and when to promote it

Option A makes a stored table, typically `pool_grid_15s_ml`, the primary
source for training and serving. The live pipeline and backfill writers must
then populate it continuously and correctly.

Reasons to promote to Option A:

- serving performance becomes a bottleneck (p95 query latency, concurrency
  load, DB CPU) even with proper indexing;
- downstream consumers (analytics, batch training, feature stores) need a
  stable precomputed grid and cannot afford on-demand assembly cost;
- strict operational guarantees are needed that dense rows are always
  present, independent of base-table sparsity and sampling behavior.

Why Option A carries more risk early:

- it adds a production write path, with more moving parts and failure modes;
- it needs long-term discipline to keep writers in sync with evolving
  contract semantics;
- backfill and the live pipeline may diverge unless parity testing is
  enforced continuously.

Promotion path from Option B to Option A:

1. Keep the Option B SQL as the single source of truth.
2. Add a periodic writer, or pipeline stage, that materialises the exact
   assembled rows into `pool_grid_15s_ml`.
3. Maintain parity tests comparing stored `pool_grid_15s_ml` rows with
   Option B assembled rows for the same `(pool_id, grid_ts)` pairs.

## Pitfalls

- **Indexing.** As-of LATERAL joins need a composite index on
  `pool_timeseries(pool_address, timestamp DESC)`; without it performance
  can degrade on larger pools.
- **Time alignment.** The frame is meaningful only when `grid_ts_end` is
  snapped to a 15 s boundary.
- **JSONB `quality_flags`.** Treat it as a key/value bag; do not rely on key
  order for equality.
- **Swap joins.** Don't pull `swap_transactions` into serving per-row joins
  by default.

## References

- Not distributed: RFC, Option B plan, Option A plan, trace report, review
  resolution, retro.
- Index migration: `scripts/migrations/versions/dense_frame_pool_ts_idx_20260120.py`
