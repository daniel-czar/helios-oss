"""Tests for the Run 3b feature-frame materialization entrypoint."""

from __future__ import annotations

import hashlib
from pathlib import Path
import shutil

import pandas as pd
import pytest
from pydantic import ValidationError
import yaml  # type: ignore[import-untyped]

from dev.ml_lab.lib.artifacts import read_manifest, write_manifest
from dev.ml_lab.lib.bootstrap_common import write_parquet_dataframe
from dev.ml_lab.lib.fingerprints import SemanticFingerprintInput, semantic_fingerprint
from dev.ml_lab.lib.features import (
    FeatureFrameMaterializationError,
    build_feature_frame_from_spec_file,
)
from dev.ml_lab.lib.manifests import (
    FeatureFrameManifest,
    ProducerCodeManifest,
    SidecarFrameManifest,
    SidecarFrameRef,
    SidecarPackageManifest,
    UpstreamArtifactRef,
    sidecar_frame_artifact_id,
)
from dev.ml_lab.lib.paths import (
    feature_frame_data_path,
    feature_frame_manifest_path,
    feature_frame_path,
    representation_pool_data_path,
    sidecar_frame_data_path,
    sidecar_frame_manifest_path,
    sidecar_package_manifest_path,
    split_data_path,
)
from dev.ml_lab.lib.specs.common import (
    OutputColumnDescriptor,
    SidecarCorpusRef,
    SidecarStateRef,
    TargetAccessAudit,
)
from dev.ml_lab.lib.specs.sidecar_recipes import SidecarRecipeSpec
from dev.ml_lab.lib.sidecar_packages import sidecar_package_manifest_fingerprint
from dev.ml_lab.scripts.build_feature_frame import main as build_feature_frame_main
from dev.ml_lab.scripts.freeze_dataset import main as freeze_dataset_main
from dev.ml_lab.scripts.make_pool_splits import main as make_pool_splits_main
from dev.ml_lab.scripts.materialize_dense_grid import (
    main as materialize_dense_grid_main,
)
from dev.ml_lab.scripts.materialize_label_view import (
    main as materialize_label_view_main,
)
from tests.ml_lab.bootstrap_test_helpers import (
    BootstrapFixture,
    DENSE_GRID_SUMMARY_FEATURE_COLUMNS,
    DENSE_GRID_SUMMARY_HYBRID_FEATURE_COLUMNS,
    DENSE_GRID_SUMMARY_HYBRID_FEATURE_FRAME_ID,
    HYBRID_TRAJECTORY_FEATURE_COLUMNS,
    HYBRID_TRAJECTORY_FEATURE_FRAME_ID,
    TRAJECTORY_FEATURE_COLUMNS,
    TRAJECTORY_FEATURE_FRAME_ID,
    TRADER_COHORT_FEATURE_COLUMNS,
    TRADER_COHORT_FEATURE_FRAME_ID,
    build_bootstrap_fixture,
    write_dense_grid_summary_hybrid_feature_spec,
    write_hybrid_trajectory_feature_spec,
    write_trajectory_feature_spec,
    write_trader_cohort_feature_spec,
)
from tests.ml_lab.manifest_test_helpers import sample_producer


def _bootstrap_split(fixture) -> None:
    """Freeze the fixture dataset through split materialization."""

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


