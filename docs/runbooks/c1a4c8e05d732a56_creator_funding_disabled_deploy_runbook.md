---
id: c1a4c8e05d732a56
alias: script chaos day road crawl climb
kind: runbook
title: "Creator Funding Disabled Deploy Baseline Runbook"
created: 2026-05-11
updated: 2026-08-03
doc_status: final
summary: "Operator runbook for deploying the creator-funding evidence runner service in disabled mode without running probes or actions."
tags: [runbook, creator-funding, scam-gate, render, operations]
---

# Runbook - Creator Funding Disabled Deploy Baseline

## 0. Overview

**Summary:**
This runbook covers the disabled deploy baseline for
`helios-creator-funding-runner`: evidence running, reaper action, and the
prediction guard remain disabled. The baseline is deploy-safe because disabled
startup idles in-process and opens no DB or Helius runtime resources.

**Scope:**
Applies to the private Render blueprint and the runner entrypoint
`python -m helios.scam_gate.creator_funding_runner`.

**Non-goals:**
This runbook does not enable production evidence probes, mutate production DB rows, enable reaper action, or add the prediction guard.

---

## 1. Disabled Baseline

The deployed baseline is intentionally inert:

- `CREATOR_FUNDING_RUNNER_ENABLED=false`
- `CREATOR_FUNDING_ACTION_ENABLED=false`
- `CREATOR_FUNDING_PREDICTION_GUARD_ENABLED=false`
- `CREATOR_FUNDING_ACTIVE_BLACKLIST_VERSION=<snapshot-version>`
- `CREATOR_FUNDING_ACTIVE_BLACKLIST_SNAPSHOT_HASH=<sha256-of-snapshot>`
- Trigger, probe, policy, and service-wallet contract versions are all `v1`.

Expected disabled warning log pattern:

```text
Creator-funding runner disabled; entering deploy-safe idle loop ...
Creator-funding runner still disabled; no DB, Helius, probe, action, or prediction-guard work is running.
```

The runner is logs-only in this disabled baseline. There is no `/metrics` or
`/health` endpoint for this service yet, so Prometheus scrape config is
intentionally not wired.

---

## 2. Required Prerequisites Before Evidence-Only Enablement

Do not set `CREATOR_FUNDING_RUNNER_ENABLED=true` until the target DB has the creator-funding schema and active blacklist manifest in place:

- migrations applied for `scam_blacklist_snapshots`
- `scam_blacklist` available for the active version
- `scam_blacklist_provenance` available for the active version
- `creator_funding_probe_jobs` available
- `creator_funding_risk_results` available
- `creator_funding_risk_edges` available
- active snapshot row present for the configured version/hash

No live Postgres migration proof is claimed by this reference release. Treat
the disabled deploy as code/config readiness only.

---

## 3. Evidence-Only Enablement Steps

When separately approved:

1. Confirm target DB prerequisites in Section 2.
2. Confirm the deployed runner carries the configured snapshot version/hash and
   all contract versions at `v1`.
3. Set only `CREATOR_FUNDING_RUNNER_ENABLED=true`.
4. Keep `CREATOR_FUNDING_ACTION_ENABLED=false`.
5. Keep `CREATOR_FUNDING_PREDICTION_GUARD_ENABLED=false`.
6. Watch runner logs for snapshot verification, enqueue counts, claimed jobs, completed jobs, failed jobs, partials, and budget exhaustion.
7. Verify persisted jobs/results/edges through read-only DB checks before considering any action path.

Action enablement requires a separate greenlight after evidence-only proof. Prediction guard enablement is deferred to a later slice and must remain disabled here.

---

## 4. Replay Evidence Boundary

Private replay counts and results are not distributed. They informed deploy
shape and budget sizing but do not establish live action safety. Before
evidence-only enablement, run a new operator-controlled replay against the
intended target and review trigger coverage, job exclusion, provider partials,
budget exhaustion, classification completeness, and candidate actions. Do not
generalize a bounded replay into a full-population action claim.

---

## 5. Rollback

To roll back the disabled baseline:

1. Revert the Render blueprint change that adds `helios-creator-funding-runner`, or suspend the service in Render.
2. Confirm `CREATOR_FUNDING_ACTION_ENABLED=false` remains on the pipeline service.
3. Confirm `CREATOR_FUNDING_PREDICTION_GUARD_ENABLED=false` remains wherever the flag is present.
4. Check logs for the absence of creator-funding probe cycles.

Because disabled mode does not write production jobs/results/edges, there is no
creator-funding data cleanup step for this baseline.

---

## 6. Troubleshooting

- Service repeatedly exits while disabled: verify the deployed code includes the disabled idle loop in `helios/scam_gate/creator_funding_runner.py`.
- Evidence jobs appear while disabled: verify Render has `CREATOR_FUNDING_RUNNER_ENABLED=false` on `helios-creator-funding-runner`.
- Reaper action appears possible: verify `CREATOR_FUNDING_ACTION_ENABLED=false` on the pipeline service.
- Prometheus target is missing: expected in the disabled baseline; the runner
  is logs-only until a real metrics/health endpoint is added.
