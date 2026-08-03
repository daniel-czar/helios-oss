---
id: ff010bb55bcd27c6
kind: adr
title: "ADR-004: Pool Lifecycle Management"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 4
decision_status: accepted
summary: "ADR-004 — Pool Lifecycle Management. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-004: Pool Lifecycle Management

**Status:** Accepted

**Context:** Different pools require different collection frequencies based on age to optimize API usage while maintaining data relevance.

**Decision:** Implement three-tier lifecycle system:

1. **ACTIVE:** First configured period - collect every pipeline run
2. **EARLY_COOLDOWN:** Next period - collect at medium frequency
3. **LATE_COOLDOWN:** Final period - collect at low frequency
4. **INACTIVE:** After total monitoring window - no collection

**Consequences:**

- **Positive:** Optimized API usage. High resolution for critical period. Configurable durations.
- **Negative:** Complex state management. Additional transition points to handle.
