---
id: 3a8cbf7283224e60
kind: index
title: "Runtime & Services"
created: 2026-05-04
updated: 2026-05-04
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

## Charter

This lane explains how Helios's services are arranged and how they communicate at runtime. It covers the three-service topology (Pipeline, Prediction, Trading), the config and feature-flag surface, and the "Postgres as message bus" coordination pattern that ties them together. Read this lane to understand *where things run* and *how they talk to each other*.

## Near-MECE seams

- **Looks adjacent but lives elsewhere — DB schema and table ownership:** which tables exist, what they own → see [`data_and_contracts/`](../data_and_contracts/README.md). This lane treats Postgres as a message bus pattern; the schema itself is owned by `data_and_contracts`.
- **Looks adjacent but lives elsewhere — deployment topology and observability surfaces:** how services are deployed, scaled, and monitored → see [`observability_and_operations/`](../observability_and_operations/README.md).

## Current pages

*Lane is currently sparse. The runtime topology is well-described in `docs/architecture/`; this lane will host explanatory companions over time. No pending migrations from the legacy KB at Phase 1.*

## Related architecture (non-wiki)

- [Architecture Overview](../../architecture/da3349d4a7994708_architecture_overview.md) — three-service decomposition, control flow
- [Engineering Primer](../../architecture/536ea7cf2baf447f_engineering_primer.md)

## Related runbooks

- [Phase 1 Observability Stack Runbook](../../runbooks/cafefb74ec1cad32_phase1_observability_stack_runbook.md) — covers service bring-up paths

## Code paths

- `helios/orchestrator/` — RPC pipeline orchestrator entrypoints
- `helios/config.py` — `AppConfig` and feature flags
- `helios/__init__.py` — top-level package shape

## Historical / superseded

- See [`history_and_superseded_paths/`](../history_and_superseded_paths/README.md) for the Solscan-era pipeline runtime narrative.

## Known gaps

- No standalone "Postgres as message bus" concept page yet. Candidate for a Phase 4 write-up once the wiki structure is settled.
- Config/feature-flag reference page does not exist yet — current truth is `helios/config.py` itself.
