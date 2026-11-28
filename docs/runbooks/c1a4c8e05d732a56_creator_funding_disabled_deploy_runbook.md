---
id: c1a4c8e05d732a56
alias: script chaos day road crawl climb
kind: runbook
title: "Creator Funding Disabled Deploy Baseline Runbook"
created: 2026-05-11
updated: '2026-11-28'
doc_status: final
summary: "Operator runbook for deploying the creator-funding evidence runner service in disabled mode without running probes or actions."
tags: [runbook, creator-funding, scam-gate, render, operations]
---

# Creator-funding disabled deploy baseline

This runbook deploys `helios-creator-funding-runner` in its disabled
baseline, with evidence running, reaper action and the prediction guard all
disabled. The baseline is deploy-safe because disabled startup idles
in-process and opens no DB or Helius runtime resources.

It applies to the private Render blueprint and the runner entrypoint
`python -m helios.scam_gate.creator_funding_runner`. Out of scope: enabling
production evidence probes, mutating production DB rows, enabling reaper
action and adding the prediction guard.

## Disabled baseline

The deployed baseline is intentionally inert:

- `CREATOR_FUNDING_RUNNER_ENABLED=false`
- `CREATOR_FUNDING_ACTION_ENABLED=false`
- `CREATOR_FUNDING_PREDICTION_GUARD_ENABLED=false`
- `CREATOR_FUNDING_ACTIVE_BLACKLIST_VERSION=<snapshot-version>`
- `CREATOR_FUNDING_ACTIVE_BLACKLIST_SNAPSHOT_HASH=<sha256-of-snapshot>`
- trigger, probe, policy and service-wallet contract versions all `v1`

Expected disabled warning log pattern:

```text
Creator-funding runner disabled; entering deploy-safe idle loop ...
Creator-funding runner still disabled; no DB, Helius, probe, action, or prediction-guard work is running.
```

The runner is logs-only in this baseline. The service has no `/metrics` or
`/health` endpoint yet, so Prometheus scrape config is intentionally not
wired.

## Before evidence-only enablement

Do not set `CREATOR_FUNDING_RUNNER_ENABLED=true` until the target DB has the
creator-funding schema and active blacklist manifest in place:

- migrations applied for `scam_blacklist_snapshots`
- `scam_blacklist` available for the active version
- `scam_blacklist_provenance` available for the active version
- `creator_funding_probe_jobs` available
- `creator_funding_risk_results` available
- `creator_funding_risk_edges` available
- active snapshot row present for the configured version/hash

This reference release claims no live Postgres migration proof; treat the
disabled deploy as code and config readiness only.

Private replay counts and results are not distributed. They informed deploy
shape and budget sizing; they do not establish live action safety. Before
evidence-only enablement, run a new operator-controlled replay against the
intended target and review trigger coverage, job exclusion, provider
partials, budget exhaustion, classification completeness and candidate
actions. Do not generalize a bounded replay into a full-population action
claim.

## Evidence-only enablement

Evidence-only enablement is a separately approved step:

1. Confirm the target DB prerequisites in
   [Before evidence-only enablement](#before-evidence-only-enablement).
2. Confirm the deployed runner carries the configured snapshot version/hash
   and all contract versions at `v1`.
3. Set only `CREATOR_FUNDING_RUNNER_ENABLED=true`.
4. Keep `CREATOR_FUNDING_ACTION_ENABLED=false`.
5. Keep `CREATOR_FUNDING_PREDICTION_GUARD_ENABLED=false`.
6. Watch runner logs for snapshot verification, enqueue counts, claimed
   jobs, completed jobs, failed jobs, partials and budget exhaustion.
7. Verify persisted jobs/results/edges through read-only DB checks before
   considering any action path.

Action enablement needs a separate approval after evidence-only proof.
Prediction guard enablement is deferred to later work and must stay
disabled here.

## Rollback

1. Revert the Render blueprint change that adds
   `helios-creator-funding-runner`, or suspend the service in Render.
2. Confirm `CREATOR_FUNDING_ACTION_ENABLED=false` remains on the pipeline
   service.
3. Confirm `CREATOR_FUNDING_PREDICTION_GUARD_ENABLED=false` remains wherever
   the flag is present.
4. Check logs for the absence of creator-funding probe cycles.

Disabled mode writes no production jobs/results/edges, so this baseline has
no creator-funding data cleanup step.

## Troubleshooting

| Symptom | Action |
| :-- | :-- |
| Service repeatedly exits while disabled | Verify the deployed code includes the disabled idle loop in `helios/scam_gate/creator_funding_runner.py`. |
| Evidence jobs appear while disabled | Verify Render has `CREATOR_FUNDING_RUNNER_ENABLED=false` on `helios-creator-funding-runner`. |
| Reaper action appears possible | Verify `CREATOR_FUNDING_ACTION_ENABLED=false` on the pipeline service. |
| Prometheus target is missing | Expected in the disabled baseline: the runner is logs-only until a real metrics/health endpoint is added. |
