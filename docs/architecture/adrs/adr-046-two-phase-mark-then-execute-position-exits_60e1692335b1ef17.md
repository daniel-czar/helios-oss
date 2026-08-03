---
id: 60e1692335b1ef17
kind: adr
title: "ADR-046: Two-Phase Mark-then-Execute Position Exits"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 46
decision_status: accepted
summary: "ADR-046 — Two-Phase Mark-then-Execute Position Exits. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-046: Two-Phase Mark-then-Execute Position Exits

**Status:** Accepted

**Context:** PriceMonitorTask needs concurrent position management without race conditions or long-held locks during on-chain operations.

**Decision:** Implement mark-then-execute pattern:

1. **Phase 1 (Mark):** Lock positions, evaluate exits, UPDATE to PENDING_EXIT, commit transaction.
2. **Phase 2 (Execute):** Perform on-chain sells without database locks.
3. **Safety:** Unique index prevents new positions while sell pending.

**Consequences:**

- **Positive:** Eliminates race conditions. Database locks held milliseconds not seconds. Crash resilient.
- **Negative:** Additional PENDING_EXIT state to manage. Need recovery for orphaned positions.
