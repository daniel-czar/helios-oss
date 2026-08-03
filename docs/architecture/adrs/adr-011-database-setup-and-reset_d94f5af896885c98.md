---
id: d94f5af896885c98
kind: adr
title: "ADR-011: Database Setup and Reset"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 11
decision_status: accepted
summary: "ADR-011 — Database Setup and Reset. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-011: Database Setup and Reset

**Status:** Accepted

**Context:** Database schema needs initialization before first run and occasional reset for testing.

**Decision:** Dedicated scripts separate from pipeline:

1. **`db_setup.py`:** Initialize schema once before first run
2. **`db_wipe.py`:** Clear test database while preserving schema

**Consequences:**

- **Positive:** Clear separation from runtime logic. Safe testing approach.
- **Negative:** Manual setup step required. Scripts must stay synchronized with schema.
