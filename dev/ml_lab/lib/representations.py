"""Run 3a derived representation materialization for the ML lab workspace."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from dev.ml_lab.lib.artifacts import write_manifest
from dev.ml_lab.lib.bootstrap_common import (
    RAW_POOL_MEMBERSHIP_TABLE,
    RAW_POOL_METADATA_TABLE,
    RAW_POOL_TIMESERIES_TABLE,
    RAW_WINDOWS_GRID_TABLE,
    build_producer_manifest,
    ensure_path_absent,
    load_dataset_spec_file,
    read_dataset_export_manifest,
    read_parquet,
    utc_now_iso,
    write_parquet_dataframe,
)
from dev.ml_lab.lib.fingerprints import (
    SemanticFingerprintInput,
    normalize_semantic_payload,
    semantic_fingerprint,
)
from dev.ml_lab.lib.manifests import DerivedRepresentationManifest, UpstreamArtifactRef
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    REPO_ROOT,
    SCRIPTS_ROOT,
    dataset_export_table_file_path,
    dataset_export_table_partition_path,
    representation_manifest_path,
    representation_path,
    representation_pool_data_path,
)
from dev.ml_lab.lib.specs.datasets import DatasetSpec, ProdDbDense15sSourceBundleSpec


class RepresentationMaterializationError(ValueError):
    """Raised when dense-grid materialization cannot complete cleanly."""


@dataclass(frozen=True)
class DenseGridMaterializationSummary:
    """Summary counters for one dense-grid materialization run."""

    row_count: int
    missing_windows_grid_count: int
    missing_pool_timeseries_count: int


def _restore_canonical_side_volume_columns(
    frame: pd.DataFrame,
    *,
    prefer_closed_window: bool,
) -> pd.DataFrame:
    """Restore canonical side-volume fields from any preserved upstream sources."""

    restored = frame.copy()
    for canonical_name, source_name in (
        ("buy_volume_15s_usd", "buy_volume_usd"),
        ("sell_volume_15s_usd", "sell_volume_usd"),
    ):
        canonical_values = (
            pd.to_numeric(restored[canonical_name], errors="coerce")
            if canonical_name in restored.columns
            else None
        )
        if source_name in restored.columns:
            source_values = pd.to_numeric(restored[source_name], errors="coerce")
            if canonical_values is None:
                canonical_values = source_values
            elif prefer_closed_window:
                canonical_values = source_values.combine_first(canonical_values)
            else:
                canonical_values = canonical_values.combine_first(source_values)
        if canonical_values is None:
            canonical_values = pd.Series(pd.NA, index=restored.index, dtype="Float64")
        restored[canonical_name] = canonical_values
    return restored


def _restore_canonical_closed_window_activity_columns(
    frame: pd.DataFrame,
    *,
    prefer_closed_window: bool,
) -> pd.DataFrame:
    """Restore canonical 15s activity fields from closed-window columns."""

    restored = frame.copy()
    for canonical_name, source_name in (
        ("swap_count_15s", "swap_count"),
        ("unique_traders_15s", "unique_traders"),
        ("volume_15s_usd", "volume_usd"),
    ):
        if source_name not in restored.columns:
            continue
        source_values = pd.to_numeric(restored[source_name], errors="coerce")
        canonical_values = (
            pd.to_numeric(restored[canonical_name], errors="coerce")
            if canonical_name in restored.columns
            else None
        )
        if canonical_values is None:
            restored[canonical_name] = source_values
        elif prefer_closed_window:
            restored[canonical_name] = source_values.combine_first(canonical_values)
        else:
            restored[canonical_name] = canonical_values.combine_first(source_values)
    return restored


def _state_join_policy(dataset_spec: DatasetSpec) -> str:
    """Return the dense-grid state join policy for one dataset source bundle."""

    if isinstance(dataset_spec.source_bundle, ProdDbDense15sSourceBundleSpec):
        return dataset_spec.source_bundle.state_join_policy
    return "exact_window_end"


def _load_pool_membership(
    *,
    dataset_id: str,
    export_id: str,
    ml_lab_root: Path,
) -> list[str]:
    """Load the frozen membership oracle rows from the export."""

    frame = read_parquet(
        dataset_export_table_file_path(
            dataset_id,
            export_id,
            "raw",
            RAW_POOL_MEMBERSHIP_TABLE,
            ml_lab_root=ml_lab_root,
        )
    )
    if "pool_address" not in frame.columns:
        raise RepresentationMaterializationError(
            "frozen membership table is missing 'pool_address'"
        )
    return [str(value) for value in frame["pool_address"].dropna().tolist()]


def _load_pool_metadata(
    *,
    dataset_id: str,
    export_id: str,
    ml_lab_root: Path,
) -> dict[str, dict[str, Any]]:
    """Load frozen pool metadata keyed by pool address."""

    frame = read_parquet(
        dataset_export_table_file_path(
            dataset_id,
            export_id,
            "raw",
            RAW_POOL_METADATA_TABLE,
            ml_lab_root=ml_lab_root,
        )
    )
    if "pool_address" not in frame.columns:
        return {}
    metadata: dict[str, dict[str, Any]] = {}
    for row in frame.to_dict(orient="records"):
        pool_address = row.get("pool_address")
        if pool_address is None:
            continue
        metadata[str(pool_address)] = row
    return metadata


def _validate_dense_grid_cadence(
    frame: pd.DataFrame,
    *,
    pool_address: str,
) -> pd.DataFrame:
    """Validate that the frozen dense-grid source keeps a strict 15s cadence."""

    if frame.empty:
        return frame

    normalized = frame.copy()
    normalized["window_start"] = pd.to_datetime(normalized["window_start"], utc=True)
    normalized["window_end"] = pd.to_datetime(normalized["window_end"], utc=True)
    normalized = normalized.sort_values(["window_start", "window_end"]).reset_index(
        drop=True
    )

    durations = (
        normalized["window_end"] - normalized["window_start"]
    ).dt.total_seconds()
    if not durations.eq(15).all():
        raise RepresentationMaterializationError(
            f"pool '{pool_address}' has non-15s dense-grid windows"
        )

    if len(normalized) > 1:
        cadence = normalized["window_start"].diff().dropna().dt.total_seconds()
        if not cadence.eq(15).all():
            raise RepresentationMaterializationError(
                f"pool '{pool_address}' has a broken dense-grid cadence"
            )

    return normalized


def _build_pool_dense_grid(
    *,
    dataset_id: str,
    export_id: str,
    pool_address: str,
    pool_metadata: dict[str, Any] | None,
    state_join_policy: str,
    ml_lab_root: Path,
) -> pd.DataFrame:
    """Materialize one pool's dense-grid representation from the frozen export."""

    windows_path = dataset_export_table_partition_path(
        dataset_id,
        export_id,
        "raw",
        RAW_WINDOWS_GRID_TABLE,
        pool_address,
        ml_lab_root=ml_lab_root,
    )
    if not windows_path.exists():
        return pd.DataFrame()

    windows = _validate_dense_grid_cadence(
        read_parquet(windows_path),
        pool_address=pool_address,
    )

    timeseries_path = dataset_export_table_partition_path(
        dataset_id,
        export_id,
        "raw",
        RAW_POOL_TIMESERIES_TABLE,
        pool_address,
        ml_lab_root=ml_lab_root,
    )
    if timeseries_path.exists():
        timeseries = read_parquet(timeseries_path).rename(
            columns={"timestamp": "window_end"}
        )
    else:
        timeseries = pd.DataFrame(columns=["pool_address", "window_end"])

    if not timeseries.empty:
        timeseries["window_end"] = pd.to_datetime(timeseries["window_end"], utc=True)
        timeseries = timeseries.sort_values(["window_end"]).reset_index(drop=True)
        timeseries["source_has_liquidity_observation"] = (
            timeseries["liquidity_usd"].notna()
            if "liquidity_usd" in timeseries.columns
            else False
        )
    if state_join_policy == "asof_lte_window_end" and not timeseries.empty:
        dense = pd.merge_asof(
            windows.sort_values("window_end").reset_index(drop=True),
            timeseries.sort_values("window_end").reset_index(drop=True),
            by="pool_address",
            on="window_end",
            direction="backward",
            suffixes=("", "_timeseries"),
        )
    else:
        dense = windows.merge(
            timeseries,
            how="left",
            on=["pool_address", "window_end"],
            suffixes=("", "_timeseries"),
        )
    prefer_closed_window = state_join_policy == "asof_lte_window_end"
    dense = _restore_canonical_side_volume_columns(
        dense,
        prefer_closed_window=prefer_closed_window,
    )
    dense = _restore_canonical_closed_window_activity_columns(
        dense,
        prefer_closed_window=prefer_closed_window,
    )
    if "source_has_liquidity_observation" not in dense.columns:
        dense["source_has_liquidity_observation"] = False
    if "liquidity_usd" in dense.columns:
        dense["liquidity_usd"] = pd.to_numeric(
            dense["liquidity_usd"],
            errors="coerce",
        )
        dense["liquidity_usd_locf"] = dense["liquidity_usd"].ffill()
    else:
        dense["liquidity_usd_locf"] = pd.NA
    dense["has_baseline_multiple"] = (
        dense["multiple"].notna() if "multiple" in dense.columns else False
    )
    dense["representation_kind"] = "dense_grid_15s"
    dense["cadence_seconds"] = 15

    if pool_metadata is not None:
        dense["inception_utc"] = pool_metadata.get("inception_utc")
        dense["baseline_minutes"] = pool_metadata.get("baseline_minutes")
        dense["dex_type"] = pool_metadata.get("dex_type")
        dense["program_id"] = pool_metadata.get("program_id")
        dense["created_time"] = pool_metadata.get("created_time")
    else:
        dense["inception_utc"] = None
        dense["baseline_minutes"] = None
        dense["dex_type"] = None
        dense["program_id"] = None
        dense["created_time"] = None

    dense["window_start"] = (
        dense["window_start"].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        if "window_start" in dense.columns
        else dense["window_start"]
    )
    dense["window_end"] = dense["window_end"].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    return dense


