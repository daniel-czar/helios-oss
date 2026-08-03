---
id: f6f584168c5297bb
kind: adr
title: "ADR-006: Configuration Management"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 6
decision_status: accepted
summary: "ADR-006 — Configuration Management. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-006: Configuration Management

**Status:** Accepted

**Context:** System requires various configuration parameters including sensitive credentials and operational settings.

**Decision:** Use environment variables via AppConfig class:

1. **Environment variables:** Primary configuration mechanism
2. **Dotenv support:** Local development via `.env` files
3. **Type conversion:** AppConfig handles validation and typing

**Consequences:**

- **Positive:** Secrets kept out of code. Platform-agnostic deployment. Easy runtime changes.
- **Negative:** Limited structure for complex configs. All changes require environment updates.
