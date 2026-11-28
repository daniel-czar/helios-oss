---
id: 11600602cc16f24e
alias: "badge ability level oblige hundred check"
kind: index
title: "Helios Knowledge Base"
created: 2026-04-13
updated: 2026-11-28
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
    note: "Canon registry: the system's state at suspension"
---

# Helios knowledge base

This wiki explains how Helios works, one subsystem at a time. Pages describe
the code in the present tense; operational state is described as it stood
when trading was suspended in 2026.

The wiki is *explanatory*. Normative decisions live in the
[ADRs and architecture docs](../architecture/), and operational procedures
in the [runbooks](../runbooks/).

## Where to start

- **What was the system doing when it stopped?** The
  [canon registry](project_and_strategy/canon_registry_c151ad3c469820d9.md).
- **Was the decision funnel ever activated?** The
  [decision funnel v1 posture](prediction_and_models/decision_funnel_v1_current_posture_cb98a884e28b374d.md):
  scaffold versus activation.
- **A question about one subsystem?** Go straight to its lane below.
- **Why did something used to work differently?**
  [`history_and_superseded_paths/`](history_and_superseded_paths/README.md).

## Lanes

The eleven lanes mirror the codebase.

| Lane | Covers | Code paths |
| :-- | :-- | :-- |
| [`project_and_strategy/`](project_and_strategy/README.md) | Runtime posture at suspension, repo scope, the project-wide canon registry | `helios/config.py`, private artifact lineage |
| [`runtime_and_services/`](runtime_and_services/README.md) | Three-service topology, configuration, Postgres as message bus | `helios/orchestrator/`, `helios/config.py` |
| [`data_and_contracts/`](data_and_contracts/README.md) | Schema, table ownership, cross-service contracts, evolution rules | `helios/database/`, `helios/schemas/`, `scripts/migrations/` |
| [`pipeline_and_discovery/`](pipeline_and_discovery/README.md) | RPC pipeline, discovery, decoder registry, lifecycle, sampling, the reaper mechanism | `helios/orchestrator/rpc_pipeline_orchestrator.py`, `helios/collectors/`, `helios/decoders/` |
| [`pricing_and_liquidity/`](pricing_and_liquidity/README.md) | SOL/USD oracle, price resolver, reserve semantics, volume-leg selection | `helios/pricing/`, `helios/calculators/` |
| [`prediction_and_models/`](prediction_and_models/README.md) | Decision-funnel scaffold, frontier/exit model lineage, runtime contract, feature assembly | `helios/prediction/`, `models/` |
| [`trading_and_execution/`](trading_and_execution/README.md) | Signal claiming, three-phase execution, direct AMM swaps, Jito/Helius submission | `helios/trading/`, `helios/trading/direct_swap/`, `helios/trading/tasks/` |
| [`safety_and_quality_controls/`](safety_and_quality_controls/README.md) | Token safety, in-house security, labeller, scam gate, reaper *policy* | `helios/security/`, `helios/labeller/`, `helios/scam_gate/` |
| [`observability_and_operations/`](observability_and_operations/README.md) | Prometheus metrics, Grafana, helios-dashboard, ops parity, deployment topology | `helios/monitoring/`, `deploy/observability/` |
| [`research_backfill_and_validation/`](research_backfill_and_validation/README.md) | Historical backfill, validation harness, dataset lineage, ML Lab control plane | `helios/backfill/`, `helios/validation/`, `dev/ml_lab/` |
| [`history_and_superseded_paths/`](history_and_superseded_paths/README.md) | Decisions and runtimes that no longer apply, and why | none; the code is gone |

`models/` and `deploy/` are not included in this distribution.

## Page metadata

Besides the common frontmatter, every page carries five wiki fields:

| Field | Meaning |
| :-- | :-- |
| `subsystem` | the lane the page belongs to; must match its directory |
| `doc_role` | the page's job: `index`, `concept`, `reference`, `glossary` or `bridge` |
| `canon_status` | how the page relates to system truth: `current`, `historical`, `mixed` or `superseded` |
| `code_paths` | repo-relative paths whose changes should prompt a review of the page |
| `review_after` | optional ISO date, a soft freshness marker |

The full schema contract is private and not distributed; the fields on each
page describe themselves.

## Provenance

The structure was filled out under a private migration plan that is not
distributed. Every page lives in its lane folder, under the page id it had
at its old flat path. The former curated entrypoint's current-canon content
lives in the
[canon registry](project_and_strategy/canon_registry_c151ad3c469820d9.md),
and its historical lineage under `history_and_superseded_paths/`.
