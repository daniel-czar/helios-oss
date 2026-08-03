---
id: 7d05d544ae81f914
kind: adr
title: "ADR-156: BlockTime Fallback Chain with Slot Cache"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 156
decision_status: accepted
previous_decision_numbers: ["ADR-119"]
summary: "ADR-156 — BlockTime Fallback Chain with Slot Cache. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-156: BlockTime Fallback Chain with Slot Cache

**Status:** Accepted

**Context:** Recent slots may return null `blockTime`; classification still needs a timestamp.

**Decision:** Fallback chain: `tx.blockTime` → `meta.blockTime` → RPC `getBlockTime(slot)` with bounded retries → estimated timestamp using ~400ms/slot from current slot. Cache slot→time for up to ~10k entries.

**Consequences:**

- **Positive:** Ensures timely classification; reduces repeated RPC via cache; metrics distinguish source (direct/retry/estimate).
- **Negative:** Estimation is approximate; requires cache eviction strategy.
