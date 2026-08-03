---
id: 88cff5f0df2db3f2
kind: adr
title: "ADR-165: Scam Gate as Pre-Execution Predicate Layer"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: safety_and_quality_controls
doc_role: reference
canon_status: current
doc_status: final
decision_number: 165
decision_status: accepted
summary: "ADR-165 — Scam Gate as Pre-Execution Predicate Layer. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-165: Scam Gate as Pre-Execution Predicate Layer

**Status:** Accepted

**Context:** Pool labelling under ADR-139–145 captures coordinated-launch and supply-concentration evidence asynchronously, but the trading service still bought tokens whose creator wallets were already linked to known scam clusters or whose supply distribution implied a manipulated launch. The earlier labeller-only posture was correct for offline ML feature lineage but wrong as a serving gate: by the time a label appeared on `pool_labels`, a position could already be open. We needed a serving-time predicate layer that could share rule logic with the offline labeller, run synchronously inside `DecisionAndRiskEngine.should_buy`, and remain default-off until the rules and the operator-driven blacklist were proven on live evidence.

**Decision:** Treat scam classification as a pre-execution predicate layer separate from the labeller:

1. **Shared rule definitions:** `helios/scam_gate/predicates.py` exports `scam_gate_predicates_v1` plus the four canonical labels (`scam:blacklisted_creator`, `scam:supply_outside_pool`, `scam:same_slot_whale`, `scam:same_slot_coordinated`) used by both the serving path and the async evidence/audit path.
2. **Default-off serving:** `SCAM_GATE_ENABLED=false` is the default; serving enforcement is opt-in until the rules and the active blacklist version (`SCAM_GATE_ACTIVE_BLACKLIST_VERSION`) are validated against live evidence.
3. **Always-on evidence:** Async evidence writing through `helios/scam_gate/observability.py` is governed by labeller toggles independent of the serving switch, so `pool_labels` accumulates audit data even before serving is turned on.
4. **Operator path:** A standalone `helios/scam_gate/blacklist_builder.py` plus a periodic Dune-backed CEX-snapshot refresh resolve scam wallets offline; live serving consumes the resulting blacklist version, never the live builder run.

**Consequences:**

- **Positive:** New serving rules can ship as default-off, accumulate evidence, and only be promoted to enforcement once predicates and blacklists are honest. Labeller and serving paths share one rule definition, eliminating drift between offline ML features and live trading decisions.
- **Negative:** The trading service now depends on `helios/scam_gate/` and on the active blacklist version rolled out separately. Operators must understand that "scam-gate enabled" and "scam-gate evidence" are independent toggles; flipping the wrong one is a real failure mode.
