---
id: d4c9e529fd2e9fd8
kind: adr
title: "ADR-058: Pool Position Cooldown Mechanism"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 58
decision_status: accepted
summary: "ADR-058 — Pool Position Cooldown Mechanism. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-058: Pool Position Cooldown Mechanism

**Status:** Accepted

**Context:** System needs to prevent rapid re-entry after exits but shouldn't block rare moonshot opportunities due to database issues.

**Decision:** Implement fail-open cooldown check:

1. **Query Recent Positions:** Check all statuses for pool.
2. **Memory Filter:** Filter for specific pool in application.
3. **Configurable Duration:** Check against configured cooldown period.
4. **Fail Open:** Return False on database errors to allow trades.

**Consequences:**

- **Positive:** Prevents rapid re-entry. Configurable per deployment. Prioritizes opportunities.
- **Negative:** Possible duplicate positions on database failure. In-memory filtering overhead.
