---
id: d1c4763ba5adcb68
kind: adr
title: "ADR-100: USD Conversion Hierarchy"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 100
decision_status: accepted
summary: "ADR-100 — USD Conversion Hierarchy. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-100: USD Conversion Hierarchy

**Status:** Accepted

**Context:** Need USD values for all swaps but not all quote tokens have reliable prices.

**Decision:** Use hierarchy: USDC/USDT direct → SOL via PriceOracle → Unknown = 0.

**Consequences:**

- Positive: Accurate USD for majority of swaps. No incorrect USD values. Clear when price unavailable.
- Negative: Some swaps have no USD value. Dependent on PriceOracle availability.
