"""Tests for Phase 4 artifact-native cache reuse."""

from __future__ import annotations

import shutil
from pathlib import Path

from dev.ml_lab.lib import training as training_lib
from dev.ml_lab.lib.artifacts import read_manifest
from dev.ml_lab.lib.cache import (
    artifact_id_from_fingerprint,
    cached_model_manifest_is_reusable,
    cached_prediction_manifest_is_reusable,
)
from dev.ml_lab.lib.features import build_feature_frame_from_spec_file
from dev.ml_lab.lib.pipeline_dag import load_validated_pipeline
from dev.ml_lab.lib.pipeline_executor import execute_pipeline_spec
from dev.ml_lab.lib.paths import (
    feature_frame_data_path,
    feature_frame_manifest_path,
    feature_frame_path,
    prediction_artifact_path,
)
from dev.ml_lab.lib.runtime_inputs import (
    load_feature_frame,
    load_label_frame,
    resolve_runtime_inputs,
)
from dev.ml_lab.lib.manifests import FeatureFrameManifest
from dev.ml_lab.lib.manifests import PredictionArtifactManifest
from dev.ml_lab.lib.specs.stages import PredictionStageSpec
from dev.ml_lab.lib.stages.prediction import (
    _label_lineage,
    _model_artifact_fingerprint,
    _prediction_artifact_fingerprint,
    build_prediction_stage_producer_manifest,
)
from dev.ml_lab.lib.tasks import prepare_stage_frame, resolve_stage_tasks
from tests.ml_lab.manifest_test_helpers import (
    feature_frame_manifest,
    model_artifact_manifest,
    prediction_artifact_manifest,
)
from tests.ml_lab.pipeline_test_helpers import (
    build_pipeline_fixture,
    materialize_behavior_trajectory_feature_frame,
    materialize_pipeline_inputs,
)
from tests.ml_lab.bootstrap_test_helpers import (
    TRAJECTORY_FEATURE_COLUMNS,
    TRAJECTORY_FEATURE_FRAME_ID,
    TRADER_COHORT_FEATURE_COLUMNS,
    TRADER_COHORT_FEATURE_FRAME_ID,
    write_trajectory_feature_spec,
    write_trader_cohort_feature_spec,
)
from tests.ml_lab.kmeans_test_helpers import (
    expand_trader_cohort_train_population,
    install_kmeans_support_specs,
    write_pipeline_text,
)


def _write_threshold_pipeline(
    path: Path,
    *,
    dataset_id: str,
    export_id: str,
    split_id: str,
    label_view_id: str,
    feature_frame_id: str,
    threshold: float,
) -> None:
    """Write a single-stage-plus-decision pipeline for threshold-only cache tests."""

    path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Buy Binary Threshold Pipeline",
                "pipeline_id: buy_binary_threshold_pipeline_v1",
                f"dataset_id: {dataset_id}",
                f"export_id: {export_id}",
                f"default_label_view_id: {label_view_id}",
                f"split_id: {split_id}",
                "nodes:",
                "  - id: buy_stage",
                "    kind: prediction_stage",
                f"    feature_frame_id: {feature_frame_id}",
                "    model_id: lgbm_buy_v1",
                "    output_heads:",
                "      - head_id: buy_binary",
                "        task_id: buy_binary",
                "        output_kind: binary_score",
                "    training_policy:",
                "      mode: oof_kfold",
                "      n_splits: 2",
                "      group_key: pool_address",
                "      final_refit: true",
                "  - id: buy_gate",
                "    kind: decision_stage",
                "    depends_on:",
                "      - buy_stage",
                "    policy:",
                "      type: threshold",
                "      input_head:",
                "        stage_id: buy_stage",
                "        head_id: buy_binary",
                "      field: primary_value",
                f"      ge: {threshold}",
                "  - id: pipeline_eval",
                "    kind: pipeline_evaluator",
                "    depends_on:",
                "      - buy_gate",
                "    report_policy:",
                "      include_stage_metrics: true",
                "      include_economic_metrics: true",
                "      include_filtered_denominator_disclosure: true",
                "",
            ]
        ),
        encoding="utf-8",
    )


