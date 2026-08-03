---
id: 26712cd73e766205
kind: adr
title: "ADR-092: Pre-filter Queue by Swap Indicators"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 92
decision_status: accepted
summary: "ADR-092 — Pre-filter Queue by Swap Indicators. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-092: Pre-filter Queue by Swap Indicators

**Status:** Accepted

**Context:** Feature 3 needs to process only swap transactions but receives all pool logs.

**Decision:** Only queue transactions that contain ray_log entries with types 3/4 (swaps) before fetching full transaction data.

**Consequences:**

- Positive: Reduces unnecessary RPC calls by ~70%. Lower memory usage in processing queue. Faster processing of relevant transactions.
- Warning: Slight coupling to ray_log format.
