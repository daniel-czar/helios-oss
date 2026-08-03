---
id: 17fb06e8675a5e98
kind: adr
title: "ADR-090: Fee Payer as Proxy for Unique Trader Identification"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 90
decision_status: accepted
summary: "ADR-090 — Fee Payer as Proxy for Unique Trader Identification. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-090: Fee Payer as Proxy for Unique Trader Identification

**Status:** Accepted

**Context:** Need to identify unique traders for ML features. Options: parse token transfers, track account owners, or use fee payer.

**Decision:** Use transaction fee payer (accountKeys[0]) as trader identity for fresh memecoin pools.

**Consequences:**

- Positive: 95-99% accuracy for target use case (new memecoins). Simple extraction without additional RPC calls. Works for both direct and bot-assisted trades.
- Negative: ~5% inaccuracy for aggregator-routed trades after 6+ hours.
