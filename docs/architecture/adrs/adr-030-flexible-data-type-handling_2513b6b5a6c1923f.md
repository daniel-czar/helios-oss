---
id: 2513b6b5a6c1923f
kind: adr
title: "ADR-030: Flexible Data Type Handling"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 30
decision_status: accepted
summary: "ADR-030 — Flexible Data Type Handling. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-030: Flexible Data Type Handling

**Status:** Accepted

**Context:** API returns legitimate type variations that should be handled gracefully.

**Decision:** Allow controlled type flexibility:

1. **Union types:** Accept int or float for numeric fields
2. **Pydantic coercion:** Leverage automatic compatible conversions
3. **String preservation:** Keep precision-critical fields as strings

**Consequences:**

- **Positive:** Reduces false validation failures. Handles API evolution.
- **Negative:** May mask data quality issues. Requires careful consideration.
