"""Tests for the Run 3a dense-grid materialization entrypoint."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from dev.ml_lab.lib.artifacts import read_manifest
from dev.ml_lab.lib.bootstrap_common import RAW_POOL_TIMESERIES_TABLE
from dev.ml_lab.lib.manifests import DerivedRepresentationManifest
from dev.ml_lab.lib.paths import (
    dataset_export_table_partition_path,
    representation_manifest_path,
    representation_pool_data_path,
)
from dev.ml_lab.scripts.freeze_dataset import main as freeze_dataset_main
from dev.ml_lab.scripts.materialize_dense_grid import (
    main as materialize_dense_grid_main,
)
from tests.ml_lab.bootstrap_test_helpers import build_bootstrap_fixture


def test_materialize_dense_grid_consumes_only_the_frozen_export(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Dense-grid materialization should stay offline once the export exists."""

    fixture = build_bootstrap_fixture(tmp_path)

    freeze_exit_code = freeze_dataset_main(
        [
            "--dataset-spec",
            str(fixture.dataset_spec_path),
            "--ml-lab-root",
            str(fixture.ml_lab_root),
        ]
    )
    assert freeze_exit_code == 0

    alpha_timeseries_path = dataset_export_table_partition_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        RAW_POOL_TIMESERIES_TABLE,
        fixture.pool_alpha,
        ml_lab_root=fixture.ml_lab_root,
    )
    alpha_timeseries = pd.read_parquet(alpha_timeseries_path)
    alpha_timeseries["buy_volume_15s_usd"] = None
    alpha_timeseries["sell_volume_15s_usd"] = None
    alpha_timeseries.to_parquet(alpha_timeseries_path, index=False)

    def _fail_live_boundary(*args, **kwargs):
        raise AssertionError(
            "dense-grid materialization must not reopen the source bundle"
        )

    monkeypatch.setattr(
        "dev.ml_lab.lib.dataset_freeze.resolve_local_backfill_source_bundle",
        _fail_live_boundary,
    )

    exit_code = materialize_dense_grid_main(
        [
            "--dataset",
            fixture.dataset_id,
            "--export",
            fixture.export_id,
            "--ml-lab-root",
            str(fixture.ml_lab_root),
        ]
    )
    assert exit_code == 0

    manifest = read_manifest(
        representation_manifest_path(
            fixture.dataset_id,
            fixture.export_id,
            fixture.representation_id,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert isinstance(manifest, DerivedRepresentationManifest)
    assert manifest.source_export_id == fixture.export_id
    assert manifest.build_parameters["cadence_seconds"] == 15
    assert manifest.build_parameters["fill_policy"] == "locf_liquidity"
    assert manifest.build_parameters["row_count"] == 9

    alpha_dense_grid = pd.read_parquet(
        representation_pool_data_path(
            fixture.dataset_id,
            fixture.export_id,
            fixture.representation_id,
            fixture.pool_alpha,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert "liquidity_usd_locf" in alpha_dense_grid.columns
    assert "buy_volume_15s_usd" in alpha_dense_grid.columns
    assert "sell_volume_15s_usd" in alpha_dense_grid.columns
    assert "baseline_minutes" in alpha_dense_grid.columns
    assert alpha_dense_grid["cadence_seconds"].nunique() == 1
    assert alpha_dense_grid["cadence_seconds"].iloc[0] == 15
    assert pd.isna(alpha_dense_grid["liquidity_usd_locf"].iloc[0])
    assert alpha_dense_grid["liquidity_usd_locf"].iloc[1:].tolist() == [
        4000.0,
        6000.0,
        6000.0,
    ]
    assert alpha_dense_grid["buy_volume_15s_usd"].tolist() == [0.0, 30.0, 70.0, 50.0]
    assert alpha_dense_grid["sell_volume_15s_usd"].tolist() == [0.0, 20.0, 50.0, 30.0]

    gamma_dense_grid = pd.read_parquet(
        representation_pool_data_path(
            fixture.dataset_id,
            fixture.export_id,
            fixture.representation_id,
            fixture.pool_gamma,
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert gamma_dense_grid["has_baseline_multiple"].sum() == 0
