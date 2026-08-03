---
id: ec9cf666058cc943
kind: adr
title: "ADR-116: Shadow Mode Default for Circuit Breakers"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 116
decision_status: accepted
summary: "ADR-116 — Shadow Mode Default for Circuit Breakers. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-116: Shadow Mode Default for Circuit Breakers

**Status:** Accepted  
**Context:** New circuit breakers need production validation before enforcement to understand false positive rates and tune thresholds.  
**Decision:** Default all new circuit breakers to "dry-run" or "shadow" mode that logs and metrics but doesn't enforce actions. Require explicit opt-in for enforcement. Implementation: `CANARY_GUARD_DRY_RUN=true` by default.  
**Consequences:**

* Positive: Safe deployment of new guards. Data-driven threshold tuning. No surprise production impacts. Fail-safe default.
* Negative: Requires manual enablement step. May delay protection if forgotten.

---
