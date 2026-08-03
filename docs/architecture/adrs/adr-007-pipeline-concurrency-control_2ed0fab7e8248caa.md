---
id: 2ed0fab7e8248caa
kind: adr
title: "ADR-007: Pipeline Concurrency Control"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 7
decision_status: accepted
summary: "ADR-007 — Pipeline Concurrency Control. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-007: Pipeline Concurrency Control

**Status:** Accepted

**Context:** Pipeline runs frequently and execution might exceed interval, causing overlapping runs.

**Decision:** Implement database-backed locking:

1. **Database flag:** Store lock status in `pipeline_state`
2. **Lock timeout:** Prevent orphaned locks with timeout mechanism

**Consequences:**

- **Positive:** Prevents data corruption. Avoids duplicate collection. Cloud-friendly approach.
- **Negative:** Skipped runs if execution exceeds interval. Complex timeout handling required.
