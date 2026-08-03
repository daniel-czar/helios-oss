---
id: 57597e403e790c33
kind: adr
title: "ADR-036: Multi-Level Pipeline Concurrency"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 36
decision_status: accepted
summary: "ADR-036 — Multi-Level Pipeline Concurrency. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-036: Multi-Level Pipeline Concurrency

**Status:** Accepted

**Context:** Database lock alone doesn't prevent process accumulation when execution exceeds interval.

**Decision:** Two-level locking strategy:

1. **Process level:** File lock using fcntl
2. **Database level:** Retain existing pipeline_state lock

**Consequences:**

- **Positive:** Prevents process accumulation. OS handles cleanup. Easy debugging.
- **Negative:** Platform-specific. Two locking mechanisms to understand.
