"""Tests for Phase 2 file-native registry refresh behavior."""

from __future__ import annotations

import json
from pathlib import Path

from dev.ml_lab.lib.artifacts import write_manifest
from dev.ml_lab.lib.benchmarks import read_named_benchmark_registry
from dev.ml_lab.lib.manifests import (
    SidecarFrameManifest,
    SidecarPackageManifest,
    SidecarStateManifest,
    TrainEligibilityManifest,
)
from dev.ml_lab.lib.paths import (
    dataset_export_manifest_path,
    decision_artifact_manifest_path,
    ensemble_artifact_manifest_path,
    feature_frame_manifest_path,
    label_view_manifest_path,
    model_artifact_manifest_path,
    prediction_artifact_manifest_path,
    representation_manifest_path,
    review_queue_manifest_path,
    run_manifest_path,
    run_sweep_summary_manifest_path,
    sidecar_frame_manifest_path,
    sidecar_package_manifest_path,
    sidecar_state_manifest_path,
    split_manifest_path,
    train_eligibility_manifest_path,
)
from dev.ml_lab.lib.registry import refresh_registry
from dev.ml_lab.scripts.build_feature_frame import main as build_feature_frame_main
from dev.ml_lab.scripts.build_review_queue import main as build_review_queue_main
from dev.ml_lab.scripts.freeze_dataset import main as freeze_dataset_main
from dev.ml_lab.scripts.make_pool_splits import main as make_pool_splits_main
from dev.ml_lab.scripts.materialize_dense_grid import (
    main as materialize_dense_grid_main,
)
from dev.ml_lab.scripts.materialize_label_view import (
    main as materialize_label_view_main,
)
from dev.ml_lab.scripts.refresh_registry import main as refresh_registry_main
from tests.ml_lab.bootstrap_test_helpers import build_bootstrap_fixture
from tests.ml_lab.manifest_test_helpers import (
    dataset_export_manifest,
    decision_artifact_manifest,
    ensemble_artifact_manifest,
    feature_frame_manifest,
    label_view_manifest,
    model_artifact_manifest,
    prediction_artifact_manifest,
    representation_manifest,
    review_queue_manifest,
    run_manifest,
    sample_producer,
    split_manifest,
    sweep_summary_manifest,
    upstream_ref,
)


def _write_fixture_manifests(ml_lab_root: Path, repo_root: Path) -> None:
    """Write one full canonical manifest set for registry tests."""

    write_manifest(
        dataset_export_manifest(),
        dataset_export_manifest_path(
            "dataset_v1", "export_v1", ml_lab_root=ml_lab_root
        ),
    )
    write_manifest(
        representation_manifest(),
        representation_manifest_path(
            "dataset_v1",
            "export_v1",
            "dense_grid_t15_v1",
            ml_lab_root=ml_lab_root,
        ),
    )
    write_manifest(
        label_view_manifest(),
        label_view_manifest_path("dataset_v1", "labels_v1", ml_lab_root=ml_lab_root),
    )
    write_manifest(
        review_queue_manifest(),
        review_queue_manifest_path("dataset_v1", "queue_v1", ml_lab_root=ml_lab_root),
    )
    write_manifest(
        split_manifest(),
        split_manifest_path("dataset_v1", "split_v1", ml_lab_root=ml_lab_root),
    )
    write_manifest(
        feature_frame_manifest(),
        feature_frame_manifest_path(
            "dataset_v1", "features_v1", ml_lab_root=ml_lab_root
        ),
    )
    write_manifest(
        model_artifact_manifest(),
        model_artifact_manifest_path("model_artifact_v1", ml_lab_root=ml_lab_root),
    )
    write_manifest(
        prediction_artifact_manifest(),
        prediction_artifact_manifest_path("prediction_v1", ml_lab_root=ml_lab_root),
    )
    write_manifest(
        decision_artifact_manifest(),
        decision_artifact_manifest_path("decision_v1", ml_lab_root=ml_lab_root),
    )
    write_manifest(
        ensemble_artifact_manifest(),
        ensemble_artifact_manifest_path("ensemble_v1", ml_lab_root=ml_lab_root),
    )
    sidecar_state = _sidecar_state_manifest()
    sidecar_frame = _sidecar_frame_manifest()
    sidecar_package = _sidecar_package_manifest()
    train_eligibility = _train_eligibility_manifest()
    write_manifest(
        sidecar_state,
        sidecar_state_manifest_path(
            str(sidecar_state.sidecar_state_id),
            ml_lab_root=ml_lab_root,
        ),
    )
    write_manifest(
        sidecar_frame,
        sidecar_frame_manifest_path(
            sidecar_frame.dataset_id,
            str(sidecar_frame.sidecar_frame_id),
            ml_lab_root=ml_lab_root,
        ),
    )
    write_manifest(
        sidecar_package,
        sidecar_package_manifest_path(
            str(sidecar_package.sidecar_package_id),
            ml_lab_root=ml_lab_root,
        ),
    )
    write_manifest(
        train_eligibility,
        train_eligibility_manifest_path(
            train_eligibility.dataset_id,
            train_eligibility.export_id,
            ml_lab_root=ml_lab_root,
        ),
    )
    write_manifest(
        run_manifest(repo_root=repo_root),
        run_manifest_path("run_v1", ml_lab_root=ml_lab_root),
    )
    write_manifest(
        sweep_summary_manifest(),
        run_sweep_summary_manifest_path("run_v1", ml_lab_root=ml_lab_root),
    )


