---
id: 281c78a3ce41d98e
kind: adr
title: "ADR-057: Separate Exception Module for Class Identity"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 57
decision_status: accepted
summary: "ADR-057 — Separate Exception Module for Class Identity. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-057: Separate Exception Module for Class Identity

**Status:** Accepted

**Context:** Module reload in tests caused exception class identity mismatch breaking pytest.raises() checks.

**Decision:** Move exceptions to separate module:

1. **Central Location:** All exceptions in helios/database/exceptions.py.
2. **Re-export Pattern:** Import and re-export for backward compatibility.
3. **Public API:** Use **all** for clean interface.

**Consequences:**

- **Positive:** Stable class identity across reloads. Zero breaking changes. Cleaner architecture.
- **Negative:** Indirection when tracing definitions. Physical separation from usage.
