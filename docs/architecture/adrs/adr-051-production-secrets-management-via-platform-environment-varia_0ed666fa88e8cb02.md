---
id: 0ed666fa88e8cb02
kind: adr
title: "ADR-051: Production Secrets Management via Platform Environment Variables"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 51
decision_status: accepted
summary: "ADR-051 — Production Secrets Management via Platform Environment Variables. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-051: Production Secrets Management via Platform Environment Variables

**Status:** Accepted

**Context:** Need secure credential storage maintainable by single developer on Render.com platform.

**Decision:** Use Render's built-in environment variables:

1. **Local:** .env files excluded from git.
2. **Production:** Environment variables in Render dashboard.
3. **No Files:** Never deploy .env to production.
4. **Secret Classification:** Mark sensitive values as secrets in UI.

**Consequences:**

- **Positive:** Appropriate security without complexity. Zero additional infrastructure. Easy rotation.
- **Negative:** Platform coupling. Manual setup per deployment. No advanced features.
