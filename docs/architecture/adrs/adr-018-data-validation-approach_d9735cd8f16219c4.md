---
id: d9735cd8f16219c4
kind: adr
title: "ADR-018: Data Validation Approach"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 18
decision_status: accepted
summary: "ADR-018 — Data Validation Approach. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-018: Data Validation Approach

**Status:** Accepted

**Context:** Data quality important but complex validation adds overhead to MVP pipeline.

**Decision:** Minimal validation in pipeline:

1. **Critical checks only:** Address format, timestamp parsing, basic types
2. **Defer complex validation:** Leave to ML preprocessing phase

**Consequences:**

- **Positive:** Simpler pipeline logic. Flexible ML-phase validation.
- **Negative:** Some bad data enters database. Greater ML preprocessing burden.
