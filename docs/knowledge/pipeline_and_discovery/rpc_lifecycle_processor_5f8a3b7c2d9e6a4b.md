---
id: 5f8a3b7c2d9e6a4b
kind: kb
title: "RPC Lifecycle Processor — Pool State Management"
created: 2025-01-23
updated: 2026-05-04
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
    heading: "3. Core Concepts & Model"
  - id: 5f8a3b7c2d9e6a4b-OP
    key: operations
    heading: "5. Examples & Use Cases"
---

# Knowledge Base – RPC Lifecycle Processor

## 0. Overview

**Summary:**  
The RPC Lifecycle Processor manages pool state transitions (ACTIVE → EARLY_COOLDOWN → LATE_COOLDOWN → INACTIVE) within the RPC Pipeline Orchestrator, enabling autonomous pool lifecycle management without dependency on the legacy Solscan pipeline runner.

**Scope:**  
This KB covers the lifecycle processor's integration into the RPC orchestrator, thread safety considerations, reference pool protection, and operational guidance for monitoring and troubleshooting.

**Non-goals:**  
This KB does not cover the lifecycle transition logic itself (see `lifecycle_module.py`) or the broader three-tier monitoring strategy (see ADR-004).

---

## 1. Definitions & Terminology

- **Lifecycle States** — The four pool monitoring states: ACTIVE (new pools), EARLY_COOLDOWN (90+ min old), LATE_COOLDOWN (8.5+ hr old), INACTIVE (monitoring stopped)
- **Reference Pools** — Critical pools like SOL/USDC used for USD pricing that must never transition to INACTIVE
- **Sidecar Task** — Background asyncio task running alongside the main 15s RPC collection cycle
- **Thread-Safe DAL** — Fresh database connection created per lifecycle run to avoid thread concurrency issues
- **Async/Sync Bridge** — Using `asyncio.to_thread` to run synchronous code without blocking the event loop

---

## 2. Background & Context

Previously, pool lifecycle transitions only occurred in the legacy Solscan-based pipeline orchestrator. When running RPC-only deployments, pools would remain ACTIVE indefinitely, causing:
- Unbounded growth of monitored pools
- Increasing RPC costs over time
- Violation of the "Fresh Pools Only" architecture principle

The RPC Lifecycle Processor solves this by integrating the existing `lifecycle_module` logic directly into the RPC orchestrator as a non-blocking background task.

---

## 3. Core Concepts & Model

### Thread Safety Architecture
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

### Key Invariants
1. **Event Loop Protection**: Lifecycle never blocks the main asyncio event loop
2. **Database Isolation**: Each lifecycle run gets fresh DB connections
3. **Reference Pool Safety**: Configured pools never transition regardless of age
4. **Atomic Updates**: Status changes use conditional WHERE clauses

---

## 4. How It Works (Mechanics)

### Startup Sequence
1. `RpcPipelineOrchestrator.start()` checks `ENABLE_LIFECYCLE_PROCESSOR`
2. If enabled, spawns `_run_lifecycle_processor()` as background task
3. Task runs independently of 15s collection cycles

### Execution Flow (every 60 seconds)
1. **Wake**: Background task wakes from sleep
2. **Thread Spawn**: Creates worker thread via `asyncio.to_thread`
3. **DB Setup**: Worker thread creates fresh `DbCore` + `PipelineDataAccess`
4. **Adapter Creation**: Wraps DAL with `_LifecycleDbAdapter` for reference pool filtering
5. **Transitions**: Calls `process_pool_lifecycle_transitions` with timezone-aware datetime
6. **Metrics**: Updates counters, histogram, and last success gauge
7. **Heartbeat**: Updates `pipeline_state.lifecycle_last_success_timestamp`
8. **Sleep**: Returns to 60s sleep

### Reference Pool Protection
The adapter pattern filters reference pools at the data layer:
```python
class _LifecycleDbAdapter:
    def get_pools_by_status(self, statuses, exclude_reference=False):
        rows = self.pipeline.get_pools_by_status(statuses, exclude_reference=True)
        # Filter out REFERENCE_PRICE_POOLS
        return [r for r in rows if r["pool_address"] not in self._skip]
```

---

## 5. Examples & Use Cases

### Example A: Normal Pool Aging
**Scenario**: New pool created at 14:00  
**Timeline**:
- 14:00 - Pool in ACTIVE state, collected every 15s
- 15:30 - Lifecycle runs, pool is 90 min old → transitions to EARLY_COOLDOWN
- 22:30 - Lifecycle runs, pool is 8.5 hr old → transitions to LATE_COOLDOWN  
- Next day 08:30 - Pool is 18.5 hr old → transitions to INACTIVE

### Example B: Established Pool Exclusion
**Scenario**: ACTIVE pool where both tokens have 1000+ holders  
**Outcome**: When `EXCLUDE_ESTABLISHED_POOLS=true`, pool transitions directly to INACTIVE, skipping cooldown phases

### Example C: Reference Pool Protection
**Scenario**: SOL/USDC pool (58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2) is 30 days old  
**Outcome**: Remains ACTIVE forever as it's in REFERENCE_PRICE_POOLS

---

## 6. Pitfalls & Gotchas

### Critical Issues
- **Missing asyncio.to_thread**: Calling lifecycle directly will block WebSocket heartbeats → disconnections
- **Sharing self.db**: Passing orchestrator's DB connection to thread → corruption/crashes
- **Wrong timezone**: Using naive datetime → comparison errors in lifecycle logic

### Common Mistakes
- **Too frequent cycles**: Setting interval <30s causes unnecessary DB load
- **Forgetting reference pools**: Not setting REFERENCE_PRICE_POOLS → pricing pools go INACTIVE
- **Race with legacy runner**: Running both RPC and legacy lifecycle → double transitions (harmless but wasteful)

### Debugging Tips
- Check `rpc_lifecycle_last_success_timestamp` metric for liveness
- Verify `rpc_lifecycle_errors_total` isn't incrementing
- Use DEBUG logging to see reference pool skips
- Query DB directly: `SELECT pool_address, status, created_time FROM pools WHERE status != 'INACTIVE'`

---

## 7. FAQ

**Q: Why not run lifecycle in the main 15s loop?**  
A: Lifecycle DB operations take 100-500ms. Adding this to the critical path would cause timing drift and potential cycle skips during high load.

**Q: Can I run multiple RPC orchestrators with lifecycle enabled?**  
A: Yes, the atomic DB updates with conditional WHERE clauses prevent race conditions. However, it's wasteful - only one instance needs it enabled.

**Q: What happens if lifecycle processor crashes?**  
A: The supervisor pattern retries 3 times with exponential backoff. After that, it waits for the next 60s interval. The main RPC collection continues unaffected.

**Q: How do I add more reference pools?**  
A: Set `REFERENCE_PRICE_POOLS=pool1,pool2,pool3` (comma-separated). Always include the SOL/USDC pool.

**Q: Why create fresh DB connections per run?**  
A: Python DB drivers like psycopg2 aren't thread-safe. Sharing connections between threads causes segfaults, corrupted results, or deadlocks. Fresh connections eliminate this risk.

---

## 8. References

- Spec: not distributed
- Implementation Retro: not distributed
- Architecture Overview: @doc[da3349d4a7994708]
- ADR-004: Three-Tier Lifecycle
- ADR-055: Async-Sync Bridge Pattern
- ADR-103: Quote Token Monitoring Allowlist
- Code: `helios/orchestrator/rpc_pipeline_orchestrator.py::_run_lifecycle_processor`
- Tests: `tests/test_rpc_lifecycle_integration.py`