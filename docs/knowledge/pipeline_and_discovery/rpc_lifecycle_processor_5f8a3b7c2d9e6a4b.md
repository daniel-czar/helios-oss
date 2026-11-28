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
| EARLY_COOLDOWN | 30+ min old (`ACTIVE_DURATION_MINUTES`) |
| LATE_COOLDOWN | 60+ min old (plus `EARLY_COOLDOWN_DURATION_MINUTES`) |
| INACTIVE | 61+ min old (plus `LATE_COOLDOWN_DURATION_MINUTES`); monitoring stopped |

The three durations are fixed in `helios/config.py` (30, 30 and 1 minutes).
No env variable changes them.

A pool with an unexpired boost key `boost:<pool_address>` in
`pipeline_state` does not age: when a transition is due, the processor sets
ACTIVE instead (`OPEN_POSITION_STATE_FLOOR`). A confirmed BUY sets the boost
to expire 60 minutes after the buy (`POSITION_BOOST_TTL_MINUTES`); a sale
moves the expiry to 15 minutes after the sale
(`POSITION_CLOSE_GRACE_PERIOD_MINUTES`). These constants are in
`helios/constants.py`.

Reference pools, critical pools such as SOL/USDC used for USD pricing, must
never transition to INACTIVE.

## Core model

```
Main Thread (asyncio event loop)
├── RPC WebSocket handlers (heartbeat critical)
├── 15s collection cycles
└── Spawns: _run_lifecycle_processor task
    └── Every LIFECYCLE_INTERVAL_SECONDS (default 60): _run_lifecycle_once
        └── await process_pool_lifecycle_transitions
            └── blocking DB calls run through asyncio.to_thread
```

Invariants:

1. **Event loop protection.** The transition logic does not block the main
   asyncio event loop; its synchronous DB work runs through
   `asyncio.to_thread`. Lifecycle DB operations take 100-500ms, so running
   them in the main 15s loop was rejected: on the critical path they would
   cause timing drift and possible cycle skips under high load.
2. **Database access.** Each lifecycle run reuses the orchestrator's
   `PipelineDataAccess`; `process_pool_lifecycle_transitions` sends its
   blocking DB calls to worker threads with `asyncio.to_thread`.
3. **Reference pool safety.** Pools flagged `is_reference_pool` never
   transition, whatever their age.
4. **Atomic updates.** Status changes use conditional WHERE clauses.

## How it works

At startup:

1. `RpcPipelineOrchestrator.start()` checks `ENABLE_LIFECYCLE_PROCESSOR`.
2. If it is enabled, it spawns `_run_lifecycle_processor()` as a background
   task.
3. The task runs independently of the 15s collection cycles.

Every `LIFECYCLE_INTERVAL_SECONDS` (default 60):

1. **Skip set.** `_run_lifecycle_processor` reads the ACTIVE and
   LATE_COOLDOWN pools and keeps those flagged `is_reference_pool` as the
   set of addresses to skip. This one read runs on the event loop, without
   `asyncio.to_thread`.
2. **Adapter.** `_run_lifecycle_once` wraps the DAL in
   `_LifecycleDbAdapter` for reference pool filtering.
3. **Transitions.** It awaits `process_pool_lifecycle_transitions` with a
   timezone-aware datetime.
4. **Sleep.** The task sleeps for the interval and repeats.

If a run raises, the task logs the error and tries again after the next
interval. The main RPC collection continues unaffected.

The adapter filters reference pools at the data layer:

```python
class _LifecycleDbAdapter:
    def get_pools_by_status(self, statuses, exclude_reference=False):
        rows = self.pipeline.get_pools_by_status(statuses, exclude_reference=True)
        # Filter out the skip set (reference pools)
        return [r for r in rows if r["pool_address"] not in self._skip]
```

## Examples

- **Normal aging.** A pool created at 14:00 is ACTIVE and collected every
  15s. At 14:30 it is 30 min old and the next run moves it to
  EARLY_COOLDOWN; at 15:00, 60 min old, to LATE_COOLDOWN; at 15:01, 61 min
  old, to INACTIVE.
- **Established pool exclusion.** With `EXCLUDE_ESTABLISHED_POOLS=true`, an
  ACTIVE pool flagged `potentially_established` moves directly to INACTIVE,
  skipping the cooldown phases. When `TOKEN_AGE_USE_RESOLVED_RISK_MINT` is
  on (the default), the pool also needs `pair_role_version` 1, a
  `main_token_mint` other than USDC, USD1 or WSOL, and a cached token age at
  or above `TOKEN_AGE_THRESHOLD_DAYS`.
- **Reference pool.** The SOL/USDC pool
  (58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2) stays ACTIVE forever, even
  at 30 days old, because its `is_reference_pool` flag is set.

## Pitfalls

Critical:

- **Missing asyncio.to_thread.** Calling lifecycle directly blocks the
  WebSocket heartbeats and causes disconnections.
- **Wrong timezone.** A naive datetime causes comparison errors in the
  lifecycle logic.

Common mistakes:

- **Too frequent cycles.** An interval <30s adds unnecessary DB load.
- **Forgetting reference pools.** A pricing pool without
  `is_reference_pool=true` ages to INACTIVE like any other pool. Set the
  flag with the reference pool migration for SOL/USDC and with the oracle
  committee migrations for the other committee pools
  (@doc[669d4b2a3cd34443]).
- **Duplicate runners.** Running both RPC and legacy lifecycle causes
  double transitions (harmless but wasteful). Several RPC orchestrators with
  lifecycle enabled are safe, because conditional WHERE clauses prevent
  races, but wasteful: only one instance needs it.

## Debugging

- Check the log for "Starting pool lifecycle processing." and for
  "Lifecycle processor error" lines. The processor exports no Prometheus
  metrics and writes no heartbeat row.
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
