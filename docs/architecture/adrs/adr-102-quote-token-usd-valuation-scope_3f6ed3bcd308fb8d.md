---
id: 3f6ed3bcd308fb8d
kind: adr
title: "ADR-102: Quote Token USD Valuation Scope"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 102
decision_status: accepted
summary: "ADR-102 — Quote Token USD Valuation Scope. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-102: Quote Token USD Valuation Scope

**Status:** Accepted 
**Context:** Need USD valuations for swaps but supporting arbitrary quote tokens adds complexity without business value. 
**Decision:** Calculate USD only for USDC/USDT/SOL quote pools. Unknown quotes get Decimal(0). 
**Consequences:**

* **Positive:** Guaranteed valuation accuracy. No complex cross-pricing. Clean aggregations without NULLs.
* **Negative:** Zero USD for exotic pairs. Blind to emerging stablecoins.
