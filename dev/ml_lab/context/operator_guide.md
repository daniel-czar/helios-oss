---
id: 6fa7622a3ad6fbc8
alias: "hurry deposit melody interest hurry tomato"
kind: note
title: "ML Lab Operator Guide"
created: 2026-04-06
updated: 2026-05-08
status: active
summary: "Operator-facing entrypoints and safe assumptions for the ML lab workspace."
---

# Operator Guide

## Start Here

1. Use the repo `.venv`.
2. Read `CONTEXT.md`.
3. Adjust specs under `dev/ml_lab/specs/`.
4. Run the validator before treating any spec change as real.

## Canonical Command

```bash
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/validate_specs.py --path dev/ml_lab/specs
```

## Preprocessing Reality

- Feature frames only apply `materialization-safe` preprocessing.
- `train-fit-only` preprocessing is applied once, at the stage-runtime boundary owned by `execute_training_policy()`.
- `imputation: none` preserves missing values, `imputation: zero` fills at feature-frame build, and `imputation: median` is fit on the stage training population only.
- `normalize: true` is train-fit-only z-score standardization after imputation.
- `columns_with_missing` lives on the feature manifest; `preprocessing_state_fingerprint` and `preprocessing_provenance` live on the model and prediction manifests; `partition_safety_by_split` plus the unified OOF lineage fields live on prediction manifests.
- Start preprocessing audits at `runs/<run_id>/summary.md` and `runs/<run_id>/pipeline_report.md`; use manifests when you need the raw provenance payload.

## Canonical Bootstrap Chain

```bash
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/freeze_dataset.py \
  --dataset-spec dev/ml_lab/specs/datasets/helios_research_v1.yaml

PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/materialize_dense_grid.py \
  --dataset helios_research_v1 \
  --export export_seed_v1

PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/materialize_target_matrix.py \
  --target-recipe dev/ml_lab/spec_sources/target_recipes/r_realizable_60s_v1.yaml \
  --dataset helios_research_v1 \
  --export export_seed_v1

PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/materialize_label_view.py \
  --label-spec dev/ml_lab/specs/labels/r_realizable_scam_v2.yaml \
  --dataset helios_research_v1 \
  --export export_seed_v1

PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/build_review_queue.py \
  --review-queue-spec dev/ml_lab/specs/review_queues/scam_gate_replay_priority_v2.yaml \
  --label-view r_realizable_scam_v2

PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/make_pool_splits.py \
  --split-spec dev/ml_lab/specs/splits/pool_split_seed42_scam_v2.yaml \
  --dataset helios_research_v1 \
  --export export_seed_v1 \
  --label-view r_realizable_scam_v2

PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/build_feature_frame.py \
  --feature-spec dev/ml_lab/specs/features/frontier_t15_scam_v2.yaml \
  --dataset helios_research_v1 \
  --export export_seed_v1 \
  --split pool_split_seed42_scam_v2 \
  --task-spec dev/ml_lab/specs/tasks/buy_binary_v2.yaml
```

- The weak v1 surfaces stay checked in for historical replay and comparison; do not overwrite them when regenerating the default v2 path.

## Prod DB Dense 15s Pulls

Use this path for new prod DB data. It is intentionally separate from `freeze_dataset.py`, which remains the local-backfill/file bundle freezer.

```bash
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/export_prod_dense_15s.py \
  --dataset-spec <prod-dense-dataset-spec.yaml> \
  --pool-list <pool-list.csv> \
  --start-ts 2026-05-01T00:00:00Z \
  --end-ts 2026-05-02T00:00:00Z

PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/validate_dense_activity_contract.py \
  --dataset-spec <prod-dense-dataset-spec.yaml> \
  --dataset <dataset_id> \
  --export <export_id>

PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/materialize_dense_grid.py \
  --dataset <dataset_id> \
  --export <export_id>

PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/validate_dense_activity_contract.py \
  --dataset-spec <prod-dense-dataset-spec.yaml> \
  --dataset <dataset_id> \
  --export <export_id> \
  --representation-id dense_grid_15s_v1
```

