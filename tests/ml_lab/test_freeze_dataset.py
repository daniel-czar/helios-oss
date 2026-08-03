"""Tests for the Run 3a dataset freeze entrypoint."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from dev.ml_lab.lib.artifacts import read_manifest
from dev.ml_lab.lib.bootstrap_common import (
    CURATED_TRAINING_LABELS_TABLE,
    RAW_AUTO_LABELS_TABLE,
    RAW_POOL_MEMBERSHIP_TABLE,
    RAW_POOL_METADATA_TABLE,
    RAW_POOL_TIMESERIES_TABLE,
    RAW_WINDOWS_GRID_TABLE,
)
from dev.ml_lab.lib.manifests import DatasetExportManifest
from dev.ml_lab.lib.paths import (
    dataset_export_manifest_path,
    dataset_export_membership_oracle_copy_path,
    dataset_export_source_provenance_path,
    dataset_export_table_file_path,
    dataset_export_table_partition_path,
)
from dev.ml_lab.scripts.freeze_dataset import main as freeze_dataset_main
from tests.ml_lab.bootstrap_test_helpers import build_bootstrap_fixture


def test_freeze_dataset_exports_manifest_and_phase_2_data_paths(
    tmp_path: Path,
) -> None:
    """Run 3a freeze should land all outputs on the canonical export contract."""

    fixture = build_bootstrap_fixture(tmp_path)

    exit_code = freeze_dataset_main(
        [
            "--dataset-spec",
            str(fixture.dataset_spec_path),
            "--ml-lab-root",
            str(fixture.ml_lab_root),
        ]
    )

    assert exit_code == 0

    manifest = read_manifest(
        dataset_export_manifest_path(
            fixture.dataset_id,
            fixture.export_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert isinstance(manifest, DatasetExportManifest)
    assert manifest.dataset_id == fixture.dataset_id
    assert manifest.export_id == fixture.export_id
    assert manifest.row_counts[RAW_POOL_MEMBERSHIP_TABLE] == 3
    assert manifest.row_counts[RAW_POOL_METADATA_TABLE] == 3
    assert manifest.row_counts[RAW_AUTO_LABELS_TABLE] == 3
    assert manifest.row_counts[RAW_WINDOWS_GRID_TABLE] == 9
    assert manifest.row_counts[RAW_POOL_TIMESERIES_TABLE] == 6
    assert manifest.row_counts[CURATED_TRAINING_LABELS_TABLE] == 3
    assert (
        manifest.source_provenance["source_bundle_kind"]
        == "local_backfill_visual_charts"
    )

    membership_copy = dataset_export_membership_oracle_copy_path(
        fixture.dataset_id,
        fixture.export_id,
        ml_lab_root=fixture.ml_lab_root,
    )
    assert membership_copy.exists()
    assert membership_copy.read_text(
        encoding="utf-8"
    ) == fixture.membership_oracle_path.read_text(encoding="utf-8")

    provenance_path = dataset_export_source_provenance_path(
        fixture.dataset_id,
        fixture.export_id,
        ml_lab_root=fixture.ml_lab_root,
    )
    provenance_payload = json.loads(provenance_path.read_text(encoding="utf-8"))
    assert provenance_payload["source_file_count"] >= 1
    assert provenance_payload["membership_oracle_source_path"].endswith(
        "pool_list_fixture.csv"
    )
    assert provenance_payload["same_slot_replay_reference_path"].endswith(
        "same_slot_replay_reference.csv"
    )
    assert provenance_payload["r_realizable_reference_path"].endswith(
        "pool_list_fixture_r_realizable.csv"
    )
    assert provenance_payload["training_labels_reference_path"].endswith(
        "pool_list_fixture_training_labels.csv"
    )
    assert provenance_payload["missing_windows_grid_pools"] == []
    assert provenance_payload["missing_pool_timeseries_pools"] == []

    membership_frame = pd.read_parquet(
        dataset_export_table_file_path(
            fixture.dataset_id,
            fixture.export_id,
            "raw",
            RAW_POOL_MEMBERSHIP_TABLE,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert membership_frame["pool_address"].tolist() == [
        fixture.pool_alpha,
        fixture.pool_beta,
        fixture.pool_gamma,
    ]

    metadata_frame = pd.read_parquet(
        dataset_export_table_file_path(
            fixture.dataset_id,
            fixture.export_id,
            "raw",
            RAW_POOL_METADATA_TABLE,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert sorted(metadata_frame["pool_address"].tolist()) == sorted(
        [fixture.pool_alpha, fixture.pool_beta, fixture.pool_gamma]
    )

    auto_labels_frame = pd.read_parquet(
        dataset_export_table_file_path(
            fixture.dataset_id,
            fixture.export_id,
            "raw",
            RAW_AUTO_LABELS_TABLE,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert "same_slot_window_max_single_tx_usd" in auto_labels_frame.columns
    assert "same_slot_window_source" in auto_labels_frame.columns
    assert "same_slot_window_missing_reason" in auto_labels_frame.columns
    alpha_sidecar = auto_labels_frame.loc[
        auto_labels_frame["pool_address"] == fixture.pool_alpha
    ].iloc[0]
    assert float(alpha_sidecar["same_slot_window_max_single_tx_usd"]) == 0.0
    assert (
        alpha_sidecar["same_slot_window_source"]
        == "discovery_slot_window_single_tx_max_v1"
    )
    assert alpha_sidecar["same_slot_window_missing_reason"] == ""

    alpha_windows = pd.read_parquet(
        dataset_export_table_partition_path(
            fixture.dataset_id,
            fixture.export_id,
            "raw",
            RAW_WINDOWS_GRID_TABLE,
            fixture.pool_alpha,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert alpha_windows["pool_address"].nunique() == 1
    assert alpha_windows["pool_address"].iloc[0] == fixture.pool_alpha
    assert alpha_windows["buy_volume_usd"].tolist() == [0.0, 30.0, 70.0, 50.0]
    assert alpha_windows["sell_volume_usd"].tolist() == [0.0, 20.0, 50.0, 30.0]

    beta_timeseries = pd.read_parquet(
        dataset_export_table_partition_path(
            fixture.dataset_id,
            fixture.export_id,
            "raw",
            RAW_POOL_TIMESERIES_TABLE,
            fixture.pool_beta,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert beta_timeseries["liquidity_usd"].tolist() == [1000.0, 1200.0]
