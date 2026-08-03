---
id: 8d5ec0b3cbfff6ca
kind: adr
title: "ADR-062: Multi-Provider Security Orchestration"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: observability_and_operations
doc_role: reference
canon_status: current
doc_status: final
decision_number: 62
decision_status: accepted
summary: "ADR-062 — Multi-Provider Security Orchestration. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-062: Multi-Provider Security Orchestration

**Status:** Accepted

**Context:** The system needed to support multiple security check providers (TokenSniffer, RugCheck) with different APIs, data formats, and reliability characteristics. A decision was needed on how to orchestrate multiple providers when both are available.

**Decision:** Implement a SecurityClient orchestrator with three modes:

1. **Single Provider Mode:** Use only TokenSniffer OR RugCheck based on configuration.
2. **Parallel Execution Mode:** When "both" is selected, run checks in parallel via `asyncio.gather`.
3. **Conservative Aggregation:** Take worst-case score, union all exploits, block if ANY provider detects hard blockers.
4. **Provider-Specific Normalization:** Each provider client normalizes responses to common `SecurityResponse` format.

**Consequences:**

- **Positive:** Maximum security when using multiple providers. Flexible configuration for different deployment scenarios. Clean abstraction over provider differences.
- **Negative:** Increased latency when using both providers. Higher API costs. Complex aggregation logic.
