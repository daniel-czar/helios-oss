---
id: 44d52798755904ab
kind: adr
title: "ADR-013: Pool Discovery Strategy"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 13
decision_status: accepted
summary: "ADR-013 — Pool Discovery Strategy. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-013: Pool Discovery Strategy

**Status:** Accepted

**Context:** Must reliably discover new Raydium pools using Solscan's limited `/market/list` endpoint without server-side filtering.

**Decision:** Client-side filtering with sliding window:

1. **Fetch recent markets:** Get default list from `/market/list`
2. **Time window filtering:** Use last successful run timestamp with buffer
3. **Program ID filtering:** Client-side Raydium program matching
4. **Duplicate prevention:** Check database before storing

**Consequences:**

- **Positive:** Adapts to varying run frequencies. Buffer handles timing discrepancies.
- **Negative:** Limited by API return count. Client-side filtering overhead.
