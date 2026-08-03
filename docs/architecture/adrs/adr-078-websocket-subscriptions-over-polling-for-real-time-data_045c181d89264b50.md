---
id: 045c181d89264b50
kind: adr
title: "ADR-078: WebSocket Subscriptions Over Polling for Real-Time Data"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 78
decision_status: accepted
summary: "ADR-078 — WebSocket Subscriptions Over Polling for Real-Time Data. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-078: WebSocket Subscriptions Over Polling for Real-Time Data

**Status**: Accepted

**Context**: Need real-time pool data updates. Options: poll RPC endpoints every N seconds or use WebSocket subscriptions.

**Decision**: Use WebSocket logsSubscribe and accountSubscribe for real-time updates, supplemented by RPC calls for full data.

**Consequences**:

- Positive: Sub-second latency for updates. Lower RPC credit usage. Event-driven architecture.
- Negative: More complex connection management. Must handle reconnections and subscription state.
