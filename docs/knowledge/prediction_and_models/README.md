---
id: 19cd1534203844dd
alias: "border hamster escape document lounge hub"
kind: index
title: "Prediction & Models"
created: 2026-05-04
updated: 2026-05-11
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

## Charter

This lane owns the runtime model surface. It covers the `decision_funnel_v1` scaffold, frontier model lineage, sidecar/model artifact contracts, threshold gates, dense feature-window assembly, and how model output is interpreted into the singleton-`[1]` trading boundary. If you need to know whether the current model surface is scaffold-ready versus production-active, start here.

## Near-MECE seams

- **Looks adjacent but lives elsewhere — strategy contract (entry/exit rules, runtime artifact bundle, canon registry):** the present-tense answer to "what is the system doing right now?" → see [`project_and_strategy/`](../project_and_strategy/README.md). This lane explains the model; that lane states the contract.
- **Looks adjacent but lives elsewhere — signal claiming and trade execution:** how a signal becomes a trade → see [`trading_and_execution/`](../trading_and_execution/README.md).
- **Looks adjacent but lives elsewhere — ML Lab training, sidecar packaging, backfill, and dataset curation:** see [`research_backfill_and_validation/`](../research_backfill_and_validation/README.md). This lane covers serving; that one covers offline research construction and proof.

## Current pages

- `reference`: [Decision Funnel V1 Current Posture](decision_funnel_v1_current_posture_cb98a884e28b374d.md) — current scaffold-versus-activation truth.
- `reference` (`canon_status: superseded`): [XGB Decision Layer S1](xgb_decision_layer_s1_7abbd949ee9c6089.md) — inactive XGB promotion-lane lineage.
- `reference` (`canon_status: superseded`): [XGB Buy Runtime Decision](xgb_buy_runtime_decision_904945baa3c94be6.md) — inactive XGB source lineage and raw-threshold gate.
- `concept`: [Dense 15s ML Frame — Option B Assemble-on-Read](dense_15s_assemble_on_read_10e6b76ed21644d2.md) — why we serve dense 15s frames assembled-on-read instead of from a persisted grid.
- `concept`: [Dense 15s Trader Metrics — ML Retraining Semantics](dense_15s_trader_metrics_ml_semantics_be09c427ef662d8d.md) — source contract for trader counts; mixing hazard before retraining.
- `concept`: [Unique Trader Windows & HLL](unique_trader_windows_hll_11fc4557732f4570.md) — 15s micro-windows and 24h rollups; HLL vs exact sets; safety caps.
- `concept`: [Age-Only Enrichment & Lifecycle Exclusion](age_only_enrichment_02251e0614fe4db7.md) — token-age classification and the established-pool exclusion path.
- `reference`: [Training Backfill Dataset Factsheet](training_backfill_dataset_factsheet_a64feeb8db9f4dd8.md) — what the core training corpus contains and how it was bounded.
- `reference`: [ML Lab Research Control Plane](../research_backfill_and_validation/ml-lab-control-plane_4e56fe4b26e51c70.md) — adjacent offline research-control-plane truth for specs, manifests, sidecar packages, and temporal holdout evidence.

## Related architecture (non-wiki)

- [Architecture Overview](../../architecture/da3349d4a7994708_architecture_overview.md)

## Related runbooks

- [Decision Funnel V1 Activation Runbook](../../runbooks/c0dffc6a1fb59387_decision_funnel_v1_activation_runbook.md)
- [Model Observatory Local Runbook](../../runbooks/e08668c62ddb1bd5_model_observatory_local_runbook.md)

## Code paths

- `helios/prediction/` — frontier runtime, decision-funnel facade integration, legacy companion paths
- `helios/prediction/funnel/` — scaffold contracts, manifest validation, runner, sidecar/model/rule/arbitration seams
- `models/` — runtime artifacts (legacy XGB bundles, threshold gates, future promoted decision-funnel manifests)

## Historical / superseded

See [`history_and_superseded_paths/`](../history_and_superseded_paths/README.md) for:
- LGBM/conformal-era decision layer (`decision_layer_s1_9b796ccd690dcd5d.md`)
- Earlier LGBM buy-side canon (`phase_3a3_buy_side_decision_13aa1777102012c6.md`)
- FAISS-era runtime gotchas (`cbec655570cc42e4_kb_faiss_macos_arm64_gotchas.md`)
- XGB promotion-lane pages in this lane after the decision-funnel scaffold closeout

## Known gaps

- The exit model (T+30m) does not have a dedicated `concept` page on the level the frontier does. Candidate for Phase 4.
