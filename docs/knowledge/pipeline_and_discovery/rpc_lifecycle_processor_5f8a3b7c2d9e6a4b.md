---
id: 5f8a3b7c2d9e6a4b
kind: kb
title: "RPC Lifecycle Processor — Pool State Management"
created: 2025-01-23
updated: 2026-11-28
domain: technical
subsystem: pipeline_and_discovery
doc_role: concept
canon_status: current
summary: "How pool lifecycle state is managed inside the RPC pipeline: status transitions (NEW/EARLY/ACTIVE/LATE/INACTIVE), eligibility, and integration with sampling and the reaper."
tags: [pipeline, lifecycle, status, transitions]
projects: [project_helios]
code_paths:
  - helios/lifecycle_module.py
  - helios/orchestrator/pipeline/stages/
anchors:
  - id: 5f8a3b7c2d9e6a4b-CO
    key: concepts
    heading: "Core model"
  - id: 5f8a3b7c2d9e6a4b-OP
    key: operations
    heading: "Examples"
---

# RPC lifecycle processor

The RPC lifecycle processor moves pools through their lifecycle states
(ACTIVE → EARLY_COOLDOWN → LATE_COOLDOWN → INACTIVE) inside the RPC Pipeline
Orchestrator, so pool lifecycle management runs without the legacy Solscan
pipeline runner. It is a sidecar task: a background asyncio task beside the
main 15s RPC collection cycle.

Lifecycle transitions used to run only in the legacy Solscan-based pipeline
orchestrator. In RPC-only deployments pools stayed ACTIVE indefinitely,
which grew the monitored set without bound, raised RPC costs over time and
violated the "Fresh Pools Only" architecture principle. The processor fixes
this by running the existing `lifecycle_module` logic inside the RPC
orchestrator as a non-blocking background task.

This page covers that integration, thread safety, reference pool protection,
monitoring and troubleshooting. The transition logic itself is in
`lifecycle_module.py`; the broader three-tier monitoring strategy is ADR-004.

| State | Meaning |
| :-- | :-- |
| ACTIVE | New pools |
| EARLY_COOLDOWN | 90+ min old |
| LATE_COOLDOWN | 8.5+ hr old |
| INACTIVE | Monitoring stopped |

Reference pools, critical pools such as SOL/USDC used for USD pricing, must
never transition to INACTIVE.

## Core model

```
Main Thread (asyncio event loop)
├── RPC WebSocket handlers (heartbeat critical)
├── 15s collection cycles
└── Spawns: _run_lifecycle_processor task
    └── Every 60s: asyncio.to_thread(...)
        └── Worker Thread (blocking allowed)
            ├── Creates fresh DbCore instance
            ├── Creates fresh PipelineDataAccess
            └── Runs process_pool_lifecycle_transitions
```

Invariants:

1. **Event loop protection.** Lifecycle never blocks the main asyncio event
   loop; synchronous work runs through `asyncio.to_thread`. Lifecycle DB
   operations take 100-500ms, so running them in the main 15s loop was
   rejected: on the critical path they would cause timing drift and
   possible cycle skips under high load.
2. **Database isolation.** Each lifecycle run gets fresh DB connections.
   Python DB drivers such as psycopg2 are not thread-safe; sharing
   connections between threads causes segfaults, corrupted results or
   deadlocks.
3. **Reference pool safety.** Configured pools never transition, whatever
   their age.
4. **Atomic updates.** Status changes use conditional WHERE clauses.

## How it works

At startup:

1. `RpcPipelineOrchestrator.start()` checks `ENABLE_LIFECYCLE_PROCESSOR`.
2. If it is enabled, it spawns `_run_lifecycle_processor()` as a background
   task.
3. The task runs independently of the 15s collection cycles.

Every 60 seconds:

1. **Wake.** The background task wakes from sleep.
2. **Thread spawn.** It creates a worker thread with `asyncio.to_thread`.
3. **DB setup.** The worker thread creates a fresh `DbCore` and
   `PipelineDataAccess`.
4. **Adapter.** It wraps the DAL in `_LifecycleDbAdapter` for reference pool
   filtering.
5. **Transitions.** It calls `process_pool_lifecycle_transitions` with a
   timezone-aware datetime.
6. **Metrics.** It updates the counters, the histogram and the last-success
   gauge.
7. **Heartbeat.** It updates `pipeline_state.lifecycle_last_success_timestamp`.
8. **Sleep.** It returns to its 60s sleep.

If the processor crashes, the supervisor retries 3 times with exponential
backoff, then waits for the next 60s interval. The main RPC collection
continues unaffected.

The adapter filters reference pools at the data layer:

```python
class _LifecycleDbAdapter:
    def get_pools_by_status(self, statuses, exclude_reference=False):
        rows = self.pipeline.get_pools_by_status(statuses, exclude_reference=True)
        # Filter out REFERENCE_PRICE_POOLS
        return [r for r in rows if r["pool_address"] not in self._skip]
```

## Examples

- **Normal aging.** A pool created at 14:00 is ACTIVE and collected every
  15s. At 15:30 it is 90 min old and the next run moves it to
  EARLY_COOLDOWN; at 22:30, 8.5 hr old, to LATE_COOLDOWN; the next day at
  08:30, 18.5 hr old, to INACTIVE.
- **Established pool exclusion.** With `EXCLUDE_ESTABLISHED_POOLS=true`, an
  ACTIVE pool whose tokens both have 1000+ holders moves directly to
  INACTIVE, skipping the cooldown phases.
- **Reference pool.** The SOL/USDC pool
  (58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2) stays ACTIVE forever, even
  at 30 days old, because it is in REFERENCE_PRICE_POOLS.

## Pitfalls

Critical:

- **Missing asyncio.to_thread.** Calling lifecycle directly blocks the
  WebSocket heartbeats and causes disconnections.
- **Sharing self.db.** Passing the orchestrator's DB connection to the
  thread causes corruption or crashes.
- **Wrong timezone.** A naive datetime causes comparison errors in the
  lifecycle logic.

Common mistakes:

- **Too frequent cycles.** An interval <30s adds unnecessary DB load.
- **Forgetting reference pools.** Without REFERENCE_PRICE_POOLS, pricing
  pools go INACTIVE. Set `REFERENCE_PRICE_POOLS=pool1,pool2,pool3`
  (comma-separated) and always include the SOL/USDC pool.
- **Duplicate runners.** Running both RPC and legacy lifecycle causes
  double transitions (harmless but wasteful). Several RPC orchestrators with
  lifecycle enabled are safe, because conditional WHERE clauses prevent
  races, but wasteful: only one instance needs it.

## Debugging

- Check the `rpc_lifecycle_last_success_timestamp` metric for liveness.
- Verify that `rpc_lifecycle_errors_total` is not incrementing.
- Use DEBUG logging to see reference pool skips.
- Query the database directly:
  `SELECT pool_address, status, created_time FROM pools WHERE status != 'INACTIVE'`

## References

- Spec and implementation retro: not distributed
- Architecture Overview: @doc[da3349d4a7994708]
- ADR-004: Three-Tier Lifecycle
- ADR-055: Async-Sync Bridge Pattern
- ADR-103: Quote Token Monitoring Allowlist
- Code: `helios/orchestrator/rpc_pipeline_orchestrator.py::_run_lifecycle_processor`
- Tests: `tests/test_rpc_lifecycle_integration.py`
