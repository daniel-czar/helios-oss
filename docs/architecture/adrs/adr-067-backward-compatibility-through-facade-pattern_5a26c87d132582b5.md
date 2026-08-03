---
id: 5a26c87d132582b5
kind: adr
title: "ADR-067: Backward Compatibility Through Facade Pattern"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: observability_and_operations
doc_role: reference
canon_status: current
doc_status: final
decision_number: 67
decision_status: accepted
summary: "ADR-067 — Backward Compatibility Through Facade Pattern. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-067: Backward Compatibility Through Facade Pattern

**Status:** Accepted

**Context:** The DatabaseHandler had grown to 3000+ lines as a god object. Refactoring to service-specific DALs was necessary but would require updating hundreds of call sites across the codebase.

**Decision:** Use temporary facade pattern for zero-downtime migration:

1. **Service-Specific DALs:** Create `PipelineDataAccess`, `PredictionDataAccess`, `TradingDataAccess` classes.
2. **Shared `DbCore`:** Single connection pool owner providing base operations.
3. **DatabaseHandler Facade:** Lazy-load new DALs and delegate calls with deprecation warnings.
4. **Incremental Migration:** Update call sites gradually while system remains operational.

**Consequences:**

- **Positive:** Zero breaking changes. Allows incremental migration. Clear service boundaries. Single connection pool maintained.
- **Negative:** Temporary code duplication. Facade adds indirection. Must track migration progress.
