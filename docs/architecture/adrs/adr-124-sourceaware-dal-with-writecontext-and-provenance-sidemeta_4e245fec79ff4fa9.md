---
id: 4e245fec79ff4fa9
kind: adr
title: "ADR-124: Source‑Aware DAL with WriteContext and Provenance Side‑Meta"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 124
decision_status: accepted
summary: "ADR-124 — Source‑Aware DAL with WriteContext and Provenance Side‑Meta. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-124: Source‑Aware DAL with WriteContext and Provenance Side‑Meta

**Status:** Accepted

**Context:** Hardcoded `collection_method` values and mixed write paths made provenance ambiguous and rollouts risky. We needed explicit attribution of writers (RPC live, backfill, legacy), idempotent conflict handling, and optional provenance without changing core schemas.

**Decision:** Make DAL writes source‑aware; add optional side‑meta for provenance.

1. Writers accept `WriteContext(source=DataSource)`; `store_pool_timeseries_batch` sets `collection_method` from context.
2. Conflict policy is enum‑backed (first/latest/precedence) and enforced in SQL for safe idempotent upserts.
3. Optional `pipeline_write_meta` table captures provenance for swaps and window side‑effects; flag‑gated; natural keys + typed JSON components; DAL exports write/meta counters.
4. Alembic migrations add side‑meta and a merge head to resolve multiple heads; default keeps side‑meta disabled until explicitly enabled per service.

**Consequences:**

- Positive: Clear attribution, safer deployments, and better observability; core tables unchanged; easy rollback toggles.
- Negative: Requires passing `WriteContext` everywhere; slight overhead; migration and operational toggles to manage.
