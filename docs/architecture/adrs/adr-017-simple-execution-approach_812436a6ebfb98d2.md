---
id: 812436a6ebfb98d2
kind: adr
title: "ADR-017: Simple Execution Approach"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: historical
doc_status: final
decision_number: 17
decision_status: accepted
summary: "ADR-017 — Simple Execution Approach. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-017: Simple Execution Approach

**Status:** Historical. Superseded in live deployment by ADR-037, ADR-038, and ADR-149.

**Reconciliation note (2026-04-13):** This entry preserves the original MVP single-entry-point worldview. The live system now runs as separate long-lived services, and current Render deployment is worker-based rather than a single cron-oriented `main.py` path.

**Context:** System needs straightforward execution without complexity for MVP by small team.

**Decision:** Single entry point with environment configuration:

1. **No CLI arguments:** Single `main.py` runs full pipeline
2. **Environment variables:** All parameters via env vars

**Consequences:**

- **Positive:** Reduced complexity. Simple deployment via cron. Easy to understand flow.
- **Negative:** Less flexibility for debugging. All changes require environment updates.
