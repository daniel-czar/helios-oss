---
id: b88b5c40c307e530
kind: adr
title: "ADR-119: Pipeline-Owned Central Price Feed"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 119
decision_status: accepted
summary: "ADR-119 — Pipeline-Owned Central Price Feed. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-119: Pipeline-Owned Central Price Feed

**Status:** Accepted  
**Context:** Multiple services need SOL/USD prices, leading to redundant API calls and inconsistent price views across services.  
**Decision:** Pipeline service owns price aggregation and persistence. Other services read from pipeline-maintained state (`pipeline_state` table) rather than making independent API calls. Builds on ADR-081 (Pipeline as data owner).  
**Consequences:**

* Positive: Single API quota consumption point. Consistent prices across system. Centralized monitoring and alerting. Natural architectural fit.
* Negative: Pipeline service becomes more critical. Additional pipeline responsibilities.
