---
id: b0f708efec9f59c1
kind: adr
title: "ADR-086: RPC Feature Flags for Progressive Rollout"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 86
decision_status: accepted
summary: "ADR-086 — RPC Feature Flags for Progressive Rollout. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-086: RPC Feature Flags for Progressive Rollout

**Status**: Accepted

**Context**: RPC features need safe deployment without affecting existing Solscan-based functionality.

**Decision**: Gate all RPC features behind environment-based configuration flags (ENABLE_VOLUME_TRACKING, etc).

**Consequences**:

- Positive: Safe rollout. Easy rollback. A/B testing capability. Gradual migration from Solscan.
- Negative: Configuration complexity. Multiple code paths to maintain.
