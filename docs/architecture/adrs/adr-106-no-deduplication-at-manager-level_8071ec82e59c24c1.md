---
id: 8071ec82e59c24c1
kind: adr
title: "ADR-106: No Deduplication at Manager Level"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 106
decision_status: accepted
summary: "ADR-106 — No Deduplication at Manager Level. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-106: No Deduplication at Manager Level

**Status:** Accepted
 **Context:** Multiple subscriptions with identical params could cause duplicate event processing. Callback identity comparison in Python is fragile.
 **Decision:** Allow duplicate subscriptions. Provide observability (WARN log + `ws_duplicate_subscribe_total{reason="params_match"}`) but don't prevent. Callers responsible for idempotency.
**Consequences:**

- **Positive:** Avoid callback identity pitfalls. Support multi-callback use cases (different collectors, same params). Simple registry (unique numeric IDs). Caller-controlled behavior.
- **Evidence:** Existing collectors (volume, unique traders) already guard duplicates with pool→sub_id maps.
- **Warning:** Accidental duplicates cause double processing. Visible via logs/metrics; easy to fix at caller.
 - **Consistent With:** ADR‑088 and ADR‑091 — deduplication remains at the collector level (e.g., `pool_id -> sub_id` guards). The connection manager intentionally does not introduce additional deduplication.

------
