---
id: dbe0e2edd59edf49
kind: adr
title: "ADR-097: Exact Sets for 15s, Optional HyperLogLog for 24h"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 97
decision_status: accepted
summary: "ADR-097 — Exact Sets for 15s, Optional HyperLogLog for 24h. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-097: Exact Sets for 15s, Optional HyperLogLog for 24h

**Status:** Accepted

**Context:** Tracking unique addresses for 24 hours could consume gigabytes of memory at scale.

**Decision:** Use Python sets for 15-second windows (exact), optionally HyperLogLog for 24-hour aggregation.

**Consequences:**

- Positive: 100% accuracy for critical 15s windows. Memory bounded at scale with HLL option. Graceful fallback if HLL unavailable.
- Negative: 2% error rate for 24h counts with HLL. Requires monitoring memory usage.
