---
id: 0764e1bdce42dfcf
kind: adr
title: "ADR-060: Shared Circuit Breaker Infrastructure"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: observability_and_operations
doc_role: reference
canon_status: current
doc_status: final
decision_number: 60
decision_status: accepted
summary: "ADR-060 — Shared Circuit Breaker Infrastructure. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-060: Shared Circuit Breaker Infrastructure

**Status:** Accepted

**Context:** Multiple external API clients (Solscan, Jupiter, TokenSniffer, CoinGecko) had inconsistent error handling and resilience patterns. Some had custom circuit breaker implementations while others had none, creating maintenance burden and inconsistent behavior during service outages.

**Decision:** Create a centralized circuit breaker utility that all external API clients use:

1. **Shared `AsyncCircuitBreaker` Class:** Located in `helios/utils/circuit_breaker.py`, provides state management for CLOSED, OPEN, and HALF_OPEN states.
2. **Per-Endpoint Isolation:** Each API endpoint gets its own breaker to prevent one failing endpoint from affecting others.
3. **Smart 429 Handling:** Automatically parses Retry-After headers and forces circuit open for the specified duration.
4. **HALF_OPEN Requirements:** Requires N consecutive successes before fully closing, preventing premature recovery.

**Consequences:**

- **Positive:** Consistent resilience pattern across all external integrations. Prevents cascading failures and resource exhaustion during outages.
- **Negative:** Adds slight complexity to API client initialization. Requires configuration of failure thresholds per service.
