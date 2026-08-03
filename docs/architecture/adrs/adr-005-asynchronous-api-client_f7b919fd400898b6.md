---
id: f7b919fd400898b6
kind: adr
title: "ADR-005: Asynchronous API Client"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 5
decision_status: accepted
summary: "ADR-005 — Asynchronous API Client. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-005: Asynchronous API Client

**Status:** Accepted

**Context:** System needs efficient data fetching for multiple tokens and pools while respecting API rate limits.

**Decision:** Create async client with resilience patterns:

1. **Batch processing:** Use batch endpoints where available
2. **Controlled concurrency:** Semaphore-based request limiting
3. **Error handling:** Exponential backoff and circuit breaker patterns

**Consequences:**

- **Positive:** High throughput for API requests. Graceful degradation on failures.
- **Negative:** Increased code complexity. Harder async debugging.
