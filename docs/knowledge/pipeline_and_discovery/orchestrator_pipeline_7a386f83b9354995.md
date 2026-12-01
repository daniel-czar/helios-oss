---
id: 7a386f83b9354995
kind: kb
title: "RPC Orchestrator — Staged Pipeline Architecture (Deep Dive)"
created: 2025-11-25
updated: 2026-12-01
domain: technical
subsystem: pipeline_and_discovery
doc_role: concept
canon_status: current
summary: "Staged decomposition of the 15-second RPC orchestrator: SyncState → TxDrain → Discovery → PoolFetch → SideCollectorSync → Filter → Decimals → Snapshot → Persistence → MLGrid → MultiPoolOracle → OpsMetrics."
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

# RPC orchestrator staged pipeline

The RPC orchestrator runs a staged pipeline every 15 seconds. Its work is
split into state managers and explicit stages, for a clearer data flow,
easier testing and better observability, with functional parity with the
legacy monolith.

- Code entry: `helios/orchestrator/rpc_pipeline_orchestrator.py`
- Pipeline executor: `helios/orchestrator/pipeline/cycle_pipeline.py`
- Interfaces: `helios/orchestrator/pipeline/interfaces.py`
- State managers: `helios/orchestrator/state/*`
- Stages: `helios/orchestrator/pipeline/stages/*`

## Execution model

Every 15s, the orchestrator:

1) Aligns to the next boundary using `seconds_until_next_boundary(...)`.
2) Builds a `CycleContext` (immutable) with initial metadata.
3) Executes ordered `Stage` objects via `CyclePipeline.execute(ctx)`.
4) Sleeps until the next boundary.

`_build_pipeline` in `helios/orchestrator/rpc_pipeline_orchestrator.py`
constructs the stages in this order:

```
SyncState → TxDrain → Discovery → PoolFetch → SideCollectorSync → Filter → Decimals → Snapshot → Persistence → MLGrid → MultiPoolOracle → OpsMetrics
```

This page does not describe SideCollectorSync, MLGrid or MultiPoolOracle.
Context fields set by the stages it describes:

- SyncState: `slot`, `slot_time`, `lag_slots`
- TxDrain: `tx_counts`
- PoolFetch: `pools_monitored`
- Filter: `pools_sampled`
- Decimals: `decimals_map`
- Snapshot: `snapshots`
- Persistence: (side effects only)
- Ops: (side effects only; may increment cycle index via `CycleState`)

On a WS fatal disconnect the orchestrator sets `_ws_fatal` and exits its
loop, and the background tasks stop; `start_with_retry` handles initial
recovery.

## State managers

- **CycleState** (`helios/orchestrator/state/cycle_state.py`) keeps the
  monotonic cycle index. `ENABLE_CYCLE_INDEX_PERSISTENCE` controls writing
  it to pipeline state every N cycles (default 10) under the key
  `rpc:cycle_index`. It wraps conservatively after a large threshold to
  avoid unbounded growth while preserving modulo properties.
- **DecoderProbeCache** (`helios/orchestrator/state/decoder_probe_cache.py`)
  caches the decode probe outcome per pool (SUPPORTED | UNSUPPORTED), with a
  TTL on UNSUPPORTED, so unsupported pools do not repeat heavy decoder
  fetch-and-parse attempts. Bounded, with simple insertion-order eviction.
- **DecimalsCache** (`helios/orchestrator/state/decimals_cache.py`) caches
  SPL token decimals in memory, with a batched
  `getMultipleAccounts(..., encoding=jsonParsed)` fallback. An `asyncio.Lock`
  serialises concurrent fills to avoid storming RPC. Bounded, with
  insertion-order eviction.

## Stages

Each stage implements `Stage.process(ctx) -> CycleContext` and
`Stage.manifest`, and has a stable name. A critical failure aborts the
cycle; a recoverable failure logs a warning and the cycle proceeds with the
data it has, recovering in later cycles.

### SyncStateStage (`stages/sync_stage.py`)

Updates `SlotTracker` and sets `slot`, `slot_time` and `lag_slots`. Emits
the gauge `slot_lag` for parity with legacy dashboards. Critical:
snapshotting depends on sync state.

### TxDrainStage (`stages/tx_drain_stage.py`)

Drains completed 15s transaction buckets from `TransactionCounter` and
aggregates per-pool `tx_count` into `ctx.tx_counts`. Adaptive drain limits,
based on the monitored pools, and `max_total` bounds avoid unbounded loops.
Emits the gauge `monitored_pools`. Non-critical: the pipeline can proceed
with zero counts and recovers next cycle.

