---
id: e2747b3d8219deb3
kind: adr
title: "ADR-094: Parse Binary ray_log Instead of JSON"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 94
decision_status: accepted
summary: "ADR-094 — Parse Binary ray_log Instead of JSON. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-094: Parse Binary ray_log Instead of JSON

**Status:** Accepted

**Context:** Initial task suggested ray_log entries were JSON, but research showed they're base64-encoded 57-byte binary structures.

**Decision:** Implement binary parser for ray_log with exact byte offset parsing.

**Consequences:**

- Positive: Correctly extracts actual swap amounts. Gets post-swap pool reserves. Handles slippage and fees properly.
- Negative: More complex parsing logic. Brittle to program upgrades.
