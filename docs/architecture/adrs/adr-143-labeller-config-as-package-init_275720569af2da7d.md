---
id: 275720569af2da7d
kind: adr
title: "ADR-143: Labeller Config as Package Init"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: safety_and_quality_controls
doc_role: reference
canon_status: current
doc_status: final
decision_number: 143
decision_status: accepted
summary: "ADR-143 — Labeller Config as Package Init. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-143: Labeller Config as Package Init

**Status:** Accepted

**Context:** Labeller configuration needs a home. Creating `helios/config/labeller_config.py` conflicts with existing `helios/config.py`. Separate config file adds unnecessary indirection for small, stable configuration.

**Decision:** Place configuration directly in `helios/labeller/__init__.py`:

1. `HEURISTIC_DEFINITIONS`, `KILL_PRINCIPLES`, `LABELLER_SETTINGS` in `__init__.py`
2. Import as: `from helios.labeller import KILL_PRINCIPLES`
3. Keeps labeller package self-contained
4. Follows Python pattern for config-only packages

**Consequences:**

- **Positive:** No naming conflicts, clean imports, self-contained package, follows Python conventions, easier to find configuration
- **Negative:** Configuration mixed with package initialization, larger `__init__.py` file, potential for circular imports if not careful
