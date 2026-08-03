---
id: 949594ed6417ab5a
kind: adr
title: "ADR-085: Separate Collectors for Different Data Types"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 85
decision_status: accepted
summary: "ADR-085 — Separate Collectors for Different Data Types. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-085: Separate Collectors for Different Data Types

**Status**: Accepted

**Context**: Different data types (prices, transactions, volumes) have different collection patterns in RPC pipeline.

**Decision**: Implement separate collector classes (Snapshotter, TxCounter, VolumeCollector) managed by orchestrator.

**Consequences**:

- Positive: Single responsibility per collector. Independent testing. Selective enable/disable.
- Negative: Potential duplicate work. More complex orchestration. Multiple WebSocket subscriptions.