def _write_faiss_pipeline(
    path: Path,
    *,
    fixture,
    k: int,
) -> None:
    """Write one single-stage FAISS pipeline for cache invalidation tests."""

    lines = [
        "schema_version: v1",
        "title: Scam Binary FAISS Single Stage",
        "pipeline_id: scam_binary_faiss_single_stage_v1",
        f"dataset_id: {fixture.dataset_id}",
        f"export_id: {fixture.export_id}",
        f"default_label_view_id: {fixture.label_view_id}",
        f"split_id: {fixture.split_id}",
        "nodes:",
        "  - id: scam_stage",
        "    kind: prediction_stage",
        f"    feature_frame_id: {TRAJECTORY_FEATURE_FRAME_ID}",
        "    model_id: lgbm_scam_v1",
        "    relational_runtime_features:",
        "      - transform_id: trader_faiss_v1",
        "        method: faiss_neighbor_features",
        "        input_columns:",
    ]
    lines.extend(
        f"          - {column_name}" for column_name in TRAJECTORY_FEATURE_COLUMNS
    )
    lines.extend(
        [
            "        params:",
            "          backend: flat",
            "          distance_metric: l2",
            "          input_scaling: zscore_train_only",
            f"          k: {k}",
            "          self_exclusion: true",
            "        output_columns:",
            "          - name: mean_neighbor_distance",
            "            kind: mean_neighbor_distance",
            "          - name: local_density",
            "            kind: local_density",
            "        sidecar:",
            "          kind: retrieval_rows",
            "          label_field: scam_flag",
            "          sink: run_local",
            "    output_heads:",
            "      - head_id: scam_binary",
            "        task_id: scam_binary",
            "        output_kind: binary_score",
            "    training_policy:",
            "      mode: full_fit",
            "  - id: faiss_eval",
            "    kind: stage_evaluator",
            "    depends_on:",
            "      - scam_stage",
            "    target_stage_id: scam_stage",
            "    metrics:",
            "      - average_precision",
            "      - roc_auc",
            "  - id: pipeline_eval",
            "    kind: pipeline_evaluator",
            "    depends_on:",
            "      - scam_stage",
            "    report_policy:",
            "      include_stage_metrics: true",
            "      include_economic_metrics: true",
            "      include_filtered_denominator_disclosure: true",
        ]
    )
    write_pipeline_text(path, lines=lines)


def _set_deferred_feature_preprocessing(fixture) -> None:
    """Switch the synthetic feature spec back to deferred median preprocessing."""

    feature_spec_path = fixture.bootstrap.feature_spec_path
    feature_spec_path.write_text(
        feature_spec_path.read_text(encoding="utf-8").replace(
            "  imputation: none",
            "  imputation: median",
            1,
        ),
        encoding="utf-8",
    )


def _prospective_stage_artifact_ids(
    fixture,
    *,
    loaded_pipeline,
    runtime_inputs,
    repo_root: Path,
) -> tuple[str, str]:
    """Return the model/prediction artifact IDs the current contracts would produce."""

    stage = next(
        node
        for node in loaded_pipeline.pipeline.nodes
        if isinstance(node, PredictionStageSpec)
    )
    model_spec = loaded_pipeline.loaded_specs.models[stage.model_id]
    feature_manifest = runtime_inputs.feature_frames[stage.feature_frame_id].manifest
    tasks_by_head = resolve_stage_tasks(
        stage.output_heads,
        loaded_specs=loaded_pipeline.loaded_specs,
    )
    feature_frame = load_feature_frame(
        dataset_id=fixture.dataset_id,
        feature_frame_id=stage.feature_frame_id,
        ml_lab_root=fixture.ml_lab_root,
    )
    label_frames_by_id = {
        label_view_id: load_label_frame(
            dataset_id=fixture.dataset_id,
            label_view_id=label_view_id,
            ml_lab_root=fixture.ml_lab_root,
        )
        for label_view_id in runtime_inputs.label_manifests
    }
    stage_frame = prepare_stage_frame(
        feature_frame,
        tasks_by_head=tasks_by_head,
        label_frames_by_id=label_frames_by_id,
        pipeline_default_label_view_id=loaded_pipeline.pipeline.default_label_view_id,
        allowed_pool_addresses=None,
    )
    _, label_fingerprints, _ = _label_lineage(
        tasks_by_head,
        pipeline=loaded_pipeline.pipeline,
        label_manifests_by_id=runtime_inputs.label_manifests,
    )
    preprocessing_contract = dict(feature_manifest.preprocessing_contract)
    producer, _ = build_prediction_stage_producer_manifest(repo_root=repo_root)
    preprocessing_state_fingerprint = None
    relational_state_fingerprint = None
    if stage.training_policy.mode == "full_fit":
        preview_artifacts = training_lib.execute_training_policy(
            model_spec=model_spec,
            tasks_by_head=tasks_by_head,
            stage_frame=stage_frame,
            feature_columns=list(feature_manifest.feature_columns),
            output_heads=stage.output_heads,
            training_policy=stage.training_policy,
            preprocessing_contract=preprocessing_contract,
            producer_code_fingerprint=producer.producer_code_fingerprint,
            relational_runtime_features=stage.relational_runtime_features,
            preprocessing_only=True,
        )
        preprocessing_state_fingerprint = (
            preview_artifacts.preprocessing_state_fingerprint
        )
        relational_state_fingerprint = preview_artifacts.relational_state_fingerprint
    model_fingerprint = _model_artifact_fingerprint(
        stage=stage,
        model_spec=model_spec,
        tasks_by_head=tasks_by_head,
        feature_manifest=feature_manifest,
        preprocessing_contract=preprocessing_contract,
        label_fingerprints=label_fingerprints,
        decision_fingerprints={},
        stage_row_count=int(len(stage_frame)),
        preprocessing_state_fingerprint=preprocessing_state_fingerprint,
        relational_state_fingerprint=relational_state_fingerprint,
        producer_code_fingerprint=producer.producer_code_fingerprint,
    )
    prediction_fingerprint = _prediction_artifact_fingerprint(
        stage=stage,
        tasks_by_head=tasks_by_head,
        preprocessing_contract=preprocessing_contract,
        model_fingerprint=model_fingerprint,
        decision_fingerprints={},
        stage_row_count=int(len(stage_frame)),
        preprocessing_state_fingerprint=preprocessing_state_fingerprint,
        relational_state_fingerprint=relational_state_fingerprint,
        producer_code_fingerprint=producer.producer_code_fingerprint,
    )
    return (
        artifact_id_from_fingerprint(
            "model",
            stage_id=stage.id,
            fingerprint=model_fingerprint,
        ),
        artifact_id_from_fingerprint(
            "prediction",
            stage_id=stage.id,
            fingerprint=prediction_fingerprint,
        ),
    )


