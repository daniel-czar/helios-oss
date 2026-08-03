---
id: 0ad261678b6e2271
kind: adr
title: "ADR-080: Slot-Anchored Reads for Cross-Account Consistency"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 80
decision_status: accepted
summary: "ADR-080 — Slot-Anchored Reads for Cross-Account Consistency. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-080: Slot-Anchored Reads for Cross-Account Consistency

**Status**: Accepted

**Context**: Reading multiple accounts at different times can produce inconsistent state due to blockchain progression.

**Decision**: Use minContextSlot parameter to ensure all account reads within a cycle reference the same slot.

**Consequences**:

- Positive: Consistent pool state across multiple account reads. No mid-cycle state transitions.
- Negative: Added complexity in RPC calls. Potential for stale reads if slot progresses quickly.
