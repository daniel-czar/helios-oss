"""Guardrails for ML Lab dense 15s closed-window activity semantics."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from dev.ml_lab.lib.bootstrap_common import (
    RAW_POOL_TIMESERIES_TABLE,
    RAW_WINDOWS_GRID_TABLE,
    load_dataset_spec_file,
    read_dataset_export_manifest,
    read_parquet,
)
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    dataset_export_table_root,
    representation_data_root,
)
from dev.ml_lab.lib.specs.datasets import DatasetSpec, ProdDbDense15sSourceBundleSpec

WINDOW_ACTIVITY_SOURCE_COLUMNS: tuple[str, ...] = (
    "swap_count",
    "unique_traders",
    "volume_usd",
    "buy_volume_usd",
    "sell_volume_usd",
)
WINDOW_ACTIVITY_CANONICAL_COLUMNS: dict[str, str] = {
    "swap_count_15s": "swap_count",
    "unique_traders_15s": "unique_traders",
    "volume_15s_usd": "volume_usd",
    "buy_volume_15s_usd": "buy_volume_usd",
    "sell_volume_15s_usd": "sell_volume_usd",
}
FORBIDDEN_POOL_TIMESERIES_15S_COLUMNS: tuple[str, ...] = (
    "tx_count_15s",
    "unique_traders_15s",
    "volume_15s_usd",
    "buy_volume_15s_usd",
    "sell_volume_15s_usd",
    "new_traders_15s",
)
EXPECTED_POOL_TIMESERIES_SNAPSHOT_COLUMNS: tuple[str, ...] = (
    "pt_tx_count_15s_snapshot",
    "pt_unique_traders_15s_snapshot",
    "pt_volume_15s_usd_snapshot",
    "pt_buy_volume_15s_usd_snapshot",
    "pt_sell_volume_15s_usd_snapshot",
    "pt_new_traders_15s_snapshot",
)


class DenseActivityContractError(ValueError):
    """Raised when a dense 15s artifact violates the ML source contract."""


@dataclass(frozen=True)
class DenseActivityContractSummary:
    """Summary of one dense activity contract check."""

    dataset_id: str
    export_id: str
    checked_window_partitions: int
    checked_timeseries_partitions: int
    checked_representation_partitions: int
    warnings: tuple[str, ...]


def _partition_paths(root: Path) -> list[Path]:
    """Return sorted parquet partitions below one by-pool root."""

    return sorted((root / "by_pool").glob("*.parquet"))


def _require_columns(
    frame: pd.DataFrame,
    required_columns: tuple[str, ...],
    *,
    artifact_label: str,
) -> None:
    """Fail if a dataframe is missing required columns."""

    missing = [column for column in required_columns if column not in frame.columns]
    if missing:
        raise DenseActivityContractError(
            f"{artifact_label} is missing required columns: {', '.join(missing)}"
        )


def _forbid_columns(
    frame: pd.DataFrame,
    forbidden_columns: tuple[str, ...],
    *,
    artifact_label: str,
) -> None:
    """Fail if a dataframe contains forbidden columns."""

    present = [column for column in forbidden_columns if column in frame.columns]
    if present:
        raise DenseActivityContractError(
            f"{artifact_label} contains forbidden pool_timeseries 15s columns: "
            + ", ".join(present)
        )


def _assert_numeric_columns_equal(
    frame: pd.DataFrame,
    *,
    artifact_label: str,
) -> None:
    """Require canonical 15s columns to match closed-window source columns."""

    for canonical_column, source_column in WINDOW_ACTIVITY_CANONICAL_COLUMNS.items():
        _require_columns(
            frame,
            (canonical_column, source_column),
            artifact_label=artifact_label,
        )
        canonical_values = pd.to_numeric(frame[canonical_column], errors="coerce")
        source_values = pd.to_numeric(frame[source_column], errors="coerce")
        canonical_missing = canonical_values.isna()
        source_missing = source_values.isna()
        equal_mask = canonical_values.eq(source_values) | (
            canonical_missing & source_missing
        )
        if not bool(equal_mask.all()):
            mismatch_count = int((~equal_mask).sum())
            raise DenseActivityContractError(
                f"{artifact_label} has {mismatch_count} rows where "
                f"{canonical_column} does not match {source_column}"
            )


def _require_prod_source_bundle(dataset_spec: DatasetSpec) -> None:
    """Fail if the dataset spec is not a prod dense 15s source bundle."""

    if not isinstance(dataset_spec.source_bundle, ProdDbDense15sSourceBundleSpec):
        raise DenseActivityContractError(
            "dense activity contract check only applies to "
            "source_bundle.kind='prod_db_dense_15s_v1'"
        )


def check_dense_activity_contract(
    dataset_spec: DatasetSpec,
    *,
    dataset_id: str,
    export_id: str,
    representation_id: str | None = None,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> DenseActivityContractSummary:
    """Check that prod dense 15s artifacts preserve closed-window activity semantics."""

    if dataset_id != dataset_spec.dataset_id:
        raise DenseActivityContractError(
            f"dataset override '{dataset_id}' does not match dataset spec '{dataset_spec.dataset_id}'"
        )
    if export_id not in dataset_spec.export_ids:
        raise DenseActivityContractError(
            f"export '{export_id}' is not declared on dataset '{dataset_id}'"
        )
    _require_prod_source_bundle(dataset_spec)

    export_manifest = read_dataset_export_manifest(
        dataset_id,
        export_id,
        ml_lab_root=ml_lab_root,
    )
    source_provenance = export_manifest.source_provenance
    canonical_activity_columns = source_provenance.get("canonical_activity_columns")
    if not isinstance(canonical_activity_columns, dict):
        raise DenseActivityContractError(
            "export source_provenance is missing canonical_activity_columns"
        )
    expected_unique_source = "volume_windows_15s.unique_traders"
    if canonical_activity_columns.get("unique_traders_15s") != expected_unique_source:
        raise DenseActivityContractError(
            "export source_provenance does not map unique_traders_15s to "
            f"{expected_unique_source}"
        )

    warnings: list[str] = []
    window_paths = _partition_paths(
        dataset_export_table_root(
            dataset_id,
            export_id,
            "raw",
            RAW_WINDOWS_GRID_TABLE,
            ml_lab_root=ml_lab_root,
        )
    )
    if not window_paths:
        raise DenseActivityContractError(
            "export has no windows_15s_grid_source partitions"
        )
    for path in window_paths:
        _require_columns(
            read_parquet(path),
            WINDOW_ACTIVITY_SOURCE_COLUMNS,
            artifact_label=str(path),
        )

    timeseries_paths = _partition_paths(
        dataset_export_table_root(
            dataset_id,
            export_id,
            "raw",
            RAW_POOL_TIMESERIES_TABLE,
            ml_lab_root=ml_lab_root,
        )
    )
    for path in timeseries_paths:
        frame = read_parquet(path)
        _forbid_columns(
            frame,
            FORBIDDEN_POOL_TIMESERIES_15S_COLUMNS,
            artifact_label=str(path),
        )
        missing_snapshot_columns = [
            column
            for column in EXPECTED_POOL_TIMESERIES_SNAPSHOT_COLUMNS
            if column not in frame.columns
        ]
        if missing_snapshot_columns:
            warnings.append(
                f"{path} is missing audit snapshot columns: "
                + ", ".join(missing_snapshot_columns)
            )

    checked_representation_partitions = 0
    if representation_id is not None:
        representation_paths = _partition_paths(
            representation_data_root(
                dataset_id,
                export_id,
                representation_id,
                ml_lab_root=ml_lab_root,
            )
        )
        if not representation_paths:
            raise DenseActivityContractError(
                f"representation '{representation_id}' has no dense-grid partitions"
            )
        checked_representation_partitions = len(representation_paths)
        for path in representation_paths:
            frame = read_parquet(path)
            _assert_numeric_columns_equal(frame, artifact_label=str(path))

    return DenseActivityContractSummary(
        dataset_id=dataset_id,
        export_id=export_id,
        checked_window_partitions=len(window_paths),
        checked_timeseries_partitions=len(timeseries_paths),
        checked_representation_partitions=checked_representation_partitions,
        warnings=tuple(warnings),
    )


def check_dense_activity_contract_from_spec_file(
    dataset_spec_path: Path,
    *,
    dataset_id: str,
    export_id: str,
    representation_id: str | None = None,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> DenseActivityContractSummary:
    """Load a dataset spec and run the dense activity contract check."""

    dataset_spec = load_dataset_spec_file(dataset_spec_path)
    return check_dense_activity_contract(
        dataset_spec,
        dataset_id=dataset_id,
        export_id=export_id,
        representation_id=representation_id,
        ml_lab_root=ml_lab_root,
    )