def test_build_feature_frame_materializes_manifest_and_records_preprocessing(
    tmp_path: Path,
) -> None:
    """Feature frames should stay immutable, cutoff-aware, and preprocessing-recorded."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_split(fixture)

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

    manifest = read_manifest(
        feature_frame_manifest_path(
            fixture.dataset_id,
            fixture.feature_frame_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert isinstance(manifest, FeatureFrameManifest)
    assert manifest.cutoff_minutes == 15
    assert manifest.fit_on_train_only is True
    assert manifest.column_count == 3
    assert manifest.preprocessing_contract["requires_train_only_fit"] is True
    assert manifest.preprocessing_contract["deferred_steps"] == ["median_imputation"]
    assert manifest.columns_with_missing is None

    feature_frame = pd.read_parquet(
        feature_frame_data_path(
            fixture.dataset_id,
            fixture.feature_frame_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    ).set_index("pool_address")

    alpha = feature_frame.loc[fixture.pool_alpha]
    assert alpha["split"] in {"train", "validation", "test"}
    assert alpha["cutoff_minutes"] == 15
    assert alpha["pool_age_seconds"] == 60.0
    assert alpha["liquidity_usd"] == 6000.0
    assert alpha["volume_15s"] == 80.0

    gamma = feature_frame.loc[fixture.pool_gamma]
    assert gamma["pool_age_seconds"] == 30.0
    assert gamma["liquidity_usd"] == 8000.0
    assert gamma["volume_15s"] == 0.0


def test_build_feature_frame_appends_sidecar_inputs_and_records_upstream(
    tmp_path: Path,
) -> None:
    """A derived feature frame should consume sidecar frames without hand joins."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_split(fixture)
    sidecar_frame_id = "packageable_sidecar_frame_v1"
    _write_feature_sidecar_frame(
        fixture,
        sidecar_frame_id=sidecar_frame_id,
        output_column="sidecar_score",
    )
    feature_spec_path = _write_sidecar_feature_spec(
        fixture,
        feature_frame_id="sidecar_augmented_features_v1",
        sidecar_frame_id=sidecar_frame_id,
        sidecar_output_column="sidecar_score",
    )

    manifest = build_feature_frame_from_spec_file(
        feature_spec_path,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        split_id=fixture.split_id,
        ml_lab_root=fixture.ml_lab_root,
    )

    assert manifest.feature_columns[-1] == "sidecar_score"
    assert (
        "sidecar_frame",
        sidecar_frame_artifact_id(fixture.dataset_id, sidecar_frame_id),
    ) in {
        (upstream.artifact_kind, upstream.artifact_id)
        for upstream in manifest.upstream_artifacts
    }
    assert ("sidecar_package", _feature_sidecar_package_id(sidecar_frame_id)) in {
        (upstream.artifact_kind, upstream.artifact_id)
        for upstream in manifest.upstream_artifacts
    }
    feature_frame = pd.read_parquet(
        feature_frame_data_path(
            fixture.dataset_id,
            "sidecar_augmented_features_v1",
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert "sidecar_score" in feature_frame.columns
    assert len(feature_frame) == manifest.row_count


def test_build_feature_frame_preprocesses_sidecar_inputs(
    tmp_path: Path,
) -> None:
    """Declared sidecar columns should share the feature-frame preprocessing contract."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_split(fixture)
    sidecar_frame_id = "missing_sidecar_frame_v1"
    _write_feature_sidecar_frame(
        fixture,
        sidecar_frame_id=sidecar_frame_id,
        output_column="sidecar_score",
        null_output=True,
    )
    feature_spec_path = _write_sidecar_feature_spec(
        fixture,
        feature_frame_id="preprocessed_sidecar_augmented_features_v1",
        sidecar_frame_id=sidecar_frame_id,
        sidecar_output_column="sidecar_score",
        imputation="zero",
    )

    build_feature_frame_from_spec_file(
        feature_spec_path,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        split_id=fixture.split_id,
        ml_lab_root=fixture.ml_lab_root,
    )

    feature_frame = pd.read_parquet(
        feature_frame_data_path(
            fixture.dataset_id,
            "preprocessed_sidecar_augmented_features_v1",
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert feature_frame["sidecar_score"].isna().sum() == 0
    assert 0.0 in set(feature_frame["sidecar_score"])


def test_build_feature_frame_accepts_payload_split_proof_without_manifest_counts(
    tmp_path: Path,
) -> None:
    """Pool-only sidecars can prove split lineage from payload/base assignments."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_split(fixture)
    sidecar_frame_id = "suppressed_split_counts_sidecar_frame_v1"
    _write_feature_sidecar_frame(
        fixture,
        sidecar_frame_id=sidecar_frame_id,
        output_column="sidecar_score",
        join_keys=("pool_address",),
        suppress_split_counts=True,
    )
    feature_spec_path = _write_sidecar_feature_spec(
        fixture,
        feature_frame_id="suppressed_split_counts_sidecar_features_v1",
        sidecar_frame_id=sidecar_frame_id,
        sidecar_output_column="sidecar_score",
        join_keys=("pool_address",),
    )

    manifest = build_feature_frame_from_spec_file(
        feature_spec_path,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        split_id=fixture.split_id,
        ml_lab_root=fixture.ml_lab_root,
    )

    assert manifest.row_count > 0
    assert "sidecar_score" in manifest.feature_columns


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        ("duplicate_keys", "duplicate join keys"),
        ("row_drift", "row set drifted"),
        ("column_collision", "column collisions"),
        ("manifest_row_count", "row count does not match manifest"),
        ("split_id_mismatch", "split mismatch"),
        ("pool_only_split_drift", "split assignments drifted"),
        ("missing_split_column_with_counts", "payload is missing split counts column"),
        ("stale_payload_fingerprint", "payload fingerprint does not match manifest"),
        ("recipe_join_key_drift", "join keys do not match recipe"),
        ("sidecar_frame_id_mismatch", "ID mismatch"),
        ("missing_package", "package manifest is missing or invalid"),
        ("blocked_package", "package did not pass validation"),
        ("package_id_mismatch", "package ID mismatch"),
        ("stale_package_fingerprint", "package artifact fingerprint is stale"),
    ],
)
def test_build_feature_frame_sidecar_inputs_fail_closed(
    tmp_path: Path,
    mutation: str,
    message: str,
) -> None:
    """Sidecar joins should reject duplicate keys, row drift, and collisions."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_split(fixture)
    sidecar_frame_id = f"{mutation}_sidecar_frame_v1"
    output_column = (
        "liquidity_usd" if mutation == "column_collision" else "sidecar_score"
    )
    _write_feature_sidecar_frame(
        fixture,
        sidecar_frame_id=sidecar_frame_id,
        output_column=output_column,
        duplicate_keys=mutation == "duplicate_keys",
        row_drift=mutation == "row_drift",
        join_keys=(
            ("pool_address",)
            if mutation in {"pool_only_split_drift", "missing_split_column_with_counts"}
            else ("pool_address", "split")
        ),
        split_assignment_drift=mutation == "pool_only_split_drift",
        write_package_manifest=mutation != "missing_package",
        package_validation_status=(
            "blocked" if mutation == "blocked_package" else "passed"
        ),
    )
    if mutation in {"missing_split_column_with_counts", "stale_payload_fingerprint"}:
        frame_path = sidecar_frame_data_path(
            fixture.dataset_id,
            sidecar_frame_id,
            ml_lab_root=fixture.ml_lab_root,
        )
        sidecar_frame = pd.read_parquet(frame_path)
        if mutation == "missing_split_column_with_counts":
            write_parquet_dataframe(sidecar_frame.drop(columns=["split"]), frame_path)
        elif mutation == "stale_payload_fingerprint":
            sidecar_frame.loc[sidecar_frame.index[0], output_column] = (
                sidecar_frame.loc[sidecar_frame.index[0], output_column] + 1.0
            )
            write_parquet_dataframe(sidecar_frame, frame_path)
    if mutation == "manifest_row_count":
        manifest_path = sidecar_frame_manifest_path(
            fixture.dataset_id,
            sidecar_frame_id,
            ml_lab_root=fixture.ml_lab_root,
        )
        manifest = read_manifest(manifest_path)
        assert isinstance(manifest, SidecarFrameManifest)
        split_counts = dict(manifest.split_counts)
        first_split = next(iter(split_counts))
        split_counts[first_split] += 10
        write_manifest(
            manifest.model_copy(
                update={
                    "row_count": manifest.row_count + 10,
                    "split_counts": split_counts,
                }
            ),
            manifest_path,
        )
    if mutation == "split_id_mismatch":
        manifest_path = sidecar_frame_manifest_path(
            fixture.dataset_id,
            sidecar_frame_id,
            ml_lab_root=fixture.ml_lab_root,
        )
        manifest = read_manifest(manifest_path)
        assert isinstance(manifest, SidecarFrameManifest)
        write_manifest(
            manifest.model_copy(
                update={
                    "score_corpus_ref": manifest.score_corpus_ref.model_copy(
                        update={"split_id": "other_split_v1"}
                    )
                }
            ),
            manifest_path,
        )
    if mutation == "recipe_join_key_drift":
        manifest_path = sidecar_frame_manifest_path(
            fixture.dataset_id,
            sidecar_frame_id,
            ml_lab_root=fixture.ml_lab_root,
        )
        manifest = read_manifest(manifest_path)
        assert isinstance(manifest, SidecarFrameManifest)
        write_manifest(
            manifest.model_copy(
                update={
                    "join_keys": ("pool_address",),
                }
            ),
            manifest_path,
        )
    if mutation == "sidecar_frame_id_mismatch":
        manifest_path = sidecar_frame_manifest_path(
            fixture.dataset_id,
            sidecar_frame_id,
            ml_lab_root=fixture.ml_lab_root,
        )
        manifest = read_manifest(manifest_path)
        assert isinstance(manifest, SidecarFrameManifest)
        write_manifest(
            manifest.model_copy(update={"sidecar_frame_id": "other_sidecar_frame_v1"}),
            manifest_path,
        )
    if mutation == "package_id_mismatch":
        package_id = _feature_sidecar_package_id(sidecar_frame_id)
        package_manifest_path = sidecar_package_manifest_path(
            package_id,
            ml_lab_root=fixture.ml_lab_root,
        )
        package_manifest = read_manifest(package_manifest_path)
        assert isinstance(package_manifest, SidecarPackageManifest)
        write_manifest(
            package_manifest.model_copy(
                update={"sidecar_package_id": "other_sidecar_package_v1"}
            ),
            package_manifest_path,
        )
    if mutation == "stale_package_fingerprint":
        package_id = _feature_sidecar_package_id(sidecar_frame_id)
        package_manifest_path = sidecar_package_manifest_path(
            package_id,
            ml_lab_root=fixture.ml_lab_root,
        )
        package_manifest = read_manifest(package_manifest_path)
        assert isinstance(package_manifest, SidecarPackageManifest)
        write_manifest(
            package_manifest.model_copy(
                update={"artifact_fingerprint": "stale_package_fingerprint"}
            ),
            package_manifest_path,
        )
    feature_spec_path = _write_sidecar_feature_spec(
        fixture,
        feature_frame_id=f"{mutation}_sidecar_augmented_features_v1",
        sidecar_frame_id=sidecar_frame_id,
        sidecar_output_column=output_column,
        join_keys=(
            ("pool_address",)
            if mutation
            in {
                "pool_only_split_drift",
                "missing_split_column_with_counts",
                "recipe_join_key_drift",
            }
            else ("pool_address", "split")
        ),
    )

    with pytest.raises(FeatureFrameMaterializationError, match=message):
        build_feature_frame_from_spec_file(
            feature_spec_path,
            dataset_id=fixture.dataset_id,
            export_id=fixture.export_id,
            split_id=fixture.split_id,
            ml_lab_root=fixture.ml_lab_root,
        )


@pytest.mark.parametrize("sidecar_package_id", ["/tmp/p4_pkg", "../p4_pkg"])
def test_build_feature_frame_rejects_noncanonical_sidecar_package_ids(
    tmp_path: Path,
    sidecar_package_id: str,
) -> None:
    """Sidecar package IDs must be canonical artifact IDs, not paths."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_split(fixture)
    feature_spec_path = _write_sidecar_feature_spec(
        fixture,
        feature_frame_id="noncanonical_package_id_sidecar_features_v1",
        sidecar_frame_id="noncanonical_package_id_sidecar_frame_v1",
        sidecar_output_column="sidecar_score",
    )
    payload = yaml.safe_load(feature_spec_path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    sidecar_inputs = payload["sidecar_frame_inputs"]
    assert isinstance(sidecar_inputs, list)
    sidecar_input = sidecar_inputs[0]
    assert isinstance(sidecar_input, dict)
    sidecar_input["sidecar_package_id"] = sidecar_package_id
    feature_spec_path.write_text(
        yaml.safe_dump(payload, sort_keys=False),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError, match="sidecar_package_id"):
        build_feature_frame_from_spec_file(
            feature_spec_path,
            dataset_id=fixture.dataset_id,
            export_id=fixture.export_id,
            split_id=fixture.split_id,
            ml_lab_root=fixture.ml_lab_root,
        )


def test_build_feature_frame_records_truthful_columns_with_missing(
    tmp_path: Path,
) -> None:
    """Feature manifests should record missingness from the emitted payload."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_split(fixture)

    representation_path = representation_pool_data_path(
        fixture.dataset_id,
        fixture.export_id,
        fixture.representation_id,
        fixture.pool_beta,
        ml_lab_root=fixture.ml_lab_root,
    )
    representation_frame = pd.read_parquet(representation_path)
    representation_frame.loc[
        representation_frame.index.max(),
        "liquidity_usd",
    ] = None
    if "liquidity_usd_locf" in representation_frame.columns:
        representation_frame.loc[
            representation_frame.index.max(),
            "liquidity_usd_locf",
        ] = None
    representation_frame.to_parquet(representation_path, index=False)

    manifest = build_feature_frame_from_spec_file(
        fixture.feature_spec_path,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        split_id=fixture.split_id,
        task_spec_path=fixture.task_spec_path,
        ml_lab_root=fixture.ml_lab_root,
    )

    assert manifest.columns_with_missing == {"liquidity_usd": 1}

    feature_frame = pd.read_parquet(
        feature_frame_data_path(
            fixture.dataset_id,
            fixture.feature_frame_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    ).set_index("pool_address")
    assert pd.isna(feature_frame.loc[fixture.pool_beta, "liquidity_usd"])


def test_build_feature_frame_rejects_cutoff_mismatch_when_task_is_supplied(
    tmp_path: Path,
) -> None:
    """Materialization should fail when a cutoff-sensitive task disagrees with the feature frame."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_split(fixture)

    original_text = fixture.task_spec_path.read_text(encoding="utf-8")
    fixture.task_spec_path.write_text(
        original_text.replace("cutoff_minutes: 15", "cutoff_minutes: 30"),
        encoding="utf-8",
    )

    with pytest.raises(FeatureFrameMaterializationError, match="cutoff 15m"):
        build_feature_frame_from_spec_file(
            fixture.feature_spec_path,
            dataset_id=fixture.dataset_id,
            export_id=fixture.export_id,
            split_id=fixture.split_id,
            task_spec_path=fixture.task_spec_path,
            ml_lab_root=fixture.ml_lab_root,
        )


def test_build_feature_frame_materializes_trader_cohort_snapshot_stably(
    tmp_path: Path,
) -> None:
    """The richer cutoff family should build reproducibly from frozen dense-grid artifacts only."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_split(fixture)
    trader_cohort_spec_path = write_trader_cohort_feature_spec(
        ml_lab_root=fixture.ml_lab_root,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        representation_id=fixture.representation_id,
    )

    first_manifest = build_feature_frame_from_spec_file(
        trader_cohort_spec_path,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        split_id=fixture.split_id,
        ml_lab_root=fixture.ml_lab_root,
    )
    shutil.rmtree(
        feature_frame_path(
            fixture.dataset_id,
            TRADER_COHORT_FEATURE_FRAME_ID,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    second_manifest = build_feature_frame_from_spec_file(
        trader_cohort_spec_path,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        split_id=fixture.split_id,
        ml_lab_root=fixture.ml_lab_root,
    )

    assert first_manifest.feature_frame_id == TRADER_COHORT_FEATURE_FRAME_ID
    assert first_manifest.feature_columns == TRADER_COHORT_FEATURE_COLUMNS
    assert first_manifest.column_count == len(TRADER_COHORT_FEATURE_COLUMNS)
    assert first_manifest.artifact_fingerprint == second_manifest.artifact_fingerprint
    assert sorted(
        (artifact.artifact_kind, artifact.artifact_id)
        for artifact in first_manifest.upstream_artifacts
    ) == [
        ("dataset_export", fixture.export_id),
        ("derived_representation", fixture.representation_id),
        ("split", fixture.split_id),
    ]

    feature_frame = pd.read_parquet(
        feature_frame_data_path(
            fixture.dataset_id,
            TRADER_COHORT_FEATURE_FRAME_ID,
            ml_lab_root=fixture.ml_lab_root,
        )
    ).set_index("pool_address")

    assert list(feature_frame.columns[-len(TRADER_COHORT_FEATURE_COLUMNS) :]) == list(
        TRADER_COHORT_FEATURE_COLUMNS
    )

    alpha = feature_frame.loc[fixture.pool_alpha]
    assert alpha["liquidity_usd_locf"] == 6000.0
    assert alpha["swap_count_15s"] == 1.0
    assert alpha["unique_traders_15s"] == 1.0
    assert alpha["unique_traders_24h"] == 5.0
    assert alpha["volume_15s_usd"] == 80.0
    assert alpha["buy_volume_15s_usd"] == 50.0
    assert alpha["sell_volume_15s_usd"] == 30.0

    gamma = feature_frame.loc[fixture.pool_gamma]
    assert gamma["swap_count_15s"] == 0.0
    assert gamma["unique_traders_24h"] == 0.0
    assert gamma["volume_15s_usd"] == 0.0
    assert gamma["buy_volume_15s_usd"] == 0.0
    assert gamma["sell_volume_15s_usd"] == 0.0


def test_build_feature_frame_prefers_swap_count_and_skips_null_tx_count_for_trader_cohort_snapshot(
    tmp_path: Path,
) -> None:
    """The cutoff family should honor dense-grid swap-count canonicalization."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_split(fixture)
    trader_cohort_spec_path = write_trader_cohort_feature_spec(
        ml_lab_root=fixture.ml_lab_root,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        representation_id=fixture.representation_id,
    )

    representation_path = representation_pool_data_path(
        fixture.dataset_id,
        fixture.export_id,
        fixture.representation_id,
        fixture.pool_beta,
        ml_lab_root=fixture.ml_lab_root,
    )
    representation_frame = pd.read_parquet(representation_path)
    latest_row_index = representation_frame.index.max()
    representation_frame.loc[latest_row_index, "tx_count_15s"] = None
    representation_frame.loc[latest_row_index, "swap_count"] = 1
    representation_frame.to_parquet(representation_path, index=False)

    gamma_representation_path = representation_pool_data_path(
        fixture.dataset_id,
        fixture.export_id,
        fixture.representation_id,
        fixture.pool_gamma,
        ml_lab_root=fixture.ml_lab_root,
    )
    gamma_representation_frame = pd.read_parquet(gamma_representation_path)
    gamma_latest_row_index = gamma_representation_frame.index.max()
    gamma_representation_frame.loc[gamma_latest_row_index, "tx_count_15s"] = None
    gamma_representation_frame.loc[gamma_latest_row_index, "swap_count"] = None
    gamma_representation_frame.to_parquet(gamma_representation_path, index=False)

    manifest = build_feature_frame_from_spec_file(
        trader_cohort_spec_path,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        split_id=fixture.split_id,
        ml_lab_root=fixture.ml_lab_root,
    )

    assert manifest.columns_with_missing is None
    assert "dense_grid_15s_v1:swap_count@cutoff" in manifest.source_column_descriptors

    feature_frame = pd.read_parquet(
        feature_frame_data_path(
            fixture.dataset_id,
            TRADER_COHORT_FEATURE_FRAME_ID,
            ml_lab_root=fixture.ml_lab_root,
        )
    ).set_index("pool_address")

    beta = feature_frame.loc[fixture.pool_beta]
    assert beta["swap_count_15s"] == 1.0
    gamma = feature_frame.loc[fixture.pool_gamma]
    assert gamma["swap_count_15s"] == 0.0


def test_build_feature_frame_records_truthful_missingness_for_trader_cohort_snapshot(
    tmp_path: Path,
) -> None:
    """The richer cutoff family should record missingness honestly on its manifest."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_split(fixture)
    trader_cohort_spec_path = write_trader_cohort_feature_spec(
        ml_lab_root=fixture.ml_lab_root,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        representation_id=fixture.representation_id,
    )

    representation_path = representation_pool_data_path(
        fixture.dataset_id,
        fixture.export_id,
        fixture.representation_id,
        fixture.pool_beta,
        ml_lab_root=fixture.ml_lab_root,
    )
    representation_frame = pd.read_parquet(representation_path)
    latest_row_index = representation_frame.index.max()
    representation_frame.loc[latest_row_index, "unique_traders_24h"] = None
    representation_frame.loc[latest_row_index, "volume_15s_usd"] = None
    representation_frame.to_parquet(representation_path, index=False)

    manifest = build_feature_frame_from_spec_file(
        trader_cohort_spec_path,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        split_id=fixture.split_id,
        ml_lab_root=fixture.ml_lab_root,
    )

    assert manifest.columns_with_missing == {
        "unique_traders_24h": 1,
        "volume_15s_usd": 1,
    }

    feature_frame = pd.read_parquet(
        feature_frame_data_path(
            fixture.dataset_id,
            TRADER_COHORT_FEATURE_FRAME_ID,
            ml_lab_root=fixture.ml_lab_root,
        )
    ).set_index("pool_address")
    assert pd.isna(feature_frame.loc[fixture.pool_beta, "unique_traders_24h"])
    assert pd.isna(feature_frame.loc[fixture.pool_beta, "volume_15s_usd"])


def test_build_feature_frame_materializes_behavior_trajectory_stably(
    tmp_path: Path,
) -> None:
    """The trajectory family should stay immutable, ordered, and reproducible."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_split(fixture)
    trajectory_spec_path = write_trajectory_feature_spec(
        ml_lab_root=fixture.ml_lab_root,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        representation_id=fixture.representation_id,
    )

    first_manifest = build_feature_frame_from_spec_file(
        trajectory_spec_path,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        split_id=fixture.split_id,
        ml_lab_root=fixture.ml_lab_root,
    )
    shutil.rmtree(
        feature_frame_path(
            fixture.dataset_id,
            TRAJECTORY_FEATURE_FRAME_ID,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    second_manifest = build_feature_frame_from_spec_file(
        trajectory_spec_path,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        split_id=fixture.split_id,
        ml_lab_root=fixture.ml_lab_root,
    )

    assert first_manifest.feature_frame_id == TRAJECTORY_FEATURE_FRAME_ID
    assert first_manifest.feature_columns == TRAJECTORY_FEATURE_COLUMNS
    assert first_manifest.column_count == len(TRAJECTORY_FEATURE_COLUMNS)
    assert first_manifest.artifact_fingerprint == second_manifest.artifact_fingerprint
    assert sorted(
        (artifact.artifact_kind, artifact.artifact_id)
        for artifact in first_manifest.upstream_artifacts
    ) == [
        ("dataset_export", fixture.export_id),
        ("derived_representation", fixture.representation_id),
        ("split", fixture.split_id),
    ]
    assert "dense_grid_15s_v1:price_base_per_token@step_03" in (
        first_manifest.source_column_descriptors
    )

    feature_frame = pd.read_parquet(
        feature_frame_data_path(
            fixture.dataset_id,
            TRAJECTORY_FEATURE_FRAME_ID,
            ml_lab_root=fixture.ml_lab_root,
        )
    ).set_index("pool_address")

    for column_name in TRAJECTORY_FEATURE_COLUMNS:
        assert pd.api.types.is_numeric_dtype(feature_frame[column_name])

    assert list(feature_frame.columns[-len(TRAJECTORY_FEATURE_COLUMNS) :]) == list(
        TRAJECTORY_FEATURE_COLUMNS
    )

    alpha = feature_frame.loc[fixture.pool_alpha]
    assert alpha["price_state_step_00"] == 1.0
    assert alpha["price_state_step_01"] == 1.5
    assert alpha["price_state_step_02"] == 3.0
    assert alpha["price_state_step_03"] == 2.0
    assert pd.isna(alpha["liquidity_usd_locf_step_00"])
    assert alpha["liquidity_usd_locf_step_01"] == 4000.0
    assert alpha["liquidity_usd_locf_step_02"] == 6000.0
    assert alpha["liquidity_usd_locf_step_03"] == 6000.0
    assert alpha["swap_count_15s_step_03"] == 1.0
    assert alpha["volume_15s_usd_step_03"] == 80.0
    assert alpha["unique_traders_15s_step_03"] == 1.0

    beta = feature_frame.loc[fixture.pool_beta]
    assert pd.isna(beta["price_state_step_00"])
    assert beta["price_state_step_01"] == 1.0
    assert beta["price_state_step_02"] == 5.0
    assert beta["price_state_step_03"] == 10.0


def test_build_feature_frame_materializes_hybrid_behavior_trajectory_cleanly(
    tmp_path: Path,
) -> None:
    """Hybrid trajectory frames should preserve the canonical block and appended supported columns."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_split(fixture)
    hybrid_spec_path = write_hybrid_trajectory_feature_spec(
        ml_lab_root=fixture.ml_lab_root,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        representation_id=fixture.representation_id,
    )

    manifest = build_feature_frame_from_spec_file(
        hybrid_spec_path,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        split_id=fixture.split_id,
        ml_lab_root=fixture.ml_lab_root,
    )

    assert manifest.feature_frame_id == HYBRID_TRAJECTORY_FEATURE_FRAME_ID
    assert manifest.feature_columns == HYBRID_TRAJECTORY_FEATURE_COLUMNS
    assert manifest.column_count == len(HYBRID_TRAJECTORY_FEATURE_COLUMNS)
    assert "dense_grid_15s_v1:price_base_per_token@step_03" in (
        manifest.source_column_descriptors
    )
    assert "dense_grid_15s_v1:liquidity_usd_locf@cutoff" in (
        manifest.source_column_descriptors
    )
    assert "dense_grid_15s_v1:volume_15s_usd@60s_window" in (
        manifest.source_column_descriptors
    )

    feature_frame = pd.read_parquet(
        feature_frame_data_path(
            fixture.dataset_id,
            HYBRID_TRAJECTORY_FEATURE_FRAME_ID,
            ml_lab_root=fixture.ml_lab_root,
        )
    ).set_index("pool_address")

    assert list(
        feature_frame.columns[-len(HYBRID_TRAJECTORY_FEATURE_COLUMNS) :]
    ) == list(HYBRID_TRAJECTORY_FEATURE_COLUMNS)

    alpha = feature_frame.loc[fixture.pool_alpha]
    assert alpha["price_state_step_03"] == 2.0
    assert alpha["liquidity_usd_locf"] == 6000.0
    assert alpha["volume_60s"] == 250.0

    beta = feature_frame.loc[fixture.pool_beta]
    assert beta["price_state_step_03"] == 10.0
    assert beta["liquidity_usd_locf"] == 1200.0
    assert beta["volume_60s"] == 130.0

    gamma = feature_frame.loc[fixture.pool_gamma]
    assert gamma["liquidity_usd_locf"] == 8000.0
    assert gamma["volume_60s"] == 0.0


def test_build_feature_frame_materializes_dense_grid_summary_hybrid_cleanly(
    tmp_path: Path,
) -> None:
    """Hybrid trajectory-plus-summary specs should materialize the narrow summary whitelist."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_split(fixture)
    summary_spec_path = write_dense_grid_summary_hybrid_feature_spec(
        ml_lab_root=fixture.ml_lab_root,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        representation_id=fixture.representation_id,
    )

    manifest = build_feature_frame_from_spec_file(
        summary_spec_path,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        split_id=fixture.split_id,
        ml_lab_root=fixture.ml_lab_root,
    )

    assert manifest.feature_frame_id == DENSE_GRID_SUMMARY_HYBRID_FEATURE_FRAME_ID
    assert manifest.feature_columns == DENSE_GRID_SUMMARY_HYBRID_FEATURE_COLUMNS
    assert manifest.column_count == len(DENSE_GRID_SUMMARY_HYBRID_FEATURE_COLUMNS)
    assert manifest.columns_with_missing is not None
    assert manifest.columns_with_missing["buy_pressure_15m"] == 1
    assert manifest.columns_with_missing["buy_pressure_last120s"] == 1
    assert "dense_grid_15s_v1:closing_price|price_base_per_token@return_15m" in (
        manifest.source_column_descriptors
    )
    assert (
        "dense_grid_15s_v1:buy_volume_usd|buy_volume_15s_usd@buy_pressure_15m+"
        "sell_volume_usd|sell_volume_15s_usd@buy_pressure_15m"
    ) in manifest.source_column_descriptors
    assert (
        "dense_grid_15s_v1:liquidity_usd_locf|liquidity_usd@volume_liquidity_ratio_15m+"
        "volume_usd|volume_15s_usd@volume_liquidity_ratio_15m"
    ) in manifest.source_column_descriptors

    feature_frame = pd.read_parquet(
        feature_frame_data_path(
            fixture.dataset_id,
            DENSE_GRID_SUMMARY_HYBRID_FEATURE_FRAME_ID,
            ml_lab_root=fixture.ml_lab_root,
        )
    ).set_index("pool_address")

    assert list(
        feature_frame.columns[-len(DENSE_GRID_SUMMARY_HYBRID_FEATURE_COLUMNS) :]
    ) == list(DENSE_GRID_SUMMARY_HYBRID_FEATURE_COLUMNS)
    for column_name in DENSE_GRID_SUMMARY_FEATURE_COLUMNS:
        assert pd.api.types.is_numeric_dtype(feature_frame[column_name])

    alpha = feature_frame.loc[fixture.pool_alpha]
    assert alpha["return_15m"] == pytest.approx(1.0)
    assert alpha["realized_vol_15s_mad_preT15"] == pytest.approx(0.5)
    assert alpha["jump_95p_abs_return_15s_preT15"] == pytest.approx(0.95)
    assert alpha["max_drawdown_preT15"] == pytest.approx(1.0 / 3.0)
    assert alpha["buy_pressure_15m"] == pytest.approx(0.6)
    assert alpha["buy_pressure_last120s"] == pytest.approx(0.6)
    assert alpha["net_buy_volume_usd_15m"] == pytest.approx(50.0)
    assert alpha["ofi_reversal_count"] == pytest.approx(0.0)
    assert alpha["liquidity_change_ratio_15m"] == pytest.approx(0.5)
    assert alpha["liquidity_growth_rate_last_5m"] == pytest.approx(0.5)
    assert alpha["volume_liquidity_ratio_15m"] == pytest.approx(0.046875)

    beta = feature_frame.loc[fixture.pool_beta]
    assert beta["return_15m"] == pytest.approx(9.0)
    assert beta["realized_vol_15s_mad_preT15"] == pytest.approx(1.5)
    assert beta["jump_95p_abs_return_15s_preT15"] == pytest.approx(3.85)
    assert beta["max_drawdown_preT15"] == pytest.approx(0.0)
    assert beta["buy_pressure_15m"] == pytest.approx(80.0 / 130.0)
    assert beta["buy_pressure_last120s"] == pytest.approx(80.0 / 130.0)
    assert beta["net_buy_volume_usd_15m"] == pytest.approx(30.0)
    assert beta["ofi_reversal_count"] == pytest.approx(0.0)
    assert beta["liquidity_change_ratio_15m"] == pytest.approx(0.2)
    assert beta["liquidity_growth_rate_last_5m"] == pytest.approx(0.2)
    assert beta["volume_liquidity_ratio_15m"] == pytest.approx(130.0 / 1100.0)

    gamma = feature_frame.loc[fixture.pool_gamma]
    assert gamma["return_15m"] == pytest.approx(0.0)
    assert gamma["realized_vol_15s_mad_preT15"] == pytest.approx(0.0)
    assert gamma["jump_95p_abs_return_15s_preT15"] == pytest.approx(0.0)
    assert gamma["max_drawdown_preT15"] == pytest.approx(0.0)
    assert pd.isna(gamma["buy_pressure_15m"])
    assert pd.isna(gamma["buy_pressure_last120s"])
    assert gamma["net_buy_volume_usd_15m"] == pytest.approx(0.0)
    assert gamma["ofi_reversal_count"] == pytest.approx(0.0)
    assert gamma["liquidity_change_ratio_15m"] == pytest.approx(0.0)
    assert gamma["liquidity_growth_rate_last_5m"] == pytest.approx(0.0)
    assert gamma["volume_liquidity_ratio_15m"] == pytest.approx(0.0)


def test_build_feature_frame_rejects_unsupported_dense_grid_summary_name(
    tmp_path: Path,
) -> None:
    """Unsupported dense-grid summary names should remain fail-closed."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_split(fixture)
    summary_spec_path = write_dense_grid_summary_hybrid_feature_spec(
        ml_lab_root=fixture.ml_lab_root,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        representation_id=fixture.representation_id,
    )
    summary_spec_path.write_text(
        summary_spec_path.read_text(encoding="utf-8").replace(
            "  - name: volume_liquidity_ratio_15m\n",
            "  - name: reserve_liquidity_ratio_15m\n",
            1,
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        FeatureFrameMaterializationError,
        match="unsupported feature column 'reserve_liquidity_ratio_15m'",
    ):
        build_feature_frame_from_spec_file(
            summary_spec_path,
            dataset_id=fixture.dataset_id,
            export_id=fixture.export_id,
            split_id=fixture.split_id,
            ml_lab_root=fixture.ml_lab_root,
        )


def test_build_feature_frame_records_truthful_missingness_for_behavior_trajectory(
    tmp_path: Path,
) -> None:
    """Trajectory manifests should preserve honest missingness for short histories."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_split(fixture)
    trajectory_spec_path = write_trajectory_feature_spec(
        ml_lab_root=fixture.ml_lab_root,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        representation_id=fixture.representation_id,
    )

    manifest = build_feature_frame_from_spec_file(
        trajectory_spec_path,
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        split_id=fixture.split_id,
        ml_lab_root=fixture.ml_lab_root,
    )

    assert manifest.columns_with_missing == {
        "price_state_step_00": 2,
        "price_state_step_01": 1,
        "liquidity_usd_locf_step_00": 3,
        "liquidity_usd_locf_step_01": 2,
        "liquidity_usd_locf_step_02": 1,
        "swap_count_15s_step_00": 2,
        "swap_count_15s_step_01": 1,
        "volume_15s_usd_step_00": 2,
        "volume_15s_usd_step_01": 1,
        "unique_traders_15s_step_00": 3,
        "unique_traders_15s_step_01": 2,
        "unique_traders_15s_step_02": 1,
    }

    feature_frame = pd.read_parquet(
        feature_frame_data_path(
            fixture.dataset_id,
            TRAJECTORY_FEATURE_FRAME_ID,
            ml_lab_root=fixture.ml_lab_root,
        )
    ).set_index("pool_address")
    assert pd.isna(feature_frame.loc[fixture.pool_gamma, "price_state_step_01"])
    assert pd.isna(feature_frame.loc[fixture.pool_gamma, "liquidity_usd_locf_step_02"])
    assert pd.isna(feature_frame.loc[fixture.pool_beta, "unique_traders_15s_step_01"])


def _write_feature_sidecar_frame(
    fixture: BootstrapFixture,
    *,
    sidecar_frame_id: str,
    output_column: str,
    duplicate_keys: bool = False,
    row_drift: bool = False,
    null_output: bool = False,
    join_keys: tuple[str, ...] = ("pool_address", "split"),
    split_assignment_drift: bool = False,
    suppress_split_counts: bool = False,
    write_package_manifest: bool = True,
    package_validation_status: str = "passed",
) -> None:
    """Write a minimal sidecar-frame input aligned to the fixture split."""

    recipe_payload = _write_feature_sidecar_recipe_spec(
        fixture,
        output_column=output_column,
        join_keys=join_keys,
    )
    split_frame = pd.read_parquet(
        split_data_path(
            fixture.dataset_id,
            fixture.split_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    ).loc[:, ["pool_address", "split"]]
    sidecar_frame = split_frame.copy()
    sidecar_frame[output_column] = [float(index) for index in range(len(sidecar_frame))]
    if null_output:
        sidecar_frame.loc[sidecar_frame.index[0], output_column] = None
    if split_assignment_drift:
        first_index = sidecar_frame.index[0]
        second_index = next(
            index
            for index in sidecar_frame.index[1:]
            if sidecar_frame.loc[index, "split"]
            != sidecar_frame.loc[first_index, "split"]
        )
        first_split = sidecar_frame.loc[first_index, "split"]
        sidecar_frame.loc[first_index, "split"] = sidecar_frame.loc[
            second_index,
            "split",
        ]
        sidecar_frame.loc[second_index, "split"] = first_split
    if duplicate_keys:
        sidecar_frame = pd.concat(
            [sidecar_frame, sidecar_frame.iloc[[0]]],
            ignore_index=True,
        )
    if row_drift:
        sidecar_frame = sidecar_frame.iloc[:-1].copy()
    write_parquet_dataframe(
        sidecar_frame,
        sidecar_frame_data_path(
            fixture.dataset_id,
            sidecar_frame_id,
            ml_lab_root=fixture.ml_lab_root,
        ),
    )

    fit_corpus_ref = SidecarCorpusRef(
        corpus_id="fixture_fit_corpus_v1",
        dataset_id="fixture_fit_dataset_v1",
        export_id="fixture_fit_export_v1",
        source_feature_frame_id=fixture.feature_frame_id,
        included_exports=("fixture_fit_export_v1",),
        label_availability_policy="fit_only_labels_allowed",
    )
    score_corpus_ref = SidecarCorpusRef(
        corpus_id="fixture_score_corpus_v1",
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        source_feature_frame_id=fixture.feature_frame_id,
        split_id=fixture.split_id,
        included_exports=(fixture.export_id,),
        label_availability_policy="transform_targets_forbidden",
    )
    state_ref = SidecarStateRef(
        sidecar_state_id="fixture_sidecar_state_v1",
        sidecar_recipe_id="fixture_sidecar_recipe_v1",
        state_role="heldout_safe_final_fit",
        fit_corpus_ref=fit_corpus_ref,
        score_corpus_ref=score_corpus_ref,
        materialization_mode="heldout_safe_transform",
        state_generation="v1",
        artifact_fingerprint="fixture_state_fp",
    )
    split_counts = {
        str(split): int(count)
        for split, count in split_frame["split"].value_counts().sort_index().items()
    }
    manifest_split_counts = (
        split_counts
        if not duplicate_keys and not row_drift and not suppress_split_counts
        else {}
    )
    target_access_audit = TargetAccessAudit()
    manifest = SidecarFrameManifest(
        dataset_id=fixture.dataset_id,
        export_id=fixture.export_id,
        sidecar_frame_id=sidecar_frame_id,
        sidecar_recipe_id="fixture_sidecar_recipe_v1",
        score_corpus_ref=score_corpus_ref,
        source_sidecar_state_refs=(state_ref,),
        materialization_mode="heldout_safe_transform",
        output_columns=(OutputColumnDescriptor(name=output_column, kind="score"),),
        row_grain="pool_address_split",
        join_keys=join_keys,
        row_count=len(sidecar_frame),
        split_counts=manifest_split_counts,
        duplicate_key_count=1 if duplicate_keys else 0,
        partition_safety_by_split=(
            {split_name: "heldout_safe" for split_name in split_counts}
            if not duplicate_keys and not row_drift and not suppress_split_counts
            else {}
        ),
        state_role_by_split=(
            {split_name: "heldout_safe_final_fit" for split_name in split_counts}
            if not duplicate_keys and not row_drift and not suppress_split_counts
            else {}
        ),
        target_access_audit=target_access_audit,
        upstream_artifacts=(
            UpstreamArtifactRef(
                artifact_kind="sidecar_state",
                artifact_id="fixture_sidecar_state_v1",
                artifact_fingerprint="fixture_state_fp",
            ),
        ),
        artifact_fingerprint=_feature_sidecar_frame_fingerprint(
            recipe_payload=recipe_payload,
            score_corpus_ref=score_corpus_ref,
            sidecar_frame_id=sidecar_frame_id,
            materialization_mode="heldout_safe_transform",
            row_count=len(sidecar_frame),
            split_counts=manifest_split_counts,
            frame=sidecar_frame,
            target_access_audit=target_access_audit,
        ),
        producer=sample_producer(),
    )
    write_manifest(
        manifest,
        sidecar_frame_manifest_path(
            fixture.dataset_id,
            sidecar_frame_id,
            ml_lab_root=fixture.ml_lab_root,
        ),
    )
    if write_package_manifest:
        package_id = _feature_sidecar_package_id(sidecar_frame_id)
        frame_key = sidecar_frame_artifact_id(fixture.dataset_id, sidecar_frame_id)
        package_manifest = SidecarPackageManifest(
            sidecar_package_id=package_id,
            required_sidecar_recipe_ids=(manifest.sidecar_recipe_id,),
            required_sidecar_state_refs=(state_ref,),
            required_sidecar_frame_refs=(
                SidecarFrameRef(
                    dataset_id=fixture.dataset_id,
                    sidecar_frame_id=sidecar_frame_id,
                    artifact_fingerprint=manifest.artifact_fingerprint,
                    manifest_path=(
                        f"dev/ml_lab/datasets/{fixture.dataset_id}/sidecars/"
                        f"{sidecar_frame_id}/manifest.json"
                    ),
                ),
            ),
            expected_output_schemas={frame_key: manifest.output_columns},
            expected_materialization_modes={
                frame_key: manifest.materialization_mode,
            },
            package_validation_status=package_validation_status,  # type: ignore[arg-type]
            required_package_kind="scorer",
            validation_reason=(
                "Fixture package blocked."
                if package_validation_status == "blocked"
                else None
            ),
            validation_blockers=(
                ("FIXTURE_BLOCKED",) if package_validation_status == "blocked" else ()
            ),
            validation_evidence_kind="seeded_holdout",
            semantic_contract_refs=("fixture_semantic_contract_v1",),
            upstream_artifacts=(
                UpstreamArtifactRef(
                    artifact_kind="sidecar_state",
                    artifact_id="fixture_sidecar_state_v1",
                    artifact_fingerprint="fixture_state_fp",
                ),
                UpstreamArtifactRef(
                    artifact_kind="sidecar_frame",
                    artifact_id=frame_key,
                    artifact_fingerprint=manifest.artifact_fingerprint,
                ),
                UpstreamArtifactRef(
                    artifact_kind="semantic_contract",
                    artifact_id="fixture_semantic_contract_v1",
                    artifact_fingerprint="fixture_semantic_fp",
                ),
            ),
            artifact_fingerprint="pending_package_fingerprint",
            producer=_sample_sidecar_package_producer(),
        )
        package_manifest = package_manifest.model_copy(
            update={
                "artifact_fingerprint": sidecar_package_manifest_fingerprint(
                    package_manifest
                )
            }
        )
        write_manifest(
            package_manifest,
            sidecar_package_manifest_path(
                package_id,
                ml_lab_root=fixture.ml_lab_root,
            ),
        )


def _write_feature_sidecar_recipe_spec(
    fixture: BootstrapFixture,
    *,
    output_column: str,
    join_keys: tuple[str, ...],
) -> dict[str, object]:
    """Write the sidecar recipe spec needed to validate fixture fingerprints."""

    payload: dict[str, object] = {
        "schema_version": "v1",
        "sidecar_recipe_id": "fixture_sidecar_recipe_v1",
        "title": "Fixture Sidecar Recipe V1",
        "recipe_kind": "deterministic_transform",
        "implementation": {
            "module": "dev.ml_lab.lib.sidecars.recipes",
            "fit_function": "fit_mean_centered_score",
            "transform_function": "transform_mean_centered_score",
        },
        "cutoff_minutes": 15,
        "row_grain": "pool_address_split",
        "join_keys": list(join_keys),
        "input_columns": ["pool_age_seconds", "liquidity_usd", "volume_15s"],
        "forbidden_transform_columns": ["target_signal", "r_realizable"],
        "target_dependency": "none",
        "output_columns": [{"name": output_column, "kind": "score"}],
        "promotion_status_floor": "recipe_backed",
    }
    recipe_path = (
        fixture.ml_lab_root
        / "specs"
        / "sidecar_recipes"
        / "fixture_sidecar_recipe_v1.yaml"
    )
    recipe_path.parent.mkdir(parents=True, exist_ok=True)
    recipe_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return payload


def _sample_sidecar_package_producer() -> ProducerCodeManifest:
    """Return a package-validator-shaped producer for feature-frame fixtures."""

    return ProducerCodeManifest(
        entrypoint_path="dev/ml_lab/scripts/validate_sidecar_package.py",
        resolved_file_paths=(
            "dev/ml_lab/lib/sidecar_packages.py",
            "dev/ml_lab/scripts/validate_sidecar_package.py",
        ),
        producer_code_fingerprint="package_validator_fp_v1",
    )


def _feature_sidecar_frame_fingerprint(
    *,
    recipe_payload: dict[str, object],
    score_corpus_ref: SidecarCorpusRef,
    sidecar_frame_id: str,
    materialization_mode: str,
    row_count: int,
    split_counts: dict[str, int],
    frame: pd.DataFrame,
    target_access_audit: TargetAccessAudit,
) -> str:
    """Return the expected fixture sidecar-frame artifact fingerprint."""

    recipe = SidecarRecipeSpec.model_validate(recipe_payload)
    data_fingerprint = hashlib.sha256(
        frame.to_json(orient="records", double_precision=12).encode("utf-8")
    ).hexdigest()
    return semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=recipe.normalized_payload(),
            upstream_artifact_fingerprints={
                "sidecar_state:fixture_sidecar_state_v1": "fixture_state_fp",
            },
            execution_parameters={
                "artifact_kind": "sidecar_frame",
                "sidecar_frame_id": sidecar_frame_id,
                "materialization_mode": materialization_mode,
                "score_corpus_ref": score_corpus_ref.model_dump(
                    mode="json",
                    exclude_none=True,
                ),
                "row_count": row_count,
                "split_counts": split_counts,
                "data_fingerprint": data_fingerprint,
                "target_access_audit": target_access_audit.model_dump(
                    mode="json",
                    exclude_none=True,
                ),
            },
            producer_code_fingerprint=sample_producer().producer_code_fingerprint,
        )
    )


def _write_sidecar_feature_spec(
    fixture: BootstrapFixture,
    *,
    feature_frame_id: str,
    sidecar_frame_id: str,
    sidecar_output_column: str,
    imputation: str = "none",
    join_keys: tuple[str, ...] = ("pool_address", "split"),
) -> Path:
    """Write a feature spec that declares a sidecar-frame input."""

    spec_path = fixture.ml_lab_root / "specs" / "features" / f"{feature_frame_id}.yaml"
    spec_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": "v1",
        "feature_frame_id": feature_frame_id,
        "title": f"{feature_frame_id} Fixture",
        "dataset_id": fixture.dataset_id,
        "export_id": fixture.export_id,
        "representation_ids": [fixture.representation_id],
        "cutoff": "t15",
        "feature_columns": [
            {
                "name": "pool_age_seconds",
                "source": fixture.representation_id,
            },
            {
                "name": "liquidity_usd",
                "source": fixture.representation_id,
            },
            {
                "name": "volume_15s",
                "source": fixture.representation_id,
            },
        ],
        "sidecar_frame_inputs": [
            {
                "sidecar_frame_id": sidecar_frame_id,
                "sidecar_package_id": _feature_sidecar_package_id(sidecar_frame_id),
                "join_keys": list(join_keys),
                "required_output_columns": [sidecar_output_column],
            }
        ],
        "preprocessing": {
            "normalize": False,
            "imputation": imputation,
            "fit_on_train_only": True,
        },
    }
    spec_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return spec_path


def _feature_sidecar_package_id(sidecar_frame_id: str) -> str:
    """Return the fixture package ID for one sidecar frame."""

    return f"{sidecar_frame_id}_package_v1"
