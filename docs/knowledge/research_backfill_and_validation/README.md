---
id: aeff0fd7cfe34d61
kind: index
title: "Research, Backfill & Validation"
created: 2026-05-04
updated: 2026-05-09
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

## Charter

This lane covers the offline research and data plane — how training datasets are built, validated, reasoned about, and converted into reproducible ML Lab artifacts. It owns the historical backfill service (multi-AMM), the validation harness (full-stack pre-production checks), dataset lineage and factsheets, ML Lab control-plane contracts, and parity mappings between live-pipeline state and backfilled state.

## Near-MECE seams

- **Looks adjacent but lives elsewhere — live RPC pipeline:** see [`pipeline_and_discovery/`](../pipeline_and_discovery/README.md). Backfill writes the same tables but uses different sources and is offline.
- **Looks adjacent but lives elsewhere — live model serving:** see [`prediction_and_models/`](../prediction_and_models/README.md). This lane covers offline ML Lab construction and proof; that lane covers the runtime model contract.
- **Looks adjacent but lives elsewhere — schema and table ownership:** see [`data_and_contracts/`](../data_and_contracts/README.md).

## Current pages

- `concept`: [Historical Backfill Service](historical_backfill_service_3f8e2a7b94c64d12.md) — multi-AMM (Raydium V4/CPMM/CLMM, Meteora DAMM v2, Pumpswap) historical backfill architecture and operations.
- `concept`: [Validation Harness](validation_harness_386e3a5f17774a06.md) — full-stack pre-production validation flow; bypass flags; canary/staging/predeploy operational policy.
- `reference`: [ML Lab Research Control Plane](ml-lab-control-plane_4e56fe4b26e51c70.md) — current `dev/ml_lab` contract, semantic sidecars, package validation, and temporal holdout evidence.
- `reference`: [Backfill Run Summaries Factsheet](backfill_run_summaries_factsheet_f5d6e435dd55476a.md) — EDA-light HTML dashboards and YAML summaries; reproducibility.
- `reference`: [Parity Mapping — Monolith to Pipeline](parity_mapping_2e0dd84ba24e46ba.md) — function-by-function decomposition of the original monolithic orchestrator.

## Related architecture (non-wiki)

- [Architecture Overview](../../architecture/da3349d4a7994708_architecture_overview.md)

## Related runbooks

- [Validation Harness Runbook](../../runbooks/88ee0786149c4448_runbook_validation_harness.md)
- [Prod-like Test DB Local Smoke Runbook](../../runbooks/ade47e7977151283_prod_like_test_db_local_smoke_runbook.md)

## Code paths

- `helios/backfill/` — historical backfill workers
- `helios/validation/` — validation harness
- `dev/ml_lab/` — offline research control plane, specs, manifests, sidecar packages, temporal split proof, and pipeline runners

## Historical / superseded

- *(none currently)*

## Known gaps

- A consolidated "dataset lineage" page (which features came from which collection method, with provenance flags) does not yet exist. Currently the lineage is implicit in the factsheet, ML Lab manifests, and the `pool_timeseries.collection_method` column.
