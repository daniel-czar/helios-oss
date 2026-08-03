---
id: 3190a59c65578aaf
kind: adr
title: "ADR-037: Continuous Execution Architecture"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 37
decision_status: accepted
summary: "ADR-037 — Continuous Execution Architecture. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-037: Continuous Execution Architecture

**Status:** Accepted

**Reconciliation note (2026-04-13):** Still active for the pipeline service. Prediction and trading now deploy as separate long-running workers rather than inheriting this entry as a system-wide deployment description; see ADR-038 and ADR-149.

**Context:** Cron execution had massive overhead from Python startup and imports.

**Decision:** Long-running process with internal scheduling:

1. **Single process:** Reuse initialized resources
2. **Circuit breaker:** Stop after consecutive failures
3. **Memory monitoring:** Auto-restart at threshold

**Consequences:**

- **Positive:** Eliminates startup overhead. Consistent performance. Better resource use.
- **Negative:** Different deployment model. Memory leaks have greater impact.
