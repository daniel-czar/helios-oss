---
id: 57cece14063ecdc3
kind: adr
title: "ADR-108: Separate Heartbeat Timeout from RPC Request Timeout"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 108
decision_status: accepted
summary: "ADR-108 — Separate Heartbeat Timeout from RPC Request Timeout. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-108: Separate Heartbeat Timeout from RPC Request Timeout

**Status:** Accepted (Critical Fix)
 **Context:** Initial implementation used single `request_timeout` (15s) for both JSON-RPC requests and heartbeat liveness checks.
 **Decision:** Separate `heartbeat_timeout` (60s) parameter. Use for message age and pong waiter checks. Keep `request_timeout` (15s) for JSON-RPC only.
 **Consequences:**

- **Positive:** Meets ≤60s detection goal. No false positives from normal message delays. Proper separation of concerns.
- **Critical:** Using 15s caused constant reconnection churn. Would fail AC-1 and make system unusable.
- **Caught By:** Peer review before staging deployment.

------
