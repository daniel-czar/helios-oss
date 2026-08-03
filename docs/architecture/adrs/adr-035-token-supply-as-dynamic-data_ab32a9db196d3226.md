---
id: ab32a9db196d3226
kind: adr
title: "ADR-035: Token Supply as Dynamic Data"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 35
decision_status: accepted
summary: "ADR-035 — Token Supply as Dynamic Data. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-035: Token Supply as Dynamic Data

**Status:** Accepted

**Context:** Supply changes frequently through minting/burning but was treated as static.

**Decision:** Move supply to timeseries tracking:

1. **Schema change:** Add supply to `token_timeseries`
2. **Remove from hash:** Exclude from static field calculation
3. **Dual storage:** Keep current in tokens, history in timeseries

**Consequences:**

- **Positive:** Reduces unnecessary updates. Enables mint/burn analysis. Critical for rug detection.
- **Negative:** Increased timeseries storage. Migration complexity.
