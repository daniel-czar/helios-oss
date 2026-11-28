---
id: aeff0fd7cfe34d61
kind: index
title: "Research, Backfill & Validation"
created: 2026-05-04
updated: 2026-11-28
domain: technical
subsystem: research_backfill_and_validation
doc_role: index
canon_status: current
doc_status: final
summary: "Historical backfill, validation harness, dataset lineage, training corpus factsheets, and the ML Lab research control plane."
tags: [backfill, validation, dataset, training, parity, harness, ml-lab]
projects: [project_helios]
code_paths:
  - helios/backfill/
  - helios/validation/
  - dev/ml_lab/
links:
  - rel: see_also
    id: 4e56fe4b26e51c70
    note: "ML Lab research control plane"
---

# Research, Backfill & Validation

This lane covers the offline research and data plane: how training datasets
are built, validated, reasoned about and turned into reproducible ML Lab
artifacts. It covers the multi-AMM historical backfill service, the
full-stack validation harness, dataset lineage and factsheets, ML Lab
control-plane contracts, and parity mappings between live-pipeline and
backfilled state.

## Pages

| Page | Role | What it answers |
| :-- | :-- | :-- |
| [Historical Backfill Service](historical_backfill_service_3f8e2a7b94c64d12.md) | `concept` | Multi-AMM (Raydium V4/CPMM/CLMM, Meteora DAMM v2, Pumpswap) historical backfill: architecture and operations. |
| [Validation Harness](validation_harness_386e3a5f17774a06.md) | `concept` | The full-stack pre-production run, its bypass flags, and why AMM venue checks belong in canary/staging/predeploy. |
| [ML Lab Research Control Plane](ml-lab-control-plane_4e56fe4b26e51c70.md) | `reference` | The `dev/ml_lab` contract: semantic sidecars, package validation, temporal holdout evidence. |
| [Backfill Run Summaries Factsheet](backfill_run_summaries_factsheet_f5d6e435dd55476a.md) | `reference` | The EDA-light HTML dashboards and YAML summaries for backfill runs, and how to reproduce them. |
| [Parity Mapping — Monolith to Pipeline](parity_mapping_2e0dd84ba24e46ba.md) | `reference` | Where each function of the original monolithic orchestrator went in the staged pipeline. |

## Lives elsewhere

| Topic | Lane |
| :-- | :-- |
| The live RPC pipeline | [`pipeline_and_discovery/`](../pipeline_and_discovery/README.md). Backfill writes the same tables but is offline and uses different sources. |
| Live model serving | [`prediction_and_models/`](../prediction_and_models/README.md). This lane covers offline ML Lab construction and proof; that lane covers the runtime model contract. |
| Schema and table ownership | [`data_and_contracts/`](../data_and_contracts/README.md) |

## Related architecture and runbooks

- [Architecture Overview](../../architecture/da3349d4a7994708_architecture_overview.md)
- [Validation Harness Runbook](../../runbooks/88ee0786149c4448_runbook_validation_harness.md)
- [Prod-like Test DB Local Smoke Runbook](../../runbooks/ade47e7977151283_prod_like_test_db_local_smoke_runbook.md)

## Code

- `helios/backfill/` — historical backfill workers
- `helios/validation/` — validation harness
- `dev/ml_lab/` — offline research control plane, specs, manifests, sidecar
  packages, temporal split proof and pipeline runners

## Known gaps

- No consolidated dataset-lineage page (which features came from which
  collection method, with provenance flags). The lineage is implicit in the
  factsheet, the ML Lab manifests and the `pool_timeseries.collection_method`
  column.
