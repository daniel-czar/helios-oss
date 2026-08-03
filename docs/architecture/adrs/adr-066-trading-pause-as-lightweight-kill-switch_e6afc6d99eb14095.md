---
id: e6afc6d99eb14095
kind: adr
title: "ADR-066: Trading Pause as Lightweight Kill Switch"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: observability_and_operations
doc_role: reference
canon_status: current
doc_status: final
decision_number: 66
decision_status: accepted
summary: "ADR-066 — Trading Pause as Lightweight Kill Switch. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-066: Trading Pause as Lightweight Kill Switch

**Status:** Accepted

**Context:** Initial designs considered complex multi-level emergency systems with automatic triggers and forced liquidations. Analysis showed this was over-engineered for a system doing 5-10 trades/day with small position sizes.

**Decision:** Implement minimal viable safety via simple pause mechanism:

1. **Boolean Flag:** Store pause state as JSON in existing `pipeline_state` table.
2. **Entry-Only Gate:** Pause prevents new trades but allows exits to continue.
3. **No Migrations Required:** Reuse existing table to avoid schema changes.
4. **Manual Control:** Console script for pause/resume, with future Telegram bot planned.

**Consequences:**

- **Positive:** Simple to understand and maintain. No complex state machines. Allows positions to be managed during pause.
- **Negative:** No automatic triggers. Requires manual intervention. No graduated response levels.
