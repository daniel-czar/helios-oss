---
id: b6cd09dbd871a3ed
kind: adr
title: "ADR-020: No Historical Backfilling"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 20
decision_status: accepted
summary: "ADR-020 — No Historical Backfilling. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-020: No Historical Backfilling

**Status:** Accepted

**Context:** Pools created during downtime could be backfilled, but Solscan lacks fine-grained historical endpoints.

**Decision:** Forward-only data collection:

1. **No backfilling:** Only track pools discovered during active operation
2. **Accept data gaps:** Pools during downtime are missed

**Consequences:**

- **Positive:** Simpler implementation. Consistent collection methodology.
- **Negative:** Permanent data loss during outages. No recovery mechanism.
 - **Clarification (WS v2):** For WebSocket reconnection gaps (4–45s typical), REST backfill is explicitly deferred — see ADR‑104. Accept small gaps (2–5 snapshots) as tolerable for the GOLD window; revisit if gap frequency becomes problematic.
