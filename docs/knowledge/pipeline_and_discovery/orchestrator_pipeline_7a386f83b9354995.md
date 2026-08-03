---
id: 7a386f83b9354995
kind: kb
title: "RPC Orchestrator — Staged Pipeline Architecture (Deep Dive)"
created: 2025-11-25
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: concept
canon_status: current
summary: "Staged decomposition of the 15-second RPC orchestrator: Discovery → SyncState → TxDrain → PoolFetch → Filter → Decimals → Snapshot → Persistence → Canary → Ops."
tags: [pipeline, orchestrator, rpc, helius, staged]
projects: [project_helios]
code_paths:
  - helios/orchestrator/rpc_pipeline_orchestrator.py
  - helios/orchestrator/pipeline/
  - helios/orchestrator/state/
links:
  - rel: see_also
    id: 2e0dd84ba24e46ba
    note: "Parity Mapping — Monolith to Pipeline"
---

# 0. Executive Summary

The RPC orchestrator is refactored into a staged pipeline that runs every 15 seconds. Responsibilities are split into state managers and explicit stages, yielding clearer data flow, easier testing, and better observability while preserving functional parity with the legacy monolith.

Code entry: `helios/orchestrator/rpc_pipeline_orchestrator.py`
Core abstractions:
- Pipeline executor: `helios/orchestrator/pipeline/cycle_pipeline.py`
- Interfaces: `helios/orchestrator/pipeline/interfaces.py`
- State managers: `helios/orchestrator/state/*`
- Stages: `helios/orchestrator/pipeline/stages/*`

# 1. Architectural Overview

## 1.1 Execution Model
Every 15s, the orchestrator:
1) Aligns to the next boundary using `seconds_until_next_boundary(...)`.
2) Builds a `CycleContext` (immutable) with initial metadata.
3) Executes ordered `Stage` objects via `CyclePipeline.execute(ctx)`.
4) Sleeps until the next boundary.

## 1.2 Data Flow (High Level)
```
Discovery → SyncState → TxDrain → PoolFetch → Filter → Decimals → Snapshot → Persistence → Canary → Ops
```

Context fields updated through stages:
- SyncState: `slot`, `slot_time`, `lag_slots`
- TxDrain: `tx_counts`
- PoolFetch: `pools_monitored`
- Filter: `pools_sampled`
- Decimals: `decimals_map`
- Snapshot: `snapshots`
- Persistence: (side effects only)
- Canary: (side effects only)
- Ops: (side effects only; may increment cycle index via `CycleState`)

# 2. State Managers

## 2.1 CycleState (`helios/orchestrator/state/cycle_state.py`)
- Maintains the monotonic cycle index.
- Persistence: `ENABLE_CYCLE_INDEX_PERSISTENCE` controls writing to pipeline state every N cycles (default 10) under key `rpc:cycle_index`.
- Wrap guards: wraps conservatively after a large threshold to avoid unbounded growth while preserving modulo properties.

## 2.2 DecoderProbeCache (`helios/orchestrator/state/decoder_probe_cache.py`)
- Caches decode probe outcome per pool (SUPPORTED | UNSUPPORTED) with TTL on UNSUPPORTED.
- Prevents repeated heavy decoder fetch+parse attempts for unsupported pools.
- Bounded size with simple insertion-order eviction.

## 2.3 DecimalsCache (`helios/orchestrator/state/decimals_cache.py`)
- In-memory cache for SPL token decimals with batched `getMultipleAccounts(..., encoding=jsonParsed)` fallback.
- Uses an `asyncio.Lock` to serialize concurrent fills and avoid storming RPC.
- Bounded size with insertion-order eviction.

# 3. Stages (Detailed)

Each stage implements `Stage.process(ctx) -> CycleContext`, `Stage.manifest`, and has a stable name. Stages may be critical or recoverable; critical failures abort the cycle; recoverable failures log warnings and allow the cycle to proceed.

## 3.1 DiscoveryStage (`stages/discovery_stage.py`)
- Drains `PoolDiscoveryCollector` (basic) and persists to `pool_discovery_log` via `DatabaseHandler.store_pool_discovery_log`.
- Non-critical; absence of discoveries is normal.

## 3.2 SyncStateStage (`stages/sync_stage.py`)
- Updates `SlotTracker` and sets `slot`, `slot_time`, `lag_slots` in context.
- Emits gauge `slot_lag` for parity with legacy dashboards.
- Critical stage: snapshotting depends on sync state.

