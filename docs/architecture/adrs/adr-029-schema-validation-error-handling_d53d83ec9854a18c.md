---
id: d53d83ec9854a18c
kind: adr
title: "ADR-029: Schema Validation Error Handling"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 29
decision_status: accepted
summary: "ADR-029 — Schema Validation Error Handling. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-029: Schema Validation Error Handling

**Status:** Accepted

**Context:** Schema validation introduces new failure modes requiring appropriate handling.

**Decision:** Tiered error handling for validation:

1. **Custom exceptions:** APISchemaValidationError hierarchy
2. **Fail-fast critical:** Single endpoints fail immediately
3. **Degrade batch:** Continue with valid items in batches
4. **Circuit breaker integration:** Validation failures count toward breaker

**Consequences:**

- **Positive:** Precise diagnostics. Maintains operation with partial data.
- **Negative:** Complex error logic. Must categorize failure severity.
