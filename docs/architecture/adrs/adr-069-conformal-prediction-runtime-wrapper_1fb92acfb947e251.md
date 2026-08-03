---
id: 1fb92acfb947e251
alias: "cabbage sing recycle income lawsuit chuckle"
kind: adr
title: "ADR-069: Conformal Prediction Runtime Wrapper"
created: 2026-05-04
updated: 2026-05-11
domain: technical
subsystem: observability_and_operations
doc_role: reference
canon_status: mixed
doc_status: final
decision_number: 69
decision_status: accepted
summary: "ADR-069 — Conformal Prediction Runtime Wrapper. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-069: Conformal Prediction Runtime Wrapper

**Status:** Narrowed. Parquet-calibration runtime conformalization remains a compatibility path. The later XGB JSON threshold companion is now also inactive lineage after the decision-funnel scaffold closeout.

**Posture note (2026-05-11):** Do not read this entry as the current repo-default serving contract. Trading is suspended, old XGB artifacts are inactive/to be superseded, and `decision_funnel_v1` is the intended next scaffold. Preserve this ADR as compatibility-path lineage for conformal serving.

**Context:** Conformal prediction requires a held-out calibration set to provide valid uncertainty quantification. The initial implementation tried to save the conformalized model, which violated the statistical requirements.

**Decision:** Create conformal wrapper at runtime using separate calibration set:

1. **Separate Calibration Artifact:** Save `frontier_calibration_set_v1.0.parquet` as distinct artifact.
2. **Runtime Conformalization:** Load base model and calibration set, create `SplitConformalClassifier` at startup.
3. **95% Confidence Level:** Use 0.95 confidence for prediction sets.
4. **Set Membership Check:** Replace probability threshold with check for 1 in prediction set.

**Consequences:**

- **Positive:** Statistically valid uncertainty quantification. Prevents data leakage. Proper separation of training and calibration.
- **Negative:** Slightly longer startup time. Additional artifact to manage. More complex initialization.
