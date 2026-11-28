---
id: 8512427664be4b3c
alias: "lunar must outside siren tool own"
kind: runbook
title: "Historical Tiny-Live Deployment Plan"
created: 2026-04-13
updated: '2026-11-28'
doc_status: final
canon_status: superseded
links:
  - rel: superseded_by
    id: c0dffc6a1fb59387
    note: "Decision funnel v1 activation runbook replaces the tiny-live activation path"
  - rel: see_also
    id: cb98a884e28b374d
    note: "Decision funnel v1 current posture"
---

# Historical tiny-live deployment plan

This page is superseded. It is kept only as an architectural lineage marker
for the historical tiny-live deployment lane, and it is not an activation or
deployment procedure.

## History

The tiny-live lane joined the pipeline, prediction and trading services
around a frozen model bundle, a registry binding, database migrations and a
small supervised capital posture. The project later suspended trading and
superseded that runtime with the decision-funnel architecture.

## Lessons preserved

- Runtime artifacts, registry rows, feature order and deployment
  configuration must be treated as one versioned contract.
- Startup must fail closed when a required artifact, checksum, schema column
  or environment binding is absent.
- Prediction and trading services should come up in dependency order before
  any capital-bearing feature is enabled.
- Rollback should target a known stable deployed revision and configuration,
  not an untracked local backup.
- A small supervised deployment is an observation window, not evidence for
  scale-up.

## Public-release boundary

The original provider topology, artifact filenames, environment bindings,
database rollout records, monitoring channels and rollback instructions are
private operational material. This reference release does not include them.

For the activation procedure that replaces this plan, see the
[Decision Funnel V1 Activation Runbook](c0dffc6a1fb59387_decision_funnel_v1_activation_runbook.md).
For the current product posture, see
[Decision Funnel V1 Current Posture](../knowledge/prediction_and_models/decision_funnel_v1_current_posture_cb98a884e28b374d.md).
