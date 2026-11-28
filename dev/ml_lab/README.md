---
id: d3b104aae2d244c0
alias: "squirrel market click shield cattle gas"
kind: note
title: "ML Lab Workspace README"
created: 2026-04-06
updated: 2026-11-28
summary: "Entry point for the repo-native ML lab control plane."
---

> **In this distribution:** the research data layer (datasets, run/model
> artifacts, catalog registries) is withheld — see "Included and withheld" in
> the repository README. Spec-tree validation commands referenced below (e.g.
> `scripts/validate_specs.py`) cross-check materialized dataset manifests
> and fail-closed without that layer; the same boundary shows up in the test
> suite as `requires_private_ml_lab_data` skips.
>
> The public validator vocabulary is reviewer-neutral. Private historical
> label rows that used owner-specific status or derivation literals require an
> operator-controlled migration before validation here; this reference release
> carries no compatibility aliases for those private literals.


# ML Lab Workspace

`dev/ml_lab/` is the canonical ML research control plane for Helios.

## Contract

- Use the repo `.venv` only.
- Treat dataset freeze as the only live-data boundary.
- Keep reusable payloads in shared `artifacts/`, not in run folders.
- Keep runs thin: manifests, reports, previews, and pointers.
- Treat specs and manifests as the authority for what was intended and what was built.
- Treat replay contracts under `specs/replay_contracts/` as no-training
  source-artifact replay controls, not deploy or promotion evidence.
- Treat official filtered universes under `specs/filtered_universes/` as
  immutable sibling population controls with explicit denominator and
  fingerprint disclosure; they are not ad hoc stage-time scratch filters.
- Feature frames remain immutable, but they may still expose missing values when the feature spec leaves them for train-fit-only preprocessing.
- The runtime applies declared train-fit-only preprocessing once, at stage runtime, and records the result in manifest provenance.
- A sealed/scored export may enter a successor training corpus only after a visible train-eligibility manifest exists under that export with `status: train_eligible` and `approved_by: danielczar`; refitting must fail closed until that operator-authored marker exists.
- Treat sidecar packageability as a separate gate from spec validity: sidecar frames must prove mechanical replayability, semantic permission, route evidence, and denominator accounting before feature-frame consumption.
- Treat temporal-holdout claims as manifest-backed evidence only; seeded splits remain `seeded_holdout`.

## Entry Points

- Read `CONTEXT.md` for the top-level rules.
- Read `context/operator_guide.md` for operator-facing commands and safe assumptions.
- Read `context/labeling.md` for label-view and review-queue regeneration rules.
- Validate the current spec tree with:

```bash
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/validate_specs.py --path dev/ml_lab/specs
```

## Capability Surface

A parametric mental model of what `lib/` exposes, before the recipes below. All axes are declared in spec YAML/JSON; runtime never imports from this tree.

