---
id: a900da51a92ee1f9
kind: index
title: "ML Lab Catalog"
created: 2026-05-31
updated: 2026-11-28
doc_status: final
canon_status: current
alias: "poverty almost nerve false unlock wish"
---

> **In this distribution:** the catalog registries, current-truth maps,
> readiness procedure, and source-of-truth map are withheld with the research
> data layer because they pin concrete private artifacts by hash and review
> provenance. Commands that require those surfaces fail closed here. Public
> documentation names semantic evidence roles without publishing private
> filenames, local paths, run identifiers, or row-level artifacts. See
> "Included and withheld" in the repository README.


# ML Lab Catalog

The catalog is the human-facing canon map for ML lab datasets, label
surfaces, features, sidecars, wallet/graph artifacts, and current usage
boundaries. It is a pointer registry: it records what exists and how it should
be interpreted, without moving or copying large parquet/CSV artifacts.

Consult it before starting new ML/R&D work, so that A-E training canon,
selected Pull F candidate labels, Pull G frozen-eval material, Pull H/I/J
dense-only data, and wallet/graph diagnostics do not get blurred together.
When the private data layer is present, the catalog registries are current
truth and override old or superseded notes and generated summaries.

## Start here

- **New modelling lane.** Run
  `PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/ml_lab_readiness.py current --write-prompt-block /tmp/stage2_lane_contract.md`
  to emit a standalone readiness contract, then follow the private readiness
  procedure.
- **New pull.** Follow the private readiness procedure and stop at
  raw/dense/target closeout unless labels, models, or sidecars are explicitly
  requested.
- **Artifact or current-path lookup.** Consult the private machine pointer
  map, the human source-of-truth map, and the relevant registry.
- **Catalog promotion** and **validation**: see the sections below.

## Readiness and source of truth

- The private readiness procedure governs movement from a new pull or
  modelling idea to a safe readiness state; the public readiness CLI is its
  low-friction front door.
- The private source-of-truth map covers datasets, pulls, labels, features,
  folds, scripts, and external artifact roots.

## Withheld surfaces

The current-truth surfaces and registries below are withheld in this
distribution.

Current truth:

- Current routing and landing guidance.
- Accepted training canon.
- Candidate labels and target-definition evidence.
- Frozen evaluation, dense-only, diagnostic, and control surfaces.

Registries:

- Dataset-pull registry for fresh research populations.
- Label registry for accepted, candidate, evidence-rider, and frozen/partial
  surfaces.
- Feature and fold registries for frames, sequence tensors, score features,
  and reusable OOF scaffolds.
- Sidecar and wallet/graph registries for packaged evaluations and network
  diagnostics.
- Machine-readable current and report pointers consumed by the readiness CLI
  and reconciled against the registries.

## Promotion

The catalog does not promote data by itself, and a parquet existing on disk is
not promotion. Promotion is a deliberate update, made together, to the
relevant registry entry and its status, the current-truth map and docs, and
the machine pointer surface.

## Validation

Run `dev/ml_lab/scripts/validate_ml_lab_catalog.py`,
`dev/ml_lab/scripts/validate_specs.py`, `git diff --check` over changed
catalog/spec docs, and `dev/ml_lab/scripts/ml_lab_readiness.py current`:

```bash
.venv/bin/python dev/ml_lab/scripts/validate_ml_lab_catalog.py
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/validate_specs.py
git diff --check -- dev/ml_lab/catalog dev/ml_lab/specs dev/ml_lab/spec_sources
```

[catalog_guidelines.md](catalog_guidelines.md) defines the field names,
status vocabulary, path policy, and future iteration rules.
