---
id: 7877746ed155bf02
kind: adr
title: "ADR-041: Enforced Column Ordering for Inference"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 41
decision_status: accepted
summary: "ADR-041 — Enforced Column Ordering for Inference. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-041: Enforced Column Ordering for Inference

**Status:** Accepted

**Context:** LightGBM models are sensitive to feature column order. Mismatch between training and inference causes silent failures with garbage predictions.

**Decision:** Enforce canonical column order via persisted configuration:

1. **Save Order:** Training script saves feature order to feature_order.json.
2. **Runtime Enforcement:** PredictionEngine reorders DataFrame columns before inference.

**Consequences:**

- **Positive:** Eliminates column mismatch risk. Makes prediction deterministic.
- **Negative:** Additional artifact to maintain. Must keep synchronized with training.
