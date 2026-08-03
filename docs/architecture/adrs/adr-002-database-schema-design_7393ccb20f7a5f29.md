---
id: 7393ccb20f7a5f29
kind: adr
title: "ADR-002: Database Schema Design"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 2
decision_status: accepted
summary: "ADR-002 — Database Schema Design. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-002: Database Schema Design

**Status:** Accepted

**Context:** System needs to store both static metadata and time-series data for tokens and pools, with key metrics changing frequently for ML analysis.

**Decision:** Implement multi-table schema with clear separation:

1. **Static tables:** `tokens` for metadata, `pools` for pool configuration
2. **Timeseries tables:** `token_timeseries` and `pool_timeseries` for dynamic metrics
3. **State management:** `pipeline_state` for persistent pipeline state

**Consequences:**

- **Positive:** Clear data separation. Historical metrics preserved. Proper foreign key relationships.
- **Negative:** Complex joins required. Increased storage from timeseries tables.
