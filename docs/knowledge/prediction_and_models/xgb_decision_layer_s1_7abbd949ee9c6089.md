---
id: 7abbd949ee9c6089
alias: "kingdom tell fame tag ship duty"
kind: note
title: "XGB Decision Layer S1 (Superseded Lineage)"
created: 2026-04-24
updated: 2026-08-03
domain: technical
subsystem: prediction_and_models
doc_role: reference
canon_status: superseded
summary: "Superseded XGB promotion-lane lineage: raw-threshold `040`, unchanged entry interface, and faithful `4x + 6h` exits before the decision_funnel_v1 scaffold."
tags: [xgb, decision, frontier, strategy, contract]
projects: [project_helios]
code_paths:
  - helios/config.py
  - helios/prediction/
links:
  - rel: superseded_by
    id: cb98a884e28b374d
    note: "Decision funnel v1 current posture"
  - rel: see_also
    id: 904945baa3c94be6
    note: "XGB buy-runtime decision"
  - rel: see_also
    id: f2b5bb162072995b
    note: "XGB sell-side posture"
  - rel: supersedes
    id: 9b796ccd690dcd5d
    note: "Superseded LGBM decision layer"
---

# So what

This page is superseded lineage. It records the previous XGB promotion-lane contract, but it should not be read as current production activation truth.

Current posture after the `decision_funnel_v1` scaffold closeout:

- Trading is suspended.
- Prediction may still run for system health, not active trading decisions.
- The old deployed XGB artifacts are inactive and expected to be superseded.
- `decision_funnel_v1` is the intended next production architecture scaffold, but is not production-active.

For present-tense truth, start with [Decision Funnel V1 Current Posture](decision_funnel_v1_current_posture_cb98a884e28b374d.md).

The superseded XGB S1 contract was:

- entry:
  - `buy_prediction_set == [1]`
  - `entry_liquidity_usd >= 5000`
- sell:
  - direct rules-only `4x + 6h timeout`

The canonical runtime bundle for that contract is:

- model: `frontier_model_xgb_buy_v1`
- companion: `frontier_threshold_gate_xgb_raw_balanced_040_v1`
- runtime semantics: raw threshold gate, not conformal ambiguity semantics

This document is lineage for that earlier promotion lane. It does not claim that Render, the production DB, or active trading are currently using these artifacts.

Distribution boundary: the artifact names and checksums below describe the
historical private runtime. Trained models and runtime bundles are not included
in this reference release.

# Superseded Repo Contract

- frozen buy lineage:
  - family: `xgb_buy_v1`
  - source model artifact: withheld
  - source prediction artifact: withheld
- active runtime pair:
  - `frontier_model_xgb_buy_v1:v1.0`
  - `frontier_threshold_gate_xgb_raw_balanced_040_v1:v1.0`
- active runtime path:
  - no FAISS
  - artifacts were bundled under `models/` in the historical private runtime
  - `buy_probability` remains observability, not a hidden second gate

# Entry Semantics

- The trading interface is intentionally unchanged:
  - `buy_prediction_set`
  - `entry_liquidity_usd`
- The superseded XGB companion emits only singleton prediction sets:
  - score `< 0.40` -> `[0]`
  - score `>= 0.40` -> `[1]`
- The older conformal middle band `[0, 1]` was not part of the XGB contract.
- Trading still fail-closes missing or sub-floor `entry_liquidity_usd`.

# Exit Semantics

- New S1 positions now default to:
  - `target_multiple=4.0`
  - `max_hold_hours=6`
- `TRADING_USE_LEGACY_EXIT_ENRICHMENT=false` remains the canonical posture.
- The exit model remains compatibility-only and does not redefine the direct S1 exit contract.

# Staged Sibling Boundary

- `frontier_threshold_gate_xgb_raw_default_050_v1` was historically staged on
  disk in the private runtime.
- Its role in this lane is fixed:
  - staged-only
  - non-canonical
  - absent from canonical verifier keys
  - absent from canonical registration SQL
  - absent from canonical manifest truth

# Relationship To Older Docs

- [DecisionLayer S1 Decision](../history_and_superseded_paths/decision_layer_s1_9b796ccd690dcd5d.md) is now historical lineage for the prior LGBM/conformal/`2x + 6h` canon.
- [Phase 3A3 Buy-Side Decision](../history_and_superseded_paths/phase_3a3_buy_side_decision_13aa1777102012c6.md) remains useful for the earlier LGBM branch and `0.52` anchor, but it is no longer the present-tense repo answer.
- [Sell-Side Decision](../history_and_superseded_paths/sell_side_decision_ed074925614fcbf5.md) remains useful for how `2x + 6h` became canon in the previous lane, but it is no longer the present-tense repo answer.
