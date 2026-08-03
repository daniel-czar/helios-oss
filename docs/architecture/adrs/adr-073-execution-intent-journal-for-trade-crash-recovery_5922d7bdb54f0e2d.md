---
id: 5922d7bdb54f0e2d
kind: adr
title: "ADR-073: Execution Intent Journal for Trade Crash Recovery"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 73
decision_status: accepted
summary: "ADR-073 — Execution Intent Journal for Trade Crash Recovery. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-073: Execution Intent Journal for Trade Crash Recovery

**Status:** Accepted

**Context:** Worker crashes between successful on-chain trade execution and database reconciliation caused the reaper to incorrectly refund reserved capital, creating phantom bankroll entries. System lacked visibility into whether trades actually executed before crashes.

**Decision:** Implement an execution intent journal to track trade lifecycle and enable crash recovery.

1. Create `execution_intents` table recording all trade attempts with unique intent IDs before calling `executor.buy()`
2. Persist transaction signatures immediately after successful execution, outside Phase 3 transaction
3. Reaper queries intents and verifies blockchain state before refunding stale claims
4. Unreconciled intents older than `INTENT_RECONCILIATION_TIMEOUT_SECONDS` (300s) without signatures are marked failed, allowing safe capital refund. The 300-second timeout ensures trades that never started (worker crashed before execution) don't block capital indefinitely, while allowing sufficient time for slow RPC responses and retries.

**Consequences:**

* **Positive:**Eliminates phantom capital from crash scenarios. Provides audit trail for all trade attempts. Enables position reconstruction from on-chain data. 

* **Negative:**Additional database write per trade attempt. Requires blockchain RPC calls during reaping. Manual reconciliation needed for ambiguous cases. 