### DiscoveryStage (`stages/discovery_stage.py`)

Drains `PoolDiscoveryCollector` (basic) and persists to `pool_discovery_log`
via `DatabaseHandler.store_pool_discovery_log`. The enhanced collector does
its own validation and, optionally, auto-insert. Non-critical; no
discoveries is normal.

### PoolFetchStage (`stages/pool_fetch_stage.py`)

Reads pools by status (ACTIVE, EARLY_COOLDOWN, LATE_COOLDOWN) from the DB,
applies the quote token whitelist when `MONITOR_ONLY_ALLOWED_QUOTES=true`,
and sets `ctx.pools_monitored` to immutable `PoolRecord`s. Critical: no
pools → `StageAbort` (graceful abort).

### FilterStage (`stages/filter_stage.py`)

Uses `SamplingStrategy.should_snapshot(status, cycle_index, is_reference, config)`
to choose the pools to snapshot, sets `ctx.pools_sampled`, and increments
`skipped_snapshots_total{status}` for each skip. Critical: on failure
it falls back to sample-all to ensure continuity.

### DecimalsStage (`stages/decimals_stage.py`)

Collects candidate mints from `pools_sampled` and fills decimals from the
DB first, then RPC via `DecimalsCache`. Merges DB and resolved values,
preferring DB > 0, and persists newly discovered decimals asynchronously
when `ENABLE_DECIMALS_PERSISTENCE=true`. Sets `ctx.decimals_map`.
Non-critical: downstream consumers guard for 0 decimals, missing values are
backfilled later, and a failed resolution is retried next cycle while the
DB-prefilled mapping keeps values stable.

### SnapshotStage (`stages/snapshot_stage.py`)

Builds `PoolContext` from a registry of decoders (AMM/CLMM) and
`DecoderProbeCache`. Prefetches pool_state and vaults in batches via
`getMultipleAccounts(..., encoding=base64)` with `min_context_slot=ctx.slot`:
3 addresses per pool, so `GET_MULTIPLE_ACCOUNTS_BATCH // 3` pools per
batch. Calls `PoolSnapshotter.tick_with_prefetched(...)` when the prefetch
is available, else `tick(...)`; a failed batch falls back to per-pool
`tick()`. Adds `tx_count_15s` to each snapshot dict and turns it into a DB
row via `_to_timeseries_row`. Non-critical: a snapshot error increments
`snapshot_errors_total{reason="decode"}` and that pool is skipped.

### PersistenceStage (`stages/persistence_stage.py`)

Enriches snapshots with Volume (15s and 24h) and Unique Trader stats. The
15s volume is written only when the volume calculator's current window is
the cycle's window (`window_15s_anchor(ctx.slot_time)`, as in
`MLGridStage`), and `tx_count_15s` then takes the max of the counter and
the calculator's swap count. Otherwise the 15s volume fields are 0 and
`tx_count_15s` keeps the counter's value. Persists rows via the DAL
`store_pool_timeseries_batch` with `WriteContext(source=RPC_LIVE)`, a bulk
insert with idempotent constraints. Honours `DRYRUN_PIPELINE` (log-only, no
DB writes). After success, schedules the flush for the Volume and
(optionally) Trader windows. Non-critical: the next cycle retries, and the
idempotent upsert avoids duplicates.

### Canary update

The pipeline has no separate canary stage. `MultiPoolOracleStage`
(`stages/multi_pool_oracle_stage.py`) updates the PriceOracle SOL/USD
canary through `PriceOracle.update_canary`, and a failed update does not
fail the stage.

### OpsMetricsStage (`stages/ops_metrics_stage.py`)

Updates the heartbeat (`last_successful_run_timestamp`) and
`pools.last_collection_ts` for pools present in snapshots, advances and
persists the cycle index via `CycleState`, and sends periodic Telegram
notifications when enabled. Non-critical.

## Pipeline executor

`CyclePipeline.execute(ctx)`:

- Lazily initialises metrics (histograms for stage and cycle durations;
  error counters per stage).
- Executes the stages in order, enforcing context preconditions via the
  stage manifests.
- Error policy:
  - `StageAbort` → debug log and break (graceful abort).
  - `CriticalStageError` → error counter and break (abort cycle).
  - Any other exception → error counter; continue if the stage is
    non-critical, else break.
- Appends `(stage_name, duration)` audit entries to `ctx.audit_trail`.

## Observability

