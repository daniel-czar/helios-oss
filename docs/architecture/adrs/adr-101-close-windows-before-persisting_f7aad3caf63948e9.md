---
id: f7aad3caf63948e9
kind: adr
title: "ADR-101: Close Windows Before Persisting"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 101
decision_status: accepted
summary: "ADR-101 — Close Windows Before Persisting. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-101: Close Windows Before Persisting

**Status:** Accepted

**Context:** Need to decide when to persist aggregated windows.

**Decision:** Only persist windows from rolling_24h_buckets (already closed), never the current window.

**Consequences:**

- Positive: No partial window data. Consistent window boundaries. Simpler recovery logic.
- Warning: Up to 15 seconds of data lag.
