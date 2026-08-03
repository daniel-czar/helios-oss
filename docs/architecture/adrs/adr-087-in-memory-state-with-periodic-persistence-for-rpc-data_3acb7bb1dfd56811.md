---
id: 3acb7bb1dfd56811
kind: adr
title: "ADR-087: In-Memory State with Periodic Persistence for RPC Data"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 87
decision_status: accepted
summary: "ADR-087 — In-Memory State with Periodic Persistence for RPC Data. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-087: In-Memory State with Periodic Persistence for RPC Data

**Status**: Accepted

**Context**: RPC pipeline needs to aggregate data over multiple cycles but can't afford database writes every operation.

**Decision**: Maintain state in memory during cycles, persist aggregates periodically via flush_persistence().

**Consequences**:

- Positive: Fast operations. Reduced database load. Efficient aggregation.
- Negative: Potential data loss on crash. Memory growth over time. Complex recovery logic.
- Warning: Requires careful memory management and pruning strategies.
