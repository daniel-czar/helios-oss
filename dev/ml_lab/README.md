---
id: d3b104aae2d244c0
alias: "squirrel market click shield cattle gas"
kind: note
title: "ML Lab Workspace README"
created: 2026-04-06
updated: 2026-11-28
summary: "Entry point for the repo-native ML lab control plane."
---

# ML Lab

`dev/ml_lab/` is the offline research control plane for Helios. It freezes
datasets, builds targets and labels, runs model pipelines, and validates
specs and artifacts against their declared contracts. The runtime services never
import from it; all axes are declared in spec YAML/JSON.

> **In this distribution:** the research data layer (datasets, run and model artifacts, catalog registries) is withheld; see "Included and withheld" in the repository README. Spec-tree validation commands such as `scripts/validate_specs.py` cross-check materialized dataset manifests and fail closed without that layer, and the test suite shows the same boundary as `requires_private_ml_lab_data` skips. The public validator vocabulary is reviewer-neutral: private historical label rows that used owner-specific status or derivation literals need an operator-controlled migration before they validate here, and this release carries no compatibility aliases for them.

## Start here

| Read | For |
| :-- | :-- |
| [`CONTEXT.md`](CONTEXT.md) | the top-level rules |
| [`context/operator_guide.md`](context/operator_guide.md) | operator commands and safe assumptions; the canonical source for reference-run, compare and quality-gate commands |
| [`context/labeling.md`](context/labeling.md) | label-view and review-queue regeneration rules |

Validate the spec tree:

```bash
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/validate_specs.py --path dev/ml_lab/specs
```

## Rules

- Use the repo `.venv` only.
- Dataset freeze is the only live-data boundary.
- Keep reusable payloads in shared `artifacts/`, not in run folders. Runs
  stay thin: manifests, reports, previews and pointers.
- Specs and manifests are the authority for what was intended and what was
  built.
- Dataset specs must declare their full source bundle explicitly, not just
  the membership oracle.
- Replay contracts under `specs/replay_contracts/` are no-training
  source-artifact replay controls, not deploy or promotion evidence.
- Official filtered universes under `specs/filtered_universes/` are
  immutable sibling population controls with explicit denominator and
  fingerprint disclosure, not ad hoc stage-time scratch filters.
- Feature frames are immutable, but may still expose missing values when the
  feature spec leaves them for train-fit-only preprocessing. The runtime
  applies declared train-fit-only preprocessing once, at stage runtime, and
  records the result in manifest provenance.
- A sealed or scored export may enter a successor training corpus only after
  a visible train-eligibility manifest exists under that export
  (`datasets/<dataset_id>/exports/<export_id>/train_eligibility/manifest.json`)
  with `status: train_eligible` and `approved_by: danielczar`. Refitting
  fails closed until that operator-authored marker exists; scoring and
  evaluation do not need it.
- Sidecar packageability is a separate gate from spec validity: sidecar
  frames must prove mechanical replayability, semantic permission, route
  evidence and denominator accounting before feature-frame consumption.
- Temporal-holdout claims are manifest-backed evidence only; seeded splits
  remain `seeded_holdout`.
- Cutoff coupling is enforced where the contract is explicit: feature frames
  record normalized cutoff minutes, and cutoff-sensitive task specs must
  match them.

## Capabilities

What `lib/` exposes, axis by axis.

- **Pipeline executor** (`lib/pipeline_executor.py`, `lib/stages/`): a
  composable DAG of `PredictionStageSpec`, `EnsembleStageSpec`,
  `DecisionStageSpec`, `StageEvaluatorSpec` and `PipelineEvaluatorSpec`. A
  semantic-fingerprint artifact cache lets unchanged upstream stages skip
  recomputation. Manifests carry `preprocessing_provenance`,
  `preprocessing_state_fingerprint`, `source_data_fingerprint`,
  `artifact_fingerprint` and `partition_safety_by_split`.
- **Training policies** (`lib/training.py`): `mode = full_fit | oof_kfold`;
  `group_key`, `n_splits`, `stratify_field`, optional `final_refit`. Sample
  weighting: `none | balanced_binary | column_value | balanced_binary_x_column_value`.
- **Sweeps** (`lib/sweeps.py`, `scripts/run_sweep.py`): a base pipeline plus
  a list of variant overrides (each an arbitrary override dict), with an
  optional `comparison_baseline` against a named registry benchmark or an
  explicit `run_id`. Cutoff templating via the `{cutoff}` token;
  version-suffix validation on family ids.
- **Research families** (`lib/specs/research_families.py`,
  `lib/research_family_renderer.py`): bind
  `cutoff_minutes_list × target_recipe_id × split_profile × feature_profile × label_view`;
  `feature_frame_id_template` and `title_template` parameterize artifact
  identity.
