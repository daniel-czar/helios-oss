---
id: 80c9f099215ed66e
kind: adr
title: "ADR-049: Decoupled Database Migration Service"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 49
decision_status: accepted
summary: "ADR-049 — Decoupled Database Migration Service. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-049: Decoupled Database Migration Service

**Status:** Accepted

**Context:** Containerized services starting concurrently could connect before schema exists, causing startup failures.

**Decision:** Dedicated migrations service in docker-compose:

1. **Separate Service:** Runs alembic upgrade head.
2. **Dependency Chain:** Apps wait for service_completed_successfully.
3. **Health Prerequisite:** Migrations wait for postgres healthy status.

**Consequences:**

- **Positive:** Eliminates startup race conditions. Automated schema deployment. Clear separation of concerns.
- **Negative:** Slightly slower stack startup.
