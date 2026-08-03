---
id: a9ac1e36b1df83aa
kind: adr
title: "ADR-147: Runtime Conformal Threshold Companion Semantics"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: history_and_superseded_paths
doc_role: reference
canon_status: historical
doc_status: final
decision_number: 147
decision_status: accepted
summary: "ADR-147 — Runtime Conformal Threshold Companion Semantics. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-147: Runtime Conformal Threshold Companion Semantics

**Status:** Accepted

**Context:** The canonical no-FAISS frontier runtime no longer ships a parquet calibration artifact as its primary serving companion. The live runtime needed a deterministic, artifact-registered serving contract that preserves the audited split-conformal semantics without recreating the older FAISS/parquet deployment burden.

**Decision:** Serve the canonical frontier runtime through a JSON threshold companion:

1. **Canonical companion artifact:** Use `frontier_conformal_buy_alt_v1` as the active conformal runtime companion.
2. **Serving implementation:** `PredictionEngine` uses `BinaryThresholdConformalClassifier` for the canonical live path while retaining the parquet-calibration path only as compatibility support.
3. **Ambiguous middle band:** Scores between `negative_class_threshold` and `positive_class_threshold` remain ambiguous `[0, 1]`.
4. **Confident-buy band:** Singleton `[1]` remains reserved for the confident-buy region only.
5. **Artifact governance:** Companion checksum and registry rows are part of the active runtime contract and must match the repo-shipped bundle.

**Consequences:**

- **Positive:** Removes canonical dependence on the older calibration parquet and FAISS-era frontier runtime. Preserves the audited ambiguity semantics directly in runtime artifacts and code.
- **Negative:** The code now supports two conformal serving paths, so docs must keep canonical versus compatibility behavior explicit.
