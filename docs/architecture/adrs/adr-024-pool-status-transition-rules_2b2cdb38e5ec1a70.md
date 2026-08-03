---
id: 2b2cdb38e5ec1a70
kind: adr
title: "ADR-024: Pool Status Transition Rules"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 24
decision_status: accepted
summary: "ADR-024 — Pool Status Transition Rules. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-024: Pool Status Transition Rules

**Status:** Accepted

**Context:** Need deterministic rules for lifecycle transitions to manage API usage.

**Decision:** Time-based transitions from creation time:

1. **Age-based rules:** Transitions at configured intervals
2. **No reactivation:** Inactive pools stay inactive

**Consequences:**

- **Positive:** Simple deterministic rules. Predictable resource usage.
- **Negative:** Not activity-based. May miss hot old pools or track dead young ones.
