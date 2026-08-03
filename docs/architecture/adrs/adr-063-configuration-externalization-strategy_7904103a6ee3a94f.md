---
id: 7904103a6ee3a94f
kind: adr
title: "ADR-063: Configuration Externalization Strategy"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: observability_and_operations
doc_role: reference
canon_status: current
doc_status: final
decision_number: 63
decision_status: accepted
summary: "ADR-063 — Configuration Externalization Strategy. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-063: Configuration Externalization Strategy

**Status:** Accepted

**Context:** The codebase contained approximately 30 hardcoded values for timeouts, thresholds, batch sizes, and API parameters. This prevented operational tuning without code deployment and made the system inflexible to changing conditions.

**Decision:** Migrate all operationally tunable values to environment variables:

1. **Structured Sections:** Organize config into logical sections (TIME_INTERVALS, API_SERVICE_PARAMETERS, DATABASE_SETTINGS).
2. **Service-Prefixed Naming:** Use prefixes like `TRADING_*`, `PREDICTION_*`, `SOLSCAN_*` for clarity.
3. **JSON Support:** Add helpers for complex config (lists, dicts) via JSON parsing.
4. **Retain Defaults:** All values have sensible defaults in constants.py for zero-config startup.

**Consequences:**

- **Positive:** Enables runtime tuning without code deployment. Clear separation of concerns. Supports different configurations per environment.
- **Negative:** Increases configuration surface area. Risk of misconfiguration. Requires documentation of all parameters.