- Prod dense dataset specs must use `source_bundle.kind: prod_db_dense_15s_v1`.
- The exporter reads prod DB through a read-only transaction and writes local immutable artifacts only.
- Closed 15s activity comes from `volume_windows_15s`; `pool_timeseries` is as-of state only.
- Treat `pt_*_snapshot` columns as audit evidence, not canonical model features.
- Do not build feature frames or retrain from a prod dense export until the validator passes after dense-grid materialization.

## Reference Pipeline Commands

```bash
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/run_pipeline.py \
  --pipeline-spec dev/ml_lab/specs/pipelines/reference/frontier_buy_binary_single_stage_v1.yaml \
  --benchmark-name frontier_buy_binary_single_stage_v1

PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/run_pipeline.py \
  --pipeline-spec dev/ml_lab/specs/pipelines/reference/two_stage_scam_screen_to_buy_v1.yaml \
  --benchmark-name two_stage_scam_screen_to_buy_v1

PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/run_pipeline.py \
  --pipeline-spec dev/ml_lab/specs/pipelines/reference/scam_anomaly_sidecar_v1.yaml \
  --benchmark-name scam_anomaly_sidecar_v1

PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/run_sweep.py \
  --sweep-spec dev/ml_lab/specs/sweeps/frontier_threshold_matrix_v1.yaml

PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/compare_runs.py \
  --benchmark-a frontier_buy_binary_single_stage_v1 \
  --run-b <variant-run-id>
```

- The new v2 candidate siblings live beside these historical references under
  `dev/ml_lab/specs/pipelines/reference/`; use them when you explicitly want the
  scam-gate-aligned training lineage rather than the historical weak-label
  benchmark lineage.

## Semantic Sidecar Package Commands

Validate sidecar recipes, semantic contracts, and decision stacks with the
canonical spec validator before packaging:

```bash
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/validate_specs.py --path dev/ml_lab/specs
```

Build and validate a package request from materialized sidecar-frame manifests:

```bash
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/materialize_sidecar.py \
  --mode fit-transform \
  --sidecar-recipe dev/ml_lab/specs/sidecar_recipes/<recipe_id>.yaml \
  --state-id <state_id> \
  --frame-id <sidecar_frame_id> \
  --fit-corpus-id <fit_corpus_id> \
  --fit-dataset <dataset_id> \
  --fit-export <fit_export_id> \
  --fit-feature-frame <feature_frame_id> \
  --fit-included-export <fit_export_id> \
  --score-corpus-id <score_corpus_id> \
  --score-dataset <dataset_id> \
  --score-export <score_export_id> \
  --score-feature-frame <feature_frame_id> \
  --score-included-export <score_export_id>

PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/validate_sidecar_package.py \
  --build-package-id <package_id> \
  --frame <dataset_id>:<sidecar_frame_id> \
  --required-package-kind <scorer|reference_package|decision_stack> \
  --semantic-contract-ref <semantic_contract_id> \
  --decision-stack-contract-ref <decision_stack_id> \
  --denominator-accounting-report-ref <repo-relative-report.json> \
  --write-request <optional-request.json>
```

- Use `heldout_safe_transform` or `fresh_transform` for packageable score
  frames; `refit_state` only describes a fitted state lifecycle.
- Decision-stack packages must prove that routed columns and terminal-reason
  columns exist in the package evidence payloads.
- The package builder derives frame refs, state refs, expected output schemas,
  and expected materialization modes from canonical manifests.
- Feature-frame sidecar consumption requires a passed sidecar package and records
  both sidecar frame and sidecar package upstream lineage.

## Smoke Runs

- Use the ordinary executor path for smoke evidence; do not shortcut through notebooks or ad hoc scripts.
- Run the three named smoke benchmarks through `run_pipeline.py` with `--benchmark-name` matching each pipeline ID so their benchmark pointers repin cleanly.
- Start the post-run audit in `runs/<run_id>/summary.md` and `runs/<run_id>/pipeline_report.md`; they now expose the preprocessing summary directly.
- Inspect the emitted manifests after that when you need raw provenance fields such as `preprocessing_state_fingerprint`, `preprocessing_provenance`, and, for unified OOF outputs, both `oof_fold_preprocessing_states` and `heldout_safe_preprocessing_state`.

