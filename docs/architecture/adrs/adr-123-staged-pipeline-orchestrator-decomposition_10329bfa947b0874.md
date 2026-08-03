---
id: 10329bfa947b0874
kind: adr
title: "ADR-123: Staged Pipeline Orchestrator Decomposition"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 123
decision_status: accepted
summary: "ADR-123 — Staged Pipeline Orchestrator Decomposition. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-123: Staged Pipeline Orchestrator Decomposition

**Status:** Accepted

**Context:** The RPC orchestrator evolved into a large monolith mixing discovery, sync, decoding, snapshotting, persistence, ops, and metrics. This coupling increased cognitive load, impeded testing, and obscured error boundaries, even as functional parity needed to be preserved.

**Decision:** Decompose the orchestrator into a staged pipeline executed by `CyclePipeline`.

1. Ordered stages: Discovery → SyncState → TxDrain → PoolFetch → Filter → Decimals → Snapshot → Persistence → Canary → Ops.
2. Immutable `CycleContext` flows through stages; manifests declare preconditions and required fields.
3. Error policy: critical stages abort the cycle; non‑critical stages fail open with counters and continue.
4. State managers: `CycleState` (monotonic index with periodic persistence), `DecoderProbeCache` (TTL outcomes), `DecimalsCache` (DB‑first resolution; batched RPC).
5. Observability: `rpc_stage_duration_seconds{stage}`, `rpc_cycle_duration_seconds`; counters for snapshot success/errors and skipped; parity gauges `slot_lag` and `monitored_pools`; per‑cycle audit trail of stage timings.
6. Background tasks (lifecycle processor, SOL/USD canary guard) retained, decoupled from stage execution.

**Consequences:**

- Positive: Clear boundaries, improved testability, stable parity, stronger metrics and failure isolation.
- Negative: More modules and wiring; requires maintenance of stage contracts and state managers.
