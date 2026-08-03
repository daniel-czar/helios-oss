---
id: 96e31e757b0efef8
kind: adr
title: "ADR-115: Hysteresis Thresholds for Circuit Breakers"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 115
decision_status: accepted
summary: "ADR-115 — Hysteresis Thresholds for Circuit Breakers. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-115: Hysteresis Thresholds for Circuit Breakers

**Status:** Accepted  
**Context:** Divergence-based circuit breakers can "flap" if using the same threshold for entering and exiting the triggered state.  
**Decision:** Use different thresholds for trigger (5%) and clear (2%) conditions, creating a hysteresis band that prevents rapid state oscillation. The 3% band balances sensitivity with stability.  
**Consequences:**

* Positive: Prevents flapping around threshold. Reduces false positives and alert fatigue. More predictable operational behavior.
* Negative: Slightly slower to clear after recovery. Additional configuration complexity.

---
