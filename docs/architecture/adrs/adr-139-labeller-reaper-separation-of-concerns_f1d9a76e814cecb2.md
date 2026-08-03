---
id: f1d9a76e814cecb2
kind: adr
title: "ADR-139: Labeller/Reaper Separation of Concerns"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: safety_and_quality_controls
doc_role: reference
canon_status: current
doc_status: final
decision_number: 139
decision_status: accepted
summary: "ADR-139 — Labeller/Reaper Separation of Concerns. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-139: Labeller/Reaper Separation of Concerns

**Status:** Accepted

**Context:** Coordinated launch detection requires both pattern identification and action decisions. Coupling detection logic with kill decisions creates rigid, hard-to-tune systems that can't evolve independently.

**Decision:** Separate detection (labelling) from action (killing) into distinct components:

1. **Discovery:** Applies structural criteria (hard facts, binary decisions)
2. **Labeller:** Applies heuristic labels (annotation only, no status change)  
3. **Reaper:** Consumes labels and makes kill decisions based on principles

**Consequences:**

- **Positive:** Composable rules ("kill if A AND B"), independent tuning of detection vs action thresholds, observability into detection without affecting pool status, testable pure functions
- **Negative:** Slight latency between label application and kill (60s cycle each), additional database columns for labels, more complex debugging path
