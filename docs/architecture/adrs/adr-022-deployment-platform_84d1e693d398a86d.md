---
id: 84d1e693d398a86d
kind: adr
title: "ADR-022: Deployment Platform"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: mixed
doc_status: final
decision_number: 22
decision_status: accepted
summary: "ADR-022 — Deployment Platform. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-022: Deployment Platform

**Status:** Narrowed. Render remains the platform, but the cron-centric deployment framing is historical; see ADR-149 for the current worker-based tiny-live contract.

**Reconciliation note (2026-04-13):** Keep the core platform decision, but do not read this entry as the current deployment topology. Current operational reality is three Render workers with repo-bundled runtime artifacts and explicit schema/registry rollout checks.

**Context:** System needs reliable hosting for database and scheduled pipeline execution.

**Decision:** Use Render.com for all infrastructure:

1. **Database hosting:** PostgreSQL on Premium tier
2. **Pipeline execution:** Cron job scheduling feature

**Consequences:**

- **Positive:** Integrated platform. Simple environment management. Premium resources adequate.
- **Negative:** Vendor lock-in. Less customization than self-managed.
