---
id: 36bcc19168ca13c9
kind: adr
title: "ADR-001: Language and Framework Selection"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 1
decision_status: accepted
summary: "ADR-001 — Language and Framework Selection. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-001: Language and Framework Selection

**Status:** Accepted

**Context:** The project required a language suitable for data collection, API integration, and database operations with future ML capabilities.

**Decision:** Use Python with asyncio for implementation:

1. **Python as primary language:** Rich ecosystem for data processing and ML integration
2. **Asyncio for concurrency:** Handle multiple API requests efficiently without threading complexity

**Consequences:**

- **Positive:** Rapid development with extensive libraries. Lower barrier for small team. Strong ML ecosystem.
- **Negative:** Performance limitations vs systems languages. GIL constraints for CPU-bound work.
