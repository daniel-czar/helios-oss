---
id: 19cd1534203844dd
alias: "border hamster escape document lounge hub"
kind: index
title: "Prediction & Models"
created: 2026-05-04
updated: 2026-11-28
domain: technical
subsystem: prediction_and_models
doc_role: index
canon_status: current
doc_status: final
summary: "Decision-funnel scaffold, frontier and exit model lineage, runtime contracts, threshold gates, sidecar packaging, dense feature assembly."
tags: [prediction, model, decision-funnel, xgb, frontier, exit, feature]
projects: [project_helios]
code_paths:
  - helios/prediction/
  - models/
---

# Prediction & Models

This lane covers the runtime model surface: the `decision_funnel_v1`
scaffold, frontier model lineage, sidecar and model artifact contracts,
threshold gates, dense feature-window assembly, and how model output maps to
the singleton-`[1]` trading boundary. Start here to learn what is scaffold and
what was production-active.

## Pages

| Page | Role | What it answers |
| :-- | :-- | :-- |
| [Decision Funnel V1 Current Posture](decision_funnel_v1_current_posture_cb98a884e28b374d.md) | `reference` | What the scaffold provides, and what blocked activation at suspension. |
| [XGB Decision Layer S1](xgb_decision_layer_s1_7abbd949ee9c6089.md) | `reference`, superseded | The S1 contract of the inactive XGB promotion lane. |
| [XGB Buy Runtime Decision](xgb_buy_runtime_decision_904945baa3c94be6.md) | `reference`, superseded | XGB source lineage, its artifact pair and the raw-threshold gate. |
| [Dense 15s ML Frame — Option B Assemble-on-Read](dense_15s_assemble_on_read_10e6b76ed21644d2.md) | `concept` | Why dense 15s frames are assembled on read instead of stored as a persisted grid. |
| [Dense 15s Trader Metrics — ML Retraining Semantics](dense_15s_trader_metrics_ml_semantics_be09c427ef662d8d.md) | `concept` | Which trader count matches a 15s swap window; the mixing hazard before retraining. |
| [Unique Trader Windows & HLL](unique_trader_windows_hll_11fc4557732f4570.md) | `concept` | 15s micro-windows and 24h rollups; HLL versus exact sets; safety caps. |
| [Age-Only Enrichment & Lifecycle Exclusion](age_only_enrichment_02251e0614fe4db7.md) | `concept` | Token-age classes, and how established pools leave ACTIVE monitoring. |
| [Training Backfill Dataset Factsheet](training_backfill_dataset_factsheet_a64feeb8db9f4dd8.md) | `reference` | What the core training corpus contains and how it was bounded. |
| [ML Lab Research Control Plane](../research_backfill_and_validation/ml-lab-control-plane_4e56fe4b26e51c70.md) | `reference`, in `research_backfill_and_validation/` | The adjacent offline control plane: specs, manifests, sidecar packages, temporal holdout evidence. |

Superseded pages carry `canon_status: superseded`. The XGB promotion-lane
pages stayed in this lane after the decision-funnel scaffold closeout.

## Lives elsewhere

| Topic | Lane |
| :-- | :-- |
| The strategy contract: entry and exit rules, runtime artifact bundle, canon registry | [`project_and_strategy/`](../project_and_strategy/README.md). This lane explains the model; that lane states the contract. |
| Signal claiming and trade execution | [`trading_and_execution/`](../trading_and_execution/README.md) |
| ML Lab training, sidecar packaging, backfill, dataset curation | [`research_backfill_and_validation/`](../research_backfill_and_validation/README.md). This lane covers serving; that lane covers offline construction and proof. |
| Earlier model canon | [`history_and_superseded_paths/`](../history_and_superseded_paths/README.md): the [LGBM/conformal-era decision layer](../history_and_superseded_paths/decision_layer_s1_9b796ccd690dcd5d.md), the [earlier LGBM buy-side canon](../history_and_superseded_paths/phase_3a3_buy_side_decision_13aa1777102012c6.md), [FAISS-era runtime gotchas](../history_and_superseded_paths/faiss_macos_arm64_gotchas_cbec655570cc42e4.md) |

## Related architecture and runbooks

- [Architecture Overview](../../architecture/da3349d4a7994708_architecture_overview.md)
- [Decision Funnel V1 Activation Runbook](../../runbooks/c0dffc6a1fb59387_decision_funnel_v1_activation_runbook.md)
- [Model Observatory Local Runbook](../../runbooks/e08668c62ddb1bd5_model_observatory_local_runbook.md)

## Code

- `helios/prediction/` — frontier runtime, decision-funnel facade integration,
  legacy companion paths
- `helios/prediction/funnel/` — scaffold contracts, manifest validation,
  runner, sidecar/model/rule/arbitration seams
- `models/` — runtime artifacts (legacy XGB bundles, threshold gates, future
  promoted decision-funnel manifests); not included in this release

## Known gaps

- The exit model (T+30m) has no `concept` page at the depth of the frontier's.
