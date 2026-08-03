---
id: 20ebc222e34a5af8
kind: adr
title: "ADR-148: Direct S1 Exit Defaults and Legacy Enrichment Compatibility"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: history_and_superseded_paths
doc_role: reference
canon_status: historical
doc_status: final
decision_number: 148
decision_status: accepted
summary: "ADR-148 — Direct S1 Exit Defaults and Legacy Enrichment Compatibility. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-148: Direct S1 Exit Defaults and Legacy Enrichment Compatibility

**Status:** Accepted

**Context:** Earlier trading ADRs assumed positions would open before exit targets were known, creating a T+15 to T+30 monitoring blind spot. The reconciled live strategy instead uses a fixed rules-only exit policy and only keeps exit enrichment for compatibility or non-canonical flows.

**Decision:** Make direct S1 exit defaults canonical and legacy enrichment optional:

1. **Position defaults:** New positions default to `target_multiple=2.0` and `max_hold_hours=6`.
2. **Compatibility gate:** `TRADING_USE_LEGACY_EXIT_ENRICHMENT=false` is the canonical setting; legacy enrichment remains opt-in only.
3. **Schema contract:** Trading preflight requires direct-exit columns plus `predictions_outbox.entry_liquidity_usd`; the rollout migration sets the open-position hold default to `6`.
4. **Stop-loss posture:** Canonical live behavior uses `ENABLE_STOP_LOSS_EXITS=false`; stop-loss remains an explicit overlay, not a default live rule.
5. **Exit model role:** The exit model remains compatibility-only in the artifact manifest and should not be described as the canonical live exit contract.

**Consequences:**

- **Positive:** Removes the canonical monitoring blind spot, reduces live dependency on delayed exit enrichment, and aligns the trading runtime with the fixed `2x + 6h` strategy contract.
- **Negative:** Two execution modes remain in code, so operators and docs must be precise about whether legacy enrichment is enabled.
