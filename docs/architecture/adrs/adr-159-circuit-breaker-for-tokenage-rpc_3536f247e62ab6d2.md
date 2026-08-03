---
id: 3536f247e62ab6d2
kind: adr
title: "ADR-159: Circuit Breaker for Token‑Age RPC"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 159
decision_status: accepted
previous_decision_numbers: ["ADR-122"]
summary: "ADR-159 — Circuit Breaker for Token‑Age RPC. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-159: Circuit Breaker for Token‑Age RPC

**Status:** Accepted

**Context:** RPC degradation should not cascade into the pipeline or exhaust retries.

**Decision:** Wrap token‑age page calls in an `AsyncCircuitBreaker` (failures=5, recovery=60s). Classify failed attempts as `UNKNOWN` and schedule TTL retry. Complement RpcClient’s own bounded retries.

**Consequences:**

- **Positive:** Prevents thundering herd; predictable backoff; clear observability when breaker opens.
- **Negative:** Adds another failure state to monitor; requires tuning thresholds.
