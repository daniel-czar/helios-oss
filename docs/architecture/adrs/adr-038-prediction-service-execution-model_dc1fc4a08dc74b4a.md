---
id: dc1fc4a08dc74b4a
alias: "swing wreck choice breeze input pink"
kind: adr
title: "ADR-038: Prediction Service Execution Model"
created: 2026-05-04
updated: 2026-05-11
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: mixed
doc_status: final
decision_number: 38
decision_status: accepted
summary: "ADR-038 — Prediction Service Execution Model. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-038: Prediction Service Execution Model

**Status:** Narrowed. The service split remains active, but current trading is suspended and the next activation path is the `decision_funnel_v1` scaffold.

**Posture note (2026-05-11):** `FrontierPredictionWorker` and `ExitPredictionWorker` still exist. Prediction may run for health/runtime checks while trading is suspended; do not read the older T+15/T+30 live-trading dependency as current activation truth.

**Context:** The system needed clear execution timing and fault tolerance for two-stage prediction generation (Frontier/BUY at T+15m and Exit/SELL at T+30m). The T+15m BUY signal is critical for latency while other components can fail without blocking trades.

**Decision:** Implement two independent workers in a separate prediction service:

1. **Independent Workers:** `FrontierPredictionWorker` INSERTs partial records at T+15m with null exit_bucket. `ExitPredictionWorker` UPDATEs records at T+30m with exit predictions.
2. **Service Separation:** Data Pipeline Service handles only collection. Prediction Service runs only prediction workers.

**Consequences:**

- **Positive:** Maximum fault isolation. Prioritized latency for critical BUY signal. Clear service boundaries.
- **Negative:** Temporal dependency where exit_bucket unavailable at buy decision. Additional service to manage.