- **Ensembles** (`lib/stages/ensemble.py`, `lib/specs/ensembles.py`):
  `weighted_score` (normalized weight dict), `rank_average`, or `vote` with a
  `minimum_votes` quorum. Inputs are explicit `HeadRef(stage_id, head_id)`
  lists; heads must produce the same row set.
- **Calibration and conformal** (`lib/`): Platt calibration with split-safe
  slices; degenerate single-class slices fall back to a constant
  calibrator. Split-conformal sets with an `alpha` selector and the
  `ceil((n+1)(1−α))/n` quantile rule. Output flows through `aux_payload` JSON
  merged into predictions.
- **Relational / FAISS retrieval** (`lib/relational_runtime.py`,
  `lib/relational_faiss.py`): fit-time-only neighbour features. FAISS:
  backend (`flat | ivf`), distance metric (`l2 | cosine`), input scaling
  (`none | zscore`), `k`, `self_exclusion`. KMeans: `n_clusters`, `init`,
  `n_init`, `max_iter`, scaling. Fitted state is immutable, fingerprinted
  (`relational_state_fingerprint`) and persisted as bundle sidecars.
  `HELIOS_ML_LAB_IMPORT_FAISS_FIRST=1` guards against macOS ARM64 OpenMP
  conflicts.
- **Output kinds** (`lib/representations.py`, `lib/models.py`):
  `binary_score | multiclass_distribution | regression_value | rank_score | anomaly_score | prediction_set`.
- **Decision boundaries** (`lib/stages/decision.py`):
  `threshold | top_k | budget | rule (pipeline string expression)`.
- **Hard-gate rule sets** (`specs/hard_gate_rule_sets/`): versioned
  compound-predicate rule sets for deterministic gates. V1 supports `all` /
  `any` / `not` predicates, scalar comparisons, membership and missingness
  checks, `between` and `within_abs` bands, with explicit required columns,
  missing-data policy, output columns, rationale, collateral notes, evidence
  refs, and evaluation-only label and cohort metadata.
- **Evaluators** (`lib/evaluate.py`, `lib/stages/evaluators.py`): AP,
  ROC-AUC, log_loss, top-k precision (auto-scaled `k = ceil(√n)`), F1,
  confusion. Pipeline-level evaluators read stage outputs; reports embed
  dataset-prevalence notes so an enriched dataset is not read as live
  prevalence.
- **Comparison** (`lib/compare.py`, `scripts/compare_runs.py`): baseline is a
  `named_benchmark` (registry lookup) or an explicit `run_id`; output is
  run-level deltas plus per-metric annotations.
- **Targets** (`lib/targets.py`): the `r_realizable_custom` family,
  parameterized by cutoff, persistence rule, price columns and liquidity
  thresholds, materialized to export-scoped target matrices.
- **Label sources** (`lib/label_sources.py`): external CSV/TXT label imports
  tracked by SHA-256, with column mapping and output semantics declared in
  the spec.
- **Label views** (`lib/labeling.py`): combine target matrices and imported
  label sources via `TargetMatrixLabelSourceRef` / `ImportedLabelSourceRef`,
  with one-row-per-pool enforcement.
- **Dataset bundles** (`lib/specs/datasets.py`): `LocalBackfillSourceBundleSpec`
  (membership oracle plus raw windows/timeseries) for the historical
  backfill path; `ProdDbDense15sSourceBundleSpec` for read-only prod DB
  pulls.
- **Temporal split proof** (`lib/splits.py`, `lib/split_proofs.py`):
  `seeded_hash_ratio` remains seeded holdout; `chronological_cut` temporal
  evidence requires frozen raw `pool_metadata.created_time`, fixed UTC
  boundaries, fail-closed timestamp handling and a target-free assignment
  audit.
- **Review queues** (`lib/review_queues.py`): manual-review staging with
  reviewer, comment and timestamp tracking and evidence-link checks; the
  Fresh PumpSwap T+n readiness pipeline consumes them.

## Materialization chain

### Historical backfill path

`freeze_dataset.py` consumes the historical local-backfill bundle. The chain
runs through splits and feature frames:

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

PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/import_label_source.py \
  --label-source dev/ml_lab/spec_sources/label_sources/scam_blacklist_pool_addresses_v1.yaml

PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/import_label_source.py \
  --label-source dev/ml_lab/spec_sources/label_sources/manual_price_manipulation_labels_v1.yaml

PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/materialize_label_view.py \
  --label-spec dev/ml_lab/specs/labels/r_realizable_scam_v1.yaml \
  --dataset helios_research_v1 \
  --export export_seed_v1

PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/materialize_label_view.py \
  --label-spec dev/ml_lab/specs/labels/research_label_matrix_v1.yaml \
  --dataset helios_research_v1 \
  --export export_seed_v2

PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/build_review_queue.py \
  --review-queue-spec dev/ml_lab/specs/review_queues/scam_flag_priority_v1.yaml \
  --label-view r_realizable_scam_v1

PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/make_pool_splits.py \
  --split-spec dev/ml_lab/specs/splits/pool_split_seed42_v1.yaml \
  --dataset helios_research_v1 \
  --export export_seed_v1 \
  --label-view r_realizable_scam_v1

PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/build_feature_frame.py \
  --feature-spec dev/ml_lab/specs/features/frontier_t15_v1.yaml \
  --dataset helios_research_v1 \
  --export export_seed_v1 \
  --split pool_split_seed42_v1
```

- `materialize_target_matrix.py` is the canonical seam for cutoff-sensitive
  target truth. It writes export-scoped target matrices from frozen
  membership, raw windows, raw pool timeseries and raw pool metadata only;
  label views should consume these artifacts instead of re-encoding cutoff
  truth.
- `import_label_source.py` is the canonical seam for external TXT/CSV
  labels. Ordinary label-view materialization consumes imported
  `label_source` artifacts and target matrices, not raw external files.
- `materialize_label_view.py` fails closed when the written parquet would
  drift from the declared `LabelSpec` shape, or when `manual_override_sources`
  is set before that path is implemented.
- `research_label_matrix_v1` is the first research label view over
  `export_seed_v2`. It joins `r_realizable_60s_v1` target-matrix columns with
  imported blacklist and manual review labels, one row per `pool_address`.

### Prod DB dense 15-second pulls

`export_prod_dense_15s.py` consumes the read-only prod DB dense 15s bundle.
For new prod DB dense pulls, closed 15-second activity must come from
`volume_windows_15s` via `windows_15s_grid_source`; `pool_timeseries` contributes as-of state only,
with its 15-second snapshot fields renamed to `pt_*_snapshot` audit columns.
The same downstream chain applies after the exporter and source-contract
validator:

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

### Runs, sweeps and comparison

- `dev/ml_lab/scripts/run_pipeline.py` runs reference pipelines,
  `dev/ml_lab/scripts/run_sweep.py` bounded sweeps, and
  `dev/ml_lab/scripts/compare_runs.py` benchmark-or-run comparisons.
- `dev/ml_lab/specs/filtered_universes/behavior_trajectory_t15_v1_entryliq_ge_5000_v1.yaml`
  is the first official immutable tradeable-universe sibling, rooted on
  `behavior_trajectory_t15_v1`.
- `dev/ml_lab/specs/replay_contracts/frontier_buy_xgb_promoted_replay_v1.yaml`
  is the repo-declared runtime frontier buy source-artifact replay contract.
- Quality gates are explicit: `ruff`, `black --check`, `mypy` and targeted
  `pytest`.
- Start aligned-runtime audits in `runs/<run_id>/summary.md` and
  `runs/<run_id>/pipeline_report.md`. Use the emitted manifests for raw
  provenance fields such as `columns_with_missing`,
  `preprocessing_state_fingerprint`, `preprocessing_provenance` and
  `partition_safety_by_split`.

## Semantic sidecar packages

Sidecar recipes live under `specs/sidecar_recipes/`, semantic contracts under
`specs/semantic_contracts/`, hard-gate rule-set contracts under
`specs/hard_gate_rule_sets/`, and decision-stack routing contracts under
`specs/decision_stacks/`.

Score-frame materialization modes are `heldout_safe_transform`,
`fresh_transform`, `train_oof` and `diagnostic_transform`. `refit_state` is
state-lifecycle provenance only and is not valid for a packaged score frame.

1. Materialize sidecar state and frame artifacts through the official
   runner:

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
```

2. Build the package request from the canonical sidecar-frame manifests
   rather than hand-assembling JSON:

```bash
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/validate_sidecar_package.py \
  --build-package-id <package_id> \
  --frame <dataset_id>:<sidecar_frame_id> \
  --required-package-kind <scorer|reference_package|decision_stack> \
  --semantic-contract-ref <semantic_contract_id> \
  --decision-stack-contract-ref <decision_stack_id> \
  --denominator-accounting-report-ref <repo-relative-report.json> \
  --write-request <optional-request.json>
```

The builder derives the required recipe, state and frame refs, output
schemas and expected materialization modes from the frame manifests. The
package gate then recomputes payload fingerprints, target-access audit
fingerprints, fit/score export disjointness, semantic permission, stack
route columns, terminal reason evidence and denominator accounting.

Feature specs may consume sidecar outputs only through a passed sidecar
package. Feature-frame manifests record both the sidecar frame and the
sidecar package as upstream lineage.
