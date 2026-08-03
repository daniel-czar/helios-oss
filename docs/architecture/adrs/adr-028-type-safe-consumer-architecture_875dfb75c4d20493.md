---
id: 875dfb75c4d20493
kind: adr
title: "ADR-028: Type-Safe Consumer Architecture"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 28
decision_status: accepted
summary: "ADR-028 — Type-Safe Consumer Architecture. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-028: Type-Safe Consumer Architecture

**Status:** Accepted

**Context:** Dictionary access patterns caused AttributeError exceptions.

**Decision:** Use validated Pydantic models throughout:

1. **Attribute access:** Replace dict access with model attributes
2. **Model flow:** SolscanClient returns Pydantic instances
3. **Explicit conversion:** Use model_dump only when needed

**Consequences:**

- **Positive:** Eliminates AttributeErrors. IDE support. Better maintainability.
- **Negative:** Requires refactoring. Changes familiar patterns.
