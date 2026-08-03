"""Tests for export-scoped target-matrix materialization."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from dev.ml_lab.lib.artifacts import read_manifest, write_manifest
from dev.ml_lab.lib.manifests import DatasetExportManifest, TargetMatrixManifest
from dev.ml_lab.lib.paths import (
    dataset_export_manifest_path,
    dataset_export_table_file_path,
    dataset_export_table_partition_path,
    target_matrix_data_path,
    target_matrix_manifest_path,
)
from dev.ml_lab.lib.targets import TargetMatrixMaterializationError
from dev.ml_lab.scripts.freeze_dataset import main as freeze_dataset_main
from dev.ml_lab.scripts.materialize_target_matrix import (
    main as materialize_target_matrix_main,
)
from tests.ml_lab.bootstrap_test_helpers import build_bootstrap_fixture

REPO_ROOT = Path(__file__).resolve().parents[2]


def _recipe_path() -> Path:
    """Return the checked-in canonical target-recipe source path."""

    return (
        REPO_ROOT
        / "dev"
        / "ml_lab"
        / "spec_sources"
        / "target_recipes"
        / "r_realizable_60s_v1.yaml"
    )


def _bootstrap_export(fixture) -> None:
    """Freeze the synthetic fixture dataset into canonical raw export tables."""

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


def _mark_export_as_prod_dense(fixture) -> None:
    """Rewrite fixture export provenance to exercise prod-dense target alignment."""

    manifest_path = dataset_export_manifest_path(
        fixture.dataset_id,
        fixture.export_id,
        ml_lab_root=fixture.ml_lab_root,
    )
    manifest = read_manifest(manifest_path)
    assert isinstance(manifest, DatasetExportManifest)
    source_provenance = dict(manifest.source_provenance)
    source_provenance["source_bundle_kind"] = "prod_db_dense_15s_v1"
    source_provenance["closed_window_source"] = "volume_windows_15s"
    source_provenance["state_source"] = "pool_timeseries"
    source_provenance["state_join_policy"] = "asof_lte_window_end"
    write_manifest(
        manifest.model_copy(update={"source_provenance": source_provenance}),
        manifest_path,
    )


def _materialize_and_load_target_matrix(
    fixture,
) -> tuple[TargetMatrixManifest, pd.DataFrame]:
    """Materialize the canonical target recipe and return its manifest plus data."""

    exit_code = materialize_target_matrix_main(
        [
            "--target-recipe",
            str(_recipe_path()),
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
        target_matrix_manifest_path(
            fixture.dataset_id,
            fixture.export_id,
            "r_realizable_60s_v1",
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert isinstance(manifest, TargetMatrixManifest)
    target_frame = pd.read_parquet(
        target_matrix_data_path(
            fixture.dataset_id,
            fixture.export_id,
            "r_realizable_60s_v1",
            ml_lab_root=fixture.ml_lab_root,
        )
    ).set_index("pool_address")
    return manifest, target_frame


def _shift_alpha_timeseries_timestamps(fixture, *, seconds: int) -> None:
    """Shift alpha pool_timeseries timestamps by a fixed number of seconds."""

    alpha_timeseries_path = dataset_export_table_partition_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        "pool_timeseries",
        fixture.pool_alpha,
        ml_lab_root=fixture.ml_lab_root,
    )
    timeseries = pd.read_parquet(alpha_timeseries_path)
    timeseries["timestamp"] = pd.to_datetime(
        timeseries["timestamp"],
        utc=True,
        format="mixed",
    ) + pd.Timedelta(seconds=seconds)
    timeseries.to_parquet(alpha_timeseries_path, index=False)


def _append_alpha_duplicate_timeseries_timestamp(fixture) -> None:
    """Append a duplicate alpha pool_timeseries timestamp."""

    alpha_timeseries_path = dataset_export_table_partition_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        "pool_timeseries",
        fixture.pool_alpha,
        ml_lab_root=fixture.ml_lab_root,
    )
    timeseries = pd.read_parquet(alpha_timeseries_path)
    timeseries["timestamp"] = pd.to_datetime(
        timeseries["timestamp"],
        utc=True,
        format="mixed",
    )
    duplicate = timeseries.iloc[[0]].copy()
    pd.concat([timeseries, duplicate], ignore_index=True).to_parquet(
        alpha_timeseries_path,
        index=False,
    )


def _drop_alpha_timeseries_seconds(fixture, seconds: set[int]) -> None:
    """Drop alpha pool_timeseries rows at the requested seconds from base time."""

    alpha_timeseries_path = dataset_export_table_partition_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        "pool_timeseries",
        fixture.pool_alpha,
        ml_lab_root=fixture.ml_lab_root,
    )
    timeseries = pd.read_parquet(alpha_timeseries_path)
    timestamps = pd.to_datetime(
        timeseries["timestamp"],
        utc=True,
        format="mixed",
    )
    base_timestamp = pd.Timestamp("2026-01-01T00:00:00Z")
    offset_seconds = (timestamps - base_timestamp).dt.total_seconds().astype(int)
    timeseries.loc[~offset_seconds.isin(seconds)].to_parquet(
        alpha_timeseries_path,
        index=False,
    )


def _extend_alpha_windows_to_second(fixture, *, max_second: int) -> None:
    """Extend alpha canonical windows after observed state rows stop."""

    alpha_windows_path = dataset_export_table_partition_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        "windows_15s_grid_source",
        fixture.pool_alpha,
        ml_lab_root=fixture.ml_lab_root,
    )
    windows = pd.read_parquet(alpha_windows_path)
    windows["window_end"] = pd.to_datetime(
        windows["window_end"],
        utc=True,
        format="mixed",
    )
    current_max_second = int(
        (
            windows["window_end"].max() - pd.Timestamp("2026-01-01T00:00:00Z")
        ).total_seconds()
    )
    base_timestamp = pd.Timestamp("2026-01-01T00:00:00Z")

    def _timestamp(second: int) -> str:
        return (base_timestamp + pd.Timedelta(seconds=second)).strftime(
            "%Y-%m-%d %H:%M:%S+00:00"
        )

    extra_rows = [
        {
            "pool_address": fixture.pool_alpha,
            "window_start": _timestamp(second - 15),
            "window_end": _timestamp(second),
            "swap_count": 0,
            "volume_usd": 0.0,
            "buy_volume_usd": 0.0,
            "sell_volume_usd": 0.0,
            "buy_volume_15s_usd": 0.0,
            "sell_volume_15s_usd": 0.0,
            "closing_price": 4.0,
            "price_base_per_token": 4.0,
            "multiple": 4.0,
            "price_unit": "USD/token",
        }
        for second in range(current_max_second + 15, max_second + 1, 15)
    ]
    if not extra_rows:
        return
    windows["window_end"] = windows["window_end"].dt.strftime("%Y-%m-%d %H:%M:%S+00:00")
    pd.concat([windows, pd.DataFrame(extra_rows)], ignore_index=True).to_parquet(
        alpha_windows_path,
        index=False,
    )


def _extend_alpha_inputs(fixture) -> None:
    """Add enough frozen raw rows for alpha to exercise the 1min and 2min cutoffs."""

    alpha_windows_path = dataset_export_table_partition_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        "windows_15s_grid_source",
        fixture.pool_alpha,
        ml_lab_root=fixture.ml_lab_root,
    )
    alpha_timeseries_path = dataset_export_table_partition_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        "pool_timeseries",
        fixture.pool_alpha,
        ml_lab_root=fixture.ml_lab_root,
    )
    windows = pd.read_parquet(alpha_windows_path)
    timeseries = pd.read_parquet(alpha_timeseries_path)

    price_by_second = {
        15: 1.0,
        30: 1.5,
        45: 3.0,
        60: 2.0,
        75: 2.1,
        90: 2.2,
        105: 2.3,
        120: 2.0,
        135: 4.0,
        150: 4.2,
        165: 4.1,
        180: 4.05,
        195: 4.0,
    }
    liquidity_by_second = {
        15: 4000.0,
        30: 4000.0,
        45: 6000.0,
        60: 6000.0,
        75: 6200.0,
        90: 6200.0,
        105: 6200.0,
        120: 6200.0,
        135: 6300.0,
        150: 6400.0,
        165: 6500.0,
        180: 6500.0,
        195: 6500.0,
    }
    base_timestamp = pd.Timestamp("2026-01-01T00:00:00Z")

    def _timestamp(second: int) -> str:
        return (base_timestamp + pd.Timedelta(seconds=second)).strftime(
            "%Y-%m-%d %H:%M:%S+00:00"
        )

    all_seconds = sorted(price_by_second)
    windows = pd.DataFrame(
        [
            {
                "pool_address": fixture.pool_alpha,
                "window_start": _timestamp(second - 15),
                "window_end": _timestamp(second),
                "swap_count": 1,
                "volume_usd": 100.0,
                "buy_volume_usd": 60.0,
                "sell_volume_usd": 40.0,
                "buy_volume_15s_usd": 60.0,
                "sell_volume_15s_usd": 40.0,
                "closing_price": price_by_second[second],
                "price_base_per_token": price_by_second[second],
                "multiple": price_by_second[second],
                "price_unit": "USD/token",
            }
            for second in all_seconds
        ]
    )
    timeseries_rows = []
    for index, second in enumerate(all_seconds, start=1):
        memecoin_price = price_by_second[second]
        timeseries_rows.append(
            {
                "pool_address": fixture.pool_alpha,
                "timestamp": _timestamp(second),
                "liquidity_usd": liquidity_by_second[second],
                "tx_count_15s": 1,
                "unique_traders_15s": 1,
                "unique_traders_24h": index,
                "volume_15s_usd": 100.0,
                "buy_volume_15s_usd": 60.0,
                "sell_volume_15s_usd": 40.0,
                "token1_price_vs_token2": 1.0 / memecoin_price,
                "token2_price_vs_token1": memecoin_price,
            }
        )
    timeseries = pd.DataFrame(timeseries_rows)
    windows.to_parquet(alpha_windows_path, index=False)
    timeseries.to_parquet(alpha_timeseries_path, index=False)


def _patch_beta_prices(fixture) -> None:
    """Add low-liquidity beta rows so the entry gate fails closed."""

    beta_timeseries_path = dataset_export_table_partition_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        "pool_timeseries",
        fixture.pool_beta,
        ml_lab_root=fixture.ml_lab_root,
    )
    base_timestamp = pd.Timestamp("2026-01-01T00:00:00Z")
    beta_timeseries = pd.DataFrame(
        [
            {
                "pool_address": fixture.pool_beta,
                "timestamp": (base_timestamp + pd.Timedelta(seconds=second)).strftime(
                    "%Y-%m-%d %H:%M:%S+00:00"
                ),
                "liquidity_usd": 1200.0,
                "tx_count_15s": 1,
                "unique_traders_15s": 1,
                "unique_traders_24h": index,
                "volume_15s_usd": 80.0,
                "buy_volume_15s_usd": 40.0,
                "sell_volume_15s_usd": 40.0,
                "token1_price_vs_token2": 1.0 / price,
                "token2_price_vs_token1": price,
            }
            for index, (second, price) in enumerate(
                [(15, 1.0), (30, 5.0), (45, 10.0), (60, 8.0), (75, 7.5)],
                start=1,
            )
        ]
    )
    beta_timeseries.to_parquet(beta_timeseries_path, index=False)


def _make_gamma_price_direction_unresolved(fixture) -> None:
    """Rewrite gamma metadata so no SOL-quoted price direction can be resolved."""

    metadata_path = dataset_export_table_file_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        "pool_metadata",
        ml_lab_root=fixture.ml_lab_root,
    )
    metadata = pd.read_parquet(metadata_path)
    metadata.loc[
        metadata["pool_address"] == fixture.pool_gamma,
        "token1_address",
    ] = "token_one_non_sol"
    metadata.loc[
        metadata["pool_address"] == fixture.pool_gamma,
        "token2_address",
    ] = "token_two_non_sol"
    metadata.to_parquet(metadata_path, index=False)


def _append_membership_only_pool(fixture, pool_address: str) -> None:
    """Append one membership-only pool to the frozen export."""

    membership_path = dataset_export_table_file_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        "pool_membership",
        ml_lab_root=fixture.ml_lab_root,
    )
    membership = pd.read_parquet(membership_path)
    membership = pd.concat(
        [membership, pd.DataFrame([{"pool_address": pool_address}])],
        ignore_index=True,
    )
    membership.to_parquet(membership_path, index=False)


def _append_null_membership_row(fixture) -> None:
    """Append one null membership row to the frozen export."""

    membership_path = dataset_export_table_file_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        "pool_membership",
        ml_lab_root=fixture.ml_lab_root,
    )
    membership = pd.read_parquet(membership_path)
    membership = pd.concat(
        [membership, pd.DataFrame([{"pool_address": None}])],
        ignore_index=True,
    )
    membership.to_parquet(membership_path, index=False)


def _append_duplicate_pool_metadata_row(fixture, pool_address: str) -> None:
    """Append a duplicate metadata row for one pool."""

    metadata_path = dataset_export_table_file_path(
        fixture.dataset_id,
        fixture.export_id,
        "raw",
        "pool_metadata",
        ml_lab_root=fixture.ml_lab_root,
    )
    metadata = pd.read_parquet(metadata_path)
    duplicate_rows = metadata.loc[metadata["pool_address"] == pool_address].copy()
    metadata = pd.concat([metadata, duplicate_rows], ignore_index=True)
    metadata.to_parquet(metadata_path, index=False)


def test_materialize_target_matrix_emits_full_membership_and_expected_targets(
    tmp_path: Path,
) -> None:
    """Target matrices should stay export-scoped and backfill missing membership rows."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_export(fixture)
    _extend_alpha_inputs(fixture)
    _patch_beta_prices(fixture)
    _make_gamma_price_direction_unresolved(fixture)
    _append_membership_only_pool(fixture, "pool_delta")

    exit_code = materialize_target_matrix_main(
        [
            "--target-recipe",
            str(_recipe_path()),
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
        target_matrix_manifest_path(
            fixture.dataset_id,
            fixture.export_id,
            "r_realizable_60s_v1",
            ml_lab_root=fixture.ml_lab_root,
        )
    )
    assert isinstance(manifest, TargetMatrixManifest)
    assert manifest.target_recipe_id == "r_realizable_60s_v1"
    assert manifest.output_columns == (
        "r_realizable_60s_at_1min",
        "r_realizable_60s_at_2min",
        "r_realizable_60s_at_5min",
        "r_realizable_60s_at_10min",
        "r_realizable_60s_at_15min",
    )
    assert manifest.membership_pool_count == 4
    assert manifest.target_input_alignment_policy == {
        "mode": "exact_pool_timeseries_subset_of_window_end_v1",
        "source_timestamp_column": "pool_timeseries.timestamp",
        "canonical_timestamp_column": "windows_15s_grid_source.window_end",
        "tolerance_seconds": 0.0,
    }
    assert tuple(ref.artifact_kind for ref in manifest.upstream_artifacts) == (
        "dataset_export",
    )
    assert manifest.all_null_reason_counts["unresolved_price_col"] == 1
    assert manifest.all_null_reason_counts["missing_pool_metadata"] == 1

    target_frame = pd.read_parquet(
        target_matrix_data_path(
            fixture.dataset_id,
            fixture.export_id,
            "r_realizable_60s_v1",
            ml_lab_root=fixture.ml_lab_root,
        )
    ).set_index("pool_address")

    assert list(target_frame.index) == [
        fixture.pool_alpha,
        fixture.pool_beta,
        fixture.pool_gamma,
        "pool_delta",
    ]
    assert target_frame.loc[
        fixture.pool_alpha, "r_realizable_60s_at_1min"
    ] == pytest.approx(2.1)
    assert target_frame.loc[
        fixture.pool_alpha, "r_realizable_60s_at_2min"
    ] == pytest.approx(2.1)
    assert pd.isna(target_frame.loc[fixture.pool_alpha, "r_realizable_60s_at_5min"])

    for pool_address in (fixture.pool_beta, fixture.pool_gamma, "pool_delta"):
        assert target_frame.loc[pool_address].isna().all()


def test_materialize_target_matrix_keeps_local_offset_mismatch_fail_closed(
    tmp_path: Path,
) -> None:
    """Non-prod exports should still require exact timestamp alignment."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_export(fixture)
    _extend_alpha_inputs(fixture)
    _shift_alpha_timeseries_timestamps(fixture, seconds=1)

    manifest, target_frame = _materialize_and_load_target_matrix(fixture)

    assert manifest.target_input_alignment_policy["mode"] == (
        "exact_pool_timeseries_subset_of_window_end_v1"
    )
    assert manifest.all_null_reason_counts["window_grid_mismatch"] == 1
    assert target_frame.loc[fixture.pool_alpha].isna().all()


def test_materialize_target_matrix_aligns_prod_dense_one_second_pre_window_offset(
    tmp_path: Path,
) -> None:
    """Prod dense target inputs may use fresh state just before window_end."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_export(fixture)
    _extend_alpha_inputs(fixture)
    _mark_export_as_prod_dense(fixture)
    _shift_alpha_timeseries_timestamps(fixture, seconds=-1)

    manifest, target_frame = _materialize_and_load_target_matrix(fixture)

    assert manifest.target_input_alignment_policy["mode"] == (
        "prod_dense_horizon_window_end_asof_lte_freshness_v1"
    )
    assert manifest.target_input_alignment_policy["target_horizon_minutes"] == 60.0
    assert manifest.target_input_alignment_policy["target_window_scope"] == (
        "created_time_lte_window_end_lte_created_time_plus_exit_at_inception_min"
    )
    assert manifest.target_input_alignment_policy["unmatched_dense_window_policy"] == (
        "drop_unmatched_after_alignment"
    )
    assert manifest.target_input_alignment_policy["freshness_tolerance_seconds"] == 15.0
    assert (
        manifest.target_input_alignment_policy["state_timestamp_relation_to_window_end"]
        == "timestamp_lte_window_end"
    )
    assert "window_grid_mismatch" not in manifest.all_null_reason_counts
    assert target_frame.loc[
        fixture.pool_alpha, "r_realizable_60s_at_1min"
    ] == pytest.approx(2.1)
    assert target_frame.loc[
        fixture.pool_alpha, "r_realizable_60s_at_2min"
    ] == pytest.approx(2.1)


def test_materialize_target_matrix_aligns_prod_dense_post_boundary_state_to_later_window(
    tmp_path: Path,
) -> None:
    """A +1s state row should align to the later canonical dense window."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_export(fixture)
    _extend_alpha_inputs(fixture)
    _mark_export_as_prod_dense(fixture)
    _shift_alpha_timeseries_timestamps(fixture, seconds=1)

    manifest, target_frame = _materialize_and_load_target_matrix(fixture)

    assert manifest.target_input_alignment_policy["mode"] == (
        "prod_dense_horizon_window_end_asof_lte_freshness_v1"
    )
    assert "pool_timeseries_window_alignment_out_of_tolerance" not in (
        manifest.all_null_reason_counts
    )
    assert target_frame.loc[
        fixture.pool_alpha, "r_realizable_60s_at_1min"
    ] == pytest.approx(1.4)
    assert target_frame.loc[
        fixture.pool_alpha, "r_realizable_60s_at_2min"
    ] == pytest.approx(1.8260869565217392)
    assert target_frame.loc[
        fixture.pool_alpha, "r_realizable_60s_at_2min"
    ] != pytest.approx(2.1)


def test_materialize_target_matrix_rejects_duplicate_prod_dense_state_timestamps(
    tmp_path: Path,
) -> None:
    """Prod dense alignment should fail closed on duplicate state timestamps."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_export(fixture)
    _extend_alpha_inputs(fixture)
    _mark_export_as_prod_dense(fixture)
    _append_alpha_duplicate_timeseries_timestamp(fixture)

    manifest, target_frame = _materialize_and_load_target_matrix(fixture)

    assert manifest.all_null_reason_counts["duplicate_pool_timeseries_timestamps"] == 1
    assert target_frame.loc[fixture.pool_alpha].isna().all()


def test_materialize_target_matrix_prod_dense_drops_stale_trailing_dense_windows(
    tmp_path: Path,
) -> None:
    """Prod dense alignment should not require full chunk/day dense coverage."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_export(fixture)
    _extend_alpha_inputs(fixture)
    _extend_alpha_windows_to_second(fixture, max_second=3600)
    _mark_export_as_prod_dense(fixture)

    manifest, target_frame = _materialize_and_load_target_matrix(fixture)

    assert "pool_timeseries_window_alignment_out_of_tolerance" not in (
        manifest.all_null_reason_counts
    )
    assert target_frame.loc[
        fixture.pool_alpha, "r_realizable_60s_at_2min"
    ] == pytest.approx(2.1)


def test_materialize_target_matrix_prod_dense_fails_closed_without_fresh_horizon_state(
    tmp_path: Path,
) -> None:
    """Prod dense alignment should null rows with no fresh state in the horizon."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_export(fixture)
    _extend_alpha_inputs(fixture)
    _mark_export_as_prod_dense(fixture)
    _shift_alpha_timeseries_timestamps(fixture, seconds=61 * 60)

    manifest, target_frame = _materialize_and_load_target_matrix(fixture)

    assert (
        manifest.all_null_reason_counts[
            "no_fresh_pool_timeseries_rows_in_target_horizon"
        ]
        == 1
    )
    assert target_frame.loc[fixture.pool_alpha].isna().all()


def test_prod_dense_offset_matches_exact_aligned_r_realizable_outputs(
    tmp_path: Path,
) -> None:
    """The compatibility path should preserve r_realizable_custom output values."""

    exact_fixture = build_bootstrap_fixture(tmp_path / "exact")
    _bootstrap_export(exact_fixture)
    _extend_alpha_inputs(exact_fixture)
    exact_manifest, exact_frame = _materialize_and_load_target_matrix(exact_fixture)

    prod_fixture = build_bootstrap_fixture(tmp_path / "prod")
    _bootstrap_export(prod_fixture)
    _extend_alpha_inputs(prod_fixture)
    _mark_export_as_prod_dense(prod_fixture)
    _shift_alpha_timeseries_timestamps(prod_fixture, seconds=-1)
    prod_manifest, prod_frame = _materialize_and_load_target_matrix(prod_fixture)

    assert exact_manifest.output_columns == prod_manifest.output_columns
    for column_name in exact_manifest.output_columns:
        exact_value = exact_frame.loc[exact_fixture.pool_alpha, column_name]
        prod_value = prod_frame.loc[prod_fixture.pool_alpha, column_name]
        if pd.isna(exact_value):
            assert pd.isna(prod_value)
        else:
            assert prod_value == pytest.approx(exact_value)


def test_materialize_target_matrix_rejects_duplicate_membership_rows(
    tmp_path: Path,
) -> None:
    """Target matrices should fail closed when frozen membership is not unique."""

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_export(fixture)
    _append_membership_only_pool(fixture, fixture.pool_alpha)

    with pytest.raises(SystemExit):
        materialize_target_matrix_main(
            [
                "--target-recipe",
                str(_recipe_path()),
                "--dataset",
                fixture.dataset_id,
                "--export",
                fixture.export_id,
                "--ml-lab-root",
                str(fixture.ml_lab_root),
            ]
        )


def test_materialize_target_matrix_library_surfaces_duplicate_membership_cleanly(
    tmp_path: Path,
) -> None:
    """The library path should raise a typed error for duplicate membership rows."""

    from dev.ml_lab.lib.bootstrap_common import load_target_recipe_file
    from dev.ml_lab.lib.targets import materialize_target_matrix

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_export(fixture)
    _append_membership_only_pool(fixture, fixture.pool_alpha)

    recipe = load_target_recipe_file(_recipe_path())
    with pytest.raises(
        TargetMatrixMaterializationError,
        match="duplicate pool_address rows",
    ):
        materialize_target_matrix(
            recipe,
            dataset_id=fixture.dataset_id,
            export_id=fixture.export_id,
            ml_lab_root=fixture.ml_lab_root,
        )


def test_materialize_target_matrix_rejects_null_membership_rows(
    tmp_path: Path,
) -> None:
    """Target matrices should fail closed when frozen membership contains null rows."""

    from dev.ml_lab.lib.bootstrap_common import load_target_recipe_file
    from dev.ml_lab.lib.targets import materialize_target_matrix

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_export(fixture)
    _append_null_membership_row(fixture)

    recipe = load_target_recipe_file(_recipe_path())
    with pytest.raises(
        TargetMatrixMaterializationError,
        match="null pool_address rows",
    ):
        materialize_target_matrix(
            recipe,
            dataset_id=fixture.dataset_id,
            export_id=fixture.export_id,
            ml_lab_root=fixture.ml_lab_root,
        )


def test_materialize_target_matrix_rejects_duplicate_pool_metadata_rows(
    tmp_path: Path,
) -> None:
    """Target matrices should fail closed on duplicate pool metadata rows."""

    from dev.ml_lab.lib.bootstrap_common import load_target_recipe_file
    from dev.ml_lab.lib.targets import materialize_target_matrix

    fixture = build_bootstrap_fixture(tmp_path)
    _bootstrap_export(fixture)
    _append_duplicate_pool_metadata_row(fixture, fixture.pool_alpha)

    recipe = load_target_recipe_file(_recipe_path())
    with pytest.raises(
        TargetMatrixMaterializationError,
        match="pool_metadata table contains duplicate pool_address rows",
    ):
        materialize_target_matrix(
            recipe,
            dataset_id=fixture.dataset_id,
            export_id=fixture.export_id,
            ml_lab_root=fixture.ml_lab_root,
        )


def test_resolve_price_column_uses_validated_resolution_order() -> None:
    """Price-column resolution should honor side override, quote mint, and WSOL fallback."""

    from dev.ml_lab.lib.targets import _resolve_price_column

    assert (
        _resolve_price_column(
            {
                "main_token_side": "token1",
                "token1_address": "memecoin",
                "token2_address": "quote",
            }
        )
        == "token1_price_vs_token2"
    )
    assert (
        _resolve_price_column(
            {
                "token1_address": "memecoin",
                "token2_address": "quote",
                "pool_meta_json": '{"quote_mint": "quote"}',
            }
        )
        == "token1_price_vs_token2"
    )
    assert (
        _resolve_price_column(
            {
                "token1_address": "quote",
                "token2_address": "memecoin",
                "pool_meta_json": '{"quote_mint": "quote"}',
            }
        )
        == "token2_price_vs_token1"
    )
    assert (
        _resolve_price_column(
            {
                "token1_address": "memecoin",
                "token2_address": "So11111111111111111111111111111111111111112",
            }
        )
        == "token1_price_vs_token2"
    )
