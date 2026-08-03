---
id: 4e56fe4b26e51c70
alias: "exact retire name evidence fade day"
kind: kb
title: "ML Lab Research Control Plane"
created: 2026-05-09
updated: 2026-05-09
domain: technical
subsystem: research_backfill_and_validation
doc_role: reference
canon_status: current
doc_status: final
summary: "Current ML Lab control-plane contract, including specs, manifests, semantic sidecars, package validation, and temporal holdout evidence."
tags: [ml-lab, research, sidecars, semantic-contracts, temporal-holdout, packageability]
projects: [project_helios]
code_paths:
  - dev/ml_lab/
  - tests/ml_lab/
links:
  - rel: see_also
    id: d3b104aae2d244c0
    note: "ML Lab workspace README"
  - rel: see_also
    id: afc68becb217c3df
    note: "ML Lab context"
  - rel: see_also
    id: da3349d4a7994708
    note: "Architecture overview"
---

# ML Lab Research Control Plane

## So What

`dev/ml_lab/` is the offline research control plane for Helios. It is not a runtime service and production code does not import it; its job is to make research artifacts reproducible, typed, packageable, and auditable before any runtime promotion discussion starts.

The May 2026 semantic-sidecar work made this stricter. ML Lab now distinguishes mechanical replayability, semantic permission, decision-stack routing, package validation, and temporal-holdout evidence instead of treating all sidecar-like outputs as interchangeable feature artifacts.

Verified on 2026-05-09:
`PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/validate_specs.py --path dev/ml_lab/specs`
passes with `1 sidecar recipes`, `1 semantic contracts`, and `1 decision
stacks` loaded.

## Current Contract

- **Specs are the control plane.** YAML/JSON under `dev/ml_lab/specs/` and `dev/ml_lab/spec_sources/` declares datasets, labels, splits, features, models, pipelines, sweeps, replay contracts, filtered universes, sidecar recipes, semantic contracts, and decision stacks.
- **Manifests are the artifact truth.** Dataset exports, representations, label views, splits, feature frames, sidecar states, sidecar frames, packages, models, predictions, decisions, and reports are immutable once materialized.
- **Live-data access is bounded.** Only freeze/export steps should touch live DB or RPC systems; after freeze, dense grids, targets, labels, splits, features, sidecars, and pipelines operate on frozen local artifacts.
- **Runtime integration is by frozen artifact, not import.** Runtime services consume promoted model bundles, prediction artifacts, metadata sidecars, registry entries, or replay-contract evidence. They do not reach into `dev/ml_lab/` at runtime.

## Semantic Sidecars

The semantic-sidecar contract has four layers:

- **Mechanical sidecar recipe:** stable algorithm, join keys, input columns, forbidden target columns, output schema, and replayable materialization behavior.
- **Learned state and scored frame:** immutable fit-corpus provenance, score-corpus provenance, materialization mode, target-access audit, payload fingerprints, and exact state/frame refs.
- **Semantic contract:** component role, funnel position, decision power, packageability, feature-time class, score-time permission, source-component refs, and output feature names.
- **Decision-stack contract:** stage order, consumed population, route policy, terminal no-touch/kill/abstain behavior, emitted columns, and denominator reconciliation.

Use the official commands rather than hand-assembled JSON:

```bash
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/materialize_sidecar.py ...
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/validate_sidecar_package.py ...
```

The package gate recomputes fingerprints and validates lifecycle, fit/score export disjointness, target-blind audits, semantic permission, route evidence, terminal-reason evidence, and denominator accounting. Feature frames may consume sidecar outputs only through a passed package, and their manifests record both sidecar-frame and package lineage.

## Temporal Holdout Evidence

The split system now separates `seeded_holdout` from `temporal_holdout`.

- `seeded_hash_ratio` remains the seeded split policy.
- `chronological_cut` is the temporal policy.
- Temporal V1 uses frozen raw `pool_metadata.created_time` joined by `pool_address`, fixed UTC half-open boundaries, fail-closed null/malformed timestamp handling, and a target-free assignment audit.
- `SplitManifest` must carry `validation_evidence_kind: temporal_holdout` for chronological claims, complete boundary evidence, partition ranges, assignment payload fingerprint, and raw-source lineage.
- Package validation rejects temporal claims unless the score split manifest and assignment payload prove the chronological split from frozen raw membership and metadata.

Do not call a seeded split temporal, even if the evaluated export is time-bounded. Temporal claims require manifest-backed `chronological_cut` proof.

## Human Gates

Train eligibility is intentionally explicit. A sealed/scored export may be evaluated without approval, but it may enter a successor fit corpus only after:

```text
dev/ml_lab/datasets/<dataset_id>/exports/<export_id>/train_eligibility/manifest.json
```

exists with `status: train_eligible` and `approved_by: <maintainer>`.

Missing train eligibility is a stop gate for successor fitting, not an invitation to infer approval from good metrics.

## Primary Entry Points

- [ML Lab README](../../../dev/ml_lab/README.md) — workspace contract, capability surface, semantic sidecar commands, and bootstrap flow.
- [ML Lab Context](../../../dev/ml_lab/CONTEXT.md) — operating rules, safe reuse, and unsafe assumptions.
- [ML Lab Operator Guide](../../../dev/ml_lab/context/operator_guide.md) — canonical commands, quality gates, smoke runs, and sidecar package commands.
- [Architecture Overview](../../architecture/da3349d4a7994708_architecture_overview.md) — system-level placement of ML Lab as an offline peer of runtime services.