def test_identical_single_stage_rerun_reuses_model_and_prediction_artifacts(
    tmp_path: Path,
) -> None:
    """Running the same single-stage pipeline twice should reuse the canonical shared artifacts."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)

    first_result = execute_pipeline_spec(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )
    second_result = execute_pipeline_spec(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    first_model_id = next(
        ref.artifact_id
        for ref in first_result.run_manifest.produced_artifacts
        if ref.artifact_kind == "model"
    )
    first_prediction_id = next(
        ref.artifact_id
        for ref in first_result.run_manifest.produced_artifacts
        if ref.artifact_kind == "prediction"
    )
    reused_artifacts = {
        ref.artifact_kind: ref
        for ref in second_result.run_manifest.consumed_artifacts
        if ref.artifact_kind in {"model", "prediction"}
    }

    assert reused_artifacts["model"].artifact_id == first_model_id
    assert reused_artifacts["model"].materialization_status == "reused"
    assert reused_artifacts["prediction"].artifact_id == first_prediction_id
    assert reused_artifacts["prediction"].materialization_status == "reused"


def test_temp_pipeline_with_colliding_pipeline_id_uses_passed_spec_for_artifact_identity(
    tmp_path: Path,
) -> None:
    """A passed temp pipeline file should win over a canonical spec with the same ID."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)

    canonical_result = execute_pipeline_spec(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )
    canonical_model_id = next(
        ref.artifact_id
        for ref in canonical_result.run_manifest.produced_artifacts
        if ref.artifact_kind == "model"
    )
    canonical_prediction_id = next(
        ref.artifact_id
        for ref in canonical_result.run_manifest.produced_artifacts
        if ref.artifact_kind == "prediction"
    )

    temp_pipeline_path = tmp_path / "workbench" / "single_stage_buy_binary_temp.yaml"
    temp_pipeline_path.parent.mkdir(parents=True, exist_ok=True)
    temp_pipeline_path.write_text(
        fixture.single_stage_pipeline_path.read_text(encoding="utf-8").replace(
            "    kind: prediction_stage\n",
            "    kind: prediction_stage\n"
            "    description: fresh_training_validation_marker\n",
            1,
        ),
        encoding="utf-8",
    )

    loaded_pipeline = load_validated_pipeline(
        temp_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
    )
    runtime_inputs = resolve_runtime_inputs(
        loaded_pipeline.pipeline,
        loaded_specs=loaded_pipeline.loaded_specs,
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )
    temp_model_id, temp_prediction_id = _prospective_stage_artifact_ids(
        fixture,
        loaded_pipeline=loaded_pipeline,
        runtime_inputs=runtime_inputs,
        repo_root=tmp_path,
    )
    temp_stage = next(
        node
        for node in loaded_pipeline.pipeline.nodes
        if isinstance(node, PredictionStageSpec)
    )

    temp_result = execute_pipeline_spec(
        temp_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )
    produced_artifacts = {
        ref.artifact_kind: ref for ref in temp_result.run_manifest.produced_artifacts
    }

    assert loaded_pipeline.pipeline.pipeline_id == "single_stage_buy_binary_v1"
    assert temp_stage.description == "fresh_training_validation_marker"
    assert temp_result.run_manifest.source_spec_paths == (
        "workbench/single_stage_buy_binary_temp.yaml",
    )
    assert temp_model_id != canonical_model_id
    assert temp_prediction_id != canonical_prediction_id
    assert produced_artifacts["model"].artifact_id == temp_model_id
    assert produced_artifacts["model"].materialization_status == "built"
    assert produced_artifacts["prediction"].artifact_id == temp_prediction_id
    assert produced_artifacts["prediction"].materialization_status == "built"


