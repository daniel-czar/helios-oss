---
id: e35b203ba344bca8
kind: adr
title: "ADR-033: Enrichment Module Architecture"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 33
decision_status: accepted
summary: "ADR-033 — Enrichment Module Architecture. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-033: Enrichment Module Architecture

**Status:** Accepted

**Context:** Token metadata moved from discovery phase left pools without business logic flags.

**Decision:** Dedicated post-discovery enrichment:

1. **Separate module:** Runs between discovery and collection
2. **Batch processing:** Process all new pools together
3. **Shared metadata:** Use centralized token map

**Consequences:**

- **Positive:** Clean separation. Enables future enrichments. Efficient data reuse.
- **Negative:** Additional pipeline phase. Increased complexity.
