---
id: dd3240c214b2b3a0
kind: adr
title: "ADR-010: Monitoring and Notification"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 10
decision_status: accepted
summary: "ADR-010 — Monitoring and Notification. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-010: Monitoring and Notification

**Status:** Accepted

**Context:** System needs visibility into autonomous operation and critical issues.

**Decision:** Dual monitoring approach:

1. **Structured logging:** File and console logs via Python logging
2. **Telegram notifications:** Key events and critical failures

**Consequences:**

- **Positive:** Immediate visibility via mobile. Historical record in logs.
- **Negative:** Additional dependency for Telegram. Risk of notification fatigue.
