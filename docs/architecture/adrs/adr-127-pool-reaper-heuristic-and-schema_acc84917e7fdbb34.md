---
id: acc84917e7fdbb34
kind: adr
title: "ADR-127: Pool Reaper Heuristic and Schema"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 127
decision_status: accepted
summary: "ADR-127 — Pool Reaper Heuristic and Schema. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-127: Pool Reaper Heuristic and Schema

**Status:** Accepted

**Context:** The RPC pipeline was spending RPC and database resources monitoring pools whose liquidity had effectively collapsed. We needed an automated, explainable way to inactivate such pools while preserving an audit trail and without risking interference with open trading positions or the reference pool.

**Decision:** Introduce a liquidity‑based reaping heuristic with provenance and a periodic worker.

1. Heuristic (AND): lifecycle ∈ {ACTIVE, EARLY_COOLDOWN, LATE_COOLDOWN}; age > grace; not reference; no open positions; data sufficiency ≥ min samples; median(liquidity_usd) < threshold; most recent K windows all < threshold.  
2. Grace period: default 31 minutes to allow sufficient data accumulation post‑creation.  
3. Provenance: add inline columns on `pools` (`manual_inactive`, `reaped_at`, `reaped_reason`, `reaped_meta`) for atomic updates and easy debugging.  
4. Execution: run every 5 minutes; dry‑run mode logs candidates only; NULL‑safe behavior (insufficient data → no action).  
5. Coexistence: lifecycle remains orthogonal; reaper may inactivate at any stage; enforce a “state floor” by skipping pools with `OPEN`/`PENDING_EXIT` positions.

**Consequences:**

- Positive: Reduced steady‑state RPC/DB load; robust signal independent of price noise; auditable decisions via inline provenance; manual override supported.  
- Negative: Wider `pools` table; conservative heuristic may leave some dead pools active longer; 5‑minute cadence adds latency but reduces DB contention.
