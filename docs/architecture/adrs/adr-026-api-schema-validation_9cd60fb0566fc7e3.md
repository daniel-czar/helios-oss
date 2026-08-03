---
id: 9cd60fb0566fc7e3
kind: adr
title: "ADR-026: API Schema Validation"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 26
decision_status: accepted
summary: "ADR-026 — API Schema Validation. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-026: API Schema Validation

**Status:** Accepted

**Context:** Pipeline failed due to mismatches between assumed and actual API structures.

**Decision:** Comprehensive Pydantic validation:

1. **Empirical analysis:** Capture real responses first
2. **Pydantic models:** Validate all API endpoints
3. **Client integration:** Validate immediately after API calls
4. **Forward compatibility:** Allow extra fields

**Consequences:**

- **Positive:** Eliminates schema mismatch failures. Type-safe development. Executable documentation.
- **Negative:** Schema maintenance overhead. Validation performance impact.
