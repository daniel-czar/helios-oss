---
id: 1abfdfc46759f21e
kind: adr
title: "ADR-043: Minimum Viable Simulator for Skew Detection"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 43
decision_status: accepted
summary: "ADR-043 — Minimum Viable Simulator for Skew Detection. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-043: Minimum Viable Simulator for Skew Detection

**Status:** Accepted

**Context:** Need to verify production feature engineering matches R&D notebook without building full market simulation.

**Decision:** Implement regression test comparing production output to ground truth:

1. **Scope:** Only tests feature/prediction logic, not P&L or market dynamics.
2. **Implementation:** Script iterates historical pools, compares PredictionEngine output to pre-computed ground truth.

**Consequences:**

- **Positive:** Fast, deterministic verification. Low implementation effort. Catches training-serving skew.
- **Negative:** Doesn't test market behavior. No backtesting capability.
