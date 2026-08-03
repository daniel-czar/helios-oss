---
id: 4a2ced050d13a7bc
kind: adr
title: "ADR-138: Feature-Flagged Jito Integration (Default Disabled)"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: trading_and_execution
doc_role: reference
canon_status: current
doc_status: final
decision_number: 138
decision_status: accepted
summary: "ADR-138 — Feature-Flagged Jito Integration (Default Disabled). Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-138: Feature-Flagged Jito Integration (Default Disabled)

**Status:** Accepted

**Context:** Jito integration changes the execution path and cost profile. We need a safe rollout mechanism that allows enabling/disabling MEV-protected execution without code changes or redeploys, and we want the system to behave exactly as before when Jito is off.

**Decision:** Gate all Jito behavior behind a `JITO_ENABLED` feature flag that defaults to false.

1. Add `JITO_ENABLED` to `AppConfig` with default `False`, and guard initialization of Jito components (`JitoTipOracle`, `AdaptiveTipStrategy`, `HeliusSender`, `JitoExecutorIntegration`) behind this flag.  
2. Keep the standard RPC execution path as the baseline, with Jito considered an overlay that can be toggled on for selected environments.  
3. Ensure tests and local environments default to Jito disabled, with explicit opt-in for MEV experiments and staging.

**Consequences:**

- Positive: Safe rollout and rollback with a single environment variable; preserves legacy behavior by default; simplifies troubleshooting by allowing quick isolation of Jito-related issues.  
- Negative: Risk of forgetting to enable Jito in production; additional configuration surface and documentation required; some code paths remain lightly exercised if Jito is rarely enabled.
