"""Helpers for building lightweight Phase 2 manifest fixtures."""

from __future__ import annotations

from pathlib import Path

from dev.ml_lab.lib.manifests import (
    DatasetExportManifest,
    DecisionArtifactManifest,
    DerivedRepresentationManifest,
    EnsembleArtifactManifest,
    FeatureFrameManifest,
    LabelSourceManifest,
    LabelViewManifest,
    ModelArtifactManifest,
    PredictionArtifactManifest,
    PredictionHeadManifest,
    PredictionInputRef,
    ProducerCodeManifest,
    ReviewQueueManifest,
    RunArtifactRef,
    RunManifest,
    SplitManifest,
    SweepSummaryManifest,
    TargetMatrixManifest,
    UpstreamArtifactRef,
)
from dev.ml_lab.lib.paths import (
    decision_artifact_path,
    feature_frame_path,
    prediction_artifact_path,
    repo_relative_path,
)


def sample_producer() -> ProducerCodeManifest:
    """Return a deterministic producer contract for tests."""

    return ProducerCodeManifest(
        entrypoint_path="dev/ml_lab/scripts/example.py",
        resolved_file_paths=(
            "dev/ml_lab/lib/example.py",
            "dev/ml_lab/scripts/example.py",
        ),
        producer_code_fingerprint="producer_fp_v1",
    )


def upstream_ref(
    artifact_kind: str,
    artifact_id: str,
    fingerprint: str,
) -> UpstreamArtifactRef:
    """Return one simple upstream artifact ref."""

    return UpstreamArtifactRef(
        artifact_kind=artifact_kind,
        artifact_id=artifact_id,
        artifact_fingerprint=fingerprint,
    )


def dataset_export_manifest() -> DatasetExportManifest:
    """Return a canonical dataset export manifest fixture."""

    return DatasetExportManifest(
        dataset_id="dataset_v1",
        export_id="export_v1",
        membership_oracle_path="dev/data/dataset_v1/pool_list.csv",
        row_counts={"pools": 2218},
        source_table_names=("pool_snapshots", "pool_windows"),
        extracted_at_utc="2026-04-06T18:00:00Z",
        artifact_fingerprint="export_fp_v1",
        producer=sample_producer(),
        producer_git_sha="gitsha_export",
    )


def representation_manifest() -> DerivedRepresentationManifest:
    """Return a canonical derived representation manifest fixture."""

    return DerivedRepresentationManifest(
        dataset_id="dataset_v1",
        export_id="export_v1",
        source_export_id="export_v1",
        representation_id="dense_grid_t15_v1",
        representation_kind="dense_grid",
        build_parameters={"cadence_seconds": 15, "fill_policy": "forward_fill"},
        upstream_artifacts=(
            upstream_ref("dataset_export", "export_v1", "export_fp_v1"),
        ),
        produced_at_utc="2026-04-06T18:05:00Z",
        artifact_fingerprint="representation_fp_v1",
        producer=sample_producer(),
        producer_git_sha="gitsha_representation",
    )


def label_view_manifest() -> LabelViewManifest:
    """Return a canonical label-view manifest fixture."""

    return LabelViewManifest(
        dataset_id="dataset_v1",
        export_id="export_v1",
        label_view_id="labels_v1",
        output_columns=("pool_address", "scam_flag", "realized_return"),
        primary_outcome_field="realized_return",
        weak_label_fields=("scam_flag",),
        upstream_artifacts=(
            upstream_ref("dataset_export", "export_v1", "export_fp_v1"),
        ),
        row_count=2218,
        produced_at_utc="2026-04-06T18:10:00Z",
        artifact_fingerprint="label_fp_v1",
        producer=sample_producer(),
        producer_git_sha="gitsha_labels",
    )


def target_matrix_manifest() -> TargetMatrixManifest:
    """Return a canonical target-matrix manifest fixture."""

    return TargetMatrixManifest(
        dataset_id="dataset_v1",
        export_id="export_v1",
        target_matrix_id="r_realizable_60s_v1",
        target_recipe_id="r_realizable_60s_v1",
        recipe_kind="r_realizable_custom",
        target_input_source_kind="frozen_export_raw_tables_v1",
        output_columns=(
            "r_realizable_60s_at_1min",
            "r_realizable_60s_at_2min",
        ),
        recipe_parameters={
            "persistence_seconds": 60,
            "max_drop_pct": 0.1,
        },
        required_source_tables=(
            "pool_membership",
            "windows_15s_grid_source",
            "pool_timeseries",
            "pool_metadata",
        ),
        upstream_artifacts=(
            upstream_ref("dataset_export", "export_v1", "export_fp_v1"),
        ),
        membership_pool_count=2218,
        row_count=2218,
        all_null_row_count=10,
        all_null_reason_counts={"missing_target_input_rows": 10},
        produced_at_utc="2026-04-30T18:10:00Z",
        artifact_fingerprint="target_matrix_fp_v1",
        producer=sample_producer(),
        producer_git_sha="gitsha_targets",
    )


