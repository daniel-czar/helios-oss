---
id: 13df11ce2bb6e8ee
kind: adr
title: "ADR-064: Stale Data Handling with Metric Tracking"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: observability_and_operations
doc_role: reference
canon_status: current
doc_status: final
decision_number: 64
decision_status: accepted
summary: "ADR-064 — Stale Data Handling with Metric Tracking. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-064: Stale Data Handling with Metric Tracking

**Status:** Accepted

**Context:** The PriceMonitorTask was making exit decisions based on potentially stale liquidity data during data pipeline delays. This could trigger incorrect stop-losses or miss take-profit opportunities.

**Decision:** Add freshness checking with visibility rather than blocking:

1. **Configurable Freshness Threshold:** Check data age against `LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS`.
2. **Skip with Metrics:** Don't make exit decisions on stale data, but track occurrences via `stale_data_exit_skips` metric.
3. **Cache Format Evolution:** Support both old 2-tuple and new 3-tuple cache format for backward compatibility.
4. **Continue Monitoring:** Keep checking positions even with stale data, as freshness may improve.

**Consequences:**

- **Positive:** Prevents incorrect trading decisions based on outdated prices. Provides visibility into data pipeline health.
- **Negative:** May delay exits during data pipeline issues. Adds complexity to cache management.
