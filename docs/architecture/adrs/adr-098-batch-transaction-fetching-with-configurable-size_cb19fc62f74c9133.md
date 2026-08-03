---
id: cb19fc62f74c9133
kind: adr
title: "ADR-098: Batch Transaction Fetching with Configurable Size"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 98
decision_status: accepted
summary: "ADR-098 — Batch Transaction Fetching with Configurable Size. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-098: Batch Transaction Fetching with Configurable Size

**Status:** Accepted

**Context:** Need to fetch many transactions but must respect RPC rate limits.

**Decision:** Batch getTransaction calls in groups of 100 with parallel execution.

**Consequences:**

- Positive: 10x faster than serial fetching. Stays within Helius rate limits. Configurable for different RPC providers.
- Warning: Higher memory usage during batch processing.
