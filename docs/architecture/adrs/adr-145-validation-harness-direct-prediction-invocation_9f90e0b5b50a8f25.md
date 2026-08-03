---
id: 9f90e0b5b50a8f25
kind: adr
title: "ADR-145: Validation Harness Direct Prediction Invocation"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: safety_and_quality_controls
doc_role: reference
canon_status: current
doc_status: final
decision_number: 145
decision_status: accepted
summary: "ADR-145 — Validation Harness Direct Prediction Invocation. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-145: Validation Harness Direct Prediction Invocation

**Status:** Accepted

**Context:** The validation harness needs to generate predictions for backfilled pools. The production prediction service uses time-based worker polling that discovers candidates via database scans. Running the full worker would require waiting for real time to pass or complex time simulation.

**Decision:** Invoke prediction engine directly for specified pools, bypassing worker discovery:

1. `PredictionRunner` calls `PredictionEngine.generate_prediction()` directly with pool addresses
2. Bypasses `FrontierPredictionWorker` and `ExitPredictionWorker` polling loops
3. Inserts complete predictions (frontier + exit) via `insert_complete_prediction()`
4. Combined with ADR-144 bypass flags to allow prediction on historical data

**Consequences:**

- **Positive:** Deterministic execution (no polling delays), fast validation runs, exercises core ML inference path, validates feature extraction and model loading
- **Negative:** Doesn't test worker polling/discovery logic, doesn't test scan-claim pattern (but these are well-covered by unit tests and low-risk code paths)
