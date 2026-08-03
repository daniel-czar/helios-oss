---
id: d02825ac409a75a7
kind: adr
title: "ADR-014: API Rate Limit Handling"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 14
decision_status: accepted
summary: "ADR-014 — API Rate Limit Handling. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-014: API Rate Limit Handling

**Status:** Accepted

**Context:** Solscan Pro API has rate limits that must be respected to ensure uninterrupted service.

**Decision:** Multi-faceted rate limit strategy:

1. **Batch endpoints:** Use where available
2. **Concurrency control:** Asyncio semaphore limiting
3. **Circuit breaker:** Pause calls after consecutive rate limit errors
4. **Metrics tracking:** Log API calls per run

**Consequences:**

- **Positive:** Reduces rate limit hits. Self-protecting pipeline. Clear visibility into usage.
- **Negative:** No dynamic rate prediction. Severe limiting causes incomplete collection.
