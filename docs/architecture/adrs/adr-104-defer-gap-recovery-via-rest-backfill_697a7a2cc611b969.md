---
id: 697a7a2cc611b969
kind: adr
title: "ADR-104: Defer Gap Recovery via REST Backfill"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 104
decision_status: accepted
summary: "ADR-104 — Defer Gap Recovery via REST Backfill. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-104: Defer Gap Recovery via REST Backfill

**Status:** Accepted
 **Context:** Need to handle events missed during reconnection windows (4-45s typical). REST API scanning for missed events is complex and costly without purpose-built APIs.
 **Decision:** Defer gap recovery. Accept small gaps (2-5 snapshots) as tolerable for 0-45min GOLD window. Monitor gap frequency; add recovery later if proven necessary.
**Consequences:**

- **Positive:** Avoid 100+ RPC calls per 45s gap. No timestamp→slot mapping complexity. Simpler implementation (3 modules vs 7). Faster delivery.
- **Warning:** Missed events not recovered automatically. High disconnect frequency would accumulate gaps.
- **Future:** If gaps become problematic, consider redundant WS connections (simpler) before REST recovery.
 - **Related:** ADR‑020 established forward‑only collection; this ADR clarifies the WS reconnection gap stance under v2 robustness.

------