def label_source_manifest() -> LabelSourceManifest:
    """Return a canonical imported label-source manifest fixture."""

    return LabelSourceManifest(
        dataset_id="dataset_v1",
        export_id="export_v1",
        label_source_id="blacklist_v1",
        source_kind="membership_txt",
        original_path="/tmp/blacklist.txt",
        content_hash="raw_content_hash_v1",
        data_fingerprint="normalized_data_fp_v1",
        join_key="pool_address",
        output_columns=("scam_blacklist_flag",),
        column_mapping={"scam_blacklist_flag": "<membership_present>"},
        dedupe_policy="fail",
        parser_version="membership_txt_pool_address_v1",
        upstream_artifacts=(
            upstream_ref("dataset_export", "export_v1", "export_fp_v1"),
        ),
        row_count=10,
        unmatched_row_count=2,
        produced_at_utc="2026-04-30T18:12:00Z",
        artifact_fingerprint="label_source_fp_v1",
        producer=sample_producer(),
        producer_git_sha="gitsha_label_source",
    )


def review_queue_manifest() -> ReviewQueueManifest:
    """Return a canonical review-queue manifest fixture."""

    return ReviewQueueManifest(
        dataset_id="dataset_v1",
        export_id="export_v1",
        review_queue_id="queue_v1",
        label_view_id="labels_v1",
        selection_predicates=("scam_flag == 1",),
        priority_fields=("realized_return",),
        upstream_artifacts=(upstream_ref("label_view", "labels_v1", "label_fp_v1"),),
        row_count=128,
        produced_at_utc="2026-04-06T18:15:00Z",
        artifact_fingerprint="queue_fp_v1",
        producer=sample_producer(),
        producer_git_sha="gitsha_queue",
    )


def split_manifest() -> SplitManifest:
    """Return a canonical split manifest fixture."""

    return SplitManifest(
        dataset_id="dataset_v1",
        export_id="export_v1",
        split_id="split_v1",
        label_view_id="labels_v1",
        group_key="pool_address",
        seed=42,
        partition_counts={"train": 1500, "val": 359, "test": 359},
        upstream_artifacts=(
            upstream_ref("dataset_export", "export_v1", "export_fp_v1"),
            upstream_ref("label_view", "labels_v1", "label_fp_v1"),
        ),
        produced_at_utc="2026-04-06T18:20:00Z",
        artifact_fingerprint="split_fp_v1",
        producer=sample_producer(),
        producer_git_sha="gitsha_split",
    )


def feature_frame_manifest() -> FeatureFrameManifest:
    """Return a canonical feature-frame manifest fixture."""

    return FeatureFrameManifest(
        dataset_id="dataset_v1",
        export_id="export_v1",
        feature_frame_id="features_v1",
        split_id="split_v1",
        source_representation_ids=("dense_grid_t15_v1",),
        feature_columns=("price_change_15s", "volume_5m"),
        preprocessing_contract={"normalize": True, "imputation": "median"},
        upstream_artifacts=(
            upstream_ref("split", "split_v1", "split_fp_v1"),
            upstream_ref(
                "derived_representation",
                "dense_grid_t15_v1",
                "representation_fp_v1",
            ),
        ),
        row_count=2218,
        produced_at_utc="2026-04-06T18:25:00Z",
        artifact_fingerprint="feature_fp_v1",
        producer=sample_producer(),
        producer_git_sha="gitsha_features",
    )


def model_artifact_manifest() -> ModelArtifactManifest:
    """Return a canonical model-artifact manifest fixture."""

    return ModelArtifactManifest(
        dataset_id="dataset_v1",
        export_id="export_v1",
        model_artifact_id="model_artifact_v1",
        source_run_id="run_v1",
        stage_id="buy_stage",
        model_id="lgbm_buy_v1",
        feature_frame_id="features_v1",
        split_id="split_v1",
        label_view_id="labels_v1",
        training_policy={"mode": "full_fit"},
        upstream_artifacts=(
            upstream_ref("feature_frame", "features_v1", "feature_fp_v1"),
        ),
        artifact_fingerprint="model_fp_v1",
        producer=sample_producer(),
        producer_git_sha="gitsha_model",
        produced_at_utc="2026-04-06T18:30:00Z",
    )


def prediction_artifact_manifest() -> PredictionArtifactManifest:
    """Return a canonical prediction-artifact manifest fixture."""

    return PredictionArtifactManifest(
        dataset_id="dataset_v1",
        export_id="export_v1",
        prediction_artifact_id="prediction_v1",
        source_run_id="run_v1",
        stage_id="buy_stage",
        source_model_artifact_id="model_artifact_v1",
        source_feature_frame_id="features_v1",
        heads=(
            PredictionHeadManifest(
                head_id="buy_binary_t15_v1",
                task_id="buy_binary_t15_v1",
                output_kind="binary_score",
            ),
        ),
        upstream_artifacts=(upstream_ref("model", "model_artifact_v1", "model_fp_v1"),),
        row_count=2218,
        produced_at_utc="2026-04-06T18:35:00Z",
        artifact_fingerprint="prediction_fp_v1",
        producer=sample_producer(),
        producer_git_sha="gitsha_prediction",
    )


