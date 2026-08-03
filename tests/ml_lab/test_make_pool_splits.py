"""Tests for the Run 3b split materialization entrypoint."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from dev.ml_lab.lib.artifacts import read_manifest
from dev.ml_lab.lib.bootstrap_common import (
    RAW_POOL_METADATA_TABLE,
    RAW_POOL_MEMBERSHIP_TABLE,
    write_parquet_dataframe,
)
from dev.ml_lab.lib.manifests import SplitManifest
from dev.ml_lab.lib.paths import (
    dataset_export_table_file_path,
    split_data_path,
    split_manifest_path,
)
from dev.ml_lab.lib.splits import (
    SplitMaterializationError,
    make_pool_splits_from_spec_file,
)
from dev.ml_lab.scripts.freeze_dataset import main as freeze_dataset_main
from dev.ml_lab.scripts.make_pool_splits import main as make_pool_splits_main
from dev.ml_lab.scripts.materialize_dense_grid import (
    main as materialize_dense_grid_main,
)
from dev.ml_lab.scripts.materialize_label_view import (
    main as materialize_label_view_main,
)
from tests.ml_lab.bootstrap_test_helpers import build_bootstrap_fixture
from tests.ml_lab.bootstrap_test_helpers import set_fixture_pool_created_times


def _bootstrap_label_view(fixture) -> None:
    """Freeze the fixture dataset, dense grid, and label view."""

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


def _bootstrap_export_only(fixture) -> None:
    """Freeze the fixture dataset without label or feature materialization."""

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


def _write_temporal_split_spec(
    fixture, *, split_id: str = "pool_split_temporal_v1"
) -> Path:
    """Write a fixture chronological split spec."""

    path = fixture.ml_lab_root / "specs" / "splits" / f"{split_id}.yaml"
    path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Fixture Temporal Pool Split",
                f"split_id: {split_id}",
                f"dataset_id: {fixture.dataset_id}",
                f"export_id: {fixture.export_id}",
                "group_key: pool_address",
                "assignment_policy: chronological_cut",
                "partitions:",
                "  - name: train",
                "  - name: validation",
                "  - name: test",
                "temporal:",
                "  timestamp_source:",
                "    source_kind: raw_table",
                "    table_name: pool_metadata",
                "    column: created_time",
                "    join_key: pool_address",
                "  boundary_policy:",
                "    mode: fixed_utc",
                "    boundaries:",
                "      - partition: train",
                "        end_exclusive_utc: '2026-01-03T00:00:00Z'",
                "      - partition: validation",
                "        end_exclusive_utc: '2026-01-05T00:00:00Z'",
                "      - partition: test",
                "        end_exclusive_utc:",
                "    minimum_partition_counts:",
                "      train: 1",
                "      validation: 1",
                "      test: 1",
                "  null_timestamp_policy: fail",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return path


def _metadata_path(fixture) -> Path:
    """Return the fixture frozen pool metadata table path."""

    return dataset_export_table_file_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        RAW_POOL_METADATA_TABLE,
        ml_lab_root=fixture.ml_lab_root,
    )


def _membership_path(fixture) -> Path:
    """Return the fixture frozen pool membership table path."""

    return dataset_export_table_file_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        RAW_POOL_MEMBERSHIP_TABLE,
        ml_lab_root=fixture.ml_lab_root,
    )


def test_make_pool_splits_materializes_deterministic_pool_assignments(
    tmp_path: Path,
) -> None:
    """Split materialization should stay pool-granular and deterministic."""

    fixture_a = build_bootstrap_fixture(tmp_path / "run_a")
    fixture_b = build_bootstrap_fixture(tmp_path / "run_b")
    _bootstrap_label_view(fixture_a)
    _bootstrap_label_view(fixture_b)

    for fixture in (fixture_a, fixture_b):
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

    manifest = read_manifest(
        split_manifest_path(
            fixture_a.dataset_id,
            fixture_a.split_id,
            ml_lab_root=fixture_a.ml_lab_root,
        )
    )
    assert isinstance(manifest, SplitManifest)
    assert manifest.group_key == "pool_address"
    assert manifest.assignment_policy == "seeded_hash_ratio"
    assert manifest.validation_evidence_kind == "seeded_holdout"
    assert manifest.deterministic_policy == "seeded_hash_bucket"
    assert manifest.stratify_fields == ("scam_flag",)
    assert sum(manifest.partition_counts.values()) == 3

    assignments_a = pd.read_parquet(
        split_data_path(
            fixture_a.dataset_id,
            fixture_a.split_id,
            ml_lab_root=fixture_a.ml_lab_root,
        )
    ).sort_values("pool_address")
    assignments_b = pd.read_parquet(
        split_data_path(
            fixture_b.dataset_id,
            fixture_b.split_id,
            ml_lab_root=fixture_b.ml_lab_root,
        )
    ).sort_values("pool_address")

    assert assignments_a["pool_address"].tolist() == sorted(
        [fixture_a.pool_alpha, fixture_a.pool_beta, fixture_a.pool_gamma]
    )
    assert (
        assignments_a["group_value"].tolist() == assignments_a["pool_address"].tolist()
    )
    assert assignments_a["pool_address"].is_unique
    alpha_assignment = assignments_a.loc[
        assignments_a["pool_address"] == fixture_a.pool_alpha,
        "split",
    ]
    assert alpha_assignment.tolist() == ["train"]
    pd.testing.assert_frame_equal(
        assignments_a.reset_index(drop=True),
        assignments_b.reset_index(drop=True),
    )


def test_make_pool_splits_rejects_mismatched_pinned_label_view_override(
    tmp_path: Path,
) -> None:
    """Split specs with pinned label views should reject mismatched overrides."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_label_view(fixture)

    alternate_label_spec_path = (
        fixture.ml_lab_root / "specs" / "labels" / "alt_label_v1.yaml"
    )
    alternate_label_spec_path.write_text(
        fixture.label_spec_path.read_text(encoding="utf-8").replace(
            f"label_view_id: {fixture.label_view_id}",
            "label_view_id: alt_label_v1",
        ),
        encoding="utf-8",
    )
    assert (
        materialize_label_view_main(
            [
                "--label-spec",
                str(alternate_label_spec_path),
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

    with pytest.raises(
        SplitMaterializationError,
        match="does not match split spec",
    ):
        make_pool_splits_from_spec_file(
            fixture.split_spec_path,
            dataset_id=fixture.dataset_id,
            export_id=fixture.export_id,
            label_view_id="alt_label_v1",
            ml_lab_root=fixture.ml_lab_root,
        )


def test_make_pool_splits_supports_unstratified_label_free_mode(
    tmp_path: Path,
) -> None:
    """Split materialization should allow label-free runs when stratification is absent."""

    fixture = build_bootstrap_fixture(tmp_path)

    original_text = fixture.split_spec_path.read_text(encoding="utf-8")
    fixture.split_spec_path.write_text(
        original_text.replace("stratify_fields:\n  - scam_flag\n", "").replace(
            f"label_view_id: {fixture.label_view_id}\n",
            "",
        ),
        encoding="utf-8",
    )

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
        make_pool_splits_main(
            [
                "--split-spec",
                str(fixture.split_spec_path),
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

    assignments = pd.read_parquet(
        split_data_path(
            fixture.dataset_id,
            fixture.split_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert "stratum_key" in assignments.columns
    assert set(assignments["stratum_key"]) == {"__all__"}


def test_make_pool_splits_materializes_temporal_holdout_evidence(
    tmp_path: Path,
) -> None:
    """Chronological splits should prove fixed-UTC temporal holdout evidence."""

    fixture = build_bootstrap_fixture(tmp_path)
    set_fixture_pool_created_times(
        fixture,
        {
            fixture.pool_alpha: "2026-01-02T23:59:59+00:00",
            fixture.pool_beta: "2026-01-03T00:00:00+00:00",
            fixture.pool_gamma: "2026-01-05T00:00:00+00:00",
        },
    )
    temporal_spec_path = _write_temporal_split_spec(fixture)
    _bootstrap_export_only(fixture)

    assert (
        make_pool_splits_main(
            [
                "--split-spec",
                str(temporal_spec_path),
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

    assignments = pd.read_parquet(
        split_data_path(
            fixture.dataset_id,
            "pool_split_temporal_v1",
            ml_lab_root=fixture.ml_lab_root,
        )
    ).sort_values("pool_address")
    assert assignments.loc[
        assignments["pool_address"] == fixture.pool_alpha,
        "split",
    ].tolist() == ["train"]
    assert assignments.loc[
        assignments["pool_address"] == fixture.pool_beta,
        "split",
    ].tolist() == ["validation"]
    assert assignments.loc[
        assignments["pool_address"] == fixture.pool_gamma,
        "split",
    ].tolist() == ["test"]
    assert assignments.loc[
        assignments["pool_address"] == fixture.pool_beta,
        "assignment_timestamp_utc",
    ].tolist() == ["2026-01-03T00:00:00Z"]
    assert set(assignments["assignment_policy"]) == {"chronological_cut"}

    manifest = read_manifest(
        split_manifest_path(
            fixture.dataset_id,
            "pool_split_temporal_v1",
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert isinstance(manifest, SplitManifest)
    assert manifest.assignment_policy == "chronological_cut"
    assert manifest.validation_evidence_kind == "temporal_holdout"
    assert manifest.deterministic_policy == "fixed_utc_chronological_cut"
    assert manifest.timestamp_source is not None
    assert manifest.timestamp_source.source_ref == "raw.pool_metadata.created_time"
    assert manifest.null_timestamp_policy == "fail"
    assert manifest.null_timestamp_count == 0
    assert manifest.malformed_timestamp_count == 0
    assert manifest.excluded_count == 0
    assert manifest.assignment_payload_fingerprint is not None
    assert manifest.target_free_assignment_audit is not None
    assert manifest.target_free_assignment_audit.passed is True
    assert manifest.target_free_assignment_audit.loaded_label_sources == ()
    assert manifest.target_free_assignment_audit.loaded_target_sources == ()
    assert manifest.target_free_assignment_audit.loaded_research_view_sources == ()
    assert manifest.partition_time_ranges["train"].row_count == 1
    assert manifest.partition_counts == {"train": 1, "validation": 1, "test": 1}


def test_make_pool_splits_rejects_label_view_for_temporal_specs(
    tmp_path: Path,
) -> None:
    """The CLI should fail closed instead of loading labels for temporal assignment."""

    fixture = build_bootstrap_fixture(tmp_path)
    temporal_spec_path = _write_temporal_split_spec(fixture)
    _bootstrap_export_only(fixture)

    with pytest.raises(SystemExit) as exc_info:
        make_pool_splits_main(
            [
                "--split-spec",
                str(temporal_spec_path),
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
    assert exc_info.value.code == 2


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        ("null", "null created_time"),
        ("malformed", "malformed created_time"),
        ("duplicate", "duplicate pool_address rows"),
        ("missing", "missing pool_metadata created_time rows"),
    ],
)
def test_make_pool_splits_temporal_timestamp_fail_closed(
    tmp_path: Path,
    mutation: str,
    message: str,
) -> None:
    """Temporal assignment should reject unusable frozen metadata timestamps."""

    fixture = build_bootstrap_fixture(tmp_path)
    set_fixture_pool_created_times(
        fixture,
        {
            fixture.pool_alpha: "2026-01-02T23:59:59+00:00",
            fixture.pool_beta: "2026-01-03T00:00:00+00:00",
            fixture.pool_gamma: "2026-01-05T00:00:00+00:00",
        },
    )
    temporal_spec_path = _write_temporal_split_spec(fixture)
    _bootstrap_export_only(fixture)

    metadata = pd.read_parquet(_metadata_path(fixture))
    if mutation == "null":
        metadata.loc[metadata["pool_address"] == fixture.pool_alpha, "created_time"] = (
            None
        )
    elif mutation == "malformed":
        metadata.loc[
            metadata["pool_address"] == fixture.pool_alpha,
            "created_time",
        ] = "not-a-timestamp"
    elif mutation == "duplicate":
        metadata = pd.concat([metadata, metadata.iloc[[0]]], ignore_index=True)
    elif mutation == "missing":
        metadata = metadata.loc[metadata["pool_address"] != fixture.pool_beta].copy()
    write_parquet_dataframe(metadata, _metadata_path(fixture))

    with pytest.raises(SplitMaterializationError, match=message):
        make_pool_splits_from_spec_file(
            temporal_spec_path,
            dataset_id=fixture.dataset_id,
            export_id=fixture.export_id,
            ml_lab_root=fixture.ml_lab_root,
        )


def test_make_pool_splits_temporal_membership_duplicates_fail_closed(
    tmp_path: Path,
) -> None:
    """Temporal assignment must not silently dedupe frozen membership rows."""

    fixture = build_bootstrap_fixture(tmp_path)
    set_fixture_pool_created_times(
        fixture,
        {
            fixture.pool_alpha: "2026-01-02T23:59:59+00:00",
            fixture.pool_beta: "2026-01-03T00:00:00+00:00",
            fixture.pool_gamma: "2026-01-05T00:00:00+00:00",
        },
    )
    temporal_spec_path = _write_temporal_split_spec(fixture)
    _bootstrap_export_only(fixture)
    membership = pd.read_parquet(_membership_path(fixture))
    write_parquet_dataframe(
        pd.concat([membership, membership.iloc[[0]]], ignore_index=True),
        _membership_path(fixture),
    )

    with pytest.raises(
        SplitMaterializationError,
        match="duplicate pool_address rows",
    ):
        make_pool_splits_from_spec_file(
            temporal_spec_path,
            dataset_id=fixture.dataset_id,
            export_id=fixture.export_id,
            ml_lab_root=fixture.ml_lab_root,
        )
