---
id: 86a9e8a9dcf5cb55
alias: "mammal exercise clerk rigid frequent pride"
kind: note
title: "ML Lab Modeling Contract"
created: 2026-04-06
updated: 2026-05-01
status: active
summary: "Task, model, stage, and evaluation rules for the ML lab workspace."
---

# Modeling Contract

- Tasks declare framing, supervision mode, target kind, and evaluation intent.
- Prediction stages emit typed heads with explicit `head_id`, `task_id`, and `output_kind`.
- Decision and ensemble stages consume explicit head references rather than implicit columns.
- Stage-local metrics are mandatory for predictive stages; `stage_evaluator` is optional extra reporting.
- Learned preprocessing is applied once per stage at the training boundary, after stage population resolution and before fit or prediction.
- The runtime must not invent hidden model-local preprocessing paths; it either consumes the aligned stage-local state or fails closed.
- Unified OOF outputs must keep fold-local lineage separate from the held-out-safe state in their manifests and reports.
- Anomaly-screen stages support `isolation_forest` and `one_class_svm` as unsupervised model families.
- Prediction-stage `training_policy.sample_weighting` may declare binary class balancing and column-value row weights; weights are computed inside each fit population, including OOF folds.
