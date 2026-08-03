---
id: f2b5bb162072995b
alias: "verify punch sheriff domain civil pulse"
kind: note
title: "XGB Sell-Side Posture (Superseded Lineage)"
created: 2026-04-24
updated: 2026-05-11
domain: technical
subsystem: trading_and_execution
doc_role: reference
canon_status: superseded
summary: "Superseded faithful direct `4x + 6h` sell posture for the repo-side XGB promotion lane."
tags: [xgb, sell, exit, posture, hold]
projects: [project_helios]
code_paths:
  - helios/config.py
  - helios/trading/tasks/monitor.py
links:
  - rel: superseded_by
    id: cb98a884e28b374d
    note: "Decision funnel v1 current posture"
  - rel: see_also
    id: 7abbd949ee9c6089
    note: "XGB decision layer"
  - rel: supersedes
    id: ed074925614fcbf5
    note: "Superseded sell-side canon"
---

# So what

This page is superseded lineage. It records the faithful sell-side posture for the previous promoted XGB lane; it should not be read as saying that XGB trading is currently active.

Current posture after the `decision_funnel_v1` scaffold closeout:

- Trading is suspended.
- Prediction may still run for system health, not active trading decisions.
- The old deployed XGB artifacts and `4x + 6h` XGB lane are inactive and expected to be superseded.
- Final decision-funnel route-specific exit values remain activation blockers.

For present-tense truth, start with [Decision Funnel V1 Current Posture](../prediction_and_models/decision_funnel_v1_current_posture_cb98a884e28b374d.md).

The faithful sell-side posture for that superseded XGB lane was direct rules-only `4x + 6h timeout`.

Keeping the older `2x + 6h` continuity posture under the new XGB entry gate would create a mixed contract. This lane intentionally avoids that by moving the repo defaults, position defaults, tests, and docs together.

# Superseded XGB Defaults

- `S1_TARGET_MULTIPLE=4.0`
- `S1_MAX_HOLD_HOURS=6`
- `TRADING_USE_LEGACY_EXIT_ENRICHMENT=false`
- `ENABLE_STOP_LOSS_EXITS=false`

Positions created under the superseded XGB lane were expected to open with:

- `target_multiple=4.0`
- `max_hold_hours=6`

# Why This Is The Honest Posture

- The blessed XGB branch was selected as a `4x / 4x` lane, not as a buy-only swap onto the older `2x + 6h` continuity path.
- The repo-side promotion lane is meant to prepare one internally consistent deployment target.
- Mixing XGB `4x` entry-selection lineage with `2x + 6h` exits would make later rollout results harder to interpret and easier to misdescribe.

# What Stayed The Same

- Exit execution is still direct and rules-only.
- The service interface and position schema are unchanged.
- The exit model remains compatibility-only and does not need promotion for this lane.

# Historical Boundary

- [Sell-Side Decision](../history_and_superseded_paths/sell_side_decision_ed074925614fcbf5.md) remains useful lineage for how `2x + 6h` became the earlier canon.
- It is no longer the present-tense repo-default answer for the XGB promotion lane.
