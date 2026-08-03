---
id: fef490308521c9c2
kind: adr
title: "ADR-071: Configuration vs Constants Separation Architecture"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: observability_and_operations
doc_role: reference
canon_status: current
doc_status: final
decision_number: 71
decision_status: accepted
summary: "ADR-071 — Configuration vs Constants Separation Architecture. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-071: Configuration vs Constants Separation Architecture

**Status:** Accepted

**Context:** The system had no clear distinction between values that operators should tune (configuration) and values fundamental to the algorithms (constants). This led to confusion about what could be safely changed and what would break the system.

**Decision:** Establish clear separation between configuration and constants:

1. **`config.py`:** TRUE configuration - values that change between environments, loaded from environment variables.
2. **`constants.py`:** Domain constants - algorithmic invariants like batch sizes, intervals, model parameters.
3. **Backward Compatibility:** AppConfig imports and exposes all constants as attributes to avoid breaking changes.
4. **Validation Layer:** Type conversion, validation, and warnings at startup for configuration values.
5. **Clear Documentation:** Constants marked with "DO NOT CHANGE" warnings where applicable.

**Consequences:**

- **Positive:** Clear operational boundaries. Safer deployments. Self-documenting code. Prevents accidental breakage from casual tuning.
- **Negative:** Dual-file maintenance. Must decide where each value belongs. Temporary redundancy during transition.