- **Pipeline executor (`lib/pipeline_executor.py`, `lib/stages/`)** — composable DAG built from `PredictionStageSpec`, `EnsembleStageSpec`, `DecisionStageSpec`, `StageEvaluatorSpec`, `PipelineEvaluatorSpec`. Semantic-fingerprint artifact cache so unchanged upstream stages skip recomputation. Manifests carry `preprocessing_provenance`, `preprocessing_state_fingerprint`, `source_data_fingerprint`, `artifact_fingerprint`, `partition_safety_by_split`.
- **Training policies (`lib/training.py`)** — `mode = full_fit | oof_kfold`; `group_key`, `n_splits`, `stratify_field`, optional `final_refit`. Sample weighting: `none | balanced_binary | column_value | balanced_binary_x_column_value`.
- **Sweeps (`lib/sweeps.py`, `scripts/run_sweep.py`)** — base pipeline + variant override list (each variant is an arbitrary override dict against the base); optional `comparison_baseline` against a named registry benchmark or explicit `run_id`. Cutoff templating via the `{cutoff}` token; version-suffix validation on family ids.
- **Research families (`lib/research_families.py`)** — bind `cutoff_minutes_list × target_recipe_id × split_profile × feature_profile × label_view`. `feature_frame_id_template` and `title_template` parameterize artifact identity.
- **Ensembles (`lib/stages/ensemble.py`, `lib/ensembles.py`)** — combination policies: `weighted_score` (normalized weight dict), `rank_average`, `vote` (with `minimum_votes` quorum). Ensemble inputs are explicit `HeadRef(stage_id, head_id)` lists; heads must produce the same row set.
- **Calibration & conformal (`lib/`)** — Platt calibration with split-safe slices; degenerate single-class slices fall back to a constant calibrator. Split-conformal sets with `alpha` selector and `ceil((n+1)(1−α))/n` quantile rule. Output flows through `aux_payload` JSON merged into predictions.
- **Relational / FAISS retrieval (`lib/relational_runtime.py`, `lib/relational_faiss.py`)** — fit-time-only neighbor features. FAISS knobs: backend (`flat | ivf`), distance metric (`l2 | cosine`), input scaling (`none | zscore`), `k`, `self_exclusion`. KMeans variant: `n_clusters`, `init`, `n_init`, `max_iter`, scaling. Fitted state is immutable, fingerprinted (`relational_state_fingerprint`), and persisted as bundle sidecars. `HELIOS_ML_LAB_IMPORT_FAISS_FIRST=1` guards macOS ARM64 OpenMP conflicts.
- **Output kinds (`lib/representations.py`, `lib/models.py`)** — `binary_score | multiclass_distribution | regression_value | rank_score | anomaly_score | prediction_set`.
- **Decision boundaries (`lib/stages/decision.py`)** — `threshold | top_k | budget | rule (pipeline string expression)`. Reusable hard-gate rule stacks are formalized separately as `hard_gate_rule_sets` specs.
- **Hard-gate rule sets (`specs/hard_gate_rule_sets/`)** — versioned compound-predicate rule sets for deterministic gate formalization. V1 supports `all` / `any` / `not` predicates, scalar comparisons, membership checks, missingness checks, `between`, and `within_abs` bands, with explicit required columns, missing-data policy, output columns, rationale, collateral notes, evidence refs, and evaluation-only label/cohort metadata.
- **Evaluators (`lib/evaluate.py`, `lib/stages/evaluators.py`)** — AP, ROC-AUC, log_loss, top-k precision (auto-scaled `k = ceil(√n)`), F1, confusion. Pipeline-level evaluators read from stage outputs; reports embed dataset-prevalence notes so an enriched dataset isn't read as live prevalence.
- **Comparison (`lib/compare.py`, `scripts/compare_runs.py`)** — baseline = `named_benchmark` (registry lookup) or explicit `run_id`. Comparison emits run-level deltas plus per-metric annotations.
- **Targets (`lib/targets.py`)** — `r_realizable_custom` family parameterized by cutoff, persistence rule, price columns, liquidity thresholds. Materialized to export-scoped target matrices.
- **Label sources (`lib/label_sources.py`)** — external CSV/TXT label imports tracked by SHA-256, with column mapping and output semantics declared in spec.
- **Label views (`lib/labeling.py`)** — combine target matrices and imported label sources via `TargetMatrixLabelSourceRef` / `ImportedLabelSourceRef`. One-row-per-pool enforcement; parquet-shape validation against `LabelSpec` at write time; `manual_override_sources` fails closed until implemented.
- **Dataset bundles (`lib/datasets.py`)** — `LocalBackfillSourceBundleSpec` (membership oracle + raw windows/timeseries) for the historical backfill path; `ProdDbDense15sSourceBundleSpec` for read-only prod DB pulls. Prod-dense exports mandate closed `volume_windows_15s` for activity and `pool_timeseries` as as-of state, with `pt_*_snapshot` audit-column renaming.
- **Replay contracts** (`specs/replay_contracts/`) — no-training source-artifact replay controls; not deploy or promotion evidence.
- **Filtered universes** (`specs/filtered_universes/`) — immutable tradeable-universe siblings with explicit denominator and fingerprint disclosure.
- **Train eligibility** (`datasets/<dataset_id>/exports/<export_id>/train_eligibility/manifest.json`) — lightweight human approval that a previously sealed/scored export can be included in successor fit corpora. Scoring and evaluation do not require it; refitting with that export does.
- **Temporal split proof (`lib/splits.py`, `lib/split_proofs.py`)** — `seeded_hash_ratio` remains seeded holdout; `chronological_cut` temporal evidence requires frozen raw `pool_metadata.created_time`, fixed UTC boundaries, fail-closed timestamp handling, and target-free assignment audit.
- **Review queues (`lib/review_queues.py`)** — manual-review staging with reviewer/comment/timestamp tracking and evidence-link checks; consumed by the Fresh PumpSwap T+n readiness pipeline.

