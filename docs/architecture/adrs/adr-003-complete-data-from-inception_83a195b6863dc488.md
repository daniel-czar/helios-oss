---
id: 83a195b6863dc488
kind: adr
title: "ADR-003: Complete Data from Inception"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 3
decision_status: accepted
summary: "ADR-003 — Complete Data from Inception. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-003: Complete Data from Inception

**Status:** Accepted

**Context:** Partial time series has limited ML value. System must capture data from pool inception using Solscan's limited `/market/list` endpoint.

**Decision:** Only track pools discovered within freshness threshold:

1. **Freshness filtering:** Only track pools created within configured threshold
2. **Client-side filtering:** Filter for recency and Raydium program IDs locally
3. **Ignore old pools:** Skip pools older than threshold

**Consequences:**

- **Positive:** Consistent data quality from inception. Critical early-stage data captured.
- **Negative:** Fewer total pools tracked. Risk of missing pools if creation rate exceeds API limits.