def _sidecar_corpus(
    *,
    corpus_id: str,
    dataset_id: str,
    export_id: str,
    included_exports: tuple[str, ...],
    excluded_exports: tuple[str, ...] = (),
    label_availability_policy: str,
) -> dict[str, object]:
    """Return one sidecar corpus-ref payload for registry fixtures."""

    return {
        "corpus_id": corpus_id,
        "dataset_id": dataset_id,
        "export_id": export_id,
        "source_feature_frame_id": "features_v1",
        "split_id": "split_v1",
        "included_exports": included_exports,
        "excluded_exports": excluded_exports,
        "label_availability_policy": label_availability_policy,
    }


def _sidecar_state_manifest() -> SidecarStateManifest:
    """Return a sidecar-state manifest fixture for registry tests."""

    return SidecarStateManifest(
        sidecar_state_id="organic_quality_ad_v1",
        sidecar_recipe_id="organic_quality_reference_v1",
        fit_corpus_ref=_sidecar_corpus(
            corpus_id="pull_ad_fit_v1",
            dataset_id="pull_ad_v1",
            export_id="A_D",
            included_exports=("A", "B", "C", "D"),
            excluded_exports=("E",),
            label_availability_policy="fit_only_labels_allowed",
        ),
        target_dependency="fit_only",
        state_role="heldout_safe_final_fit",
        knowledge_cutoff="before_pull_e_evaluation",
        state_generation="ad_v1",
        state_payload_path=(
            "dev/ml_lab/artifacts/sidecar_states/organic_quality_ad_v1/data/state.joblib"
        ),
        state_payload_fingerprint="state_payload_fp_v1",
        fit_label_view_id="labels_v1",
        fit_label_fields=("organic_label",),
        fit_partition_names=("train",),
        fit_row_count=1200,
        upstream_artifacts=(upstream_ref("feature_frame", "features_v1", "fp_v1"),),
        artifact_fingerprint="sidecar_state_fp_v1",
        producer=sample_producer(),
    )


