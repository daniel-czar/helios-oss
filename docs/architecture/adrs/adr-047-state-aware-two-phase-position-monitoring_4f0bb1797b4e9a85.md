---
id: 4f0bb1797b4e9a85
alias: "excuse frown furnace walk trust dream"
kind: adr
title: "ADR-047: State-Aware Two-Phase Position Monitoring"
created: 2026-05-04
updated: 2026-05-11
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: historical
doc_status: final
decision_number: 47
decision_status: accepted
summary: "ADR-047 — State-Aware Two-Phase Position Monitoring. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-047: State-Aware Two-Phase Position Monitoring

**Status:** Historical for the current posture; compatibility-only when legacy exit enrichment is re-enabled.

**Posture note (2026-05-11):** This blind-spot model applied when profit targets arrived later via exit enrichment. Current trading is suspended, and final decision-funnel route-specific exit values remain activation blockers.

**Context:** Exit_bucket unavailable until T+30m creates monitoring blind spot from T+15m to T+30m where positions lack profit targets.

**Decision:** Implement state-aware monitoring phases:

1. **Pre-Enrichment:** Monitor only for catastrophic events (stop-loss, liquidity collapse).
2. **Post-Enrichment:** Full exit logic with profit targets and time limits.
3. **Sweeper:** Reset stuck PENDING_EXIT positions for re-evaluation.

**Consequences:**

- **Positive:** Immediate risk management from position open. Capital preservation during blind spot.
- **Negative:** Complex branching logic. Additional configuration parameters required.
