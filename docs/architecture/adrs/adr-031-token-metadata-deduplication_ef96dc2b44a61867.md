---
id: ef96dc2b44a61867
kind: adr
title: "ADR-031: Token Metadata Deduplication"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 31
decision_status: accepted
summary: "ADR-031 — Token Metadata Deduplication. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-031: Token Metadata Deduplication

**Status:** Accepted

**Context:** Redundant token fetches caused massive API overconsumption.

**Decision:** Multi-layer deduplication strategy:

1. **Per-run cache:** In-memory cache for one pipeline run
2. **Deferred discovery:** Move metadata fetch from discovery phase
3. **Centralized collection:** Single fetch in orchestrator
4. **Static field hashing:** Cache unchanging fields

**Consequences:**

- **Positive:** Major API reduction. Cleaner separation of concerns.
- **Negative:** More complex orchestration. Discovery can't calculate flags inline.
