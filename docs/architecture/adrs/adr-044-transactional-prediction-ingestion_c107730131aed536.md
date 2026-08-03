---
id: c107730131aed536
kind: adr
title: "ADR-044: Transactional Prediction Ingestion"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 44
decision_status: accepted
summary: "ADR-044 — Transactional Prediction Ingestion. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-044: Transactional Prediction Ingestion

**Status:** Accepted

**Context:** Trading Service needs concurrent prediction processing without duplicate trades when running multiple workers.

**Decision:** Use SELECT ... FOR UPDATE SKIP LOCKED pattern:

1. **Atomic Claim:** Workers claim predictions with row-level locks in transaction.
2. **Skip Locked:** Other workers skip locked rows, enabling parallel processing.
3. **Short Locks:** Transaction commits after trade lifecycle completes.

**Consequences:**

- **Positive:** Safe horizontal scaling. High throughput. Guaranteed data integrity.
- **Negative:** Requires careful transaction management. Theoretical starvation risk in extreme load.
