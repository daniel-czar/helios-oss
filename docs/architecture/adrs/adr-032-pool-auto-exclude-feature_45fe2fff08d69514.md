---
id: 45fe2fff08d69514
kind: adr
title: "ADR-032: Pool Auto-Exclude Feature"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 32
decision_status: accepted
summary: "ADR-032 — Pool Auto-Exclude Feature. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-032: Pool Auto-Exclude Feature

**Status:** Accepted

**Context:** Many established token pools waste monitoring resources without providing signals.

**Decision:** Optional auto-exclusion via configuration:

1. **Flag-based:** Use `potentially_established` flag
2. **Configuration toggle:** Environment variable control
3. **Direct transition:** Move flagged pools to INACTIVE

**Consequences:**

- **Positive:** Reduced monitoring load. Better signal-to-noise ratio. Configurable rollback.
- **Negative:** May exclude edge cases. Requires backfill for existing pools.
