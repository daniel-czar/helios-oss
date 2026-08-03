---
id: cb98a884e28b374d
alias: "slide shed cancel shallow recall pledge"
kind: kb
title: "Decision Funnel V1 Current Posture"
created: 2026-05-11
updated: 2026-05-11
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

# Decision Funnel V1 Current Posture

## So what

`decision_funnel_v1` is the intended next production architecture scaffold for Helios prediction. It is ready for PR/merge discussion as a scaffold, not production-active and not final model-quality signoff.

The current operational posture remains deliberately conservative:

- Trading is suspended.
- Prediction may still run for service health, startup, schema, metrics, and verifier checks, but not as an active trading-decision source.
- The previously deployed XGB artifacts are old, inactive, and expected to be superseded by promoted decision-funnel artifacts.
- The scaffold exists to make the next activation auditable; it does not by itself activate a production model stack.

## What the scaffold provides

The branch introduces a first-class `decision_funnel_v1` runtime family behind the existing prediction service facade:

- explicit runtime-family policy in `helios/utils/frontier_runtime_contract.py`
- manifest-first startup and activation verification in `helios/prediction/main.py` and `helios/prediction/funnel/activation.py`
- an in-process `DecisionFunnelRunner` owned by `helios/prediction/funnel/runner.py`
- typed contracts for hard gates, sidecars, model stages, arbitration, terminal decisions, and route metadata
- `queue_disposition` on `predictions_outbox`
- `prediction_funnel_attempts` for retryable non-terminal no-decision state
- route-specific exit metadata propagation without exposing funnel trace/provenance internals to trading
- bounded topology metrics and a private activation verifier

This is a scaffold because the runtime shape, validation surfaces, and trading boundary are in place, while final production artifacts and policy values are not.

## Trading boundary

The trading boundary remains intentionally simple:

- Only exact singleton `[1]` is the live buy signal.
- Durable `[0]` rows are audit-only by default via `queue_disposition='audit_only'`.
- Retryable topology, data, sidecar, model, or infrastructure no-decision paths do not write terminal outbox rows; they update retry state through `prediction_funnel_attempts`.
- Trading consumes resolved route-exit metadata only after it is valid; it does not consume the funnel graph, traces, sidecar internals, or model-stage provenance.

## Activation blockers

Production activation remains blocked until all of these are true:

- promoted decision-funnel manifest, model, and sidecar artifacts exist
- `model_registry` rows and `MODEL_DIR` paths prove those artifacts are reachable and checksummed
- the decision-funnel verifier passes against the intended production database and deployed artifact directory
- final A/B/C scoring artifacts and thresholds are approved
- final tie-break policy is approved
- final route-specific exit values are approved
- deployment and runbook proof show the intended runtime family, manifest, registry rows, and service behavior; use `docs/runbooks/c0dffc6a1fb59387_decision_funnel_v1_activation_runbook.md` for the compact activation checklist

Until then, `decision_funnel_v1` is a merge-discussion scaffold only.

## Relationship to XGB docs

The XGB pages remain useful lineage. They explain the previous repo-declared XGB promotion lane, raw-threshold companion, and faithful `4x + 6h` posture. They should not be read as saying that old XGB artifacts are currently making live trading decisions.

When a page says "current XGB" in a historical section, read it as current for that earlier promotion lane, not the active trading posture after this scaffold closeout.

## Reading order

For present-tense posture, read:

1. This page.
2. The canon registry at `docs/knowledge/project_and_strategy/canon_registry_c151ad3c469820d9.md`.
3. The architecture overview at `docs/architecture/da3349d4a7994708_architecture_overview.md`.
4. The activation runbook at `docs/runbooks/c0dffc6a1fb59387_decision_funnel_v1_activation_runbook.md` only when the promoted artifacts exist.
5. The prediction/trading cadence page if the question is about worker loops while trading is suspended.