def _sidecar_frame_manifest() -> SidecarFrameManifest:
    """Return a sidecar-frame manifest fixture for registry tests."""

    fit_corpus = _sidecar_corpus(
        corpus_id="pull_ad_fit_v1",
        dataset_id="pull_ad_v1",
        export_id="A_D",
        included_exports=("A", "B", "C", "D"),
        excluded_exports=("E",),
        label_availability_policy="fit_only_labels_allowed",
    )
    score_corpus = _sidecar_corpus(
        corpus_id="pull_e_score_v1",
        dataset_id="pull_e_v1",
        export_id="E",
        included_exports=("E",),
        label_availability_policy="transform_targets_forbidden",
    )
    return SidecarFrameManifest(
        dataset_id="pull_e_v1",
        export_id="E",
        sidecar_frame_id="organic_quality_e_scored_v1",
        sidecar_recipe_id="organic_quality_reference_v1",
        score_corpus_ref=score_corpus,
        source_sidecar_state_refs=(
            {
                "sidecar_state_id": "organic_quality_ad_v1",
                "sidecar_recipe_id": "organic_quality_reference_v1",
                "state_role": "heldout_safe_final_fit",
                "fit_corpus_ref": fit_corpus,
                "score_corpus_ref": score_corpus,
                "materialization_mode": "heldout_safe_transform",
                "artifact_fingerprint": "sidecar_state_fp_v1",
            },
        ),
        materialization_mode="heldout_safe_transform",
        output_columns=({"name": "organic_quality_score", "kind": "score"},),
        row_grain="pool_address_split",
        join_keys=("pool_address", "split"),
        row_count=20,
        split_counts={"test": 20},
        duplicate_key_count=0,
        partition_safety_by_split={"test": "heldout_safe"},
        state_role_by_split={"test": "heldout_safe_final_fit"},
        target_access_audit={
            "forbidden_transform_columns": ("r_realizable",),
            "loaded_feature_sources": ("features.parquet",),
            "loaded_label_sources": (),
            "loaded_target_sources": (),
            "evaluation_deferred_until_after_freeze": True,
            "passed": True,
        },
        upstream_artifacts=(
            upstream_ref(
                "sidecar_state", "organic_quality_ad_v1", "sidecar_state_fp_v1"
            ),
        ),
        artifact_fingerprint="sidecar_frame_fp_v1",
        producer=sample_producer(),
    )


def _sidecar_package_manifest() -> SidecarPackageManifest:
    """Return a sidecar-package manifest fixture for registry tests."""

    frame = _sidecar_frame_manifest()
    state_ref = frame.source_sidecar_state_refs[0]
    return SidecarPackageManifest(
        sidecar_package_id="organic_quality_package_v1",
        required_sidecar_recipe_ids=("organic_quality_reference_v1",),
        required_sidecar_state_refs=(state_ref,),
        required_sidecar_frame_refs=(
            {
                "dataset_id": frame.dataset_id,
                "sidecar_frame_id": frame.sidecar_frame_id,
                "artifact_fingerprint": frame.artifact_fingerprint,
            },
        ),
        expected_output_schemas={
            "pull_e_v1:organic_quality_e_scored_v1": (
                {"name": "organic_quality_score", "kind": "score"},
            )
        },
        expected_materialization_modes={
            "pull_e_v1:organic_quality_e_scored_v1": "heldout_safe_transform",
        },
        package_validation_status="passed",
        required_package_kind="scorer",
        semantic_contract_refs=("organic_quality_semantic_v1",),
        upstream_artifacts=(
            upstream_ref(
                "sidecar_state",
                "organic_quality_ad_v1",
                "sidecar_state_fp_v1",
            ),
            upstream_ref(
                "sidecar_frame",
                "pull_e_v1:organic_quality_e_scored_v1",
                "sidecar_frame_fp_v1",
            ),
            upstream_ref(
                "semantic_contract",
                "organic_quality_semantic_v1",
                "semantic_contract_fp_v1",
            ),
        ),
        artifact_fingerprint="sidecar_package_fp_v1",
        producer=sample_producer(),
    )


def _train_eligibility_manifest() -> TrainEligibilityManifest:
    """Return a train-eligibility manifest fixture for registry tests."""

    basis = upstream_ref(
        "sidecar_package",
        "organic_quality_package_v1",
        "sidecar_package_fp_v1",
    )
    return TrainEligibilityManifest(
        dataset_id="pull_e_v1",
        export_id="E",
        approved_by="danielczar",
        approved_at_utc="2026-05-07T12:00:00Z",
        eligible_after_artifact_refs=(basis,),
        reason="Pull E evaluation frozen; approved for successor training corpus.",
        upstream_artifacts=(basis,),
        artifact_fingerprint="train_eligibility_fp_v1",
        producer=sample_producer(),
    )


