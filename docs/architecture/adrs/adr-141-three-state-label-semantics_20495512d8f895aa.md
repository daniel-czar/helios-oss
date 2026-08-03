---
id: 20495512d8f895aa
kind: adr
title: "ADR-141: Three-State Label Semantics"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: safety_and_quality_controls
doc_role: reference
canon_status: current
doc_status: final
decision_number: 141
decision_status: accepted
summary: "ADR-141 — Three-State Label Semantics. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-141: Three-State Label Semantics

**Status:** Accepted  

**Context:** Binary true/false labels can't distinguish between "not applicable", "not yet evaluated", and "evaluated but pattern not found". This ambiguity leads to incorrect kill decisions.

**Decision:** Use nullable boolean with explicit three-state semantics:

1. `NULL`: Not evaluated OR not applicable to this program
2. `FALSE`: Evaluated and pattern NOT detected
3. `TRUE`: Evaluated and pattern DETECTED
4. Kill principles handle NULL explicitly: `"any"` ignores NULL, `"all"` treats NULL as unsatisfied

**Consequences:**

- **Positive:** Clean handling of program-specific heuristics, no false positives from missing data, composable AND/OR logic works correctly, database nullability enforces semantics
- **Negative:** More complex than binary flags, requires explicit NULL handling in queries, developers must understand three-state logic
