---
id: 8d37e08be12e1ad6
kind: adr
title: "ADR-023: Pipeline Locking Mechanism"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 23
decision_status: accepted
summary: "ADR-023 — Pipeline Locking Mechanism. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-023: Pipeline Locking Mechanism

**Status:** Accepted

**Context:** Need to prevent concurrent executions for data consistency.

**Decision:** Database-backed lock with timeout:

1. **Lock storage:** Flag in `pipeline_state` table
2. **Timeout mechanism:** Recover from orphaned locks

**Consequences:**

- **Positive:** Prevents corruption. Cloud-robust approach. Avoids duplicate collection.
- **Negative:** Skipped runs on overruns. Complex timeout logic.
