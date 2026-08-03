---
id: 644873a309527627
kind: adr
title: "ADR-105: No Database Persistence for Subscriptions"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 105
decision_status: accepted
summary: "ADR-105 — No Database Persistence for Subscriptions. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-105: No Database Persistence for Subscriptions

**Status:** Accepted
 **Context:** Need subscription continuity across reconnects. Database persistence would survive process restarts but adds migration/ops burden.
 **Decision:** In-memory subscription registry only. Orchestrator re-initializes collectors on startup anyway.
 **Consequences:**

- **Positive:** No migrations. No DB overhead on subscribe/unsubscribe. Simpler state management. Sufficient for single-WS-per-instance architecture.
- **Negative:** Process restart loses subscription state (must recreate via collector start()).
- **When to Revisit:** Multi-instance coordination or cross-service subscription sharing would require DB.

------
