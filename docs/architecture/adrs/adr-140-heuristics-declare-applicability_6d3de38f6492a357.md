---
id: 6d3de38f6492a357
kind: adr
title: "ADR-140: Heuristics Declare Applicability"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: safety_and_quality_controls
doc_role: reference
canon_status: current
doc_status: final
decision_number: 140
decision_status: accepted
summary: "ADR-140 — Heuristics Declare Applicability. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-140: Heuristics Declare Applicability

**Status:** Accepted

**Context:** Different AMM programs have different mechanics. Pump.fun's bonding curve legitimately distributes tokens before pool creation, making some heuristics invalid. Per-program configuration creates deep nesting complexity.

**Decision:** Each heuristic declares its own applicability via `applicable_programs`:

1. Heuristics define `applicable_programs`: list of program IDs or `"*"` for all
2. Non-applicable pools receive `NULL` labels (not FALSE)
3. Kill principles consume labels program-agnostically
4. Example: `supply_outside_pool` excludes Pump.fun, those pools get NULL

**Consequences:**

- **Positive:** Flat configuration structure, easy to add new AMMs, principles remain simple, clear semantics for "not applicable" vs "checked and OK"
- **Negative:** Must understand NULL semantics, heuristics need AMM-specific knowledge, potential for misconfiguration if programs wrongly included/excluded
