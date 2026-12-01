---
id: 2e0dd84ba24e46ba
kind: kb
title: "Parity Mapping — Monolith to Pipeline"
created: 2025-11-25
updated: 2026-12-01
domain: technical
subsystem: research_backfill_and_validation
doc_role: reference
canon_status: current
summary: "Function-by-function parity mapping showing how the original monolithic RpcPipelineOrchestrator was decomposed into staged-pipeline locations."
tags: [parity, mapping, refactor, pipeline, monolith]
projects: [project_helios]
code_paths:
  - helios/orchestrator/
links:
  - rel: see_also
    id: 7a386f83b9354995
    note: "RPC Orchestrator — Staged Pipeline Architecture"
---

# Parity mapping: monolith to pipeline

This table maps each function or block of the original monolithic
`RpcPipelineOrchestrator` to its location in the staged pipeline, described
in @doc[7a386f83b9354995].

| Original function or block | New location | Status and notes |
| :-- | :-- | :-- |
| **Lifecycle and loop** | | |
| `__init__` | `RpcPipelineOrchestrator.__init__` | **Parity.** Now initializes state managers and collectors. |
| `start` | `RpcPipelineOrchestrator.start` | **Parity.** Starts collectors, verifies the reference pool, builds the pipeline. |
| `stop` | `RpcPipelineOrchestrator.stop` | **Parity.** Stops collectors, persists the cycle index. |
| `run` | `RpcPipelineOrchestrator.run` | **Parity.** The main loop calls `self._pipeline.execute()`. |
| `_start_with_retry` | `RpcPipelineOrchestrator._start_with_retry` | **Retained.** Identical logic. |
| `_handle_ws_fatal` | `RpcPipelineOrchestrator._handle_ws_fatal` | **Retained.** Identical logic. |
| `_sleep_until_boundary` | `helios.utils.time_windows` | **Refactored.** Logic extracted to `seconds_until_next_boundary`. |
| **Cycle logic (`_run_cycle`)** | `CyclePipeline.execute` | **Refactored.** Split into the stages below. |
| — *Sync state* | `SyncStateStage.process` | **Parity.** Updates the slot tracker. |
| — *Tx drain* | `TxDrainStage.process` | **Parity.** Drains buckets, adaptive limit. |
| — *Discovery drain* | `DiscoveryStage.process` | **Parity.** Drains the queue, persists logs. |
| — *Fetch pools* (`_get_monitored_pools`) | `PoolFetchStage.process` | **Parity.** Fetches from the DB, applies the quote filter. |
| — *Sampling* (`_should_snapshot`) | `FilterStage` → `SamplingStrategy` | **Parity.** Split-list logic (Active/Ref vs Early/Late). |
| — *Cycle index increment* | `CycleState.next()`, called from `OpsMetricsStage.process` | **Parity.** Monotonic increment; wrap logic preserved. |
| — *Cycle index persist* | `CycleState.persist_if_needed()`, called from `OpsMetricsStage.process` | **Parity.** Checks the interval (10) and persists. |
| **Data preparation** | | |
| `_fetch_decimals_for_pools` | `DecimalsStage` | **Parity.** Fetches from the DB first. |
| `_fill_missing_decimals` | `DecimalsCache.fill_missing` | **Refactored.** Batched RPC logic moved to the cache manager. |
| `_validate_registry` | `SnapshotStage.__init__` | **Refactored.** Registry setup is intrinsic to the stage. |
| `_decode_vaults` | `SnapshotStage._build_pool_contexts` | **Refactored.** Uses `DecoderProbeCache` and registry routing. |
| **Snapshotting** | | |
| `_one` (prefetch batching) | `SnapshotStage._execute_snapshots` | **Parity.** Batched `getMultipleAccounts` + `tick_with_prefetched`. |
| `_to_timeseries_row` | `SnapshotStage._to_timeseries_row` | **Parity.** Maps the result to the DB schema, calculates USD metrics. |
| **Persistence and side effects** | | |
| — *Persist rows* | `PersistenceStage.process` | **Parity.** Calls DAL `store_pool_timeseries_batch` with context. |
| — *Volume enrichment* | `PersistenceStage.process` | **Parity.** Merges volume data into the snapshot before persisting. |
| — *Flush side-collectors* | `PersistenceStage.process` | **Parity.** Spawns async tasks for the Volume/Traders flush. |
| `_update_canary_from_snapshot` | `MultiPoolOracleStage.process` | **Refactored.** A separate canary stage existed first and was removed; the multi-pool oracle stage now updates the canary. |
| **Ops and metrics** | | |
| — *Heartbeat / timestamps* | `OpsMetricsStage.process` | **Parity.** Updates the pipeline-state heartbeat and pool timestamps. |
| — *Notifications* | `OpsMetricsStage.process` | **Parity.** Throttled Telegram alerts. |
| — *Metric: h_cycle* | `CyclePipeline.execute` | **Parity.** Records `helios_rpc_cycle_duration_seconds`. |
| — *Metric: c_skipped_pools* | `FilterStage.process` | **Parity.** Increments the skipped-pools counter. |
| — *Metric: c_snap_ok/err* | `PersistenceStage` / `SnapshotStage` | **Parity.** Increments success and error counters. |
| **Background tasks** | | |
| `_run_lifecycle_processor` | `RpcPipelineOrchestrator._run_lifecycle_processor` | **Retained.** |
| `_execute_lifecycle_once` | `RpcPipelineOrchestrator._run_lifecycle_once` | **Renamed.** |
| `_run_ops_guard_loop` | `RpcPipelineOrchestrator._run_ops_guard_loop` | **Retained.** Persists the SOL/USD oracle state; the divergence guard it once ran was later removed. |

## Metrics

The two legacy gauges are set in stages:

- `g_slot_lag` is set in `SyncStateStage` through a gauge named `slot_lag`.
- `g_monitored_pools` is set in `TxDrainStage` through a gauge named
  `monitored_pools`.

Cycle and stage durations are available as `helios_rpc_cycle_duration_seconds`
and `helios_rpc_stage_duration_seconds{stage}`; the exporter adds the
`helios_rpc_` prefix to the other names above too.

## Configuration and clean-up

- The orchestrator uses the staged pipeline; activating it needs no
  configuration change. No `USE_PIPELINE_ORCHESTRATOR` flag exists in the
  code.
- The refactor was additive. A check for legacy files to prune, such as unused
  collector logic, found none: the collectors are reused.
