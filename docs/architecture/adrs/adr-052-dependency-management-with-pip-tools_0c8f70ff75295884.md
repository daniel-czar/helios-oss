---
id: 0c8f70ff75295884
kind: adr
title: "ADR-052: Dependency Management with pip-tools"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 52
decision_status: accepted
summary: "ADR-052 — Dependency Management with pip-tools. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-052: Dependency Management with pip-tools

**Status:** Accepted

**Context:** Dependency drift between environments risks stability and reproducibility.

**Decision:** Use pip-tools for lock files:

1. **requirements.in:** Direct dependencies only.
2. **requirements.txt:** Full locked dependency tree.
3. **Both in Git:** Version control both files.

**Consequences:**

- **Positive:** Guaranteed reproducible builds. Explicit dependency visibility.
- **Negative:** Must run pip-compile for updates. Larger requirements.txt file.
