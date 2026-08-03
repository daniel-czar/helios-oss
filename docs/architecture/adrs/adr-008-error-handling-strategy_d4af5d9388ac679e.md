---
id: d4af5d9388ac679e
kind: adr
title: "ADR-008: Error Handling Strategy"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 8
decision_status: accepted
summary: "ADR-008 — Error Handling Strategy. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-008: Error Handling Strategy

**Status:** Accepted

**Context:** API calls and operations can fail. System needs graceful handling to maximize data collection.

**Decision:** Implement tiered error approach:

1. **Retry transient:** Exponential backoff for temporary failures
2. **Circuit breaker:** Stop calls to consistently failing endpoints
3. **Error categories:** Distinguish retryable vs permanent failures
4. **Continue on non-critical:** Proceed with partial data when possible

**Consequences:**

- **Positive:** Resilience against temporary issues. Maximizes partial collection.
- **Negative:** Complex error categorization. Must define critical vs non-critical.
