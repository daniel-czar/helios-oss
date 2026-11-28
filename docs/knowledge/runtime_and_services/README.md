---
id: 3a8cbf7283224e60
kind: index
title: "Runtime & Services"
created: 2026-05-04
updated: 2026-11-28
domain: technical
subsystem: runtime_and_services
doc_role: index
canon_status: current
doc_status: final
summary: "Service topology (Pipeline / Prediction / Trading), config and feature flags, Postgres-as-message-bus pattern."
tags: [runtime, services, topology, config, postgres]
projects: [project_helios]
code_paths:
  - helios/orchestrator/
  - helios/config.py
---

# Runtime & Services

This lane explains where Helios's services run and how they talk to each
other: the three-service topology (Pipeline, Prediction, Trading), the config
and feature-flag surface, and the "Postgres as message bus" pattern that
coordinates them.

The lane has no pages of its own. The runtime topology is described in
`docs/architecture/`, and the current truth for config is `helios/config.py`.

## Where to read

| Topic | Read |
| :-- | :-- |
| Three-service decomposition and control flow | [Architecture Overview](../../architecture/da3349d4a7994708_architecture_overview.md) |
| Runtime flows and the contracts each service respects | [Engineering Primer](../../architecture/536ea7cf2baf447f_engineering_primer.md) |
| Service bring-up paths | [Phase 1 Observability Stack Runbook](../../runbooks/cafefb74ec1cad32_phase1_observability_stack_runbook.md) |
| Config and feature flags | `helios/config.py` (`AppConfig`) |

## Lives elsewhere

| Topic | Lane |
| :-- | :-- |
| DB schema and table ownership | [`data_and_contracts/`](../data_and_contracts/README.md). This lane treats Postgres as a message-bus pattern; that lane owns the schema. |
| How services are deployed, scaled and monitored | [`observability_and_operations/`](../observability_and_operations/README.md) |
| The Solscan-era runtime | [`history_and_superseded_paths/`](../history_and_superseded_paths/README.md); [Token Timeseries Deprecation](../history_and_superseded_paths/token_timeseries_deprecation_61450f4703dd4ab2.md) covers the Solscan-era data model. |

## Code

- `helios/orchestrator/` — RPC pipeline orchestrator entry points
- `helios/config.py` — `AppConfig` and feature flags
- `helios/__init__.py` — top-level package shape

## Known gaps

- No concept page on the "Postgres as message bus" pattern.
- No config and feature-flag reference page; the current truth is
  `helios/config.py` itself.