## Quality Gates

```bash
.venv/bin/ruff check dev/ml_lab tests/ml_lab tests/integration
.venv/bin/black --check dev/ml_lab tests/ml_lab tests/integration
.venv/bin/mypy dev/ml_lab
.venv/bin/pytest -q tests/ml_lab tests/integration/test_ml_lab_bootstrap_smoke.py tests/integration/test_ml_lab_reference_pipeline_smoke.py
```

## Cold-Start Acceptance Tasks

1. Read `CONTEXT.md`, validate `dev/ml_lab/specs/pipelines/reference/frontier_buy_binary_single_stage_v1.yaml`, run it, and summarize the report.
2. Read `CONTEXT.md`, run `dev/ml_lab/specs/sweeps/frontier_threshold_matrix_v1.yaml`, then compare one variant run against benchmark `frontier_buy_binary_single_stage_v1`.
3. Read `context/labeling.md`, regenerate the default review queue, and summarize what changed relative to the prior label view / queue.
4. Copy `dev/ml_lab/specs/pipelines/reference/two_stage_scam_screen_to_buy_v1.yaml`, swap the Stage 1 `model_id`, rerun, and summarize what changed.

## Safe Assumptions

- Shared `artifacts/` is the canonical storage for reusable runtime payloads.
- Run folders are thin and can be regenerated from canonical manifests and artifacts.
- The dense-grid and label-view steps are offline-only once the frozen export exists.
- Target-matrix materialization is also offline-only once the frozen export exists, and it is the only accepted place to define cutoff-sensitive target truth such as `r_realizable_60s_v1`.
- Review queues, splits, and feature frames also stay offline-only once the frozen export exists.
- Feature manifests may still carry missing values after materialization when the declared contract leaves them for train-fit-only runtime handling.
- Cutoff-sensitive tasks must agree with the feature-frame cutoff wherever a task cutoff is declared.
- Dataset freeze expects the dataset spec to declare explicit source-bundle paths for the supported local-backfill bundle.
- Prod DB dense pulls must use `export_prod_dense_15s.py`, not `freeze_dataset.py`.
- Prod dense `unique_traders_15s` means the closed-window `volume_windows_15s.unique_traders` value after materialization, not `pool_timeseries.unique_traders_15s`.
- Label-view materialization rejects non-empty `manual_override_sources` and output-schema drift during Run 3a.
- Dataset specs explicitly declare the full local source bundle consumed by `freeze_dataset.py`.
- `trader_cohort_snapshot_t15_v1` is the richer immutable dense-grid-derived cutoff frame for forthcoming relational work. Building it should look exactly like any other feature frame build and should not read representations directly from runtime stages.
- `behavior_trajectory_t15_v1` is the immutable short-horizon dense-grid-derived trajectory frame for future FAISS work. Its ordered flattening is channel-major, with `step_00` as the oldest retained 15-second point and `step_03` as the cutoff-aligned point.
- FAISS backend behavior is still deferred. If a change starts fitting learned state, writing retrieval sidecars, or adding neighbor/index behavior here, it is out of Run 4A scope.
- Reference pipelines and sweeps must still run through the same validated executor and comparison flow; do not bypass them with ad hoc notebooks.
- Read `summary.md` / `pipeline_report.md` first when you need the preprocessing story quickly, then use emitted manifests for `columns_with_missing`, `preprocessing_state_fingerprint`, `preprocessing_provenance`, and `partition_safety_by_split`.
- When auditing OOF fold consistency in unified prediction manifests, these are red flags:
  - All `oof_fold_preprocessing_states` entries share the same `preprocessing_state_fingerprint` as the `heldout_safe_preprocessing_state` — fold-local fits should differ from the full-train fit.
  - A fold's `fit_row_count` equals the total training population — the fold fit should be on a strict subset.
  - A gated downstream stage's `fit_row_count` matches the full upstream population instead of the filtered survivor count.

## Unsafe Assumptions

- Do not assume a seed spec is execution-ready.
- Do not assume live systems are needed after freeze.
- Do not assume probability outputs are calibrated to live market prevalence.
- Do not assume changing one downstream threshold justifies rebuilding unrelated upstream artifacts.
