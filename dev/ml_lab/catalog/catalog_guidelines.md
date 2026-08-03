---
id: cb4e81a32ee190bf
kind: catalog-guidelines
title: "ML Lab Catalog Guidelines"
created: 2026-05-31
updated: 2026-06-11
status: active
alias: "slender inject hand fruit boil garbage"
---

# ML Lab Catalog Guidelines

## So What

The catalog is a registry of interpretation, not a data lake. It records which surfaces exist, where they live, and how future work may use them.

## Status Vocabulary

- `canon`: accepted training/current truth.
- `canon_candidate`: likely promotable but not yet accepted as canon.
- `near_canon`: close to canonical but still requires a promotion decision.
- `evidence`: supporting rider, assignment, or contract artifact.
- `partial_ground_truth`: reviewed subset with explicit incomplete denominator.
- `frozen_eval`: holdout/evaluation-only surface; do not tune.
- `diagnostic`: research or exploratory artifact, not deployable/training canon.
- `control`: explicit control dataset or negative/contrastive control.
- `historical`: superseded but retained for lineage.
- `local_untracked`: exists locally but is not repo-committed canon.

## Top-Level YAML Fields

Each registry YAML file must include:

- `schema_version`
- `catalog_kind`
- `updated`
- `description`
- `entries`

Current catalog kinds: `dataset_pulls`, `label_surfaces`, `feature_surfaces`, `fold_scaffolds`, `sidecar_surfaces`, `wallet_graph_surfaces`, `current_pointers` (machine-readable readiness pointers; one entry per pointer, `registry_reconciliation: not_applicable` required on entries that deliberately have no registry counterpart), and `readiness_reports` (latest generated readiness report pointer). All kinds share the same entry/path validation.

## Entry Fields

Every entry must include:

- `surface_id`
- `title`
- `status`
- `summary`
- `paths`
- `owner_notes`

Use these optional fields when relevant:

- `dataset_ids`
- `export_ids`
- `source_splits`
- `period`
- `counts`
- `coverage`
- `semantics`
- `upstream_sources`
- `validation`
- `promotion_notes`
- `do_not_use_for`

## Counts

Counts should be concrete non-negative integers. Prefer explicit denominator fields such as `root_rows`, `selected_rows`, `excluded_rows`, `reviewed_rows`, and `unreviewed_rows` when denominator semantics matter. Ratios, rates, and thresholds should live outside `counts`.

## Path Policy

- Repo-local paths are relative to the repository root.
- External Tooling paths may be absolute only when the path entry sets `storage_scope: external_tooling`.
- External absolute paths are allowed for traceability, not as a migration or copy instruction.
- `exists: false` is allowed only for planned future destinations and must be paired with `planned: true`.
- `required: false` is reserved for `local_untracked` entries and planned future destinations. Use it when the current operator workspace has a local artifact, but a clean checkout should not fail validation because the artifact is intentionally untracked.
- Path-level `storage_scope` must match the entry-level `storage_scope`.
- Repo-local paths must stay under the repository root; `..` escape paths are invalid.

## Promotion Rules

Promotion is a doc and registry change:

- Update the relevant YAML entry status.
- Update the appropriate current-truth doc.
- Preserve the old source path and upstream lineage.
- Keep Pull G frozen-eval semantics unless a new explicitly approved plan says otherwise.
- Keep selected-denominator semantics visible for Pull F-derived surfaces.

## Validator

Run the validator before handoff:

```bash
.venv/bin/python dev/ml_lab/scripts/validate_ml_lab_catalog.py
```

The validator is intentionally fast. It checks structure, status values, path policy, path existence, and non-negative counts; it does not scan full parquet or CSV payloads by default.

## Label SOT Payload Linter

Use the payload linter for label CSV/parquet files that need ML-lane compatibility:

```bash
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/validate_label_sot.py <path> --profile full_sot
```

Profiles:

- `full_sot`: strict canonical modelling SOT; no alias columns; requires `label_class`, `source_pull`, `dataset_id`, `split_role`, route flags, and `r_realizable_60s_at_3min`.
- `working`: accepts shortened working aliases such as `label`, `pull`, and `r_realizable_t3`, but reports warnings.
- `rider`: accepts partial label riders and emits within-file base rates without claiming complete-pull truth.
- `reviewed_entrypoint`: validates rich reviewer-authored Stage 2 entrypoints while preserving Pull I dev-validation and Pull J sealed boundaries.

The linter always reports row count, unique pool count, four-class label base rates, pull counts when present, target-valid count when present, and a row-order-independent canonical row fingerprint.

## Label SOT Breakdown Helper

Use the breakdown helper when you need repeatable red/green/gray/unsure label counts by T3 bucket, source pull, and AD+E versus FGH:

```bash
ma generate
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/generate_label_sot_breakdown.py <path> \
  --output-dir <private-output-dir> \
  --output-stem <id>_stage2_buyside_label_breakdown_overview \
  --doc-id <id-from-ma-generate> \
  --doc-alias "<alias-from-ma-generate>" \
  --artifact-id <operator-supplied-artifact-id>
```

The helper emits one Markdown overview with YAML frontmatter plus one companion CSV. It keeps `target_missing` separate from `ge2x` and `below2x`, using `r_realizable_60s_at_3min` as the target split.
