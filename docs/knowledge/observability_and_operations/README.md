---
id: 55aa45813e024e95
kind: index
title: "Observability & Operations"
created: 2026-05-04
updated: 2026-05-11
domain: technical
subsystem: observability_and_operations
doc_role: index
canon_status: current
doc_status: final
summary: "Prometheus metrics surface, Grafana boards, lightweight helios-dashboard, deployment topology, service health contracts, ops parity."
tags: [observability, metrics, prometheus, grafana, dashboard, ops]
projects: [project_helios]
code_paths:
  - helios/monitoring/
  - deploy/observability/
---

# Observability & Operations

## Charter

This lane explains how the system is observed and operated. It covers the Prometheus metrics surface (naming, register, gaps), Grafana boards, the lightweight `helios-dashboard` operator surface, deployment topology, service health contracts, and operational parity checks. The *runbooks* themselves remain in `docs/runbooks/`; this lane explains *how* the observability surfaces work and *how to read* them.

## Near-MECE seams

- **Looks adjacent but lives elsewhere — operational procedures:** how to actually do a thing in prod → see [`docs/runbooks/`](../../runbooks/). This lane explains the surfaces; runbooks tell you how to use them.
- **Looks adjacent but lives elsewhere — write-path provenance metadata:** the schema-level provenance side → see [`data_and_contracts/`](../data_and_contracts/README.md). The metric/dashboard side is here.

## Current pages

- `concept`: [Prometheus Metrics in Helios — Patterns and Wiring](prometheus_metrics_85cc54d2832a496a.md) — metrics naming and wiring patterns; truthful METRICS_ENABLED semantics.
- `concept`: [Operator Console Textual TUI Primer](operator_console_textual_tui_cfbba66c6a9bfc68.md) — terminal-native operator surface; Textual layout/tables/event routing.
- `reference`: [Prometheus Metrics Register and Gap Snapshot](prometheus_metrics_register_928f0c0d66da12ab.md) — source-backed inventory of Helios Prometheus exposition, honesty gaps, guardrail risks, useful missing coverage.
- `reference`: [RPC Operational Parity](rpc_ops_parity_4900c3562ab14ff5.md) — heartbeat, timestamps, notifications; rollout expectations.
- `reference`: [ENABLE_PIPELINE_WRITE_META](enable_pipeline_write_meta_c69a5fd2bd214574.md) — provenance-vs-performance trade-offs for the pipeline_write_meta side-table.

## Related runbooks

- [Phase 1 Observability Stack Runbook](../../runbooks/cafefb74ec1cad32_phase1_observability_stack_runbook.md)
- [Creator Funding Disabled Deploy Baseline Runbook](../../runbooks/c1a4c8e05d732a56_creator_funding_disabled_deploy_runbook.md)

## Code paths

- `helios/monitoring/` — metrics emission, health endpoints
- `deploy/observability/prometheus/` — Prometheus scrape config
- `deploy/observability/grafana/` — Grafana board definitions
- `deploy/observability/dashboard/` — lightweight `helios-dashboard`

## Historical / superseded

- *(none currently)*

## Known gaps

- A consolidated "service health contracts" page (what each service guarantees, what failure modes are visible where) does not yet exist.
