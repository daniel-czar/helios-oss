---
id: b2b3a009fb3eb078
kind: adr
title: "ADR-125: Per‑Status Sampling Strategy (Split‑List)"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 125
decision_status: accepted
summary: "ADR-125 — Per‑Status Sampling Strategy (Split‑List). Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-125: Per‑Status Sampling Strategy (Split‑List)

**Status:** Accepted

**Context:** Snapshotting every monitored pool each 15‑second cycle can exceed SLA as pool counts grow. WebSocket monitoring should remain broad; HTTP snapshots can be sampled by lifecycle status without losing essential coverage.

**Decision:** Implement per‑status sampling in the Filter stage.

1. Maintain WS subscriptions for all quote‑allowed pools; apply quote allow‑list when enabled.
2. Snapshot selection: ACTIVE always; EARLY every N cycles; LATE every M cycles; always include the reference pool; fallback to sample‑all on filter failure.
3. Persist and advance `CycleState` to keep sampling cadence stable across restarts; expose configs `ENABLE_PER_STATUS_SAMPLING`, `SAMPLE_EARLY_EVERY_N`, `SAMPLE_LATE_EVERY_M`.
4. Observability: increment `rpc_skipped_snapshots_total{status}`; maintain `monitored_pools` gauge; stage/cycle histograms verify SLA adherence.

**Consequences:**

- Positive: Keeps cycles within SLA, retains high‑value coverage, predictable cadence, measurable impact.
- Negative: Sampling bias risk; requires parity checks and periodic validation; slightly higher pipeline complexity.
