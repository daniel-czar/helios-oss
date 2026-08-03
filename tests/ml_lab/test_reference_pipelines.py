"""Focused execution tests for the checked-in Run 6 reference pipelines."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from dev.ml_lab.lib.paths import label_view_data_path
from dev.ml_lab.lib.pipeline_executor import execute_pipeline_spec
from tests.ml_lab.kmeans_test_helpers import (
    expand_trader_cohort_train_population,
    install_kmeans_support_specs,
)
from tests.ml_lab.bootstrap_test_helpers import TRAJECTORY_FEATURE_FRAME_ID
from tests.ml_lab.pipeline_test_helpers import (
    PipelineFixture,
    build_pipeline_fixture,
    materialize_behavior_trajectory_feature_frame,
    materialize_pipeline_inputs,
    materialize_trader_cohort_feature_frame,
)


REFERENCE_PIPELINE_FILES = (
    "frontier_buy_binary_single_stage_v1.yaml",
    "frontier_buy_exit_multi_output_v1.yaml",
    "two_stage_scam_screen_to_buy_v1.yaml",
    "scam_anomaly_sidecar_v1.yaml",
    "buy_binary_compatible_head_ensemble_v1.yaml",
    "scam_binary_kmeans_single_stage_v1.yaml",
    "scam_binary_faiss_single_stage_v1.yaml",
    "two_stage_scam_screen_to_buy_kmeans_v1.yaml",
)


def _install_reference_support_specs(fixture: PipelineFixture) -> None:
    """Add the minimum additional task/model specs needed by the Run 6 references."""

    install_kmeans_support_specs(fixture)

    # Keep the tiny synthetic fixture fully label-covered so the multiclass
    # reference head always has trainable rows on at least one partition.
    label_path = label_view_data_path(
        fixture.dataset_id,
        fixture.label_view_id,
        ml_lab_root=fixture.ml_lab_root,
    )
    label_frame = pd.read_parquet(label_path)
    label_frame["r_realizable"] = label_frame["r_realizable"].fillna(1.0)
    label_frame["scam_flag"] = label_frame["scam_flag"].fillna(0).astype(int)
    label_frame.to_parquet(label_path, index=False)
    materialize_trader_cohort_feature_frame(fixture)
    materialize_behavior_trajectory_feature_frame(fixture)
    expand_trader_cohort_train_population(fixture)
    expand_trader_cohort_train_population(
        fixture,
        feature_frame_id=TRAJECTORY_FEATURE_FRAME_ID,
    )


def _install_reference_pipelines(fixture: PipelineFixture) -> dict[str, Path]:
    """Copy the checked-in reference pipelines into the synthetic fixture tree."""

    _install_reference_support_specs(fixture)
    target_root = fixture.ml_lab_root / "specs" / "pipelines" / "reference"
    source_root = (
        Path("dev/ml_lab/specs/pipelines/reference")
        if Path("dev/ml_lab/specs/pipelines/reference").is_absolute()
        else Path.cwd() / "dev" / "ml_lab" / "specs" / "pipelines" / "reference"
    )

    installed_paths: dict[str, Path] = {}
    for file_name in REFERENCE_PIPELINE_FILES:
        source_path = source_root / file_name
        text = source_path.read_text(encoding="utf-8")
        text = text.replace(
            "dataset_id: helios_research_v1", f"dataset_id: {fixture.dataset_id}"
        )
        text = text.replace(
            "export_id: export_seed_v1", f"export_id: {fixture.export_id}"
        )
        text = text.replace(
            "split_id: pool_split_seed42_v1", f"split_id: {fixture.split_id}"
        )
        if file_name in {
            "frontier_buy_binary_single_stage_v1.yaml",
            "two_stage_scam_screen_to_buy_v1.yaml",
            "two_stage_scam_screen_to_buy_kmeans_v1.yaml",
        }:
            text = text.replace("n_splits: 5", "n_splits: 2")
        if file_name in {
            "scam_binary_kmeans_single_stage_v1.yaml",
            "two_stage_scam_screen_to_buy_kmeans_v1.yaml",
        }:
            text = text.replace("n_clusters: 8", "n_clusters: 1")
            text = text.replace("n_clusters: 4", "n_clusters: 1")
        if file_name == "scam_binary_faiss_single_stage_v1.yaml":
            text = text.replace("k: 8", "k: 2")
        if file_name == "two_stage_scam_screen_to_buy_kmeans_v1.yaml":
            text = text.replace(
                "    policy:\n"
                "      type: threshold\n"
                "      input_head:\n"
                "        stage_id: scam_stage\n"
                "        head_id: scam_binary\n"
                "      field: primary_value\n"
                "      lt: 0.5",
                "    policy:\n"
                "      type: top_k\n"
                "      input_head:\n"
                "        stage_id: scam_stage\n"
                "        head_id: scam_binary\n"
                "      field: primary_value\n"
                "      k: 2",
            )
        target_path = target_root / file_name
        target_path.write_text(text, encoding="utf-8")
        installed_paths[file_name] = target_path
    return installed_paths


def test_checked_in_reference_pipelines_execute_on_synthetic_fixture(
    tmp_path: Path,
) -> None:
    """All checked-in reference shapes should execute via the shared pipeline executor."""

    fixture = build_pipeline_fixture(tmp_path)
    materialize_pipeline_inputs(fixture)
    reference_paths = _install_reference_pipelines(fixture)

    executed_pipeline_ids: set[str] = set()
    decision_artifact_counts: dict[str, int] = {}
    for pipeline_path in reference_paths.values():
        result = execute_pipeline_spec(
            pipeline_path,
            spec_root=fixture.ml_lab_root / "specs",
            ml_lab_root=fixture.ml_lab_root,
            repo_root=tmp_path,
        )
        assert result.run_manifest.pipeline_id is not None
        executed_pipeline_ids.add(result.run_manifest.pipeline_id)
        decision_artifact_counts[result.run_manifest.pipeline_id] = len(
            [
                artifact_ref
                for artifact_ref in result.run_manifest.produced_artifacts
                if artifact_ref.artifact_kind == "decision"
            ]
        )

    assert executed_pipeline_ids == {
        "frontier_buy_binary_single_stage_v1",
        "frontier_buy_exit_multi_output_v1",
        "two_stage_scam_screen_to_buy_v1",
        "scam_anomaly_sidecar_v1",
        "buy_binary_compatible_head_ensemble_v1",
        "scam_binary_kmeans_single_stage_v1",
        "scam_binary_faiss_single_stage_v1",
        "two_stage_scam_screen_to_buy_kmeans_v1",
    }
    assert decision_artifact_counts["frontier_buy_binary_single_stage_v1"] == 1
    assert decision_artifact_counts["two_stage_scam_screen_to_buy_v1"] == 1
    assert decision_artifact_counts["two_stage_scam_screen_to_buy_kmeans_v1"] == 1