- `MetricsFactory` registers the metric names below with the prefix
  `helios_rpc_` (for example `helios_rpc_slot_lag`); a name that already
  starts with `helios_`, such as the ops-loop metrics
  `helios_sol_usd_divergence_pct` and `helios_sol_usd_unavailable_total`,
  keeps its full name.
- Counters: `snapshots_success_total` (snapshots persisted),
  `snapshot_errors_total{reason}` (decode/persist errors),
  `skipped_snapshots_total{status}` (sampling filter) and the ops-loop
  counter `helios_sol_usd_unavailable_total` (loop cycles without a fresh
  canary).
- DAL counters: the orchestrator attaches the `rpc` factory to `DbCore`, so
  `PipelineDataAccess` emits `dal_writes_total{table,source}` and
  `dal_conflicts_total{table,source}` for `pool_timeseries` writes, and
  `dal_dedup_dropped_total{table,source}` for duplicate `swap_transactions`
  rows, which the RPC process writes only with
  `PERSIST_INDIVIDUAL_SWAPS=true` (default false).
  `pipeline_write_meta_total{status}` needs write meta, which the RPC
  process does not enable. `ReaperDataAccess` reads the same factory when it
  emits `pools_reaped_total{reason}` and, in reaper dry run only, the gauge
  `reaper_candidates`.
- Gauges: `slot_lag` (SyncStateStage), `monitored_pools` (TxDrainStage),
  and the ops-loop gauge `helios_sol_usd_divergence_pct`, which is always 0.
- Histograms: `stage_duration_seconds{stage}` (per-stage timings),
  `cycle_duration_seconds` (end-to-end cycle time).
- Logs: structured INFO for the persistence summary, WARN on recoverable
  errors, DEBUG traces for aborts and low-value errors.

## Configuration

- `ENABLE_VOLUME_TRACKING`, `ENABLE_UNIQUE_TRADERS`: feature gates for the
  collectors. `ENABLE_VOLUME_TRACKING=false` or `ENABLE_UNIQUE_TRADERS=false`
  disables that enrichment and its flushes while snapshots continue.
- `POOL_DISCOVERY_ENABLE`, `POOL_DISCOVERY_AUTO_INSERT`: discovery mode.
- `ENABLE_DECIMALS_PERSISTENCE`: async persistence of discovered decimals.
- `ENABLE_CYCLE_INDEX_PERSISTENCE`: persist the cycle index to pipeline
  state.
- `ENABLE_SOL_USD_CANARY`: starts the ops loop that writes the
  `sol_usd_oracle_*` state to `pipeline_state`.
- `DRYRUN_PIPELINE`: persistence dry run (enrichment still runs).
- Bounds: `DECIMALS_CACHE_MAX_SIZE`, `PROBE_CACHE_MAX_SIZE`.

## Parity and integration

- **Parity.** See Parity Mapping. The legacy gauges (`slot_lag`,
  `monitored_pools`) are restored in stages. Functional parity was verified
  for sampling behaviour (Active/Reference always; Early/Late modulo),
  idempotent upserts and conflict behaviour, canary update behaviour and
  guard calculations, and cycle index handling and persistence. Snapshot
  frequency, sampling rules, decode routing and persistence semantics are
  preserved.
- **Schema.** No DB schema changes, except the optional
  `pipeline_write_meta` side-meta introduced by the DAL work (not
  orchestrator-bound); the timeseries schema is unchanged.
- **Entry point.** `helios/orchestrator/rpc_main.py` starts the staged
  pipeline. No `USE_PIPELINE_ORCHESTRATOR` toggle exists in the code.
- **Enrichment.** Volume and trader enrichment runs before persistence; the
  DAL writes timeseries with `collection_method` derived from `WriteContext`,
  per the source-aware DAL.

## Testing

- Unit tests: `SamplingStrategy.should_snapshot` modulo logic,
  `DecimalsCache.fill_missing` concurrency and batch behaviour,
  `DecoderProbeCache.should_probe` TTL and size eviction, and FilterStage
  and DecimalsStage minimal process-flow smoke tests.
- Integration tests (DRYRUN mode): run N cycles on a fixed pool set and
  assert that the sampled, snapshotted and persisted counts match.
- In metrics assertions, avoid high-cardinality labels; focus on counters,
  gauges and histograms.

## Future work

- A bounded persistence (backpressure) queue and adaptive sampling, if cycle
  durations exceed the SLA under sustained load.
- Shared 15s window helpers reused more broadly (e.g., in collectors and
  tests).
- Stronger types for snapshot rows (TypedDict) to reduce coupling between
  layers.
- A/B mode: an optional flag to run the legacy path in parallel (DRYRUN) for
  a 24h metrics comparison.
