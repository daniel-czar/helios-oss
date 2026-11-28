---
id: ec6e2c044f8b465d
kind: note
title: "Reconciliation Note — 2026-04-24 (XGB promotion contract pass)"
created: 2026-05-04
updated: 2026-11-28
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

# Reconciliation note — 2026-04-24 (XGB promotion contract pass)

This note records the reconciliation of 2026-04-24 between the ADR ledger and
current code, tracked strategy docs, model artifacts and the repo-side XGB
promotion contract frozen on `2026-04-24`. For the present-tense contract, see
the [ADR README](../../architecture/adrs/README.md).

## Canon at the time

For repo-default strategy and deployment truth, the pass treated
[ADR-164](../../architecture/adrs/adr-164-repo-declared-xgb-promotion-contract_e24486da7c8e3e9c.md)
as the canonical overlay on top of the older ledger.
[ADR-149](../../architecture/adrs/adr-149-render-tiny-live-deployment-contract_2adc1b367ccf80ea.md)
still carried the Render worker-topology contract and was the active
deployment contract (`canon_status: current`).

[ADR-146](../../architecture/adrs/adr-146-canonical-live-s1-contract_1743b17884c16162.md)
through
[ADR-148](../../architecture/adrs/adr-148-direct-s1-exit-defaults-and-legacy-enrichment-compatibility_20ebc222e34a5af8.md)
([ADR-147](../../architecture/adrs/adr-147-runtime-conformal-threshold-companion-semantics_a9ac1e36b1df83aa.md)
is the middle entry) were preserved as the earlier LGBM/conformal overlay
(`canon_status: historical`).

The private chronological release ledger, including the pre-`1.0` version
line, is not included in this reference release.

## Findings

- The underlying buy lineage for the repo-default contract was the frozen
  no-FAISS `xgb_buy_v1` family.
- The canonical live entry contract was
  `prediction_set == [1] and entry_liquidity_usd >= 5000`.
- The canonical XGB runtime semantics were raw-threshold singleton gating;
  the older conformal middle band was compatibility-only.
- The canonical repo-default exit contract was direct `4x + 6h`.
- The active runtime bundle names were `frontier_model_xgb_buy_v1` and
  `frontier_threshold_gate_xgb_raw_balanced_040_v1`.
- Render remained the deployment platform, with a worker-based tiny-live stack
  and repo-bundled `models/` artifacts; older cron/FAISS-era phrasing was
  historical.
- The exit model and the legacy exit enrichment path remained available for
  compatibility but were not the canonical live contract.
