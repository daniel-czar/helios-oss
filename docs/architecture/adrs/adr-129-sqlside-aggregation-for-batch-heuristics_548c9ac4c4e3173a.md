---
id: 548c9ac4c4e3173a
kind: adr
title: "ADR-129: SQL‑side Aggregation for Batch Heuristics"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 129
decision_status: accepted
summary: "ADR-129 — SQL‑side Aggregation for Batch Heuristics. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-129: SQL‑side Aggregation for Batch Heuristics

**Status:** Accepted

**Context:** Batch evaluation of pool health across many addresses can be done in Python (fetch and compute) or entirely in SQL. For reaping, we require performance, ordering correctness, and minimal client memory.

**Decision:** Use SQL CTEs with LATERAL scans and window functions to compute medians and consecutive‑failure streaks in one pass.

1. CTE pipeline: `candidates` → `timeseries_stats` (LATERAL last N within a buffered `lookback_minutes`) → `reapable`; live mode performs an UPDATE … RETURNING; dry‑run performs a SELECT.  
2. Use `INTERVAL '1 minute' * %(minutes)s` for index‑friendly filtering; derive `lookback_minutes` from windows and a buffer aligned to 15s cadence.  
3. Null‑safe checks: `COUNT(liquidity_usd)` for sufficiency; recent‑failures filter treats NULL as breaking the streak.

**Consequences:**

- Positive: Single round‑trip; scalable evaluation; leverages DB indexing; avoids Python CPU/memory overhead; clear ordering semantics.  
- Negative: Heavier SQL complexity; dependent on DB resources; requires buffer tuning and index hygiene.
