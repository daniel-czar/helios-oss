---
id: 63d5cc492facf982
alias: "glow purpose banner gap sort scissors"
kind: kb
title: "Prediction and Trading Worker Polling Cadence"
created: 2026-04-27
updated: 2026-05-11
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

# So what

As of the current code posture, the frontier prediction worker polls every `1s`, and the trading worker also uses `1s` idle polling when there is no batch to process.

Operational caveat: trading is currently suspended. Prediction may still run for system health, startup, schema, metrics, and verifier checks, but it is not an active trading-decision source. The 1s cadence explains worker-loop behavior when the services are running; it is not evidence that production trading is active.

That cadence was acceptable for the prior run because the private service instance had ample headroom and the immediate goal was lower action latency. It should not be treated as the final clean design.

# What Changed

- `FRONTIER_WORKER_SLEEP_INTERVAL` is now `1` second in `helios/constants.py`.
- `TRADING_WORKER_SLEEP_EMPTY_BATCH` is now `1.0` seconds in `helios/constants.py`.

# Why This Was Fine For The Prior Run

- The change reduces avoidable wake-up latency between “eligible now” and “worker notices.”
- The current instance has enough CPU and memory headroom that faster polling is operationally acceptable for now.
- The trading worker already used `1s` polling after non-empty batches, so this mainly tightens the idle path rather than changing steady-state throughput semantics.

# Why This Is Not The End-State

- Faster polling increases empty-loop churn against Postgres and RPC, especially on the trading worker idle path.
- It does not change the upstream `15s` pipeline cadence, so the end-to-end latency win is real but bounded.
- The current loop shape still couples “wake up and check quickly” with some relatively expensive guard work, including pause-state reads and fee-buffer checks.

# Cleaner Follow-Up To Consider

- Separate cheap queue checks from expensive guard checks, instead of running everything at the same frequency.
- Consider adaptive polling or backoff: fast when fresh work is likely, slower when the system has been idle.
- Revisit whether any parts of the current worker triggering can move toward a more event-driven or signal-driven path.

# Operational Guidance

- With trading suspended, `1s` polling should be read as service-loop posture, not activation proof.
- For a future active run, `1s` polling remains a latency-first choice that should be revisited after activation proof.
- Treat this as an explicit temporary posture rather than a settled architecture decision.