def test_threshold_only_change_reuses_upstream_predictions_and_rebuilds_decision(
    tmp_path: Path,
) -> None:
    """Changing only a downstream threshold should reuse upstream prediction artifacts."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)
    pipeline_path = (
        fixture.ml_lab_root
        / "specs"
        / "pipelines"
        / "reference"
        / "buy_binary_threshold_pipeline_v1.yaml"
    )

    _write_threshold_pipeline(
        pipeline_path,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        split_id=fixture.split_id,
        label_view_id=fixture.label_view_id,
        feature_frame_id=fixture.feature_frame_id,
        threshold=0.5,
    )
    first_result = execute_pipeline_spec(
        pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    _write_threshold_pipeline(
        pipeline_path,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        split_id=fixture.split_id,
        label_view_id=fixture.label_view_id,
        feature_frame_id=fixture.feature_frame_id,
        threshold=0.7,
    )
    second_result = execute_pipeline_spec(
        pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    first_prediction_id = next(
        ref.artifact_id
        for ref in first_result.run_manifest.produced_artifacts
        if ref.artifact_kind == "prediction"
    )
    first_decision_id = next(
        ref.artifact_id
        for ref in first_result.run_manifest.produced_artifacts
        if ref.artifact_kind == "decision"
    )
    second_consumed_prediction = next(
        ref
        for ref in second_result.run_manifest.consumed_artifacts
        if ref.artifact_kind == "prediction"
    )
    second_decision_id = next(
        ref.artifact_id
        for ref in second_result.run_manifest.produced_artifacts
        if ref.artifact_kind == "decision"
    )

    assert second_consumed_prediction.artifact_id == first_prediction_id
    assert second_consumed_prediction.materialization_status == "reused"
    assert second_decision_id != first_decision_id


def test_feature_spec_change_rebuilds_stale_feature_frame(
    tmp_path: Path,
) -> None:
    """Changing the feature spec should rebuild the canonical feature frame instead of reusing it."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)

    feature_spec_path = fixture.bootstrap.feature_spec_path
    feature_spec_path.write_text(
        feature_spec_path.read_text(encoding="utf-8").replace(
            "  - name: volume_15s",
            "  - name: volume_60s",
            1,
        ),
        encoding="utf-8",
    )

    result = execute_pipeline_spec(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    feature_ref = next(
        ref
        for ref in result.run_manifest.produced_artifacts
        if ref.artifact_kind == "feature_frame"
    )
    feature_manifest = read_manifest(
        tmp_path / feature_ref.canonical_path / "manifest.json"
    )

    assert feature_ref.materialization_status == "built"
    assert isinstance(feature_manifest, FeatureFrameManifest)
    assert feature_manifest.feature_columns == (
        "pool_age_seconds",
        "liquidity_usd",
        "volume_60s",
    )


def test_deferred_preprocessing_only_change_reuses_feature_frame_payload(
    tmp_path: Path,
) -> None:
    """Deferred-only preprocessing changes should not force a feature-frame rebuild."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)
    _set_deferred_feature_preprocessing(fixture)

    loaded_pipeline = load_validated_pipeline(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
    )
    runtime_inputs = resolve_runtime_inputs(
        loaded_pipeline.pipeline,
        loaded_specs=loaded_pipeline.loaded_specs,
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    resolved_feature_frame = runtime_inputs.feature_frames[fixture.feature_frame_id]
    assert resolved_feature_frame.materialization_status == "reused"


def test_missing_feature_root_rebuilds_feature_frame_payload(tmp_path: Path) -> None:
    """Missing feature-frame roots should rebuild instead of crashing."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)

    shutil.rmtree(
        feature_frame_path(
            fixture.dataset_id,
            fixture.feature_frame_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    )

    loaded_pipeline = load_validated_pipeline(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
    )
    runtime_inputs = resolve_runtime_inputs(
        loaded_pipeline.pipeline,
        loaded_specs=loaded_pipeline.loaded_specs,
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    resolved_feature_frame = runtime_inputs.feature_frames[fixture.feature_frame_id]
    rebuilt_feature_frame = load_feature_frame(
        dataset_id=fixture.dataset_id,
        feature_frame_id=fixture.feature_frame_id,
        ml_lab_root=fixture.ml_lab_root,
    )

    assert resolved_feature_frame.materialization_status == "built"
    assert isinstance(resolved_feature_frame.manifest, FeatureFrameManifest)
    assert int(len(rebuilt_feature_frame)) == resolved_feature_frame.manifest.row_count


def test_missing_feature_payload_rebuilds_feature_frame_payload(tmp_path: Path) -> None:
    """Missing feature payloads should rebuild even when the manifest still exists."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)

    feature_payload_path = feature_frame_data_path(
        fixture.dataset_id,
        fixture.feature_frame_id,
        ml_lab_root=fixture.ml_lab_root,
    )
    feature_payload_path.unlink()

    loaded_pipeline = load_validated_pipeline(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
    )
    runtime_inputs = resolve_runtime_inputs(
        loaded_pipeline.pipeline,
        loaded_specs=loaded_pipeline.loaded_specs,
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    resolved_feature_frame = runtime_inputs.feature_frames[fixture.feature_frame_id]
    rebuilt_feature_frame = load_feature_frame(
        dataset_id=fixture.dataset_id,
        feature_frame_id=fixture.feature_frame_id,
        ml_lab_root=fixture.ml_lab_root,
    )

    assert resolved_feature_frame.materialization_status == "built"
    assert isinstance(resolved_feature_frame.manifest, FeatureFrameManifest)
    assert feature_payload_path.exists()
    assert int(len(rebuilt_feature_frame)) == resolved_feature_frame.manifest.row_count


def test_runtime_input_preflight_reuses_materialized_trader_cohort_snapshot(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Normal feature preflight should resolve the new cutoff family without rebuilding from representations."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)

    trader_cohort_spec_path = write_trader_cohort_feature_spec(
        ml_lab_root=fixture.ml_lab_root,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        representation_id=fixture.bootstrap.representation_id,
    )
    build_feature_frame_from_spec_file(
        trader_cohort_spec_path,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        split_id=fixture.split_id,
        ml_lab_root=fixture.ml_lab_root,
    )

    fixture.single_stage_pipeline_path.write_text(
        fixture.single_stage_pipeline_path.read_text(encoding="utf-8").replace(
            f"feature_frame_id: {fixture.feature_frame_id}",
            f"feature_frame_id: {TRADER_COHORT_FEATURE_FRAME_ID}",
            1,
        ),
        encoding="utf-8",
    )

    def _fail_feature_rebuild(*args, **kwargs):
        raise AssertionError(
            "runtime preflight should reuse the immutable feature frame instead of rebuilding it"
        )

    monkeypatch.setattr(
        "dev.ml_lab.lib.runtime_inputs.build_feature_frame", _fail_feature_rebuild
    )

    loaded_pipeline = load_validated_pipeline(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
    )
    runtime_inputs = resolve_runtime_inputs(
        loaded_pipeline.pipeline,
        loaded_specs=loaded_pipeline.loaded_specs,
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    resolved_feature_frame = runtime_inputs.feature_frames[
        TRADER_COHORT_FEATURE_FRAME_ID
    ]
    assert resolved_feature_frame.materialization_status == "reused"
    assert (
        resolved_feature_frame.manifest.feature_columns == TRADER_COHORT_FEATURE_COLUMNS
    )


def test_runtime_input_preflight_reuses_materialized_behavior_trajectory(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Normal feature preflight should resolve the trajectory family without rebuilding it."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)

    trajectory_spec_path = write_trajectory_feature_spec(
        ml_lab_root=fixture.ml_lab_root,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        representation_id=fixture.bootstrap.representation_id,
    )
    build_feature_frame_from_spec_file(
        trajectory_spec_path,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        split_id=fixture.split_id,
        ml_lab_root=fixture.ml_lab_root,
    )

    fixture.single_stage_pipeline_path.write_text(
        fixture.single_stage_pipeline_path.read_text(encoding="utf-8").replace(
            f"feature_frame_id: {fixture.feature_frame_id}",
            f"feature_frame_id: {TRAJECTORY_FEATURE_FRAME_ID}",
            1,
        ),
        encoding="utf-8",
    )

    def _fail_feature_rebuild(*args, **kwargs):
        raise AssertionError(
            "runtime preflight should reuse the immutable trajectory frame instead of rebuilding it"
        )

    monkeypatch.setattr(
        "dev.ml_lab.lib.runtime_inputs.build_feature_frame", _fail_feature_rebuild
    )

    loaded_pipeline = load_validated_pipeline(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
    )
    runtime_inputs = resolve_runtime_inputs(
        loaded_pipeline.pipeline,
        loaded_specs=loaded_pipeline.loaded_specs,
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    resolved_feature_frame = runtime_inputs.feature_frames[TRAJECTORY_FEATURE_FRAME_ID]
    assert resolved_feature_frame.materialization_status == "reused"
    assert resolved_feature_frame.manifest.feature_columns == TRAJECTORY_FEATURE_COLUMNS


def test_faiss_param_change_invalidates_model_and_prediction_not_feature_frame(
    tmp_path: Path,
) -> None:
    """Changing FAISS params should rebuild stage-local artifacts without touching the trajectory frame."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)
    install_kmeans_support_specs(fixture)
    materialize_behavior_trajectory_feature_frame(fixture)
    expand_trader_cohort_train_population(
        fixture,
        feature_frame_id=TRAJECTORY_FEATURE_FRAME_ID,
    )

    pipeline_path = (
        fixture.ml_lab_root / "specs" / "pipelines" / "reference" / "faiss_cache.yaml"
    )
    _write_faiss_pipeline(pipeline_path, fixture=fixture, k=2)

    first_result = execute_pipeline_spec(
        pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )
    first_model_id = next(
        ref.artifact_id
        for ref in first_result.run_manifest.produced_artifacts
        if ref.artifact_kind == "model"
    )
    first_prediction_id = next(
        ref.artifact_id
        for ref in first_result.run_manifest.produced_artifacts
        if ref.artifact_kind == "prediction"
    )
    baseline_feature_manifest = read_manifest(
        feature_frame_manifest_path(
            fixture.dataset_id,
            TRAJECTORY_FEATURE_FRAME_ID,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert isinstance(baseline_feature_manifest, FeatureFrameManifest)
    baseline_feature_fingerprint = baseline_feature_manifest.artifact_fingerprint

    _write_faiss_pipeline(pipeline_path, fixture=fixture, k=1)
    second_result = execute_pipeline_spec(
        pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )
    second_model_id = next(
        ref.artifact_id
        for ref in second_result.run_manifest.produced_artifacts
        if ref.artifact_kind == "model"
    )
    second_prediction_id = next(
        ref.artifact_id
        for ref in second_result.run_manifest.produced_artifacts
        if ref.artifact_kind == "prediction"
    )
    second_feature_manifest = read_manifest(
        feature_frame_manifest_path(
            fixture.dataset_id,
            TRAJECTORY_FEATURE_FRAME_ID,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert isinstance(second_feature_manifest, FeatureFrameManifest)

    assert first_model_id != second_model_id
    assert first_prediction_id != second_prediction_id
    assert second_feature_manifest.artifact_fingerprint == baseline_feature_fingerprint


def test_deferred_preprocessing_only_change_invalidates_model_and_prediction_lineage(
    tmp_path: Path,
) -> None:
    """Deferred-only preprocessing changes should move downstream artifact identity."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)

    first_result = execute_pipeline_spec(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )
    first_model_id = next(
        ref.artifact_id
        for ref in first_result.run_manifest.produced_artifacts
        if ref.artifact_kind == "model"
    )
    first_prediction_id = next(
        ref.artifact_id
        for ref in first_result.run_manifest.produced_artifacts
        if ref.artifact_kind == "prediction"
    )

    _set_deferred_feature_preprocessing(fixture)
    loaded_pipeline = load_validated_pipeline(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
    )
    runtime_inputs = resolve_runtime_inputs(
        loaded_pipeline.pipeline,
        loaded_specs=loaded_pipeline.loaded_specs,
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    resolved_feature_frame = runtime_inputs.feature_frames[fixture.feature_frame_id]
    assert resolved_feature_frame.materialization_status == "reused"

    second_model_id, second_prediction_id = _prospective_stage_artifact_ids(
        fixture,
        loaded_pipeline=loaded_pipeline,
        runtime_inputs=runtime_inputs,
        repo_root=tmp_path,
    )
    second_result = execute_pipeline_spec(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )
    second_prediction_ref = next(
        ref
        for ref in second_result.run_manifest.produced_artifacts
        if ref.artifact_kind == "prediction"
    )
    second_prediction_manifest = read_manifest(
        tmp_path / second_prediction_ref.canonical_path / "manifest.json"
    )

    assert second_model_id != first_model_id
    assert second_prediction_id != first_prediction_id
    assert second_prediction_ref.artifact_id == second_prediction_id
    assert isinstance(second_prediction_manifest, PredictionArtifactManifest)
    assert second_prediction_manifest.preprocessing_provenance_kind == "single_state_v1"


def test_cached_full_fit_model_reuse_rebuilds_predictions_from_persisted_state(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Rebuilt predictions should reuse the cached full-fit model and apply persisted preprocessing state."""

    fixture = build_pipeline_fixture(tmp_path)
    _set_deferred_feature_preprocessing(fixture)
    materialize_pipeline_inputs(fixture)

    first_result = execute_pipeline_spec(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    model_ref = next(
        ref
        for ref in first_result.run_manifest.produced_artifacts
        if ref.artifact_kind == "model"
    )
    prediction_ref = next(
        ref
        for ref in first_result.run_manifest.produced_artifacts
        if ref.artifact_kind == "prediction"
    )
    shutil.rmtree(
        prediction_artifact_path(
            prediction_ref.artifact_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    )

    fit_calls = 0
    apply_calls = 0
    original_fit_and_apply = training_lib.fit_and_apply_preprocessing_state
    original_apply_fitted = training_lib.apply_fitted_preprocessing_state

    def counted_fit_and_apply(*args, **kwargs):
        nonlocal fit_calls
        fit_calls += 1
        return original_fit_and_apply(*args, **kwargs)

    def counted_apply_fitted(*args, **kwargs):
        nonlocal apply_calls
        apply_calls += 1
        return original_apply_fitted(*args, **kwargs)

    monkeypatch.setattr(
        training_lib,
        "fit_and_apply_preprocessing_state",
        counted_fit_and_apply,
    )
    monkeypatch.setattr(
        training_lib,
        "apply_fitted_preprocessing_state",
        counted_apply_fitted,
    )

    second_result = execute_pipeline_spec(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    consumed_by_kind = {
        ref.artifact_kind: ref for ref in second_result.run_manifest.consumed_artifacts
    }
    produced_by_kind = {
        ref.artifact_kind: ref for ref in second_result.run_manifest.produced_artifacts
    }

    assert consumed_by_kind["model"].artifact_id == model_ref.artifact_id
    assert consumed_by_kind["model"].materialization_status == "reused"
    assert produced_by_kind["prediction"].artifact_id == prediction_ref.artifact_id
    assert produced_by_kind["prediction"].materialization_status == "built"
    assert fit_calls == 1
    assert apply_calls == 1


def test_populated_oof_prediction_artifact_reuses_honestly(
    tmp_path: Path,
) -> None:
    """A populated unified OOF prediction artifact should be reusable on an identical rerun."""

    fixture = build_pipeline_fixture(tmp_path)
    _set_deferred_feature_preprocessing(fixture)
    materialize_pipeline_inputs(fixture)

    single_stage_pipeline = fixture.single_stage_pipeline_path
    single_stage_pipeline.write_text(
        single_stage_pipeline.read_text(encoding="utf-8").replace(
            "    training_policy:\n      mode: full_fit",
            "    training_policy:\n      mode: oof_kfold\n      n_splits: 2\n      group_key: pool_address\n      final_refit: true",
        ),
        encoding="utf-8",
    )

    first_result = execute_pipeline_spec(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )
    second_result = execute_pipeline_spec(
        fixture.single_stage_pipeline_path,
        spec_root=fixture.ml_lab_root / "specs",
        ml_lab_root=fixture.ml_lab_root,
        repo_root=tmp_path,
    )

    first_prediction_ref = next(
        ref
        for ref in first_result.run_manifest.produced_artifacts
        if ref.artifact_kind == "prediction"
    )
    second_consumed_prediction = next(
        ref
        for ref in second_result.run_manifest.consumed_artifacts
        if ref.artifact_kind == "prediction"
    )
    prediction_manifest = read_manifest(
        tmp_path / first_prediction_ref.canonical_path / "manifest.json"
    )

    assert isinstance(prediction_manifest, PredictionArtifactManifest)
    assert prediction_manifest.preprocessing_provenance_kind == "oof_unified_v1"
    assert prediction_manifest.oof_fold_preprocessing_states
    assert prediction_manifest.heldout_safe_preprocessing_state is not None
    assert second_consumed_prediction.artifact_id == first_prediction_ref.artifact_id
    assert second_consumed_prediction.materialization_status == "reused"


def test_cached_model_reuse_is_rejected_without_preprocessing_state_for_deferred_contract() -> (
    None
):
    """Deferred-train-fit contracts should reject historical model artifacts without state."""

    feature_manifest = feature_frame_manifest().model_copy(
        update={
            "preprocessing_contract": {
                "normalize": False,
                "imputation": "median",
                "fit_on_train_only": True,
                "applied_steps": [],
                "deferred_steps": ["median_imputation"],
                "requires_train_only_fit": True,
                "applied_at_materialization": False,
            }
        }
    )
    assert not cached_model_manifest_is_reusable(
        model_artifact_manifest(),
        feature_manifest=feature_manifest,
    )


def test_cached_prediction_reuse_is_rejected_without_provenance_for_deferred_contract() -> (
    None
):
    """Prediction reuse should fail closed when deferred preprocessing provenance is incomplete."""

    feature_manifest = feature_frame_manifest().model_copy(
        update={
            "preprocessing_contract": {
                "normalize": False,
                "imputation": "median",
                "fit_on_train_only": True,
                "applied_steps": [],
                "deferred_steps": ["median_imputation"],
                "requires_train_only_fit": True,
                "applied_at_materialization": False,
            }
        }
    )
    assert not cached_prediction_manifest_is_reusable(
        prediction_artifact_manifest(),
        feature_manifest=feature_manifest,
    )


def test_cached_oof_prediction_reuse_is_rejected_without_unified_provenance_fields() -> (
    None
):
    """Deferred OOF prediction reuse should require explicit fold and held-out provenance."""

    feature_manifest = feature_frame_manifest().model_copy(
        update={
            "preprocessing_contract": {
                "normalize": False,
                "imputation": "median",
                "fit_on_train_only": True,
                "applied_steps": [],
                "deferred_steps": ["median_imputation"],
                "requires_train_only_fit": True,
                "applied_at_materialization": False,
            }
        }
    )
    oof_prediction_manifest = prediction_artifact_manifest().model_copy(
        update={
            "preprocessing_state_fingerprint": "preprocess_fp_v1",
            "preprocessing_provenance_kind": "deferred_contract_only_v1",
            "partition_safety_by_split": {
                "train": "oof_safe",
                "validation": "heldout_safe",
                "test": "heldout_safe",
            },
            "split_prediction_roles": {
                "train": "train_oof",
                "validation": "validation_heldout",
                "test": "test_heldout",
            },
        }
    )

    assert not cached_prediction_manifest_is_reusable(
        oof_prediction_manifest,
        feature_manifest=feature_manifest,
    )


def test_cached_full_fit_prediction_reuse_is_rejected_with_scaffold_only_provenance() -> (
    None
):
    """Deferred full-fit reuse should reject scaffold-only prediction provenance."""

    feature_manifest = feature_frame_manifest().model_copy(
        update={
            "preprocessing_contract": {
                "normalize": False,
                "imputation": "median",
                "fit_on_train_only": True,
                "applied_steps": [],
                "deferred_steps": ["median_imputation"],
                "requires_train_only_fit": True,
                "applied_at_materialization": False,
            }
        }
    )
    full_fit_prediction_manifest = prediction_artifact_manifest().model_copy(
        update={
            "preprocessing_state_fingerprint": "preprocess_fp_v1",
            "preprocessing_provenance_kind": "deferred_contract_only_v1",
            "preprocessing_provenance": {
                "status": "deferred_train_fit_unimplemented",
            },
            "partition_safety_by_split": {
                "validation": "heldout_safe",
                "test": "heldout_safe",
            },
            "split_prediction_roles": {
                "validation": "validation_heldout",
                "test": "test_heldout",
            },
        }
    )

    assert not cached_prediction_manifest_is_reusable(
        full_fit_prediction_manifest,
        feature_manifest=feature_manifest,
    )


def test_raw_noop_prediction_reuse_remains_compatible_without_run_a_fields() -> None:
    """Raw/no-op contracts should keep historical prediction reuse compatible."""

    feature_manifest = feature_frame_manifest().model_copy(
        update={
            "preprocessing_contract": {
                "normalize": False,
                "imputation": "none",
                "fit_on_train_only": True,
                "applied_steps": [],
                "deferred_steps": [],
                "requires_train_only_fit": False,
                "applied_at_materialization": False,
            }
        }
    )
    assert cached_prediction_manifest_is_reusable(
        prediction_artifact_manifest(),
        feature_manifest=feature_manifest,
    )


def test_cached_model_reuse_requires_relational_provenance_when_declared() -> None:
    """Relational stages should reject historical model artifacts without lineage."""

    assert not cached_model_manifest_is_reusable(
        model_artifact_manifest(),
        feature_manifest=feature_frame_manifest(),
        relational_features_declared=True,
    )


def test_cached_prediction_reuse_requires_relational_provenance_when_declared() -> None:
    """Relational stages should reject historical prediction artifacts without lineage."""

    assert not cached_prediction_manifest_is_reusable(
        prediction_artifact_manifest(),
        feature_manifest=feature_frame_manifest(),
        relational_features_declared=True,
    )


def test_cached_prediction_reuse_rejects_declared_relational_scaffold_without_provenance() -> (
    None
):
    """Relational prediction reuse should fail closed when the scaffold lacks provenance."""

    relational_prediction_manifest = prediction_artifact_manifest().model_copy(
        update={
            "relational_contract": (
                {
                    "transform_id": "trader_kmeans_v1",
                    "method": "kmeans_centroid_features",
                    "input_columns": ["feature_a"],
                    "params": {"n_clusters": 2, "random_state": 42},
                    "output_columns": [
                        {
                            "name": "kmeans_nearest_distance",
                            "kind": "nearest_centroid_distance",
                        }
                    ],
                },
            ),
            "relational_state_fingerprint": "relational_fp_v1",
            "relational_provenance_kind": "single_state_v1",
            "relational_provenance": {},
        }
    )

    assert not cached_prediction_manifest_is_reusable(
        relational_prediction_manifest,
        feature_manifest=feature_frame_manifest(),
        relational_features_declared=True,
    )


def test_cached_relational_prediction_reuse_accepts_single_state_scaffold() -> None:
    """Relational full-fit prediction reuse should accept the shared-contract scaffold."""

    relational_prediction_manifest = prediction_artifact_manifest().model_copy(
        update={
            "relational_contract": (
                {
                    "transform_id": "trader_kmeans_v1",
                    "method": "kmeans_centroid_features",
                    "input_columns": ["feature_a"],
                    "params": {"n_clusters": 2},
                    "output_columns": [
                        {
                            "name": "kmeans_nearest_distance",
                            "kind": "nearest_centroid_distance",
                        }
                    ],
                },
            ),
            "relational_state_fingerprint": "relational_fp_v1",
            "relational_provenance_kind": "single_state_v1",
            "relational_provenance": {
                "fit_population_label": "train",
                "fit_row_count": 20,
                "kind": "single_state_v1",
                "produced_partition_kind": "heldout_safe",
                "produced_splits": ["validation", "test"],
                "relational_state_fingerprint": "relational_fp_v1",
                "transform_states": [],
            },
        }
    )

    assert cached_prediction_manifest_is_reusable(
        relational_prediction_manifest,
        feature_manifest=feature_frame_manifest(),
        relational_features_declared=True,
    )
