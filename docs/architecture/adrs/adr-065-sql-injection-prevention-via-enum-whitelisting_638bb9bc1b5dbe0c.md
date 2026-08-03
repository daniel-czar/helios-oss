---
id: 638bb9bc1b5dbe0c
kind: adr
title: "ADR-065: SQL Injection Prevention via Enum Whitelisting"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: observability_and_operations
doc_role: reference
canon_status: current
doc_status: final
decision_number: 65
decision_status: accepted
summary: "ADR-065 — SQL Injection Prevention via Enum Whitelisting. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-065: SQL Injection Prevention via Enum Whitelisting

**Status:** Accepted

**Context:** The `update_pool_status_with_condition()` function was concatenating SQL strings, creating a potential SQL injection vulnerability. While only hardcoded values were used, the pattern invited future misuse.

**Decision:** Replace string concatenation with enum-based whitelisting:

1. **`PoolStatusUpdateCondition` Enum:** Define allowed SQL fragments as enum values.
2. **Rejection of Dynamic SQL:** Function only accepts enum values, never raw strings.
3. **Backward Compatibility:** Map existing string calls to enum values via normalization.
4. **Pattern for Future:** Establish enum-based approach for any dynamic SQL construction.

**Consequences:**

- **Positive:** Eliminates SQL injection vulnerability class. Self-documenting allowed conditions. Type-safe at compile time.
- **Negative:** Less flexible than dynamic SQL. Requires code changes to add new conditions.
