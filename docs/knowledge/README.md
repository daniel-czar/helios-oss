---
id: 11600602cc16f24e
alias: "badge ability level oblige hundred check"
kind: index
title: "Helios Knowledge Base"
created: 2026-04-13
updated: 2026-08-03
domain: technical
subsystem: project_and_strategy
doc_role: index
canon_status: current
doc_status: final
summary: "Public knowledge-base home for docs/knowledge/. Routes to the eleven domain lanes and current decision-funnel posture."
tags: [wiki, knowledge, navigation, helios]
projects: [project_helios]
code_paths:
  - docs/knowledge/
links:
  - rel: see_also
    id: c151ad3c469820d9
    note: "Legacy curated KB entrypoint — currently mixed-purpose, deprecated; will be split in Phase 3"
---

# Helios Knowledge Base

This is the entry point for `docs/knowledge/`. The wiki is organised by **subsystem** (eleven stable lanes mirroring the codebase), and within each lane every page declares its **doc role** (`index | concept | reference | glossary | bridge`) and **canon status** (`current | historical | mixed | superseded`).

If you need to know what is *true today* about Helios, start with `project_and_strategy/`. If you have a specific question about a subsystem, jump straight to its lane.

## So what

- **Looking for the live strategy contract?** → [`project_and_strategy/`](project_and_strategy/README.md)
- **Looking for the current scaffold-versus-activation answer?** → [`prediction_and_models/decision_funnel_v1_current_posture_cb98a884e28b374d.md`](prediction_and_models/decision_funnel_v1_current_posture_cb98a884e28b374d.md)
- **Looking for runtime topology / config / message-bus pattern?** → [`runtime_and_services/`](runtime_and_services/README.md)
- **Looking for schema and cross-service contracts?** → [`data_and_contracts/`](data_and_contracts/README.md)
- **Looking for how pools are discovered, decoded, and reaped?** → [`pipeline_and_discovery/`](pipeline_and_discovery/README.md)
- **Looking for SOL/USD oracle, price resolver, reserve semantics?** → [`pricing_and_liquidity/`](pricing_and_liquidity/README.md)
- **Looking for the frontier/exit models and feature contracts?** → [`prediction_and_models/`](prediction_and_models/README.md)
- **Looking for signal claiming, swap execution, position lifecycle?** → [`trading_and_execution/`](trading_and_execution/README.md)
- **Looking for safety screening, scam-gate, labeller?** → [`safety_and_quality_controls/`](safety_and_quality_controls/README.md)
- **Looking for metrics surface, dashboards, ops parity?** → [`observability_and_operations/`](observability_and_operations/README.md)
- **Looking for backfill, validation harness, dataset lineage, or ML Lab control-plane truth?** → [`research_backfill_and_validation/`](research_backfill_and_validation/README.md)
- **Looking for *why* something used to be different?** → [`history_and_superseded_paths/`](history_and_superseded_paths/README.md)

---

## Lane index

| Lane | One-line | Code paths |
|---|---|---|
| [`project_and_strategy/`](project_and_strategy/README.md) | Current runtime posture, repo scope, project-wide canon registry. | `helios/config.py`, private artifact lineage |
| [`runtime_and_services/`](runtime_and_services/README.md) | Three-service topology, config, Postgres-as-message-bus pattern. | `helios/orchestrator/`, `helios/config.py` |
| [`data_and_contracts/`](data_and_contracts/README.md) | Schema, table ownership, cross-service contracts, evolution rules. | `helios/database/`, `helios/schemas/`, `scripts/migrations/` |
| [`pipeline_and_discovery/`](pipeline_and_discovery/README.md) | RPC pipeline, discovery, decoder registry, lifecycle, sampling, reaper mechanism. | `helios/orchestrator/rpc_pipeline_orchestrator.py`, `helios/collectors/`, `helios/decoders/` |
| [`pricing_and_liquidity/`](pricing_and_liquidity/README.md) | SOL/USD oracle, price resolver, reserve semantics, volume-leg selection. | `helios/pricing/`, `helios/calculators/` |
| [`prediction_and_models/`](prediction_and_models/README.md) | Decision-funnel scaffold, frontier/exit model lineage, runtime contract, feature assembly. | `helios/prediction/`, `models/` |
| [`trading_and_execution/`](trading_and_execution/README.md) | Signal claiming, three-phase execution, direct AMM swaps, Jito/Helius submission. | `helios/trading/`, `helios/trading/direct_swap/`, `helios/trading/tasks/` |
| [`safety_and_quality_controls/`](safety_and_quality_controls/README.md) | Token safety, in-house security, labeller, scam-gate, reaper *policy*. | `helios/security/`, `helios/labeller/`, `helios/scam_gate/` |
| [`observability_and_operations/`](observability_and_operations/README.md) | Prometheus metrics, Grafana, helios-dashboard, ops parity, deployment topology. | `helios/monitoring/`, `deploy/observability/` |
| [`research_backfill_and_validation/`](research_backfill_and_validation/README.md) | Historical backfill, validation harness, dataset lineage, ML Lab control plane. | `helios/backfill/`, `helios/validation/`, `dev/ml_lab/` |
| [`history_and_superseded_paths/`](history_and_superseded_paths/README.md) | Substantive narratives about decisions/runtimes that no longer apply. | *(none — code is gone)* |

---

## How this wiki is organised

Every page carries five wiki-specific frontmatter fields beyond the unified schema baseline:

- `subsystem` — which of the 11 lanes the page belongs to (must match the directory).
- `doc_role` — the page's job: `index | concept | reference | glossary | bridge`.
- `canon_status` — system-truth alignment: `current | historical | mixed | superseded`.
- `code_paths` — repo-relative paths that, when changed, suggest reviewing this page.
- `review_after` — optional ISO date, soft freshness marker.

The full contract lives in a private schema document that is not distributed
with this repository; the frontmatter fields visible on each page are
self-describing.

## Migration provenance

The knowledge-base structure was filled out under a private migration plan
that is not distributed. Some pages remain at the
legacy flat path `docs/knowledge/<id>_*.md`; lane README files identify those
historical and current surfaces.

The legacy
[Curated KB Entrypoint](c151ad3c469820d9_kb_curated_entrypoint.md) is retained
as a compatibility shim. Its current-canon content now lives under
`project_and_strategy/`, and its historical lineage lives under
`history_and_superseded_paths/`.

## Architecture and runbooks are *not* part of this wiki

- [`docs/architecture/`](../architecture/) — normative design and decision documents (ADRs, primers, architecture overviews). Linked from this wiki, not part of it.
- [`docs/runbooks/`](../runbooks/) — operational procedures and recovery guidance. Linked from this wiki, not part of it.

The wiki is *explanatory*. ADRs are *normative*. Runbooks are *operational*. Each surface keeps its own job.
