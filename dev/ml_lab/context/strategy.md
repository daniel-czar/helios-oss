---
id: 4638337c353fc50b
alias: "economy screen tenant heavy wisdom machine"
kind: note
title: "ML Lab Strategy Contract"
created: 2026-04-06
updated: 2026-11-28
status: active
summary: "Execution strategy boundaries for the ML lab workspace."
---

# Strategy contract

These rules set the execution strategy boundaries for the ML lab workspace.

- Favor narrow typed control-plane work before runtime work.
- Validate schema, references, and DAG shape before bootstrap or training
  logic.
- Build manifests, fingerprints, materialization, executor logic, and sweep
  execution only after the typed control plane validates. They now exist in
  `dev/ml_lab/lib/` (`manifests.py`, `fingerprints.py`, `pipeline_executor.py`,
  `sweeps.py`).
- Keep reference pipelines ordinary checked-in specs, not a parallel recipe
  system.
