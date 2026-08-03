---
id: 978a13ad17ec2bcf
kind: adr
title: "ADR-130: Helius Sender over Direct Jito Bundles"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: trading_and_execution
doc_role: reference
canon_status: current
doc_status: final
decision_number: 130
decision_status: accepted
summary: "ADR-130 — Helius Sender over Direct Jito Bundles. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-130: Helius Sender over Direct Jito Bundles

**Status:** Accepted

**Context:** We want MEV-protected execution for trades (private, stake-weighted routing with incentives) without taking on the operational and implementation complexity of native Jito bundle construction and management.

**Decision:** Use Helius Sender regional endpoints (with `/fast` suffix) instead of direct Jito bundle API integration.

1. Route transactions through Helius Sender, which internally forwards to Jito stake-weighted leaders and handles low-level integration with the Jito Block Engine.  
2. Select regional endpoints (EWR/LAX/FRA/SIN) based on deployment locality to minimize latency.  
3. Keep the executor code focused on transaction preparation and confirmation; delegate transport concerns (leader routing, infra) to Helius.

**Consequences:**

- Positive: Simpler integration; fewer moving parts than direct bundle construction; still benefits from Jito’s MEV protection and routing; easy to switch regions via configuration.  
- Negative: Less direct control than native bundles; no explicit bundle abstractions or multi-transaction atomicity guarantees; dependency on Helius Sender availability and semantics.
