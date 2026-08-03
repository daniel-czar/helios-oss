---
id: 4ce475ea8ba95d3f
kind: adr
title: "ADR-157: Kill Switch via Observe‑Only Mode"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 157
decision_status: accepted
previous_decision_numbers: ["ADR-120"]
summary: "ADR-157 — Kill Switch via Observe‑Only Mode. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-157: Kill Switch via Observe‑Only Mode

**Status:** Accepted

**Context:** Need ability to disable gating quickly during incidents or staged rollout while retaining visibility.

**Decision:** `TOKEN_AGE_GATING_ENABLED` flag. When false: verification + metrics still run; pools are activated regardless. Metrics record hypothetical decisions (`would_*`).

**Consequences:**

- **Positive:** Safe fail‑open; supports A/B evaluation; fast rollback path.
- **Negative:** Temporary exposure to recycled tokens when disabled.
