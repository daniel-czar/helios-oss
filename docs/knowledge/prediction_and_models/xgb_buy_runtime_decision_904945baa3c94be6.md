---
id: 904945baa3c94be6
alias: "motion enforce huge elegant net vessel"
kind: note
title: "XGB Buy Runtime Decision (Superseded Lineage)"
created: 2026-04-24
updated: 2026-08-03
domain: technical
subsystem: prediction_and_models
doc_role: reference
canon_status: superseded
summary: "Superseded XGB source lineage, runtime artifact pair, and raw-threshold gate semantics before the decision_funnel_v1 scaffold."
tags: [xgb, frontier, runtime, threshold, gate]
projects: [project_helios]
code_paths:
  - helios/prediction/
  - models/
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

# So what

This page is superseded lineage. It records the previous XGB buy-runtime promotion lane, not the current active trading-decision source.

Current posture after the `decision_funnel_v1` scaffold closeout:

- Trading is suspended.
- Prediction may still run for system health, not active trading decisions.
- The old deployed XGB artifacts are inactive and expected to be superseded.
- `decision_funnel_v1` is the intended next production architecture scaffold, but is not production-active.

For present-tense truth, start with [Decision Funnel V1 Current Posture](decision_funnel_v1_current_posture_cb98a884e28b374d.md).

The superseded promoted buy runtime was the frozen `xgb_buy_v1` pair packaged as:

- `frontier_model_xgb_buy_v1:v1.0`
- `frontier_threshold_gate_xgb_raw_balanced_040_v1:v1.0`

This path preserves the existing trading interface while changing the runtime semantics honestly: the canonical companion is a raw-threshold gate, not a conformal singleton/ambiguity wrapper.

Distribution boundary: the artifact names and checksums below describe the
historical private runtime. Trained models and runtime bundles are not included
in this reference release.

# Frozen Source Lineage

- source run: withheld
- source model artifact: withheld
- source prediction artifact: withheld
- feature frame: `behavior_trajectory_t15_v1`
- filtered universe: `behavior_trajectory_t15_v1_entryliq_ge_5000_v1`
- label view: `r_realizable_scam_v1`
- policy row: `xgb_raw_balanced_040`

# Superseded Runtime Artifacts

- model artifact:
  - name: `frontier_model_xgb_buy_v1`
  - checksum: `0803ad0e36c6d450d2b5030ab2352593059550e4fcf0953f6d097cb2d5fef241`
- companion artifact:
  - name: `frontier_threshold_gate_xgb_raw_balanced_040_v1`
  - checksum: `33676103526d7ee91eca119b0b8acc3b4d3347b91503bcf1dc5af6452caf7a0a`
  - `companion_kind: binary_threshold_gate_v1`
  - threshold: `0.40`
- shared feature-order artifact:
  - name: `feature_order`
  - checksum: `8a0ad455500f3bf79b8507088afa22e51912572bdc83449f80e91ada726fb4f0`

# Superseded Runtime Semantics

- `PredictionEngine` still produces:
  - `buy_probability`
  - `buy_prediction_set`
  - `entry_liquidity_usd`
- The superseded XGB gate was explicit:
  - score `< 0.40` -> `buy_prediction_set == [0]`
  - score `>= 0.40` -> `buy_prediction_set == [1]`
- There is no canonical ambiguous middle band on this path.
- `ENTRY_ELIGIBILITY_MIN_LIQUIDITY_USD=5000.0` remains a hard fail-closed lesson, not a tuning knob to loosen.

# Staged Alternate

- `frontier_threshold_gate_xgb_raw_default_050_v1` uses the same model bundle with threshold `0.50`.
- In the historical private runtime it was intentionally:
  - staged on disk only
  - non-canonical
  - absent from current verifier and registration truth

# Practical Implication

Trading did not need a new interface or a new DB column to consume the XGB lane. After the decision-funnel scaffold, this remains lineage: future activation must promote decision-funnel artifacts and prove the verifier path instead of relying on these old XGB artifacts.
