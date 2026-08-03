---
id: 81f99290b8d79d35
kind: adr
title: "ADR-045: Atomic Bankroll Management and Reconciliation"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 45
decision_status: accepted
summary: "ADR-045 — Atomic Bankroll Management and Reconciliation. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-045: Atomic Bankroll Management and Reconciliation

**Status:** Accepted

**Context:** Bankroll is critical state requiring atomic operations to prevent corruption and ensure accurate accounting.

**Decision:** Centralize capital operations through BankrollManager:

1. **Dual Interface:** Non-binding reads for checks, atomic writes for modifications.
2. **Atomic SQL:** UPDATE ... RETURNING with WHERE balance >= amount prevents overdrafts.
3. **Reconciliation Pattern:** Calculate delta between reserved and actual cost, apply adjustment.
4. **Transaction Integrity:** Trade logs and bankroll updates in same transaction.

**Consequences:**

- **Positive:** Guaranteed financial consistency. Eliminates race conditions. Correct fee accounting.
- **Negative:** All capital changes must go through manager. Direct database updates forbidden.