def materialize_dense_grid(
    dataset_spec: DatasetSpec,
    *,
    dataset_id: str,
    export_id: str,
    representation_id: str | None = None,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> DerivedRepresentationManifest:
    """Materialize the canonical dense-grid representation for one export."""

    if dataset_id != dataset_spec.dataset_id:
        raise RepresentationMaterializationError(
            f"dataset override '{dataset_id}' does not match dataset spec '{dataset_spec.dataset_id}'"
        )
    if export_id not in dataset_spec.export_ids:
        raise RepresentationMaterializationError(
            f"export '{export_id}' is not declared on dataset '{dataset_id}'"
        )

    chosen_representation_id = (
        representation_id or dataset_spec.default_representation_id
    )
    if chosen_representation_id is None:
        raise RepresentationMaterializationError(
            f"dataset '{dataset_id}' does not declare a default representation_id"
        )
    if chosen_representation_id not in dataset_spec.representation_ids:
        raise RepresentationMaterializationError(
            f"representation '{chosen_representation_id}' is not declared on dataset '{dataset_id}'"
        )

    export_manifest = read_dataset_export_manifest(
        dataset_id,
        export_id,
        ml_lab_root=ml_lab_root,
    )
    chosen_state_join_policy = _state_join_policy(dataset_spec)
    representation_root = representation_path(
        dataset_id,
        export_id,
        chosen_representation_id,
        ml_lab_root=ml_lab_root,
    )
    ensure_path_absent(representation_root)
    representation_root.mkdir(parents=True, exist_ok=False)

    pool_addresses = _load_pool_membership(
        dataset_id=dataset_id,
        export_id=export_id,
        ml_lab_root=ml_lab_root,
    )
    pool_metadata = _load_pool_metadata(
        dataset_id=dataset_id,
        export_id=export_id,
        ml_lab_root=ml_lab_root,
    )

    summary = DenseGridMaterializationSummary(
        row_count=0,
        missing_windows_grid_count=0,
        missing_pool_timeseries_count=0,
    )
    row_count = 0
    missing_windows_grid_count = 0
    missing_pool_timeseries_count = 0

    for pool_address in pool_addresses:
        windows_path = dataset_export_table_partition_path(
            dataset_id,
            export_id,
            "raw",
            RAW_WINDOWS_GRID_TABLE,
            pool_address,
            ml_lab_root=ml_lab_root,
        )
        timeseries_path = dataset_export_table_partition_path(
            dataset_id,
            export_id,
            "raw",
            RAW_POOL_TIMESERIES_TABLE,
            pool_address,
            ml_lab_root=ml_lab_root,
        )
        if not windows_path.exists():
            missing_windows_grid_count += 1
            continue
        if not timeseries_path.exists():
            missing_pool_timeseries_count += 1

        dense_grid = _build_pool_dense_grid(
            dataset_id=dataset_id,
            export_id=export_id,
            pool_address=pool_address,
            pool_metadata=pool_metadata.get(pool_address),
            state_join_policy=chosen_state_join_policy,
            ml_lab_root=ml_lab_root,
        )
        if dense_grid.empty:
            continue
        write_parquet_dataframe(
            dense_grid,
            representation_pool_data_path(
                dataset_id,
                export_id,
                chosen_representation_id,
                pool_address,
                ml_lab_root=ml_lab_root,
            ),
        )
        row_count += int(len(dense_grid))

    summary = DenseGridMaterializationSummary(
        row_count=row_count,
        missing_windows_grid_count=missing_windows_grid_count,
        missing_pool_timeseries_count=missing_pool_timeseries_count,
    )

    producer, producer_git_sha = build_producer_manifest(
        entrypoint_path=SCRIPTS_ROOT / "materialize_dense_grid.py",
        producer_module_paths=(
            Path(__file__),
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "bootstrap_common.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "paths.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "manifests.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "artifacts.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "fingerprints.py",
        ),
        repo_root=repo_root,
    )
    upstream_artifacts = (
        UpstreamArtifactRef(
            artifact_kind=export_manifest.artifact_kind,
            artifact_id=export_manifest.export_id,
            artifact_fingerprint=export_manifest.artifact_fingerprint,
        ),
    )
    artifact_fingerprint = semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=normalize_semantic_payload(
                dataset_spec.normalized_payload()
            ),
            upstream_artifact_fingerprints={
                "dataset_export": export_manifest.artifact_fingerprint
            },
            execution_parameters={
                "export_id": export_id,
                "representation_id": chosen_representation_id,
                "cadence_seconds": 15,
                "fill_policy": "locf_liquidity",
                "state_join_policy": chosen_state_join_policy,
                "missing_windows_grid_count": summary.missing_windows_grid_count,
                "missing_pool_timeseries_count": summary.missing_pool_timeseries_count,
            },
            producer_code_fingerprint=producer.producer_code_fingerprint,
        )
    )

    manifest = DerivedRepresentationManifest(
        dataset_id=dataset_id,
        export_id=export_id,
        source_export_id=export_id,
        representation_id=chosen_representation_id,
        representation_kind="dense_grid_15s",
        build_parameters={
            "cadence_seconds": 15,
            "fill_policy": "locf_liquidity",
            "source_tables": [
                RAW_WINDOWS_GRID_TABLE,
                RAW_POOL_TIMESERIES_TABLE,
                RAW_POOL_METADATA_TABLE,
            ],
            "state_join_policy": chosen_state_join_policy,
            "row_count": summary.row_count,
            "missing_windows_grid_count": summary.missing_windows_grid_count,
            "missing_pool_timeseries_count": summary.missing_pool_timeseries_count,
        },
        upstream_artifacts=upstream_artifacts,
        produced_at_utc=utc_now_iso(),
        artifact_fingerprint=artifact_fingerprint,
        producer=producer,
        producer_git_sha=producer_git_sha,
    )
    write_manifest(
        manifest,
        representation_manifest_path(
            dataset_id,
            export_id,
            chosen_representation_id,
            ml_lab_root=ml_lab_root,
        ),
    )
    return manifest


def materialize_dense_grid_from_spec_file(
    dataset_spec_path: Path,
    *,
    dataset_id: str,
    export_id: str,
    representation_id: str | None = None,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> DerivedRepresentationManifest:
    """Load a dataset spec from disk and materialize its dense-grid representation."""

    dataset_spec = load_dataset_spec_file(dataset_spec_path)
    return materialize_dense_grid(
        dataset_spec,
        dataset_id=dataset_id,
        export_id=export_id,
        representation_id=representation_id,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
