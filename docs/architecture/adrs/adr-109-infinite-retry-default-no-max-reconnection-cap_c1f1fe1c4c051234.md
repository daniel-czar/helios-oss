---
id: c1f1fe1c4c051234
kind: adr
title: "ADR-109: Infinite Retry Default (No Max Reconnection Cap)"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 109
decision_status: accepted
summary: "ADR-109 — Infinite Retry Default (No Max Reconnection Cap). Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-109: Infinite Retry Default (No Max Reconnection Cap)

**Status:** Accepted
 **Context:** Need reconnection policy for prolonged outages. Finite cap requires fatal callback or process exit - adds complexity and operational edge cases.
 **Decision:** Infinite retry by default (`WS_RECONNECT_MAX_ATTEMPTS=None`). Exponential backoff capped at 5 minutes prevents thundering herd. External supervisors (systemd, k8s) handle process restarts if needed.
**Consequences:**

- **Positive:** Always tries to reconnect. Simple behavior (no exhaustion states). Works for unsupervised deployments. Aligns with "degrade gracefully" principle.
- **Negative:** Prolonged outage = continuous (capped) retry attempts. Metrics show reconnection rate; operators intervene if needed.
- **Override:** Can set finite cap for supervised environments that prefer process restart over infinite retry.
 - **Related Patterns:** Aligns with ADR‑005/ADR‑008 resilience patterns (backoff/circuit breaker) while keeping WS reconnects infinite by default. External supervisors (systemd, k8s) manage process restarts.

------
