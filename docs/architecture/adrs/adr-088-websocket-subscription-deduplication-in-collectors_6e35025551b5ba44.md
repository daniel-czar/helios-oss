---
id: 6e35025551b5ba44
kind: adr
title: "ADR-088: WebSocket Subscription Deduplication in Collectors"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 88
decision_status: accepted
summary: "ADR-088 — WebSocket Subscription Deduplication in Collectors. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-088: WebSocket Subscription Deduplication in Collectors

**Status**: Accepted

**Context**: Multiple RPC collectors might subscribe to same accounts, causing duplicate processing and memory leaks.

**Decision**: Track subscriptions in each collector with if pool_id in self._subscriptions: return pattern.

**Consequences**:

- Positive: Prevents exponential subscription growth. Reduces WebSocket traffic. Cleaner logs.
- Negative: Requires state tracking. Potential for missed unsubscribes.
