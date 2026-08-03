---
id: c93890303b3f0ac5
kind: adr
title: "ADR-118: Exponential Backoff for Background Loops"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 118
decision_status: accepted
summary: "ADR-118 — Exponential Backoff for Background Loops. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-118: Exponential Backoff for Background Loops

**Status:** Accepted  
**Context:** Background monitoring loops need resilience during extended failures without creating tight retry loops or log flooding.  
**Decision:** Implement exponential backoff (2^n seconds, capped at 30s) on consecutive errors in background loops, with success immediately resetting the counter. Alert after 3 consecutive failures if alerts enabled.  
**Consequences:**

* Positive: Prevents resource exhaustion. Self-healing on recovery. Clear error escalation pattern. Production resilience.
* Negative: Slower recovery after multiple failures. Additional state management for error counting.

---
