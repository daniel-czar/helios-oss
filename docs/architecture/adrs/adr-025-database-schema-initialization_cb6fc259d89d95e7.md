---
id: cb6fc259d89d95e7
kind: adr
title: "ADR-025: Database Schema Initialization"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 25
decision_status: accepted
summary: "ADR-025 — Database Schema Initialization. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-025: Database Schema Initialization

**Status:** Accepted

**Context:** Schema must be initialized before first pipeline run.

**Decision:** Dedicated setup script:

1. **`db_setup.py`:** Create tables if not exist
2. **Manual execution:** Run once before first pipeline run

**Consequences:**

- **Positive:** Clear separation of concerns. Simple deployment process.
- **Negative:** Manual step required. Must maintain script sync with schema.
