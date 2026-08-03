---
id: b78be2991ab71e5e
kind: adr
title: "ADR-084: Orchestrator Pattern for RPC Component Coordination"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 84
decision_status: accepted
summary: "ADR-084 — Orchestrator Pattern for RPC Component Coordination. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-084: Orchestrator Pattern for RPC Component Coordination

**Status**: Accepted

**Context**: Multiple RPC collectors and processors need coordination within 15-second cycles.

**Decision**: Implement RpcPipelineOrchestrator that manages collector lifecycle and coordinates data flow.

**Consequences**:

- Positive: Centralized cycle control. Clean start/stop semantics. Consistent error handling.
- Negative: Single point of failure. All collectors coupled to orchestrator timing.