## 3.3 TxDrainStage (`stages/tx_drain_stage.py`)
- Drains completed 15s transaction buckets from `TransactionCounter`.
- Aggregates per-pool `tx_count` into `ctx.tx_counts`.
- Adaptive drain limits and `max_total` bounds to avoid unbounded loops.
- Emits gauge `monitored_pools`.
- Non-critical: pipeline can proceed with zero counts.

## 3.4 PoolFetchStage (`stages/pool_fetch_stage.py`)
- Reads pools by status (ACTIVE, EARLY_COOLDOWN, LATE_COOLDOWN) from DB.
- Applies quote token whitelist when `MONITOR_ONLY_ALLOWED_QUOTES=true`.
- Sets `ctx.pools_monitored` to immutable `PoolRecord`s.
- Critical: no pools → `StageAbort` (graceful abort).

## 3.5 FilterStage (`stages/filter_stage.py`)
- Uses `SamplingStrategy.should_snapshot(status, cycle_index, is_reference, config)` to choose pools for snapshot.
- Sets `ctx.pools_sampled`.
- Increments `rpc_skipped_snapshots_total{status}` when skipping.
- Critical: failure falls back to sample-all to ensure continuity.

## 3.6 DecimalsStage (`stages/decimals_stage.py`)
- Collects candidate mints from `pools_sampled` and attempts to fill decimals from DB first, then RPC via `DecimalsCache`.
- Merges DB and resolved values, preferring DB > 0; persists newly discovered decimals asynchronously when `ENABLE_DECIMALS_PERSISTENCE=true`.
- Sets `ctx.decimals_map`.
- Non-critical: downstream consumers guard for 0 decimals.

## 3.7 SnapshotStage (`stages/snapshot_stage.py`)
- Builds `PoolContext` using a registry of decoders (AMM/CLMM) and `DecoderProbeCache`.
- Prefetches pool_state + vaults in batches via `getMultipleAccounts(..., encoding=base64)` (3 addresses per pool) with `min_context_slot=ctx.slot`.
- Calls `PoolSnapshotter.tick_with_prefetched(...)` when prefetch available, else `tick(...)`.
- Enriches snapshot dict with `tx_count_15s` and transforms to DB rows via `_to_timeseries_row`.
- Non-critical: snapshot errors inc `rpc_snapshot_errors_total{reason="decode"}` and are skipped.

## 3.8 PersistenceStage (`stages/persistence_stage.py`)
- Enriches snapshots with Volume (15s and 24h) and Unique Trader stats, taking max for `tx_count_15s`.
- Persists rows via DAL `store_pool_timeseries_batch` with `WriteContext(source=RPC_LIVE)`.
- Honors `DRYRUN_PIPELINE` (log-only, no DB writes).
- Schedules flush for Volume and (optionally) Trader windows after success.
- Non-critical: errors are recoverable; persistence retried next cycle as idempotent upsert.

## 3.9 CanaryStage (`stages/canary_stage.py`)
- If the reference pool was included in this cycle's snapshots, updates PriceOracle SOL/USD canary using orientation-aware logic (WSOL/USDC vs USDC/WSOL).
- Non-critical.

## 3.10 OpsMetricsStage (`stages/ops_metrics_stage.py`)
- Updates heartbeat (`last_successful_run_timestamp`) and `pools.last_collection_ts` for pools present in snapshots.
- Advances and persists cycle index via `CycleState`.
- Sends periodic Telegram notifications when enabled.
- Non-critical.

# 4. Pipeline Executor

`CyclePipeline.execute(ctx)`:
- Lazily initializes metrics (histograms for stage and cycle durations; error counters per stage).
- Executes stages in order, enforcing context pre-conditions via stage manifests.
- Error policy:
  - `StageAbort` → debug log and break (graceful abort).
  - `CriticalStageError` → error counter and break (abort cycle).
  - Any other exception → error counter; continue if stage is non-critical, else break.
- Appends `(stage_name, duration)` audit entries to `ctx.audit_trail`.

# 5. Error Handling & Criticality

Critical stages abort the cycle (e.g., SyncState, PoolFetch). Non-critical stages are designed to fail open:
- TxDrain: zero counts are acceptable; recovery next cycle.
- Decimals: consumers guard; backfilled later.
- Snapshot: individual pools may fail without halting the cycle.
- Persistence: idempotent upsert allows safe retry next cycle.
- Discovery/Canary/Ops: optional side effects.

# 6. Observability & Metrics

## 6.1 Counters
- `rpc_snapshots_success_total` — snapshots persisted.
- `rpc_snapshot_errors_total{reason}` — decode/persist errors.
- `rpc_skipped_snapshots_total{status}` — sampling filter.
- Side-meta (DAL): `pipeline_write_meta_total{status}` (from DAL path, not orchestrator).

