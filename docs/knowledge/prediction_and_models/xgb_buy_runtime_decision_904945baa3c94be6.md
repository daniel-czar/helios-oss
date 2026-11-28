---
id: 904945baa3c94be6
alias: "motion enforce huge elegant net vessel"
kind: note
title: "XGB Buy Runtime Decision (Superseded Lineage)"
created: 2026-04-24
updated: 2026-11-28
domain: technical
subsystem: prediction_and_models
doc_role: reference
canon_status: superseded
summary: "Superseded XGB source lineage, runtime artifact pair, and raw-threshold gate semantics before the decision_funnel_v1 scaffold."
tags: [xgb, frontier, runtime, threshold, gate]
projects: [project_helios]
code_paths:
  - helios/prediction/
links:
  - rel: superseded_by
    id: cb98a884e28b374d
    note: "Decision funnel v1 current posture"
  - rel: see_also
    id: 7abbd949ee9c6089
    note: "XGB decision layer"
  - rel: supersedes
    id: 13aa1777102012c6
    note: "Superseded LGBM buy-side canon"
---

# XGB buy runtime (superseded)

This page records the XGB buy-runtime promotion lane. The lane replaced the
[LGBM buy-side canon](../history_and_superseded_paths/phase_3a3_buy_side_decision_13aa1777102012c6.md)
and was itself superseded by the `decision_funnel_v1` scaffold: a future
activation must promote decision-funnel artifacts and prove the verifier path
instead of relying on these old XGB artifacts, which remain the
`legacy_prediction_set` defaults. For the reference configuration, read
[Decision Funnel V1 Current Posture](decision_funnel_v1_current_posture_cb98a884e28b374d.md).

The promoted buy runtime was the frozen `xgb_buy_v1` pair, packaged as:

- `frontier_model_xgb_buy_v1:v1.0`
- `frontier_threshold_gate_xgb_raw_balanced_040_v1:v1.0`

The lane kept the existing trading interface and changed the runtime
semantics honestly: its canonical companion was a raw-threshold gate rather
than a conformal singleton/ambiguity wrapper. Trading needed no new interface
or database column to consume it.

The artifact names and checksums below describe the historical private
runtime. Trained models and runtime bundles are not included in this
reference release.

## Frozen source lineage

| Item | Value |
| :-- | :-- |
| Source run, source model artifact, source prediction artifact | withheld |
| Feature frame | `behavior_trajectory_t15_v1` |
| Filtered universe | `behavior_trajectory_t15_v1_entryliq_ge_5000_v1` |
| Label view | `r_realizable_scam_v1` |
| Policy row | `xgb_raw_balanced_040` |

## Runtime artifacts

| Role | Name | Checksum |
| :-- | :-- | :-- |
| Model | `frontier_model_xgb_buy_v1` | `0803ad0e36c6d450d2b5030ab2352593059550e4fcf0953f6d097cb2d5fef241` |
| Companion (`companion_kind: binary_threshold_gate_v1`, threshold `0.40`) | `frontier_threshold_gate_xgb_raw_balanced_040_v1` | `33676103526d7ee91eca119b0b8acc3b4d3347b91503bcf1dc5af6452caf7a0a` |
| Shared feature order | `feature_order` | `8a0ad455500f3bf79b8507088afa22e51912572bdc83449f80e91ada726fb4f0` |

## Runtime semantics

- `PredictionEngine` still produces `buy_probability`, `buy_prediction_set`
  and `entry_liquidity_usd`.
- The gate was explicit: score `< 0.40` gave `buy_prediction_set == [0]`;
  score `>= 0.40` gave `buy_prediction_set == [1]`. The path had no canonical
  ambiguous middle band.
- `ENTRY_ELIGIBILITY_MIN_LIQUIDITY_USD=5000.0` is a hard fail-closed floor;
  never loosen it as a tuning knob.

## Staged alternate

`frontier_threshold_gate_xgb_raw_default_050_v1` used the same model bundle
with threshold `0.50`. In the historical private runtime it was deliberately
staged on disk only, non-canonical, and absent from the then-current verifier
and registration truth.
