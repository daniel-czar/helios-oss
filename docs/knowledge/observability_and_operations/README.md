---
id: 55aa45813e024e95
kind: index
title: "Observability & Operations"
created: 2026-05-04
updated: 2026-11-28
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

This lane explains how Helios is observed and operated: the Prometheus metrics
surface (naming, register, gaps), Grafana boards, the lightweight
`helios-dashboard` operator surface, deployment topology, service health
contracts and operational parity checks. It explains *how* the surfaces work
and *how to read* them; the runbooks say how to use them.

## Pages

| Page | Role | What it answers |
| :-- | :-- | :-- |
| [Prometheus Metrics in Helios — Patterns and Wiring](prometheus_metrics_85cc54d2832a496a.md) | `concept` | Metric naming and wiring patterns; truthful METRICS_ENABLED semantics. |
| [Operator Console Textual TUI Primer](operator_console_textual_tui_cfbba66c6a9bfc68.md) | `concept` | The read-only terminal operator console, and why Textual is its chassis, not its cockpit. |
| [Prometheus Metrics Register and Gap Snapshot](prometheus_metrics_register_928f0c0d66da12ab.md) | `reference` | A source-backed inventory of the metrics Helios exposes: honesty gaps, guardrail risks, useful missing coverage. |
| [RPC Operational Parity](rpc_ops_parity_4900c3562ab14ff5.md) | `reference` | The RPC pipeline's heartbeat, collection timestamps and notifications; rollout expectations. |
| [ENABLE_PIPELINE_WRITE_META](enable_pipeline_write_meta_c69a5fd2bd214574.md) | `reference` | Provenance versus write cost for the pipeline_write_meta side-table. |

## Lives elsewhere

| Topic | Where |
| :-- | :-- |
| How to actually do a thing in production | [`docs/runbooks/`](../../runbooks/) |
| The schema side of write-path provenance metadata | [`data_and_contracts/`](../data_and_contracts/README.md). The metric and dashboard side is here. |

## Related runbooks

- [Phase 1 Observability Stack Runbook](../../runbooks/cafefb74ec1cad32_phase1_observability_stack_runbook.md)
- [Creator Funding Disabled Deploy Baseline Runbook](../../runbooks/c1a4c8e05d732a56_creator_funding_disabled_deploy_runbook.md)

## Code

- `helios/monitoring/` — metrics emission, health endpoints
- `deploy/observability/prometheus/` — Prometheus scrape config
- `deploy/observability/grafana/` — Grafana board definitions
- `deploy/observability/dashboard/` — lightweight `helios-dashboard`

The `deploy/` tree is not included in this distribution.

## Known gaps

- No consolidated page on service health contracts: what each service
  guarantees, and where each failure mode is visible.
