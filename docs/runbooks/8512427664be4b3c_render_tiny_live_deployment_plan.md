---
id: 8512427664be4b3c
alias: "lunar must outside siren tool own"
kind: runbook
title: "Historical Tiny-Live Deployment Plan"
created: 2026-04-13
updated: 2026-08-03
doc_status: final
canon_status: superseded
links:
  - rel: superseded_by
    id: cb98a884e28b374d
    note: "Decision funnel v1 current posture"
---

# Historical Tiny-Live Deployment Plan

## Status

This runbook is superseded and is retained only as an architectural lineage
marker. It is not an activation or deployment procedure.

The historical lane joined the pipeline, prediction, and trading services
around a frozen model bundle, a registry binding, database migrations, and a
small supervised capital posture. The project later suspended trading and
superseded that runtime with the decision-funnel architecture.

## Lessons Preserved

- Runtime artifacts, registry rows, feature order, and deployment configuration
  must be treated as one versioned contract.
- Startup must fail closed when a required artifact, checksum, schema column, or
  environment binding is absent.
- Prediction and trading services should come up in dependency order before
  any capital-bearing feature is enabled.
- Rollback should target a known stable deployed revision and configuration,
  not an untracked local backup.
- A small supervised deployment is an observation window, not evidence for
  scale-up.

## Public-Release Boundary

The original provider topology, artifact filenames, environment bindings,
database rollout records, monitoring channels, and rollback instructions are
private operational material and are not distributed in this reference
release.

For current product posture, see
[Decision Funnel V1 Current Posture](../knowledge/prediction_and_models/decision_funnel_v1_current_posture_cb98a884e28b374d.md).
