---
id: 49e8774c4474dacc
kind: adr
title: "ADR-012: Time Series Quality Metrics"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 12
decision_status: accepted
summary: "ADR-012 — Time Series Quality Metrics. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-012: Time Series Quality Metrics

**Status:** Accepted

**Context:** System needs to indicate quality and completeness of collected time series for ML analysis.

**Decision:** Defer quality metrics to ML phase:

1. **Raw data collection:** Pipeline focuses on acquisition only
2. **Post-collection analysis:** Quality metrics calculated during ML preprocessing

**Consequences:**

- **Positive:** Simpler pipeline. Flexible quality calculations in ML phase.
- **Negative:** Quality issues discovered late. Requires explicit ML workflow steps.
