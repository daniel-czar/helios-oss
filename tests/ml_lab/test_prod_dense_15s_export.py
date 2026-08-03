"""Tests for prod DB dense 15s export and source-contract guardrails."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

from dev.ml_lab.lib.bootstrap_common import (
    RAW_POOL_TIMESERIES_TABLE,
    RAW_WINDOWS_GRID_TABLE,
)
from dev.ml_lab.lib.dense_activity_contract import (
    DenseActivityContractError,
    check_dense_activity_contract,
)
from dev.ml_lab.lib.paths import (
    dataset_export_table_partition_path,
    representation_pool_data_path,
)
from dev.ml_lab.lib.prod_dense_15s_export import (
    ProdDense15sDataSource,
    export_prod_dense_15s,
)
from dev.ml_lab.lib.representations import materialize_dense_grid
from dev.ml_lab.lib.specs.datasets import DatasetSpec


class FakeProdDense15sDataSource(ProdDense15sDataSource):
    """Deterministic in-memory prod export source for tests."""

    def load_pool_metadata(self, pool_addresses: list[str]) -> pd.DataFrame:
        """Return minimal pool metadata for the requested pools."""

        return pd.DataFrame(
            [
                {
                    "pool_address": pool_address,
                    "program_id": "pumpswap",
                    "created_time": "2026-05-01T00:00:00Z",
                    "status": "ACTIVE",
                }
                for pool_address in pool_addresses
            ]
        )

    def load_volume_windows(
        self,
        pool_addresses: list[str],
        *,
        start_ts: datetime,
        end_ts: datetime,
    ) -> pd.DataFrame:
        """Return sparse closed-window activity rows."""

        del start_ts, end_ts
        pool_address = pool_addresses[0]
        return pd.DataFrame(
            [
                {
                    "pool_address": pool_address,
                    "window_start": datetime(2026, 5, 1, 0, 0, 0, tzinfo=timezone.utc),
                    "window_end": datetime(2026, 5, 1, 0, 0, 15, tzinfo=timezone.utc),
                    "swap_count": 12,
                    "unique_traders": 9,
                    "volume_usd": 100.0,
                    "buy_volume_usd": 60.0,
                    "sell_volume_usd": 40.0,
                    "closing_price": 1.2,
                },
                {
                    "pool_address": pool_address,
                    "window_start": datetime(2026, 5, 1, 0, 0, 15, tzinfo=timezone.utc),
                    "window_end": datetime(2026, 5, 1, 0, 0, 30, tzinfo=timezone.utc),
                    "swap_count": 6,
                    "unique_traders": 4,
                    "volume_usd": 200.0,
                    "buy_volume_usd": 80.0,
                    "sell_volume_usd": 120.0,
                    "closing_price": 1.4,
                },
            ]
        )

    def load_pool_timeseries(
        self,
        pool_addresses: list[str],
        *,
        start_ts: datetime,
        end_ts: datetime,
        state_lookback_hours: int,
    ) -> pd.DataFrame:
        """Return as-of state rows with intentionally conflicting 15s snapshots."""

        del start_ts, end_ts, state_lookback_hours
        pool_address = pool_addresses[0]
        return pd.DataFrame(
            [
                {
                    "pool_address": pool_address,
                    "timestamp": datetime(2026, 5, 1, 0, 0, 5, tzinfo=timezone.utc),
                    "liquidity_usd": 1_000.0,
                    "tx_count_15s": 99,
                    "unique_traders_15s": 1,
                    "volume_15s_usd": 9_999.0,
                    "buy_volume_15s_usd": 8_888.0,
                    "sell_volume_15s_usd": 7_777.0,
                    "unique_traders_24h": 111,
                    "new_traders_15s": 1,
                },
                {
                    "pool_address": pool_address,
                    "timestamp": datetime(2026, 5, 1, 0, 0, 34, tzinfo=timezone.utc),
                    "liquidity_usd": 1_500.0,
                    "tx_count_15s": 88,
                    "unique_traders_15s": 2,
                    "volume_15s_usd": 8_888.0,
                    "buy_volume_15s_usd": 6_666.0,
                    "sell_volume_15s_usd": 5_555.0,
                    "unique_traders_24h": 222,
                    "new_traders_15s": 2,
                },
            ]
        )

    def close(self) -> None:
        """Release fake source resources."""


def _prod_dataset_spec() -> DatasetSpec:
    """Return a minimal prod dense 15s dataset spec."""

    return DatasetSpec.model_validate(
        {
            "schema_version": "v1",
            "title": "Prod Dense 15s Fixture Dataset",
            "dataset_id": "prod_dense_fixture_v1",
            "membership_oracle_path": "pool_list.csv",
            "source_bundle": {
                "kind": "prod_db_dense_15s_v1",
                "closed_window_source": "volume_windows_15s",
                "state_source": "pool_timeseries",
                "state_join_policy": "asof_lte_window_end",
            },
            "horizon": "t15_to_exit",
            "required_source_tables": [
                "pool_metadata",
                "pool_timeseries",
                "windows_15s_grid_source",
            ],
            "export_ids": ["prod_export_v1"],
            "default_export_id": "prod_export_v1",
            "representation_ids": ["dense_grid_15s_v1"],
            "default_representation_id": "dense_grid_15s_v1",
        }
    )


def _write_pool_list(tmp_path: Path) -> Path:
    """Write a one-pool membership list."""

    pool_list_path = tmp_path / "pool_list.csv"
    pool_list_path.write_text("pool_address\nPOOL_ALPHA\n", encoding="utf-8")
    return pool_list_path


def test_prod_dense_15s_export_quarantines_pool_timeseries_snapshots(
    tmp_path: Path,
) -> None:
    """Prod export and materialization should keep 15s activity window-sourced."""

    dataset_spec = _prod_dataset_spec()
    pool_list_path = _write_pool_list(tmp_path)
    ml_lab_root = tmp_path / "ml_lab"
    summary = export_prod_dense_15s(
        dataset_spec,
        export_id=None,
        pool_list_path=pool_list_path,
        start_ts=datetime(2026, 5, 1, 0, 0, 0, tzinfo=timezone.utc),
        end_ts=datetime(2026, 5, 1, 0, 0, 45, tzinfo=timezone.utc),
        source=FakeProdDense15sDataSource(),
        ml_lab_root=ml_lab_root,
    )
    assert summary.row_counts[RAW_WINDOWS_GRID_TABLE] == 3

    windows = pd.read_parquet(
        dataset_export_table_partition_path(
            dataset_spec.dataset_id,
            dataset_spec.default_export_id,
            "raw",
            RAW_WINDOWS_GRID_TABLE,
            "POOL_ALPHA",
            ml_lab_root=ml_lab_root,
        )
    )
    assert windows["swap_count"].tolist() == [12, 6, 0]
    assert windows["unique_traders"].tolist() == [9, 4, 0]
    assert windows["unique_traders_source"].tolist() == [
        "volume_windows_15s.unique_traders",
        "volume_windows_15s.unique_traders",
        "default_zero",
    ]

    pool_timeseries = pd.read_parquet(
        dataset_export_table_partition_path(
            dataset_spec.dataset_id,
            dataset_spec.default_export_id,
            "raw",
            RAW_POOL_TIMESERIES_TABLE,
            "POOL_ALPHA",
            ml_lab_root=ml_lab_root,
        )
    )
    assert "unique_traders_15s" not in pool_timeseries.columns
    assert "volume_15s_usd" not in pool_timeseries.columns
    assert pool_timeseries["pt_unique_traders_15s_snapshot"].tolist() == [1, 2]
    assert pool_timeseries["pt_volume_15s_usd_snapshot"].tolist() == [9_999.0, 8_888.0]

    representation_manifest = materialize_dense_grid(
        dataset_spec,
        dataset_id=dataset_spec.dataset_id,
        export_id=dataset_spec.default_export_id,
        ml_lab_root=ml_lab_root,
    )
    assert representation_manifest.build_parameters["state_join_policy"] == (
        "asof_lte_window_end"
    )

    dense = pd.read_parquet(
        representation_pool_data_path(
            dataset_spec.dataset_id,
            dataset_spec.default_export_id,
            dataset_spec.default_representation_id or "",
            "POOL_ALPHA",
            ml_lab_root=ml_lab_root,
        )
    )
    assert dense["unique_traders_15s"].tolist() == [9, 4, 0]
    assert dense["volume_15s_usd"].tolist() == [100.0, 200.0, 0.0]
    assert dense["buy_volume_15s_usd"].tolist() == [60.0, 80.0, 0.0]
    assert dense["sell_volume_15s_usd"].tolist() == [40.0, 120.0, 0.0]
    assert dense["pt_unique_traders_15s_snapshot"].tolist() == [1, 1, 2]
    assert dense["liquidity_usd_locf"].tolist() == [1_000.0, 1_000.0, 1_500.0]

    contract_summary = check_dense_activity_contract(
        dataset_spec,
        dataset_id=dataset_spec.dataset_id,
        export_id=dataset_spec.default_export_id,
        representation_id=dataset_spec.default_representation_id,
        ml_lab_root=ml_lab_root,
    )
    assert contract_summary.checked_window_partitions == 1
    assert contract_summary.checked_representation_partitions == 1


def test_prod_dense_15s_export_defaults_empty_pool_windows_to_zero(
    tmp_path: Path,
) -> None:
    """Pools without sparse volume rows should still receive dense zero windows."""

    dataset_spec = _prod_dataset_spec()
    pool_list_path = tmp_path / "pool_list.csv"
    pool_list_path.write_text(
        "pool_address\nPOOL_ALPHA\nPOOL_WITHOUT_WINDOWS\n",
        encoding="utf-8",
    )
    ml_lab_root = tmp_path / "ml_lab"

    summary = export_prod_dense_15s(
        dataset_spec,
        export_id=None,
        pool_list_path=pool_list_path,
        start_ts=datetime(2026, 5, 1, 0, 0, 0, tzinfo=timezone.utc),
        end_ts=datetime(2026, 5, 1, 0, 0, 45, tzinfo=timezone.utc),
        source=FakeProdDense15sDataSource(),
        ml_lab_root=ml_lab_root,
    )

    assert summary.row_counts[RAW_WINDOWS_GRID_TABLE] == 6
    windows = pd.read_parquet(
        dataset_export_table_partition_path(
            dataset_spec.dataset_id,
            dataset_spec.default_export_id,
            "raw",
            RAW_WINDOWS_GRID_TABLE,
            "POOL_WITHOUT_WINDOWS",
            ml_lab_root=ml_lab_root,
        )
    )
    assert windows["swap_count"].tolist() == [0, 0, 0]
    assert windows["unique_traders"].tolist() == [0, 0, 0]
    assert windows["volume_usd"].tolist() == [0.0, 0.0, 0.0]
    assert windows["volume_window_present"].tolist() == [False, False, False]


def test_dense_activity_contract_rejects_pool_timeseries_15s_leakage(
    tmp_path: Path,
) -> None:
    """The post-pull checker should fail if raw pool_timeseries keeps canonical 15s fields."""

    dataset_spec = _prod_dataset_spec()
    pool_list_path = _write_pool_list(tmp_path)
    ml_lab_root = tmp_path / "ml_lab"
    export_prod_dense_15s(
        dataset_spec,
        export_id=None,
        pool_list_path=pool_list_path,
        start_ts=datetime(2026, 5, 1, 0, 0, 0, tzinfo=timezone.utc),
        end_ts=datetime(2026, 5, 1, 0, 0, 45, tzinfo=timezone.utc),
        source=FakeProdDense15sDataSource(),
        ml_lab_root=ml_lab_root,
    )

    timeseries_path = dataset_export_table_partition_path(
        dataset_spec.dataset_id,
        dataset_spec.default_export_id,
        "raw",
        RAW_POOL_TIMESERIES_TABLE,
        "POOL_ALPHA",
        ml_lab_root=ml_lab_root,
    )
    pool_timeseries = pd.read_parquet(timeseries_path)
    pool_timeseries["unique_traders_15s"] = [123, 456]
    pool_timeseries.to_parquet(timeseries_path, index=False)

    with pytest.raises(DenseActivityContractError, match="forbidden"):
        check_dense_activity_contract(
            dataset_spec,
            dataset_id=dataset_spec.dataset_id,
            export_id=dataset_spec.default_export_id,
            ml_lab_root=ml_lab_root,
        )
