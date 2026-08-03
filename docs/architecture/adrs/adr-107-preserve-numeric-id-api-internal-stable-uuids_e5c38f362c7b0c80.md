---
id: e5c38f362c7b0c80
kind: adr
title: "ADR-107: Preserve Numeric ID API (Internal Stable UUIDs)"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 107
decision_status: accepted
summary: "ADR-107 — Preserve Numeric ID API (Internal Stable UUIDs). Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-107: Preserve Numeric ID API (Internal Stable UUIDs)

**Status:** Accepted
 **Context:** Provider assigns new numeric subscription IDs on reconnect. Need stability for unsubscribe() without breaking existing collectors.
 **Decision:** Public API returns `int` (provider numeric ID). Internally track stable UUID + `previous_ids` set for stale ID resolution. Manager resolves both current and pre-reconnect IDs.
 **Consequences:**

- **Positive:** Zero breaking changes. Collectors unchanged. Clean backward compatibility. Internal complexity hidden.
- **Negative:** Registry mapping slightly more complex (current_id + previous_ids). Must update mappings on reconnect/handoff.
- **Alternative Rejected:** Expose SubscriptionHandle (UUID) - breaks existing code, forces collector changes.

------
