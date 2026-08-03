---
id: f8bcbff9c5bd2f39
kind: adr
title: "ADR-077: Blockchain State Verification for Crash Recovery"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 77
decision_status: accepted
summary: "ADR-077 — Blockchain State Verification for Crash Recovery. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-077: Blockchain State Verification for Crash Recovery

From HELIOS-102/119 - This introduces blockchain as source of truth for recovery:

**Status:** Accepted

**Context:** Worker crashes after trade execution but before database reconciliation required deterministic recovery mechanism to reconstruct correct position economics.

**Decision:** Implement on-chain reconstruction for incomplete trades:

1. Query transaction metadata through RPC on recovery
2. Calculate token deltas from pre/post balances
3. Derive actual price from qty_in/qty_out
4. Create positions with reconstructed values or flag for manual reconciliation

**Consequences:**

- **Positive:** Accurate position recovery from blockchain truth. Eliminates invalid placeholder economics. Deterministic crash recovery.
- **Negative:** Requires RPC calls during recovery. Added complexity in reaper logic. Manual reconciliation for ambiguous cases.
