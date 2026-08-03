---
id: deadaaa6b63ec0fc
kind: adr
title: "ADR-053: Modular Service-Oriented Data Access Layer"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 53
decision_status: accepted
summary: "ADR-053 — Modular Service-Oriented Data Access Layer. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-053: Modular Service-Oriented Data Access Layer

**Status:** Accepted

**Context:** DatabaseHandler became 3000+ line god object violating single responsibility and hindering development.

**Decision:** Decompose into service-oriented DAL:

1. **DbCore:** Manages shared connection pool and base operations.
2. **Service DALs:** PipelineDataAccess, PredictionDataAccess, TradingDataAccess.
3. **Facade Pattern:** DatabaseHandler becomes deprecation facade for migration.

**Consequences:**

- **Positive:** Enforces service boundaries. Improved testability. Shared connection pool.
- **Negative:** More boilerplate. Requires migration discipline.
