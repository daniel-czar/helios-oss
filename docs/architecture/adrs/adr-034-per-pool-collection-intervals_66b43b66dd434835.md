---
id: 66b43b66dd434835
kind: adr
title: "ADR-034: Per-Pool Collection Intervals"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 34
decision_status: accepted
summary: "ADR-034 — Per-Pool Collection Intervals. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-034: Per-Pool Collection Intervals

**Status:** Accepted

**Context:** Modulo arithmetic for collection intervals failed catastrophically due to arbitrary pipeline start times.

**Decision:** Track last collection per pool:

1. **Database field:** Add `last_collection_ts` to pools
2. **Elapsed calculation:** Check time since last collection
3. **Tolerance factor:** Apply multiplier for timing variations

**Consequences:**

- **Positive:** Actually enables cooldown collection. Robust against timing variations.
- **Negative:** Additional database field. Potential collection spikes after outages.
