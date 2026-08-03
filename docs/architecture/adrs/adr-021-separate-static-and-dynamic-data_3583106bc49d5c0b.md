---
id: 3583106bc49d5c0b
kind: adr
title: "ADR-021: Separate Static and Dynamic Data"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 21
decision_status: accepted
summary: "ADR-021 — Separate Static and Dynamic Data. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-021: Separate Static and Dynamic Data

**Status:** Accepted

**Context:** Token data includes frequently changing metrics and relatively static metadata.

**Decision:** Split into static and timeseries tables:

1. **Static storage:** `tokens` table for metadata
2. **Dynamic storage:** `token_timeseries` for changing metrics

**Consequences:**

- **Positive:** Efficient storage. Historical trajectories preserved. Enables time-series analysis.
- **Negative:** Join complexity. Increased database size.
