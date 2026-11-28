---
id: 4e56fe4b26e51c70
alias: "exact retire name evidence fade day"
kind: kb
title: "ML Lab Research Control Plane"
created: 2026-05-09
updated: 2026-11-28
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

# ML Lab research control plane

`dev/ml_lab/` is the offline research control plane for Helios. It is not a
runtime service, and production code does not import it. Its job is to make
research artifacts reproducible, typed, packageable and auditable before any
runtime promotion is discussed.

Since the May 2026 semantic-sidecar work, ML Lab keeps mechanical
replayability, semantic permission, decision-stack routing, package
validation and temporal-holdout evidence apart. Sidecar-like outputs are not
interchangeable feature artifacts.

Spec validation passed on 2026-05-09:
`PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/validate_specs.py --path dev/ml_lab/specs`
loaded `1 sidecar recipes`, `1 semantic contracts` and `1 decision stacks`.

## Contract

- **Specs are the control plane.** YAML and JSON under `dev/ml_lab/specs/`
  and `dev/ml_lab/spec_sources/` declare datasets, labels, splits, features,
  models, pipelines, sweeps, replay contracts, filtered universes, sidecar
  recipes, semantic contracts and decision stacks.
- **Manifests are the artifact truth.** Dataset exports, representations,
  label views, splits, feature frames, sidecar states, sidecar frames,
  packages, models, predictions, decisions and reports are immutable once
  materialized.
- **Live-data access is bounded.** Only freeze and export steps should touch
  live DB or RPC systems. After the freeze, dense grids, targets, labels,
  splits, features, sidecars and pipelines work on frozen local artifacts.
- **Runtime integration is by frozen artifact, not import.** Runtime services
  consume promoted model bundles, prediction artifacts, metadata sidecars,
  registry entries or replay-contract evidence. They do not reach into
  `dev/ml_lab/` at runtime.

## Semantic sidecars

The semantic-sidecar contract has four layers:

- **Mechanical sidecar recipe:** stable algorithm, join keys, input columns,
  forbidden target columns, output schema and replayable materialization
  behaviour.
- **Learned state and scored frame:** immutable fit-corpus and score-corpus
  provenance, materialization mode, target-access audit, payload fingerprints
  and exact state and frame refs.
- **Semantic contract:** component role, funnel position, decision power,
  packageability, feature-time class, score-time permission, source-component
  refs and output feature names.
- **Decision-stack contract:** stage order, consumed population, route policy,
  terminal no-touch/kill/abstain behaviour, emitted columns and denominator
  reconciliation.

Build and check sidecars with the official commands, not hand-assembled JSON:

```bash
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/materialize_sidecar.py ...
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/validate_sidecar_package.py ...
```

The package gate recomputes fingerprints and validates lifecycle, fit/score
export disjointness, target-blind audits, semantic permission, route evidence,
terminal-reason evidence and denominator accounting. A feature frame may
consume sidecar outputs only through a passed package, and its manifest
records both the sidecar-frame and the package lineage.

## Temporal holdout evidence

The split system separates `seeded_holdout` from `temporal_holdout`.

- `seeded_hash_ratio` is the seeded split policy; `chronological_cut` is the
  temporal policy.
- Temporal V1 uses frozen raw `pool_metadata.created_time` joined by
  `pool_address`, fixed UTC half-open boundaries, fail-closed handling of null
  or malformed timestamps, and a target-free assignment audit.
- For a chronological claim, `SplitManifest` must carry
  `validation_evidence_kind: temporal_holdout`, complete boundary evidence,
  partition ranges, the assignment payload fingerprint and raw-source lineage.
- Package validation rejects a temporal claim unless the score split manifest
  and assignment payload prove the chronological split from frozen raw
  membership and metadata.

Do not call a seeded split temporal, even when the evaluated export is
time-bounded. A temporal claim needs manifest-backed `chronological_cut`
proof.

## Train eligibility

A sealed or scored export may be evaluated without approval. It may enter a
successor fit corpus only when

```text
dev/ml_lab/datasets/<dataset_id>/exports/<export_id>/train_eligibility/manifest.json
```

exists with `status: train_eligible` and `approved_by: danielczar` (the only
value the manifest model accepts). Without
that manifest, successor fitting stops; good metrics do not imply approval.

## Entry points

- [ML Lab README](../../../dev/ml_lab/README.md) — workspace contract,
  capability surface, semantic sidecar commands and bootstrap flow.
- [ML Lab Context](../../../dev/ml_lab/CONTEXT.md) — operating rules, safe
  reuse and unsafe assumptions.
- [ML Lab Operator Guide](../../../dev/ml_lab/context/operator_guide.md) —
  canonical commands, quality gates, smoke runs and sidecar package commands.
- [Architecture Overview](../../architecture/da3349d4a7994708_architecture_overview.md)
  — system-level placement of ML Lab as an offline peer of runtime services.
