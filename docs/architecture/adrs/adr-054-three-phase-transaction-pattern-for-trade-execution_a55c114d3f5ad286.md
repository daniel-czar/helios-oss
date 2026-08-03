---
id: a55c114d3f5ad286
kind: adr
title: "ADR-054: Three-Phase Transaction Pattern for Trade Execution"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 54
decision_status: accepted
summary: "ADR-054 — Three-Phase Transaction Pattern for Trade Execution. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-054: Three-Phase Transaction Pattern for Trade Execution

**Status:** Accepted

**Context:** Holding database transaction during slow Jupiter API calls caused connection pool exhaustion and prevented concurrent processing.

**Decision:** Separate database and network operations:

1. **Phase 1:** Claim predictions, mark in_flight, reserve capital (short transaction).
2. **Phase 2:** Security checks and trade execution (no transaction).
3. **Phase 3:** Log trade, create position, reconcile bankroll (short transaction).
4. **Reaper:** Clean up stale claims from crashes.

**Consequences:**

- **Positive:** Lock duration reduced 99%. Crash resilient. Enables parallel processing.
- **Negative:** Complex state management. Requires recovery mechanism.