def _materialize_run_3b_artifacts(tmp_path: Path):
    """Materialize one small real Run 3b artifact set for registry smoke tests."""

    fixture = build_bootstrap_fixture(tmp_path)
    assert (
        freeze_dataset_main(
            [
                "--dataset-spec",
                str(fixture.dataset_spec_path),
                "--ml-lab-root",
                str(fixture.ml_lab_root),
            ]
        )
        == 0
    )
    assert (
        materialize_dense_grid_main(
            [
                "--dataset",
                fixture.dataset_id,
                "--export",
                fixture.export_id,
                "--ml-lab-root",
                str(fixture.ml_lab_root),
            ]
        )
        == 0
    )
    assert (
        materialize_label_view_main(
            [
                "--label-spec",
                str(fixture.label_spec_path),
                "--dataset",
                fixture.dataset_id,
                "--export",
                fixture.export_id,
                "--ml-lab-root",
                str(fixture.ml_lab_root),
            ]
        )
        == 0
    )
    assert (
        build_review_queue_main(
            [
                "--review-queue-spec",
                str(fixture.review_queue_spec_path),
                "--label-view",
                fixture.label_view_id,
                "--ml-lab-root",
                str(fixture.ml_lab_root),
            ]
        )
        == 0
    )
    assert (
        make_pool_splits_main(
            [
                "--split-spec",
                str(fixture.split_spec_path),
                "--dataset",
                fixture.dataset_id,
                "--export",
                fixture.export_id,
                "--label-view",
                fixture.label_view_id,
                "--ml-lab-root",
                str(fixture.ml_lab_root),
            ]
        )
        == 0
    )
    assert (
        build_feature_frame_main(
            [
                "--feature-spec",
                str(fixture.feature_spec_path),
                "--dataset",
                fixture.dataset_id,
                "--export",
                fixture.export_id,
                "--split",
                fixture.split_id,
                "--task-spec",
                str(fixture.task_spec_path),
                "--ml-lab-root",
                str(fixture.ml_lab_root),
            ]
        )
        == 0
    )
    return fixture


def test_refresh_registry_rebuilds_indexes_and_is_byte_stable(tmp_path: Path) -> None:
    """Registry refresh should rebuild deterministic JSONL and benchmark pointer files."""

    repo_root = tmp_path / "repo"
    ml_lab_root = repo_root / "dev" / "ml_lab"
    _write_fixture_manifests(ml_lab_root, repo_root)

    result = refresh_registry(ml_lab_root=ml_lab_root)
    first_artifacts_bytes = result.artifacts_registry_path.read_bytes()
    first_runs_bytes = result.runs_registry_path.read_bytes()
    first_benchmarks_bytes = result.named_benchmarks_path.read_bytes()

    assert len(result.artifact_entries) == 15
    assert len(result.run_entries) == 1
    assert list(result.benchmark_registry.benchmarks) == [
        "frontier_buy_binary_single_stage_v1"
    ]

    second_result = refresh_registry(ml_lab_root=ml_lab_root)

    assert second_result.artifacts_registry_path.read_bytes() == first_artifacts_bytes
    assert second_result.runs_registry_path.read_bytes() == first_runs_bytes
    assert second_result.named_benchmarks_path.read_bytes() == first_benchmarks_bytes

    artifact_lines = [
        json.loads(line)
        for line in first_artifacts_bytes.decode("utf-8").splitlines()
        if line.strip()
    ]
    assert {line["artifact_kind"] for line in artifact_lines} >= {
        "dataset_export",
        "prediction",
        "sidecar_frame",
        "sidecar_package",
        "sidecar_state",
        "sweep_summary",
        "train_eligibility",
    }

    benchmark_registry = read_named_benchmark_registry(result.named_benchmarks_path)
    assert (
        benchmark_registry.benchmarks["frontier_buy_binary_single_stage_v1"].run_id
        == "run_v1"
    )


def test_refresh_registry_cli_succeeds_on_canonical_manifests(tmp_path: Path) -> None:
    """The refresh-registry CLI should succeed against canonical fixture manifests."""

    repo_root = tmp_path / "repo"
    ml_lab_root = repo_root / "dev" / "ml_lab"
    _write_fixture_manifests(ml_lab_root, repo_root)

    assert refresh_registry_main(["--ml-lab-root", str(ml_lab_root)]) == 0


def test_refresh_registry_discovers_materialized_run_3b_artifacts(
    tmp_path: Path,
) -> None:
    """Registry refresh should index real Run 3b review-queue, split, and feature artifacts."""

    fixture = _materialize_run_3b_artifacts(tmp_path)

    result = refresh_registry(ml_lab_root=fixture.ml_lab_root)
    indexed_artifacts = {
        (entry.artifact_kind, entry.artifact_id): entry
        for entry in result.artifact_entries
    }

    assert ("review_queue", fixture.review_queue_id) in indexed_artifacts
    assert ("split", fixture.split_id) in indexed_artifacts
    assert ("feature_frame", fixture.feature_frame_id) in indexed_artifacts
