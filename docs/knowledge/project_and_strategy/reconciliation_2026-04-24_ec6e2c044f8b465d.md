---
id: ec6e2c044f8b465d
kind: note
title: "Reconciliation Note — 2026-04-24 (XGB promotion contract pass)"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: project_and_strategy
doc_role: concept
canon_status: historical
doc_status: final
summary: "Snapshot of the 2026-04-24 reconciliation that froze the repo-side XGB promotion contract: ADR-164 as canonical overlay, no-FAISS xgb_buy_v1, singleton raw-threshold runtime, direct 4x+6h."
tags: [reconciliation, adr, xgb, promotion, contract, helios]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---

# Reconciliation Note — 2026-04-24 (XGB promotion contract pass)

> **Snapshot.** This page records the reconciliation between the ADR ledger and current code, tracked strategy docs, model artifacts, and the repo-side XGB promotion contract frozen on `2026-04-24`. It is `canon_status: historical` because it describes a specific past reconciliation pass. For the present-tense contract, see the [ADR README](../../architecture/adrs/README.md).

## Repo-default canon at the time of this pass

For present-tense repo-default strategy and deployment truth, the pass treats [ADR-164](../../architecture/adrs/adr-164-repo-declared-xgb-promotion-contract_e24486da7c8e3e9c.md) as the canonical overlay on top of the older ledger, with [ADR-149](../../architecture/adrs/adr-149-render-tiny-live-deployment-contract_2adc1b367ccf80ea.md) still carrying the Render worker-topology contract.

[ADR-146](../../architecture/adrs/adr-146-canonical-live-s1-contract_1743b17884c16162.md) through [ADR-148](../../architecture/adrs/adr-148-direct-s1-exit-defaults-and-legacy-enrichment-compatibility_20ebc222e34a5af8.md) ([ADR-147](../../architecture/adrs/adr-147-runtime-conformal-threshold-companion-semantics_a9ac1e36b1df83aa.md) is the middle entry) are preserved as the earlier LGBM/conformal overlay (`canon_status: historical`); ADR-149 is the active deployment contract (`canon_status: current`).

The private chronological release ledger, including the pre-`1.0` version
line, is not included in this reference release.

## Specific findings recorded by the pass

- Underlying buy lineage for the current repo-default contract is the frozen no-FAISS `xgb_buy_v1` family.
- Canonical live entry contract is `prediction_set == [1] and entry_liquidity_usd >= 5000`.
- Canonical XGB runtime semantics are raw-threshold singleton gating; the older conformal middle band is compatibility-only.
- Canonical repo-default exit contract is direct `4x + 6h`.
- Active runtime bundle names are `frontier_model_xgb_buy_v1` and `frontier_threshold_gate_xgb_raw_balanced_040_v1`.
- Render remains the deployment platform, but the active posture is a worker-based tiny-live stack with repo-bundled `models/` artifacts; older cron/FAISS-era phrasing is historical.
- The exit model and legacy exit enrichment path remain available for compatibility, but they are not the canonical live contract.