## Semantic Sidecar Packages

- Sidecar recipes live under `specs/sidecar_recipes/`; semantic contracts live
  under `specs/semantic_contracts/`; hard-gate rule-set contracts live under
  `specs/hard_gate_rule_sets/`; decision-stack routing contracts live under
  `specs/decision_stacks/`.
- Score-frame materialization modes are `heldout_safe_transform`,
  `fresh_transform`, `train_oof`, and `diagnostic_transform`. `refit_state` is
  state lifecycle provenance only and is not valid for a packaged score frame.
- Materialize sidecar state/frame artifacts through the official runner before
  packaging:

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

- Build a package request from canonical sidecar-frame manifests instead of
  hand-assembling JSON:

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

- The builder derives required recipe refs, state refs, frame refs, output
  schemas, and expected materialization modes from the frame manifests. The
  package gate then recomputes payload fingerprints, target-access audit
  fingerprints, fit/score export disjointness, semantic permission, stack
  route columns, terminal reason evidence, and denominator accounting.
- Feature specs may consume sidecar outputs only through a passed sidecar
  package. Feature-frame manifests record both the sidecar frame and sidecar
  package as upstream lineage.

## Current Validated Flow

- Dataset specs must now declare the supported source bundle explicitly; `freeze_dataset.py` consumes the historical local-backfill bundle, while `export_prod_dense_15s.py` consumes the read-only prod DB dense 15s bundle.
- For new prod DB dense pulls, closed 15s activity must come from `volume_windows_15s` via `windows_15s_grid_source`; `pool_timeseries` contributes as-of state only, and its 15s snapshot fields are renamed to `pt_*_snapshot` audit columns.
- `materialize_label_view.py` now fails fast when the declared label contract drifts from the parquet it would write, or when `manual_override_sources` is set before that path is implemented.
- The workspace now supports the bootstrap/materialization chain through splits and feature frames:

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

Prod DB dense 15s pulls use the same downstream materialization chain, but start with the prod exporter and source-contract validator:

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

- The validated runtime surface (pipeline execution, sweeps, and comparison) also includes:
  - `dev/ml_lab/scripts/run_pipeline.py` for reference pipelines
  - `dev/ml_lab/scripts/run_sweep.py` for bounded sweep execution
  - `dev/ml_lab/scripts/compare_runs.py` for benchmark-or-run comparisons
  - `dev/ml_lab/specs/filtered_universes/behavior_trajectory_t15_v1_entryliq_ge_5000_v1.yaml` for the first official immutable tradeable-universe sibling rooted on `behavior_trajectory_t15_v1`
  - `dev/ml_lab/specs/replay_contracts/frontier_buy_xgb_promoted_replay_v1.yaml` for the repo-declared runtime frontier buy source-artifact replay contract
  - explicit quality gates via `ruff`, `black --check`, `mypy`, and targeted `pytest`
- `context/operator_guide.md` is the canonical source for the exact reference-run, compare, and quality-gate commands.
- Cutoff coupling is enforced where the contract is explicit: feature frames record normalized cutoff minutes, and cutoff-sensitive task specs must match them.
- Start aligned-runtime audits in `runs/<run_id>/summary.md` and `runs/<run_id>/pipeline_report.md`; use emitted manifests when you need raw provenance fields such as `columns_with_missing`, `preprocessing_state_fingerprint`, `preprocessing_provenance`, and `partition_safety_by_split`.
- Dataset specs must declare the full Run 3a source bundle explicitly, not just the membership oracle.
- Label materialization now fails closed if the written parquet does not match the declared `LabelSpec` shape or if unsupported `manual_override_sources` are present.
- `materialize_target_matrix.py` is the canonical Go 1 seam for cutoff-sensitive target truth. It writes export-scoped target matrices from frozen membership, raw windows, raw pool timeseries, and raw pool metadata only. Later label-view wiring should consume these artifacts rather than re-encoding cutoff truth.
- `import_label_source.py` is the canonical Go 2 seam for external TXT / CSV labels. Ordinary label-view materialization consumes imported `label_source` artifacts and target matrices, not raw external files.
- `research_label_matrix_v1` is the first Go 2 research label view over `export_seed_v2`; it joins `r_realizable_60s_v1` target-matrix columns with imported blacklist and manual review labels while enforcing one row per `pool_address`.
