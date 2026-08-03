---
id: 47cec7a6294999e0
kind: adr
title: "ADR-074: Worker Error Recovery Pattern"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 74
decision_status: accepted
summary: "ADR-074 — Worker Error Recovery Pattern. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-074: Worker Error Recovery Pattern

**Status:** Accepted

**Context:** Prediction workers experiencing transient failures (network timeouts, temporary DB unavailability) were using fixed 60-second retry delays, causing unnecessary resource waste during persistent failures and slow recovery from transient issues.

**Decision:** Implement exponential backoff with optional circuit breaker for worker error recovery:

1. Exponential backoff enabled by default (60s → 120s → 240s → capped at 600s)
2. Circuit breaker disabled by default, raises SystemExit(1) after configurable failure threshold when enabled
3. Pattern applies to both FrontierPredictionWorker and ExitPredictionWorker
4. Configuration via environment variables allows runtime tuning without code changes

**Consequences:**

**Positive:**

- Faster recovery from transient errors (first retry at 60s vs fixed 60s between all)
- Reduced resource consumption during persistent failures
- Optional container restart via circuit breaker for unrecoverable states

**Negative:**

- Added configuration complexity (5 new config parameters)
- Code duplication between workers (acceptable for 2 instances)
