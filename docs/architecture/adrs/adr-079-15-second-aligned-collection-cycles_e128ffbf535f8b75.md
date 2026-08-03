---
id: e128ffbf535f8b75
kind: adr
title: "ADR-079: 15-Second Aligned Collection Cycles"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 79
decision_status: accepted
summary: "ADR-079 — 15-Second Aligned Collection Cycles. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-079: 15-Second Aligned Collection Cycles

**Status**: Accepted

**Context**: ML models require consistent time-series data with predictable intervals.

**Decision**: Align all data collection to 15-second boundaries based on wall clock time (seconds % 15 == 0).

**Consequences**:

- Positive: Consistent time-series data. Predictable collection times. Clean aggregation boundaries.
- Negative: Potential data staleness up to 14.9 seconds. Must handle cycle overruns.
- Note (pool inception): We never create per-pool “partial” windows shorter than 15 seconds. Swaps that occur immediately after pool creation (e.g., at T0+6s) are assigned to the first aligned 15s window (e.g., [05:29:15, 05:29:30)), not to a dedicated [T0, T0+15s) bucket. For “time since inception” features, use the curated inception timestamp (`t_inception_utc` / `open_time`) rather than the first window’s `window_start`.
