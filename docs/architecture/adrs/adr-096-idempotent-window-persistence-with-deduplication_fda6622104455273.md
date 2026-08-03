---
id: fda6622104455273
kind: adr
title: "ADR-096: Idempotent Window Persistence with Deduplication"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 96
decision_status: accepted
summary: "ADR-096 — Idempotent Window Persistence with Deduplication. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-096: Idempotent Window Persistence with Deduplication

**Status:** Accepted

**Context:** Same time windows might be persisted multiple times across cycles.

**Decision:** Track persisted windows in memory with (pool_id, window_start) keys and use ON CONFLICT DO UPDATE.

**Consequences:**

- Positive: No duplicate window records. Late updates handled gracefully. Resilient to cycle interruptions.
- Warning: Memory grows with tracked windows (mitigated by 24h pruning).
