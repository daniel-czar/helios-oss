---
id: 7abbd949ee9c6089
alias: "kingdom tell fame tag ship duty"
kind: note
title: "XGB Decision Layer S1 (Superseded Lineage)"
created: 2026-04-24
updated: 2026-11-28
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

# XGB decision layer S1 (superseded)

This page records the S1 contract of the XGB promotion lane. The lane
replaced the LGBM/conformal/`2x + 6h` canon and was itself superseded by the
`decision_funnel_v1` scaffold; its old deployed artifacts were inactive at
suspension. The page makes no claim that Render, the production database or
active trading were using these artifacts at suspension. For the posture at
suspension, read
[Decision Funnel V1 Current Posture](decision_funnel_v1_current_posture_cb98a884e28b374d.md).

The artifact names and checksums referred to here describe the historical
private runtime. Trained models and runtime bundles are not included in this
reference release.

## The S1 contract

| Side | Rule |
| :-- | :-- |
| Entry | `buy_prediction_set == [1]` and `entry_liquidity_usd >= 5000` |
| Sell | direct rules-only `4x + 6h timeout` |

## Runtime bundle

- Frozen buy lineage: family `xgb_buy_v1`; the source model and source
  prediction artifacts are withheld.
- Canonical runtime pair: `frontier_model_xgb_buy_v1:v1.0` (model
  `frontier_model_xgb_buy_v1`) and
  `frontier_threshold_gate_xgb_raw_balanced_040_v1:v1.0` (companion
  `frontier_threshold_gate_xgb_raw_balanced_040_v1`).
- Semantics: a raw threshold gate, not conformal ambiguity semantics.
- No FAISS. In the historical private runtime the artifacts were bundled
  under `models/`.
- `buy_probability` is observability, not a hidden second gate.

## Entry semantics

- The trading interface stayed deliberately unchanged:
  `buy_prediction_set` and `entry_liquidity_usd`.
- The XGB companion emitted only singleton prediction sets: score `< 0.40`
  gave `[0]`, score `>= 0.40` gave `[1]`. The older conformal middle band
  `[0, 1]` was not part of the XGB contract.
- Trading still fail-closes missing or sub-floor `entry_liquidity_usd`.

## Exit semantics

- New S1 positions default to `target_multiple=4.0` and `max_hold_hours=6`.
- `TRADING_USE_LEGACY_EXIT_ENRICHMENT=false` remains the canonical posture.
- The exit model was compatibility-only and did not redefine the direct S1
  exit contract.

## Staged sibling

`frontier_threshold_gate_xgb_raw_default_050_v1` was staged on disk in the
historical private runtime. Its role in this lane was fixed: staged-only,
non-canonical, and absent from canonical verifier keys, canonical
registration SQL and canonical manifest truth.

## Earlier lineage

These pages record what the XGB lane replaced:

- [DecisionLayer S1 Decision](../history_and_superseded_paths/decision_layer_s1_9b796ccd690dcd5d.md):
  the prior LGBM/conformal/`2x + 6h` canon.
- [Phase 3A3 Buy-Side Decision](../history_and_superseded_paths/phase_3a3_buy_side_decision_13aa1777102012c6.md):
  the earlier LGBM branch and its `0.52` anchor.
- [Sell-Side Decision](../history_and_superseded_paths/sell_side_decision_ed074925614fcbf5.md):
  how `2x + 6h` became canon in the previous lane.
