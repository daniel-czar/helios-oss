---
id: c844f95c6cf51003
kind: adr
title: "ADR-016: Database Testing Approach"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 16
decision_status: accepted
summary: "ADR-016 — Database Testing Approach. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-016: Database Testing Approach

**Status:** Accepted

**Context:** Need reliable database testing without risking production data.

**Decision:** Separate test database instance:

1. **Dedicated test instance:** Separate PostgreSQL on Render
2. **Exclusive targeting:** `db_wipe.py` only targets test database

**Consequences:**

- **Positive:** Complete isolation from production. Safe frequent resets. Same technology stack.
- **Negative:** Additional instance cost. Two sets of credentials to manage.
