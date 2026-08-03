---
id: d8a4f4ec4029cae5
kind: adr
title: "ADR-135: Single-Transaction Tips (No Multi-Tx Bundles)"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: trading_and_execution
doc_role: reference
canon_status: current
doc_status: final
decision_number: 135
decision_status: accepted
summary: "ADR-135 — Single-Transaction Tips (No Multi-Tx Bundles). Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-135: Single-Transaction Tips (No Multi-Tx Bundles)

**Status:** Accepted

**Context:** Jito supports multi-transaction bundles, which enable atomic arbitrage and complex strategies. For Helios’ T+15 post-chaos trading style, we primarily need MEV-protected single swaps, not multi-leg atomic operations.

**Decision:** Append tip instructions to single Jupiter swap transactions rather than constructing multi-transaction Jito bundles.

1. Treat each trade as a single VersionedTransaction with an inlined tip instruction; do not coordinate multiple separate transactions into a bundle.  
2. Enforce transaction size limits (1,232 bytes) after tip injection; raise a sender-specific error when the combined transaction would exceed this limit.  
3. Keep the execution flow aligned with existing single-tx semantics: one swap, one tip, one confirmation.

**Consequences:**

- Positive: Simpler mental model and implementation; sufficient to protect single trades from most MEV scenarios; avoids complexity of bundle construction, ordering, and atomicity semantics.  
- Negative: Cannot support atomic multi-step arbitrage or cross-pool operations; no bundle-level guarantees across multiple instructions or transactions.
