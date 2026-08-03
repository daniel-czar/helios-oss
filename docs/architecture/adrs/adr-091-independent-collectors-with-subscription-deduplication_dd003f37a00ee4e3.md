---
id: dd003f37a00ee4e3
kind: adr
title: "ADR-091: Independent Collectors with Subscription Deduplication"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 91
decision_status: accepted
summary: "ADR-091 — Independent Collectors with Subscription Deduplication. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-091: Independent Collectors with Subscription Deduplication

**Status:** Accepted

**Context:** Features 2 and 3 both need WebSocket subscriptions to the same pools. Options: shared subscription manager or independent collectors.

**Decision:** Keep collectors independent but implement subscription deduplication within each collector.

**Consequences:**

- Positive: Features can be enabled/disabled independently. Simpler debugging and troubleshooting. No tight coupling between features.
- Negative: Duplicate log processing (acceptable overhead). Duplicate transaction fetches (future optimization opportunity).