## 6.2 Gauges
- `slot_lag` — set in SyncStateStage.
- `monitored_pools` — set in TxDrainStage.
- Canary guard: `helios_canary_guard_active`.

## 6.3 Histograms
- `rpc_stage_duration_seconds{stage}` — per-stage timings.
- `rpc_cycle_duration_seconds` — end-to-end cycle time.

## 6.4 Logs
- Structured INFO for persistence summary; WARN on recoverable errors; DEBUG traces for aborts and low-value errors.

# 7. Configuration & Flags

- `ENABLE_VOLUME_TRACKING`, `ENABLE_UNIQUE_TRADERS` — feature gates for collectors.
- `POOL_DISCOVERY_ENABLE`, `POOL_DISCOVERY_AUTO_INSERT` — discovery mode control.
- `ENABLE_DECIMALS_PERSISTENCE` — async persistence of discovered decimals.
- `ENABLE_CYCLE_INDEX_PERSISTENCE` — persist cycle index to pipeline state.
- `ENABLE_SOL_USD_CANARY` — canary ops loop; `CANARY_*` thresholds control guard.
- `DRYRUN_PIPELINE` — persistence dry run (enrichment still runs).
- Bounds: `DECIMALS_CACHE_MAX_SIZE`, `PROBE_CACHE_MAX_SIZE`.

# 8. Performance & Backpressure

- Batch sizes: snapshot prefetch uses `GET_MULTIPLE_ACCOUNTS_BATCH // 3` per batch (3 addresses per pool).
- TxDrain uses adaptive drain limits based on monitored pools.
- Persistence uses DAL bulk insert with idempotent constraints.
- Future (optional): integrate a bounded persistence queue and adaptive sampling if cycle durations exceed SLA.

# 9. Failure Modes & Recovery

- WS fatal disconnect → orchestrator sets `_ws_fatal` and exits loop; background tasks stop; `start_with_retry` used for initial recovery.
- RPC batch failures in snapshot prefetch → fallback to per-pool `tick()`.
- Decimals resolution failures → retry on next cycle; DB-prefilled mapping maintains stability.
- Persistence failure → recoverable; next cycle reattempts; DAL idempotency avoids duplicates.

# 10. Parity Assurance

See Parity Mapping. Legacy gauges (`slot_lag`, `monitored_pools`) are restored in stages. Functional parity was verified for:
- Sampling behavior (Active/Reference always; Early/Late modulo).
- Idempotent upserts and conflict behavior.
- Canary update behavior and guard calculations.
- Cycle index handling and persistence.

# 11. Testing Guidelines

- Unit tests for:
  - `SamplingStrategy.should_snapshot` modulo logic.
  - `DecimalsCache.fill_missing` concurrency and batch behavior.
  - `DecoderProbeCache.should_probe` TTL and size eviction.
  - Stage smoke tests: FilterStage and DecimalsStage minimal process flows.
- Integration tests (DRYRUN mode):
  - Execute N cycles on a fixed pool set; assert counts for sampled, snapshotted, and persisted match expectations.
- Avoid high-cardinality labels in metrics assertions; focus on counters/gauges and histograms.

# 12. Integration Notes

- Orchestrator uses the staged pipeline by default (`rpc_main.py`). `USE_PIPELINE_ORCHESTRATOR` remains available if we reintroduce a legacy toggle.
- Volume/Traders enrichment occurs pre-persist; DAL writes timeseries with `collection_method` derived from `WriteContext` per the source-aware DAL.
- Discovery: enhanced collector manages validation and (optionally) auto-insert; basic discovery drains to `pool_discovery_log` via stage.

# 13. Future Work

- Persistence backpressure queue and adaptive sampling under sustained load.
- Shared 15s window helpers reused more broadly (e.g., in collectors/tests).
- Strengthen types for snapshot rows (TypedDict) to reduce coupling between layers.
- A/B mode: optional flag to run legacy path in parallel (DRYRUN) for 24h metrics comparison.

# 14. FAQ

Q: Does this change DB schemas?
A: No, except the optional `pipeline_write_meta` side‑meta introduced by the DAL work (not orchestrator-bound). Timeseries schema remains unchanged.

Q: Is behavior identical to the previous orchestrator?
A: Yes. Snapshot frequency, sampling rules, decode routing, and persistence semantics are preserved. Observability improved.

Q: Can we disable volume/traders while keeping snapshots?
A: Yes. `ENABLE_VOLUME_TRACKING=false` or `ENABLE_UNIQUE_TRADERS=false` disables respective enrichments and flushes.

Q: What happens on failures in a non-critical stage?
A: The stage logs a warning/counter and the pipeline proceeds with available data; recovery occurs in subsequent cycles.

