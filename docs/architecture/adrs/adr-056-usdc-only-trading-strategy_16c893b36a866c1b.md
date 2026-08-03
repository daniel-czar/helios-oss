---
id: 16c893b36a866c1b
kind: adr
title: "ADR-056: USDC-Only Trading Strategy"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 56
decision_status: accepted
summary: "ADR-056 — USDC-Only Trading Strategy. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-056: USDC-Only Trading Strategy

**Status:** Accepted

**Context:** System needs clear quote currency strategy. Investigation confirmed Jupiter can handle multi-hop routing transparently.

**Decision:** Operate with USDC-only bankroll for MVP:

1. **Single Currency:** Hold only USDC plus minimal SOL for fees.
2. **Jupiter Routing:** Delegate all routing complexity to Jupiter.
3. **Transparent Hops:** Multi-hop routes execute atomically.
4. **Restrict Intermediates:** Use only liquid intermediaries.

**Consequences:**

- **Positive:** Simplified bankroll management. Atomic P&L calculation. Leverages Jupiter routing.
- **Negative:** Extra AMM fees per hop. Higher compute usage. Indirect trading path.
