"""Tests for Phase 2 canonical path contracts."""

from __future__ import annotations

from pathlib import Path

from dev.ml_lab.lib.constants import CANONICAL_ENV_DIR
from dev.ml_lab.lib.paths import (
    artifacts_registry_path,
    dataset_export_membership_oracle_copy_path,
    dataset_export_manifest_path,
    dataset_export_source_provenance_path,
    dataset_export_table_file_path,
    dataset_export_table_partition_path,
    feature_frame_data_path,
    feature_frame_manifest_path,
    label_view_data_path,
    label_view_manifest_path,
    model_artifact_manifest_path,
    named_benchmarks_path,
    prediction_artifact_manifest_path,
    relational_transform_sidecar_path,
    relational_transform_sidecar_root,
    representation_data_file_path,
    representation_pool_data_path,
    representation_manifest_path,
    review_queue_data_path,
    review_queue_manifest_path,
    run_manifest_path,
    run_sidecars_root,
    run_sweep_summary_manifest_path,
    runs_registry_path,
    sidecar_frame_data_path,
    sidecar_frame_manifest_path,
    sidecar_frame_path,
    sidecar_package_artifact_path,
    sidecar_package_manifest_path,
    sidecar_recipe_spec_path,
    sidecar_state_artifact_path,
    sidecar_state_manifest_path,
    sidecar_state_payload_path,
    stage_sidecars_root,
    split_data_path,
    split_manifest_path,
    target_matrix_data_path,
    target_matrix_manifest_path,
    train_eligibility_manifest_path,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKSPACE_DOC_PATHS = (
    REPO_ROOT / "dev" / "ml_lab" / "README.md",
    REPO_ROOT / "dev" / "ml_lab" / "CONTEXT.md",
    REPO_ROOT / "dev" / "ml_lab" / "context" / "operator_guide.md",
)


def test_canonical_dataset_paths_follow_export_rooted_layout(tmp_path: Path) -> None:
    """Dataset-scoped manifests should follow the accepted export-rooted layout."""

    ml_lab_root = tmp_path / "repo" / "dev" / "ml_lab"

    assert dataset_export_manifest_path(
        "dataset_v1", "export_v1", ml_lab_root=ml_lab_root
    ) == (
        ml_lab_root
        / "datasets"
        / "dataset_v1"
        / "exports"
        / "export_v1"
        / "manifest.json"
    )
    assert dataset_export_membership_oracle_copy_path(
        "dataset_v1",
        "export_v1",
        ml_lab_root=ml_lab_root,
    ) == (
        ml_lab_root
        / "datasets"
        / "dataset_v1"
        / "exports"
        / "export_v1"
        / "membership_oracle.csv"
    )
    assert dataset_export_source_provenance_path(
        "dataset_v1",
        "export_v1",
        ml_lab_root=ml_lab_root,
    ) == (
        ml_lab_root
        / "datasets"
        / "dataset_v1"
        / "exports"
        / "export_v1"
        / "source_provenance.json"
    )
    assert dataset_export_table_file_path(
        "dataset_v1",
        "export_v1",
        "raw",
        "pool_metadata",
        ml_lab_root=ml_lab_root,
    ) == (
        ml_lab_root
        / "datasets"
        / "dataset_v1"
        / "exports"
        / "export_v1"
        / "raw"
        / "pool_metadata"
        / "data.parquet"
    )
    assert dataset_export_table_partition_path(
        "dataset_v1",
        "export_v1",
        "raw",
        "windows_15s_grid_source",
        "pool_abc",
        ml_lab_root=ml_lab_root,
    ) == (
        ml_lab_root
        / "datasets"
        / "dataset_v1"
        / "exports"
        / "export_v1"
        / "raw"
        / "windows_15s_grid_source"
        / "by_pool"
        / "pool_abc.parquet"
    )
    assert representation_manifest_path(
        "dataset_v1",
        "export_v1",
        "dense_grid_t15_v1",
        ml_lab_root=ml_lab_root,
    ) == (
        ml_lab_root
        / "datasets"
        / "dataset_v1"
        / "exports"
        / "export_v1"
        / "representations"
        / "dense_grid_t15_v1"
        / "manifest.json"
    )
    assert representation_data_file_path(
        "dataset_v1",
        "export_v1",
        "dense_grid_t15_v1",
        ml_lab_root=ml_lab_root,
    ) == (
        ml_lab_root
        / "datasets"
        / "dataset_v1"
        / "exports"
        / "export_v1"
        / "representations"
        / "dense_grid_t15_v1"
        / "data"
        / "data.parquet"
    )
    assert representation_pool_data_path(
        "dataset_v1",
        "export_v1",
        "dense_grid_t15_v1",
        "pool_abc",
        ml_lab_root=ml_lab_root,
    ) == (
        ml_lab_root
        / "datasets"
        / "dataset_v1"
        / "exports"
        / "export_v1"
        / "representations"
        / "dense_grid_t15_v1"
        / "data"
        / "by_pool"
        / "pool_abc.parquet"
    )
    assert label_view_manifest_path(
        "dataset_v1", "labels_v1", ml_lab_root=ml_lab_root
    ) == (
        ml_lab_root
        / "datasets"
        / "dataset_v1"
        / "labels"
        / "labels_v1"
        / "manifest.json"
    )
    assert label_view_data_path(
        "dataset_v1",
        "labels_v1",
        ml_lab_root=ml_lab_root,
    ) == (
        ml_lab_root
        / "datasets"
        / "dataset_v1"
        / "labels"
        / "labels_v1"
        / "data"
        / "labels.parquet"
    )
    assert target_matrix_manifest_path(
        "dataset_v1",
        "export_v1",
        "r_realizable_60s_v1",
        ml_lab_root=ml_lab_root,
    ) == (
        ml_lab_root
        / "datasets"
        / "dataset_v1"
        / "exports"
        / "export_v1"
        / "target_matrices"
        / "r_realizable_60s_v1"
        / "manifest.json"
    )
    assert target_matrix_data_path(
        "dataset_v1",
        "export_v1",
        "r_realizable_60s_v1",
        ml_lab_root=ml_lab_root,
    ) == (
        ml_lab_root
        / "datasets"
        / "dataset_v1"
        / "exports"
        / "export_v1"
        / "target_matrices"
        / "r_realizable_60s_v1"
        / "data"
        / "targets.parquet"
    )
    assert review_queue_manifest_path(
        "dataset_v1", "queue_v1", ml_lab_root=ml_lab_root
    ) == (
        ml_lab_root
        / "datasets"
        / "dataset_v1"
        / "review_queues"
        / "queue_v1"
        / "manifest.json"
    )
    assert review_queue_data_path(
        "dataset_v1", "queue_v1", ml_lab_root=ml_lab_root
    ) == (
        ml_lab_root
        / "datasets"
        / "dataset_v1"
        / "review_queues"
        / "queue_v1"
        / "data"
        / "queue.parquet"
    )
    assert split_manifest_path("dataset_v1", "split_v1", ml_lab_root=ml_lab_root) == (
        ml_lab_root
        / "datasets"
        / "dataset_v1"
        / "splits"
        / "split_v1"
        / "manifest.json"
    )
    assert split_data_path("dataset_v1", "split_v1", ml_lab_root=ml_lab_root) == (
        ml_lab_root
        / "datasets"
        / "dataset_v1"
        / "splits"
        / "split_v1"
        / "data"
        / "assignments.parquet"
    )
    assert feature_frame_manifest_path(
        "dataset_v1", "features_v1", ml_lab_root=ml_lab_root
    ) == (
        ml_lab_root
        / "datasets"
        / "dataset_v1"
        / "features"
        / "features_v1"
        / "manifest.json"
    )
    assert feature_frame_data_path(
        "dataset_v1", "features_v1", ml_lab_root=ml_lab_root
    ) == (
        ml_lab_root
        / "datasets"
        / "dataset_v1"
        / "features"
        / "features_v1"
        / "data"
        / "features.parquet"
    )


def test_canonical_shared_artifact_and_registry_paths_are_centralized(
    tmp_path: Path,
) -> None:
    """Shared artifacts, run folders, and registry files should each have one canonical home."""

    ml_lab_root = tmp_path / "repo" / "dev" / "ml_lab"

    assert model_artifact_manifest_path(
        "model_artifact_v1", ml_lab_root=ml_lab_root
    ) == (ml_lab_root / "artifacts" / "models" / "model_artifact_v1" / "manifest.json")
    assert prediction_artifact_manifest_path(
        "prediction_v1", ml_lab_root=ml_lab_root
    ) == (ml_lab_root / "artifacts" / "predictions" / "prediction_v1" / "manifest.json")
    assert run_manifest_path("run_v1", ml_lab_root=ml_lab_root) == (
        ml_lab_root / "runs" / "run_v1" / "manifest.json"
    )
    assert run_sidecars_root("run_v1", ml_lab_root=ml_lab_root) == (
        ml_lab_root / "runs" / "run_v1" / "sidecars"
    )
    assert stage_sidecars_root("run_v1", "buy_stage", ml_lab_root=ml_lab_root) == (
        ml_lab_root / "runs" / "run_v1" / "sidecars" / "buy_stage"
    )
    assert relational_transform_sidecar_root(
        "run_v1",
        "buy_stage",
        "trader_kmeans_v1",
        ml_lab_root=ml_lab_root,
    ) == (
        ml_lab_root / "runs" / "run_v1" / "sidecars" / "buy_stage" / "trader_kmeans_v1"
    )
    assert relational_transform_sidecar_path(
        "run_v1",
        "buy_stage",
        "trader_kmeans_v1",
        ml_lab_root=ml_lab_root,
    ) == (
        ml_lab_root
        / "runs"
        / "run_v1"
        / "sidecars"
        / "buy_stage"
        / "trader_kmeans_v1"
        / "sidecar.json"
    )
    assert run_sweep_summary_manifest_path("run_v1", ml_lab_root=ml_lab_root) == (
        ml_lab_root / "runs" / "run_v1" / "sweep_summary_manifest.json"
    )
    assert artifacts_registry_path(ml_lab_root=ml_lab_root) == (
        ml_lab_root / "registry" / "artifacts.jsonl"
    )
    assert runs_registry_path(ml_lab_root=ml_lab_root) == (
        ml_lab_root / "registry" / "runs.jsonl"
    )
    assert named_benchmarks_path(ml_lab_root=ml_lab_root) == (
        ml_lab_root / "registry" / "named_benchmarks.yaml"
    )


def test_sidecar_contract_paths_follow_v1_layout(tmp_path: Path) -> None:
    """P1 sidecar specs, manifests, and approvals should route canonically."""

    ml_lab_root = tmp_path / "repo" / "dev" / "ml_lab"
    specs_root = ml_lab_root / "specs"

    assert sidecar_recipe_spec_path(
        "organic_quality_reference_v1",
        specs_root=specs_root,
    ) == (specs_root / "sidecar_recipes" / "organic_quality_reference_v1.yaml")
    assert sidecar_state_artifact_path(
        "organic_quality_ad_v1",
        ml_lab_root=ml_lab_root,
    ) == (ml_lab_root / "artifacts" / "sidecar_states" / "organic_quality_ad_v1")
    assert sidecar_state_manifest_path(
        "organic_quality_ad_v1",
        ml_lab_root=ml_lab_root,
    ) == (
        ml_lab_root
        / "artifacts"
        / "sidecar_states"
        / "organic_quality_ad_v1"
        / "manifest.json"
    )
    assert sidecar_state_payload_path(
        "organic_quality_ad_v1",
        ml_lab_root=ml_lab_root,
    ) == (
        ml_lab_root
        / "artifacts"
        / "sidecar_states"
        / "organic_quality_ad_v1"
        / "data"
        / "state.json"
    )
    assert sidecar_frame_path(
        "pull_e_v1",
        "organic_quality_e_scored_v1",
        ml_lab_root=ml_lab_root,
    ) == (
        ml_lab_root
        / "datasets"
        / "pull_e_v1"
        / "sidecars"
        / "organic_quality_e_scored_v1"
    )
    assert sidecar_frame_manifest_path(
        "pull_e_v1",
        "organic_quality_e_scored_v1",
        ml_lab_root=ml_lab_root,
    ) == (
        ml_lab_root
        / "datasets"
        / "pull_e_v1"
        / "sidecars"
        / "organic_quality_e_scored_v1"
        / "manifest.json"
    )
    assert sidecar_frame_data_path(
        "pull_e_v1",
        "organic_quality_e_scored_v1",
        ml_lab_root=ml_lab_root,
    ) == (
        ml_lab_root
        / "datasets"
        / "pull_e_v1"
        / "sidecars"
        / "organic_quality_e_scored_v1"
        / "data"
        / "sidecar.parquet"
    )
    assert sidecar_package_artifact_path(
        "organic_quality_package_v1",
        ml_lab_root=ml_lab_root,
    ) == (ml_lab_root / "artifacts" / "sidecar_packages" / "organic_quality_package_v1")
    assert sidecar_package_manifest_path(
        "organic_quality_package_v1",
        ml_lab_root=ml_lab_root,
    ) == (
        ml_lab_root
        / "artifacts"
        / "sidecar_packages"
        / "organic_quality_package_v1"
        / "manifest.json"
    )
    assert train_eligibility_manifest_path(
        "pull_e_v1",
        "E",
        ml_lab_root=ml_lab_root,
    ) == (
        ml_lab_root
        / "datasets"
        / "pull_e_v1"
        / "exports"
        / "E"
        / "train_eligibility"
        / "manifest.json"
    )


def test_workspace_contract_pins_repo_venv_only() -> None:
    """The checked-in workspace contract should pin operators to the repo .venv."""

    assert CANONICAL_ENV_DIR == ".venv"

    for doc_path in WORKSPACE_DOC_PATHS:
        text = doc_path.read_text(encoding="utf-8")
        assert ".venv" in text
        assert ".venv_" not in text