def decision_artifact_manifest() -> DecisionArtifactManifest:
    """Return a canonical decision-artifact manifest fixture."""

    return DecisionArtifactManifest(
        dataset_id="dataset_v1",
        export_id="export_v1",
        decision_artifact_id="decision_v1",
        source_run_id="run_v1",
        stage_id="buy_gate",
        source_prediction_artifact_id="prediction_v1",
        source_head_id="buy_binary_t15_v1",
        decision_policy_type="threshold",
        selected_population_contract="primary_value >= 0.7",
        upstream_artifacts=(
            upstream_ref("prediction", "prediction_v1", "prediction_fp_v1"),
        ),
        row_count=512,
        produced_at_utc="2026-04-06T18:40:00Z",
        artifact_fingerprint="decision_fp_v1",
        producer=sample_producer(),
        producer_git_sha="gitsha_decision",
    )


def ensemble_artifact_manifest() -> EnsembleArtifactManifest:
    """Return a canonical ensemble-artifact manifest fixture."""

    return EnsembleArtifactManifest(
        dataset_id="dataset_v1",
        export_id="export_v1",
        ensemble_artifact_id="ensemble_v1",
        source_run_id="run_v1",
        stage_id="buy_ensemble",
        inputs=(
            PredictionInputRef(
                prediction_artifact_id="prediction_v1",
                stage_id="buy_stage",
                head_id="buy_binary_t15_v1",
                artifact_fingerprint="prediction_fp_v1",
            ),
        ),
        policy_type="weighted_score",
        output_prediction_artifact_id="prediction_v1",
        output_head=PredictionHeadManifest(
            head_id="buy_binary_t15_v1",
            task_id="buy_binary_t15_v1",
            output_kind="binary_score",
        ),
        upstream_artifacts=(
            upstream_ref("prediction", "prediction_v1", "prediction_fp_v1"),
        ),
        produced_at_utc="2026-04-06T18:45:00Z",
        artifact_fingerprint="ensemble_fp_v1",
        producer=sample_producer(),
        producer_git_sha="gitsha_ensemble",
    )


def run_manifest(*, repo_root: Path) -> RunManifest:
    """Return a canonical run manifest fixture."""

    return RunManifest(
        run_id="run_v1",
        dataset_id="dataset_v1",
        export_id="export_v1",
        pipeline_id="frontier_buy_binary_single_stage_v1",
        split_id="split_v1",
        default_label_view_id="labels_v1",
        benchmark_names=("frontier_buy_binary_single_stage_v1",),
        source_spec_paths=(
            "dev/ml_lab/specs/pipelines/reference/frontier_buy_binary_single_stage_v1.yaml",
        ),
        consumed_artifacts=(
            RunArtifactRef(
                artifact_kind="feature_frame",
                artifact_id="features_v1",
                artifact_fingerprint="feature_fp_v1",
                canonical_path=repo_relative_path(
                    feature_frame_path(
                        "dataset_v1",
                        "features_v1",
                        ml_lab_root=repo_root / "dev" / "ml_lab",
                    ),
                    repo_root=repo_root,
                ),
                materialization_status="reused",
            ),
        ),
        produced_artifacts=(
            RunArtifactRef(
                artifact_kind="prediction",
                artifact_id="prediction_v1",
                artifact_fingerprint="prediction_fp_v1",
                canonical_path=repo_relative_path(
                    prediction_artifact_path(
                        "prediction_v1", ml_lab_root=repo_root / "dev" / "ml_lab"
                    ),
                    repo_root=repo_root,
                ),
                materialization_status="built",
            ),
            RunArtifactRef(
                artifact_kind="decision",
                artifact_id="decision_v1",
                artifact_fingerprint="decision_fp_v1",
                canonical_path=repo_relative_path(
                    decision_artifact_path(
                        "decision_v1", ml_lab_root=repo_root / "dev" / "ml_lab"
                    ),
                    repo_root=repo_root,
                ),
                materialization_status="built",
            ),
        ),
        started_at_utc="2026-04-06T18:30:00Z",
        completed_at_utc="2026-04-06T18:50:00Z",
        artifact_fingerprint="run_fp_v1",
        producer=sample_producer(),
        producer_git_sha="gitsha_run",
    )


def sweep_summary_manifest() -> SweepSummaryManifest:
    """Return a canonical sweep-summary manifest fixture."""

    return SweepSummaryManifest(
        sweep_summary_id="sweep_summary_v1",
        run_id="run_v1",
        sweep_id="frontier_threshold_matrix_v1",
        source_run_ids=("run_v1",),
        benchmark_name="frontier_buy_binary_single_stage_v1",
        compared_run_ids=("run_v1",),
        produced_at_utc="2026-04-06T18:55:00Z",
        artifact_fingerprint="sweep_summary_fp_v1",
        producer=sample_producer(),
        producer_git_sha="gitsha_sweep",
    )
