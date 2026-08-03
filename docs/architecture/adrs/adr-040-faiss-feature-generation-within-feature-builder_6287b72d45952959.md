---
id: 6287b72d45952959
alias: "glad diet slender menu family prosper"
kind: adr
title: "ADR-040: FAISS Feature Generation within Feature Builder"
created: 2026-05-04
updated: 2026-05-11
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: historical
doc_status: final
decision_number: 40
decision_status: accepted
summary: "ADR-040 — FAISS Feature Generation within Feature Builder. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-040: FAISS Feature Generation within Feature Builder

**Status:** Historical for the current runtime posture; compatibility-only for FAISS-era frontier paths.

**Posture note (2026-05-11):** Trading is suspended and `decision_funnel_v1` is the intended next scaffold. Preserve this ADR as lineage for older FAISS-based frontier families and optional non-canonical paths that still materialize `winner_neighbor_ratio`; do not read it as active trading truth.

**Context:** The winner_neighbor_ratio feature requires FAISS index search. Clear ownership of this complex logic was needed to maintain module boundaries.

**Decision:** Fully encapsulate FAISS feature generation in FeatureBuilder:

1. **Dependency Injection:** PredictionEngine loads FAISS artifacts and injects into FeatureBuilder.
2. **Conditional Execution:** Feature only calculated when include_faiss_feature=True.

**Consequences:**

- **Positive:** Clean module boundaries. All feature logic co-located. Testable in isolation.
- **Negative:** FeatureBuilder has external dependencies. Complex initialization.
