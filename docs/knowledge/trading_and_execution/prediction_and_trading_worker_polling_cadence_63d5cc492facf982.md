---
id: 63d5cc492facf982
alias: "glow purpose banner gap sort scissors"
kind: kb
title: "Prediction and Trading Worker Polling Cadence"
created: 2026-04-27
updated: 2026-11-28
domain: technical
subsystem: trading_and_execution
doc_role: reference
canon_status: current
doc_status: draft
summary: "Directional note on the 1s polling posture for prediction and trading workers, with current suspended-trading caveat."
tags: [trading, prediction, worker, polling, cadence]
projects: [project_helios]
code_paths:
  - helios/constants.py
  - helios/trading/tasks/
  - helios/prediction/
links:
  - rel: see_also
    id: 7a386f83b9354995
    note: "RPC orchestrator 15s pipeline cadence"
---

# Prediction and trading worker polling cadence

The frontier prediction worker polls every `1s`. The trading worker also
waits `1s` when it finds no batch to process. Both values are constants in
`helios/constants.py`:

| Constant | Value |
| :-- | :-- |
| `FRONTIER_WORKER_SLEEP_INTERVAL` | `1` second |
| `TRADING_WORKER_SLEEP_EMPTY_BATCH` | `1.0` seconds |

The cadence describes how the worker loops behave while the services run.
After trading was suspended, prediction could still run for system health,
startup, schema, metrics and verifier checks, but it was no longer a source of
trading decisions. A running 1s loop therefore shows only the service-loop
posture.

## Why 1 second

The 1s cadence was a latency-first choice for the prior run, and acceptable
there:

- It cuts the avoidable wake-up latency between "eligible now" and "worker
  notices".
- The private service instance had enough CPU and memory headroom for faster
  polling.
- The trading worker already slept `1s` after non-empty batches, so the
  change mainly tightened the idle path; steady-state throughput semantics
  stayed the same.

## Why it is not the end state

The cadence is an explicit temporary posture; the architecture decision is
still open. In a future active run it should be revisited once activation is
proven.

- Faster polling increases empty-loop churn against Postgres and RPC,
  especially on the trading worker's idle path.
- The upstream `15s` pipeline cadence is unchanged, so the end-to-end latency
  gain is real but bounded.
- Each fast wake-up still runs relatively expensive guard work, including
  pause-state reads and fee-buffer checks.

Cleaner designs to consider:

- Separate cheap queue checks from expensive guard checks, so they no longer
  run at the same frequency.
- Adaptive polling or backoff: fast when fresh work is likely, slower after
  the system has been idle.
- Move parts of the worker triggering towards an event-driven or
  signal-driven path.
