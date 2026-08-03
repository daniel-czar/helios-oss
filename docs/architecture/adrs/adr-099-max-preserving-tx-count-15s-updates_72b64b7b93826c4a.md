---
id: 72b64b7b93826c4a
kind: adr
title: "ADR-099: Max-Preserving tx_count_15s Updates"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 99
decision_status: accepted
summary: "ADR-099 — Max-Preserving tx_count_15s Updates. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-099: Max-Preserving tx_count_15s Updates

**Status:** Accepted

**Context:** Both transaction counter and swap counter want to update tx_count_15s column.

**Decision:** Use max(existing_count, new_count) when updating tx_count_15s.

**Consequences:**

- Positive: Never lose transaction counts. Features don't overwrite each other. Backwards compatible.
- Warning: Might double-count in edge cases.
