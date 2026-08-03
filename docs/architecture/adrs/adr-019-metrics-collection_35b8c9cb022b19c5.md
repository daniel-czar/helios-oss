---
id: 35b8c9cb022b19c5
kind: adr
title: "ADR-019: Metrics Collection"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 19
decision_status: accepted
summary: "ADR-019 — Metrics Collection. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-019: Metrics Collection

**Status:** Accepted

**Context:** Need visibility into pipeline performance for health monitoring and ML preparation.

**Decision:** Track focused operational metrics:

1. **Operational:** Run duration, API calls, errors
2. **Discovery:** New pools and tokens found
3. **Collection:** Records added per category

**Consequences:**

- **Positive:** Good operational visibility. Quick issue identification. Trend analysis capability.
- **Negative:** Computational overhead. Storage requirements for metrics.
