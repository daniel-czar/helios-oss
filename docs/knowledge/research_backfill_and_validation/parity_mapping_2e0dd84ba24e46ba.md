---
id: 2e0dd84ba24e46ba
kind: kb
title: "Parity Mapping — Monolith to Pipeline"
created: 2025-11-25
updated: 2026-05-04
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

# Parity Mapping: Monolith to Pipeline

| **Original Function/Block**              | **New Location**                                   | **Status / Notes**                                           |
| ---------------------------------------- | -------------------------------------------------- | ------------------------------------------------------------ |
| **Lifecycle & Loop**                     |                                                    |                                                              |
| `__init__`                               | `RpcPipelineOrchestrator.__init__`                 | **Parity.** Now initializes State Managers & Collectors.     |
| `start`                                  | `RpcPipelineOrchestrator.start`                    | **Parity.** Starts collectors, verifies reference pool, builds pipeline. |
| `stop`                                   | `RpcPipelineOrchestrator.stop`                     | **Parity.** Stops collectors, persists cycle index.          |
| `run`                                    | `RpcPipelineOrchestrator.run`                      | **Parity.** Main loop now calls `self._pipeline.execute()`.  |
| `_start_with_retry`                      | `RpcPipelineOrchestrator._start_with_retry`        | **Retained.** Identical logic.                               |
| `_handle_ws_fatal`                       | `RpcPipelineOrchestrator._handle_ws_fatal`         | **Retained.** Identical logic.                               |
| `_sleep_until_boundary`                  | `helios.utils.time_windows`                        | **Refactored.** Logic extracted to `seconds_until_next_boundary`. |
| **Cycle Logic (`_run_cycle`)**           | `CyclePipeline.execute`                            | **Refactored.** Logic split into stages below.               |
| — *Sync State*                           | `SyncStateStage.process`                           | **Parity.** Updates slot tracker.                            |
| — *Tx Drain*                             | `TxDrainStage.process`                             | **Parity.** Drains buckets, adaptive limit.                  |
| — *Discovery Drain*                      | `DiscoveryStage.process`                           | **Parity.** Drains queue, persists logs.                     |
| — *Fetch Pools* (`_get_monitored_pools`) | `PoolFetchStage.process`                           | **Parity.** Fetches DB, applies Quote Filter.                |
| — *Sampling* (`_should_snapshot`)        | `FilterStage` → `SamplingStrategy`                 | **Parity.** Split-List logic (Active/Ref vs Early/Late).     |
| — *Cycle Index Increment*                | `CycleState.next()`                                | **Parity.** Monotonic increment, wrap logic preserved.       |
| — *Cycle Index Persist*                  | `CycleState.persist_if_needed()`                   | **Parity.** Checks interval (10) and persists.               |
| **Data Preparation**                     |                                                    |                                                              |
| `_fetch_decimals_for_pools`              | `DecimalsStage`                                    | **Parity.** Fetches from DB first.                           |
| `_fill_missing_decimals`                 | `DecimalsCache.fill_missing`                       | **Refactored.** Batched RPC logic moved to cache manager.    |
| `_validate_registry`                     | `SnapshotStage.__init__`                           | **Refactored.** Registry setup is now intrinsic to the stage. |
| `_decode_vaults`                         | `SnapshotStage._build_pool_contexts`               | **Refactored.** Uses `DecoderProbeCache` and Registry routing. |
| **Snapshotting**                         |                                                    |                                                              |
| `_one` (prefetch batching)               | `SnapshotStage._execute_snapshots`                 | **Parity.** Batched `getMultipleAccounts` + `tick_with_prefetched`. |
| `_to_timeseries_row`                     | `SnapshotStage._to_timeseries_row`                 | **Parity.** Maps result to DB schema, calculates USD metrics. |
| **Persistence & Side Effects**           |                                                    |                                                              |
| — *Persist Rows*                         | `PersistenceStage.process`                         | **Parity.** Calls DAL `store_pool_timeseries_batch` with context. |
| — *Volume Enrichment*                    | `PersistenceStage.process`                         | **Parity.** Merges volume data into snapshot before persist. |
| — *Flush Side-Collectors*                | `PersistenceStage.process`                         | **Parity.** Spawns async tasks for Volume/Traders flush.     |
| `_update_canary_from_snapshot`           | `CanaryStage.process`                              | **Parity.** Updates Oracle if reference pool snapshotted.    |
| **Ops & Metrics**                        |                                                    |                                                              |
| — *Heartbeat / Timestamps*               | `OpsMetricsStage.process`                          | **Parity.** Updates pipeline state heartbeat & pool timestamps. |
| — *Notifications*                        | `OpsMetricsStage.process`                          | **Parity.** Throttled Telegram alerts.                       |
| — *Metric: h_cycle*                      | `CyclePipeline.execute`                            | **Parity.** Records `rpc_cycle_duration_seconds`.            |
| — *Metric: c_skipped_pools*              | `FilterStage.process`                              | **Parity.** Increments counter for skipped pools.            |
| — *Metric: c_snap_ok/err*                | `PersistenceStage` / `SnapshotStage`               | **Parity.** Increments success/error counters.               |
| **Background Tasks**                     |                                                    |                                                              |
| `_run_lifecycle_processor`               | `RpcPipelineOrchestrator._run_lifecycle_processor` | **Retained.** No changes to lifecycle logic.                 |
| `_execute_lifecycle_once`                | `RpcPipelineOrchestrator._execute_lifecycle_once`  | **Retained.** No changes.                                    |
| `_run_ops_guard_loop`                    | `RpcPipelineOrchestrator._run_ops_guard_loop`      | **Retained.** No changes to Canary Guard.                    |

### Observation on Metrics

Two legacy gauges are now covered in stages:

- `g_slot_lag` is set in `SyncStateStage` via a gauge named `slot_lag`.
- `g_monitored_pools` is set in `TxDrainStage` via a gauge named `monitored_pools`.

Cycle and stage durations remain available via `rpc_cycle_duration_seconds` and `rpc_stage_duration_seconds{stage}`.

### Follow-Up Actions / Left to Implement

1. **Delete Legacy Files:** The refactoring plan was additive. Verify if any old files (e.g., unused collector logic) can be pruned. (None found; collectors are reused).
2. **Metric Restoration (Optional):** Re-add `g_slot_lag.set()` in `SyncStateStage` and `g_monitored_pools.set()` in `TxDrainStage` if dashboards rely on them. [n/a, since we do not have active dashboards]
3. **Unit Tests:** The codebase now has testable units (`SamplingStrategy`, `DecimalsCache`). Writing tests for these is the next logical step to lock in stability.
4. **Verify Config:** The orchestrator now uses the staged pipeline by default. The `USE_PIPELINE_ORCHESTRATOR` flag is reserved for rollout control if needed; no change required to activate the pipeline.
