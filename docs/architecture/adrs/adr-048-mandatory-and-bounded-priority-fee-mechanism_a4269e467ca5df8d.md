---
id: a4269e467ca5df8d
kind: adr
title: "ADR-048: Mandatory and Bounded Priority Fee Mechanism"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 48
decision_status: accepted
summary: "ADR-048 — Mandatory and Bounded Priority Fee Mechanism. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-048: Mandatory and Bounded Priority Fee Mechanism

**Status:** Accepted

**Context:** Solana network congestion requires priority fees for transaction inclusion, but unbounded fees risk extreme costs.

**Decision:** Implement multi-layered fee mechanism:

1. **Never Zero:** Always include priority fee.
2. **Dynamic Base:** Fetch from Jupiter API with fallback default.
3. **Multiplier:** Apply configurable multiplier to base fee.
4. **Hard Ceiling:** Cap final fee regardless of calculation.

**Consequences:**

- **Positive:** Maximizes inclusion probability. Prevents overpayment. Maintains operation during API failures.
- **Negative:** Configuration complexity. No inclusion guarantee.
