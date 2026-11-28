---
id: cb98a884e28b374d
alias: "slide shed cancel shallow recall pledge"
kind: kb
title: "Decision Funnel V1 Current Posture"
created: 2026-05-11
updated: 2026-11-28
domain: technical
subsystem: prediction_and_models
doc_role: reference
canon_status: current
doc_status: final
summary: "Current scaffold-versus-activation posture for the decision_funnel_v1 prediction runtime."
tags: [prediction, decision-funnel, runtime, scaffold, activation]
projects: [project_helios]
code_paths:
  - helios/utils/frontier_runtime_contract.py
  - helios/prediction/main.py
  - helios/prediction/prediction_engine.py
  - helios/prediction/funnel/
  - helios/database/prediction.py
  - helios/database/trading.py
  - helios/trading/engine.py
  - helios/trading/registry.py
links:
  - rel: see_also
    id: c151ad3c469820d9
    note: "Canon registry"
  - rel: see_also
    id: 7abbd949ee9c6089
    note: "Superseded XGB decision-layer lineage"
  - rel: see_also
    id: 904945baa3c94be6
    note: "Superseded XGB buy-runtime lineage"
  - rel: see_also
    id: f2b5bb162072995b
    note: "Superseded XGB sell-side lineage"
  - rel: see_also
    id: c0dffc6a1fb59387
    note: "Decision funnel v1 activation runbook"
---

# Decision funnel v1 posture

`decision_funnel_v1` is the intended next production architecture for Helios
prediction: a scaffold, not an activated production model stack. The runtime
shape, validation surfaces and trading boundary are in place; the final
production artifacts and policy values are not. The scaffold exists to make
the next activation auditable.

## Status at suspension

Trading was suspended. The prediction service could still run for service
health, startup, schema, metrics and verifier checks, but it was not a
trading-decision source. The previously deployed XGB artifacts were old and
inactive, made no live trading decisions, and were expected to be superseded
by promoted decision-funnel artifacts.

## What the scaffold provides

The scaffold adds a first-class `decision_funnel_v1` runtime family behind the
existing prediction service facade:

- explicit runtime-family policy in `helios/utils/frontier_runtime_contract.py`
- manifest-first startup and activation verification in
  `helios/prediction/main.py` and `helios/prediction/funnel/activation.py`
- an in-process `DecisionFunnelRunner` owned by
  `helios/prediction/funnel/runner.py`
- typed contracts for hard gates, sidecars, model stages, arbitration,
  terminal decisions and route metadata
- `queue_disposition` on `predictions_outbox`
- `prediction_funnel_attempts` for retryable non-terminal no-decision state
- route-specific exit metadata propagation that does not expose funnel
  trace or provenance internals to trading
- bounded topology metrics and a private activation verifier

## Trading boundary

- Only exact singleton `[1]` remains the live buy signal for any future
  activation.
- Durable `[0]` rows are audit-only by default, through
  `queue_disposition='audit_only'`.
- Retryable topology, data, sidecar, model or infrastructure no-decision
  paths write no terminal outbox rows; they update retry state in
  `prediction_funnel_attempts`.
- Trading consumes resolved route-exit metadata only once it is valid. It
  never consumes the funnel graph, traces, sidecar internals or model-stage
  provenance.

## Activation blockers

Production activation is blocked until all of these are true:

- promoted decision-funnel manifest, model and sidecar artifacts exist;
- `model_registry` rows and `MODEL_DIR` paths prove those artifacts are
  reachable and checksummed;
- the decision-funnel verifier passes against the intended production
  database and deployed artifact directory;
- the final A/B/C scoring artifacts and thresholds are approved;
- the final tie-break policy is approved;
- the final route-specific exit values are approved;
- deployment and runbook proof show the intended runtime family, manifest,
  registry rows and service behavior. The compact activation checklist is
  `docs/runbooks/c0dffc6a1fb59387_decision_funnel_v1_activation_runbook.md`.

## Relationship to the XGB pages

The XGB pages are lineage. They explain the previous repo-declared XGB
promotion lane, its raw-threshold companion and the faithful `4x + 6h`
posture. Where a historical section says "current XGB", it means current for
that earlier promotion lane, not the trading posture described above.

## Reading order

For the posture, read:

1. This page.
2. The canon registry at
   `docs/knowledge/project_and_strategy/canon_registry_c151ad3c469820d9.md`.
3. The architecture overview at
   `docs/architecture/da3349d4a7994708_architecture_overview.md`.
4. The activation runbook at
   `docs/runbooks/c0dffc6a1fb59387_decision_funnel_v1_activation_runbook.md`,
   only once the promoted artifacts exist.
5. The prediction and trading worker cadence page,
   `docs/knowledge/trading_and_execution/prediction_and_trading_worker_polling_cadence_63d5cc492facf982.md`,
   for questions about worker loops while trading was suspended.
