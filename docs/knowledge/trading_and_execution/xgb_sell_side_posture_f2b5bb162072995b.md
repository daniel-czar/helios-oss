---
id: f2b5bb162072995b
alias: "verify punch sheriff domain civil pulse"
kind: note
title: "XGB Sell-Side Posture (Superseded Lineage)"
created: 2026-04-24
updated: 2026-11-28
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

# XGB sell-side posture (superseded)

This page records the sell-side posture of the previously promoted XGB lane:
direct, rules-only `4x + 6h timeout` exits. For the present posture, start
with [Decision Funnel V1 Current Posture](../prediction_and_models/decision_funnel_v1_current_posture_cb98a884e28b374d.md).

After the `decision_funnel_v1` scaffold closeout, the recorded posture was:

- trading was suspended;
- prediction could still run, for system health rather than for active
  trading decisions;
- the old deployed XGB artifacts and the `4x + 6h` XGB lane were inactive and
  expected to be superseded;
- the decision funnel's final route-specific exit values remained activation
  blockers.

## Defaults the lane set

The lane set these repo defaults:

- `S1_TARGET_MULTIPLE=4.0`
- `S1_MAX_HOLD_HOURS=6`
- `TRADING_USE_LEGACY_EXIT_ENRICHMENT=false`
- `ENABLE_STOP_LOSS_EXITS=false`

Positions created under the lane were expected to open with
`target_multiple=4.0` and `max_hold_hours=6`.

## Why 4x + 6h

The blessed XGB branch was selected as a `4x / 4x` lane, not as a buy-only
swap onto the older `2x + 6h` continuity path. The repo-side promotion lane
was meant to prepare one internally consistent deployment target.

The rejected alternative was to keep the older `2x + 6h` continuity posture
under the new XGB entry gate. That would have created a mixed contract:
XGB `4x` entry-selection lineage with `2x + 6h` exits, which would have made
later rollout results harder to interpret and easier to misdescribe. The lane
avoided it by moving the repo defaults, position defaults, tests and docs
together.

## What stayed the same

- Exit execution stayed direct and rules-only.
- The service interface and the position schema stayed unchanged.
- The exit model needed no promotion for this lane; it remained
  compatibility-only.

## Lineage

[Sell-Side Decision](../history_and_superseded_paths/sell_side_decision_ed074925614fcbf5.md)
records how `2x + 6h` became the earlier canon. This posture replaced it as
the repo-default answer for the XGB promotion lane, and the decision funnel v1
posture later superseded this one.
