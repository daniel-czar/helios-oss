---
id: fc7ef6f815526069
kind: adr
title: "ADR-055: Hybrid Concurrency Model for Synchronous Libraries"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 55
decision_status: accepted
summary: "ADR-055 — Hybrid Concurrency Model for Synchronous Libraries. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-055: Hybrid Concurrency Model for Synchronous Libraries

**Status:** Accepted

**Context:** System uses asyncio but critical dependencies (psycopg2, scikit-learn) are synchronous and would block event loop.

**Decision:** Use asyncio.to_thread() as standard bridge:

1. **Wrap Blocking Calls:** All synchronous operations wrapped in to_thread.
2. **Database Bridge:** DAL provides async wrappers for psycopg2.
3. **ML Bridge:** Prediction workers use to_thread for inference.
4. **Shared Thread Pool:** Single ThreadPoolExecutor managed by event loop.

**Consequences:**

- **Positive:** Preserves responsiveness. Enables best-in-class libraries. Standardized pattern.
- **Negative:** Threading overhead. Requires identifying all blocking calls.
