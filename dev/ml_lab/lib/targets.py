"""Target-matrix materialization for the ML lab workspace."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from dev.ml_lab.lib.artifacts import write_manifest
from dev.ml_lab.lib.bootstrap_common import (
    RAW_POOL_MEMBERSHIP_TABLE,
    RAW_POOL_METADATA_TABLE,
    RAW_POOL_TIMESERIES_TABLE,
    RAW_WINDOWS_GRID_TABLE,
    build_producer_manifest,
    ensure_path_absent,
    load_target_recipe_file,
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
from dev.ml_lab.lib.manifests import (
    DatasetExportManifest,
    TargetMatrixManifest,
    UpstreamArtifactRef,
)
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    REPO_ROOT,
    SCRIPTS_ROOT,
    dataset_export_table_file_path,
    dataset_export_table_partition_path,
    target_matrix_data_path,
    target_matrix_manifest_path,
    target_matrix_path,
)
from dev.ml_lab.lib.specs.targets import TargetRecipeSpec

WSOL_MINT = "So11111111111111111111111111111111111111112"
PROD_DENSE_SOURCE_BUNDLE_KIND = "prod_db_dense_15s_v1"
PROD_DENSE_TARGET_ALIGNMENT_FRESHNESS_TOLERANCE = pd.Timedelta(seconds=15)
PROD_DENSE_ALIGNMENT_SOURCE_CONTRACT: dict[str, object] = {
    "source_bundle_kind": PROD_DENSE_SOURCE_BUNDLE_KIND,
    "closed_window_source": "volume_windows_15s",
    "state_source": "pool_timeseries",
    "state_join_policy": "asof_lte_window_end",
}


class TargetMatrixMaterializationError(ValueError):
    """Raised when target-matrix materialization cannot complete cleanly."""


@dataclass(frozen=True)
class PoolTargetRow:
    """Resolved target values for one pool."""

    pool_address: str
    values: dict[str, float]
    null_row_reason: str | None


@dataclass(frozen=True)
class PoolTargetInputs:
    """Loaded target-input frame plus any explicit null-row reason."""

    frame: pd.DataFrame | None
    null_row_reason: str | None


def r_realizable_custom(
    pool_df: pd.DataFrame,
    *,
    entry_cutoff_min: float,
    persistence_seconds: float,
    max_drop_pct: float,
    min_liq_during_persistence_usd: float,
    exit_at_inception_min: float = 60.0,
    price_col: str = "price_memecoin_in_sol",
    min_liq_at_entry_usd: float | None = None,
) -> float:
    """Mirror of experiments.py r_realizable_custom (validated source contract)."""

    if entry_cutoff_min >= exit_at_inception_min:
        return float("nan")

    cutoff_s = entry_cutoff_min * 60
    exit_s = exit_at_inception_min * 60
    df = pool_df.sort_values("seconds_since_creation").reset_index(drop=True)

    before_entry = df[df["seconds_since_creation"] <= cutoff_s]
    if before_entry.empty:
        return float("nan")
    entry_row = before_entry.iloc[-1]
    p_entry = entry_row.get(price_col)
    if p_entry is None or pd.isna(p_entry) or float(p_entry) <= 0:
        return float("nan")
    p_entry = float(p_entry)

    if min_liq_at_entry_usd is not None:
        entry_liq = entry_row.get("liquidity_usd")
        if (
            entry_liq is None
            or pd.isna(entry_liq)
            or float(entry_liq) < min_liq_at_entry_usd
        ):
            return float("nan")

    fwd = df[
        (df["seconds_since_creation"] > cutoff_s)
        & (df["seconds_since_creation"] <= exit_s)
    ]
    if fwd.empty:
        return float("nan")
    prices = fwd[price_col].astype(float).to_numpy()
    liqs = fwd["liquidity_usd"].astype(float).to_numpy()
    secs = fwd["seconds_since_creation"].astype(float).to_numpy()

    best = 0.0
    for index in range(len(prices)):
        if np.isnan(prices[index]) or prices[index] <= 0:
            continue
        target = prices[index] * (1.0 - max_drop_pct)
        end_s = secs[index] + persistence_seconds
        mask = (secs >= secs[index]) & (secs <= end_s)
        if not mask.any():
            continue
        sub_p = prices[mask]
        sub_l = liqs[mask]
        if (
            np.all(sub_p >= target)
            and np.all(sub_l >= min_liq_during_persistence_usd)
            and not np.isnan(sub_p).any()
        ):
            multiple = prices[index] / p_entry
            if multiple > best:
                best = multiple
    return best if best > 0 else float("nan")


def _null_value_map(recipe: TargetRecipeSpec) -> dict[str, float]:
    """Return one all-null target-value mapping for the recipe."""

    return {field_name: float("nan") for field_name in recipe.output_columns}


def _is_prod_dense_export(export_manifest: DatasetExportManifest) -> bool:
    """Return whether one export came from the prod dense 15s source bundle."""

    return (
        export_manifest.source_provenance.get("source_bundle_kind")
        == PROD_DENSE_SOURCE_BUNDLE_KIND
    )


def _requires_prod_dense_target_alignment(
    export_manifest: DatasetExportManifest,
) -> bool:
    """Return whether target input timestamps should use prod dense alignment."""

    if not _is_prod_dense_export(export_manifest):
        return False

    mismatched_fields = {
        field_name: {
            "expected": expected_value,
            "actual": export_manifest.source_provenance.get(field_name),
        }
        for field_name, expected_value in PROD_DENSE_ALIGNMENT_SOURCE_CONTRACT.items()
        if export_manifest.source_provenance.get(field_name) != expected_value
    }
    if mismatched_fields:
        raise TargetMatrixMaterializationError(
            "prod dense target alignment requires source_provenance contract "
            f"{PROD_DENSE_ALIGNMENT_SOURCE_CONTRACT}; mismatches={mismatched_fields}"
        )
    return True


def _target_input_alignment_tolerance(
    export_manifest: DatasetExportManifest,
) -> pd.Timedelta | None:
    """Return the timestamp alignment tolerance for target inputs, if any."""

    if _requires_prod_dense_target_alignment(export_manifest):
        return PROD_DENSE_TARGET_ALIGNMENT_FRESHNESS_TOLERANCE
    return None


def _target_input_alignment_policy(
    export_manifest: DatasetExportManifest,
    *,
    exit_at_inception_min: float,
) -> dict[str, object]:
    """Describe the timestamp alignment policy recorded in target manifests."""

    if _requires_prod_dense_target_alignment(export_manifest):
        return {
            "mode": "prod_dense_horizon_window_end_asof_lte_freshness_v1",
            **PROD_DENSE_ALIGNMENT_SOURCE_CONTRACT,
            "source_timestamp_column": "pool_timeseries.timestamp",
            "canonical_timestamp_column": "windows_15s_grid_source.window_end",
            "target_horizon_minutes": exit_at_inception_min,
            "target_window_scope": (
                "created_time_lte_window_end_lte_created_time_plus_exit_at_inception_min"
            ),
            "source_state_scope": (
                "created_time_lte_pool_timeseries_timestamp_lte_created_time_plus_exit_at_inception_min"
            ),
            "freshness_tolerance_seconds": float(
                PROD_DENSE_TARGET_ALIGNMENT_FRESHNESS_TOLERANCE.total_seconds()
            ),
            "state_timestamp_relation_to_window_end": "timestamp_lte_window_end",
            "duplicate_or_ambiguous_match_policy": "explicit_null_row_fail_closed",
            "unmatched_dense_window_policy": "drop_unmatched_after_alignment",
            "no_fresh_matched_state_policy": "explicit_null_row_fail_closed",
            "target_timestamp_used_for_seconds_since_creation": (
                "windows_15s_grid_source.window_end"
            ),
            "audit_source_timestamp_column": "source_pool_timeseries_timestamp",
        }
    return {
        "mode": "exact_pool_timeseries_subset_of_window_end_v1",
        "source_timestamp_column": "pool_timeseries.timestamp",
        "canonical_timestamp_column": "windows_15s_grid_source.window_end",
        "tolerance_seconds": 0.0,
    }


def _load_pool_membership(
    *,
    dataset_id: str,
    export_id: str,
    ml_lab_root: Path,
) -> list[str]:
    """Load and validate the frozen membership universe."""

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
        raise TargetMatrixMaterializationError(
            "frozen membership table is missing 'pool_address'"
        )
    if frame["pool_address"].isna().any():
        raise TargetMatrixMaterializationError(
            "frozen membership table contains null pool_address rows"
        )
    membership = [str(value) for value in frame["pool_address"].tolist()]
    duplicates = frame["pool_address"].dropna().duplicated(keep=False)
    if duplicates.any():
        duplicate_values = sorted(
            str(value)
            for value in frame.loc[duplicates, "pool_address"]
            .dropna()
            .unique()
            .tolist()
        )
        raise TargetMatrixMaterializationError(
            f"frozen membership table contains duplicate pool_address rows: {duplicate_values}"
        )
    return membership


def _load_pool_metadata_map(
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
        raise TargetMatrixMaterializationError(
            "frozen pool_metadata table is missing 'pool_address'"
        )
    duplicates = frame["pool_address"].dropna().duplicated(keep=False)
    if duplicates.any():
        duplicate_values = sorted(
            str(value)
            for value in frame.loc[duplicates, "pool_address"]
            .dropna()
            .unique()
            .tolist()
        )
        raise TargetMatrixMaterializationError(
            "frozen pool_metadata table contains duplicate pool_address rows: "
            f"{duplicate_values}"
        )
    metadata_map: dict[str, dict[str, Any]] = {}
    for row in frame.to_dict(orient="records"):
        pool_address = row.get("pool_address")
        if pool_address is None:
            continue
        metadata_map[str(pool_address)] = row
    return metadata_map


def _metadata_value(pool_metadata: dict[str, Any], key: str) -> Any:
    """Return one metadata value from flattened or JSON payload fields."""

    value = pool_metadata.get(key)
    if value is not None and not (isinstance(value, float) and pd.isna(value)):
        return value

    raw_payload = pool_metadata.get("pool_meta_json")
    if raw_payload is None or (isinstance(raw_payload, float) and pd.isna(raw_payload)):
        return None
    if isinstance(raw_payload, dict):
        return raw_payload.get(key)
    if isinstance(raw_payload, str):
        try:
            payload = json.loads(raw_payload)
        except json.JSONDecodeError:
            return None
        if isinstance(payload, dict):
            return payload.get(key)
    return None


def _resolve_created_time(pool_metadata: dict[str, Any]) -> pd.Timestamp | None:
    """Resolve one pool's creation timestamp from frozen metadata."""

    created_time = pool_metadata.get("created_time")
    if created_time is None or (
        isinstance(created_time, float) and pd.isna(created_time)
    ):
        return None
    parsed = pd.to_datetime(
        created_time,
        utc=True,
        errors="coerce",
        format="mixed",
    )
    if pd.isna(parsed):
        return None
    return parsed


def _resolve_price_column(pool_metadata: dict[str, Any]) -> str | None:
    """Resolve price_col using the validated source ordering."""

    main_token_side = _metadata_value(pool_metadata, "main_token_side")
    if main_token_side == "token1":
        return "token1_price_vs_token2"
    if main_token_side == "token2":
        return "token2_price_vs_token1"

    quote_mint = _metadata_value(pool_metadata, "quote_mint")
    token1_address = _metadata_value(pool_metadata, "token1_address")
    token2_address = _metadata_value(pool_metadata, "token2_address")
    if quote_mint and quote_mint == token2_address:
        return "token1_price_vs_token2"
    if quote_mint and quote_mint == token1_address:
        return "token2_price_vs_token1"
    if token2_address == WSOL_MINT:
        return "token1_price_vs_token2"
    if token1_address == WSOL_MINT:
        return "token2_price_vs_token1"
    return None


def _load_pool_target_inputs(
    *,
    dataset_id: str,
    export_id: str,
    pool_address: str,
    created_time: pd.Timestamp,
    exit_at_inception_min: float,
    timestamp_alignment_tolerance: pd.Timedelta | None,
    ml_lab_root: Path,
) -> PoolTargetInputs:
    """Load the raw target-input frame for one pool from frozen export tables."""

    windows_path = dataset_export_table_partition_path(
        dataset_id,
        export_id,
        "raw",
        RAW_WINDOWS_GRID_TABLE,
        pool_address,
        ml_lab_root=ml_lab_root,
    )
    if not windows_path.exists():
        return PoolTargetInputs(frame=None, null_row_reason="missing_target_input_rows")
    timeseries_path = dataset_export_table_partition_path(
        dataset_id,
        export_id,
        "raw",
        RAW_POOL_TIMESERIES_TABLE,
        pool_address,
        ml_lab_root=ml_lab_root,
    )
    if not timeseries_path.exists():
        return PoolTargetInputs(frame=None, null_row_reason="missing_target_input_rows")

    windows = read_parquet(windows_path)
    timeseries = read_parquet(timeseries_path)
    if windows.empty or timeseries.empty:
        return PoolTargetInputs(
            frame=pd.DataFrame(),
            null_row_reason="empty_target_input_rows",
        )

    windows = windows.copy()
    timeseries = timeseries.copy()
    windows["window_end"] = pd.to_datetime(
        windows["window_end"],
        utc=True,
        format="mixed",
    )
    timeseries["timestamp"] = pd.to_datetime(
        timeseries["timestamp"],
        utc=True,
        format="mixed",
    )
    if windows["window_end"].isna().any() or timeseries["timestamp"].isna().any():
        return PoolTargetInputs(frame=None, null_row_reason="invalid_target_timestamps")

    if windows["window_end"].duplicated(keep=False).any():
        return PoolTargetInputs(
            frame=None,
            null_row_reason="duplicate_windows_grid_timestamps",
        )
    if timeseries["timestamp"].duplicated(keep=False).any():
        return PoolTargetInputs(
            frame=None,
            null_row_reason="duplicate_pool_timeseries_timestamps",
        )

    if timestamp_alignment_tolerance is not None:
        return _align_prod_dense_pool_timeseries_to_window_end(
            windows,
            timeseries,
            created_time=created_time,
            exit_at_inception_min=exit_at_inception_min,
            tolerance=timestamp_alignment_tolerance,
        )

    window_end_values = set(windows["window_end"].tolist())
    timeseries_values = set(timeseries["timestamp"].tolist())
    if not timeseries_values.issubset(window_end_values):
        return PoolTargetInputs(frame=None, null_row_reason="window_grid_mismatch")

    return PoolTargetInputs(
        frame=timeseries.sort_values(["timestamp"]).reset_index(drop=True),
        null_row_reason=None,
    )


def _align_prod_dense_pool_timeseries_to_window_end(
    windows: pd.DataFrame,
    timeseries: pd.DataFrame,
    *,
    created_time: pd.Timestamp,
    exit_at_inception_min: float,
    tolerance: pd.Timedelta,
) -> PoolTargetInputs:
    """Align prod dense state timestamps to canonical dense window ends.

    The prod dense exporter keeps `pool_timeseries` as state/as-of evidence,
    while `windows_15s_grid_source.window_end` is the canonical dense grid
    clock. This target-only compatibility path scopes that clock to the recipe
    horizon, materializes on canonical `window_end`, and uses the latest fresh
    state at or before each window end.
    """

    horizon_end = created_time + pd.Timedelta(minutes=exit_at_inception_min)
    window_clock = (
        windows.loc[
            (windows["window_end"] >= created_time)
            & (windows["window_end"] <= horizon_end),
            ["pool_address", "window_end"],
        ]
        .sort_values("window_end")
        .reset_index(drop=True)
    )
    if window_clock.empty:
        return PoolTargetInputs(
            frame=None,
            null_row_reason="no_target_relevant_dense_windows",
        )

    source = timeseries.copy()
    source = source.loc[
        (source["timestamp"] >= created_time) & (source["timestamp"] <= horizon_end)
    ].copy()
    if source.empty:
        return PoolTargetInputs(
            frame=None,
            null_row_reason="no_fresh_pool_timeseries_rows_in_target_horizon",
        )

    source["source_pool_timeseries_timestamp"] = source["timestamp"]
    aligned = pd.merge_asof(
        window_clock,
        source.sort_values("timestamp").reset_index(drop=True),
        by="pool_address",
        left_on="window_end",
        right_on="timestamp",
        direction="backward",
        tolerance=tolerance,
    )
    matched_state = aligned["source_pool_timeseries_timestamp"].notna()
    if not matched_state.any():
        return PoolTargetInputs(
            frame=None,
            null_row_reason="no_fresh_pool_timeseries_rows_in_target_horizon",
        )

    aligned = aligned.loc[matched_state].copy()
    aligned["timestamp"] = aligned["window_end"]
    aligned = aligned.drop(columns=["window_end"])
    return PoolTargetInputs(
        frame=aligned.sort_values("timestamp").reset_index(drop=True),
        null_row_reason=None,
    )


def _compute_pool_targets(
    recipe: TargetRecipeSpec,
    *,
    dataset_id: str,
    export_id: str,
    pool_address: str,
    pool_metadata: dict[str, Any] | None,
    timestamp_alignment_tolerance: pd.Timedelta | None,
    ml_lab_root: Path,
) -> PoolTargetRow:
    """Compute target values for one pool or return an explicit null row."""

    null_values = _null_value_map(recipe)
    if pool_metadata is None:
        return PoolTargetRow(
            pool_address=pool_address,
            values=null_values,
            null_row_reason="missing_pool_metadata",
        )

    created_time = _resolve_created_time(pool_metadata)
    if created_time is None:
        return PoolTargetRow(
            pool_address=pool_address,
            values=null_values,
            null_row_reason="missing_created_time",
        )

    price_col = _resolve_price_column(pool_metadata)
    if price_col is None:
        return PoolTargetRow(
            pool_address=pool_address,
            values=null_values,
            null_row_reason="unresolved_price_col",
        )

    pool_target_inputs = _load_pool_target_inputs(
        dataset_id=dataset_id,
        export_id=export_id,
        pool_address=pool_address,
        created_time=created_time,
        exit_at_inception_min=float(recipe.parameters.exit_at_inception_min),
        timestamp_alignment_tolerance=timestamp_alignment_tolerance,
        ml_lab_root=ml_lab_root,
    )
    if pool_target_inputs.frame is None:
        return PoolTargetRow(
            pool_address=pool_address,
            values=null_values,
            null_row_reason=pool_target_inputs.null_row_reason,
        )
    if pool_target_inputs.frame.empty:
        return PoolTargetRow(
            pool_address=pool_address,
            values=null_values,
            null_row_reason=pool_target_inputs.null_row_reason,
        )

    pool_frame = pool_target_inputs.frame.copy()
    pool_frame["seconds_since_creation"] = (
        pool_frame["timestamp"] - created_time
    ).dt.total_seconds()
    pool_frame = pool_frame[pool_frame["seconds_since_creation"] >= 0].copy()
    if pool_frame.empty:
        return PoolTargetRow(
            pool_address=pool_address,
            values=null_values,
            null_row_reason="no_post_creation_rows",
        )
    if price_col not in pool_frame.columns:
        return PoolTargetRow(
            pool_address=pool_address,
            values=null_values,
            null_row_reason="missing_price_column",
        )

    values: dict[str, float] = {}
    for cutoff_min, output_field in zip(
        recipe.parameters.cutoff_minutes,
        recipe.output_columns,
        strict=True,
    ):
        values[output_field] = r_realizable_custom(
            pool_frame,
            entry_cutoff_min=float(cutoff_min),
            persistence_seconds=float(recipe.parameters.persistence_seconds),
            max_drop_pct=float(recipe.parameters.max_drop_pct),
            min_liq_during_persistence_usd=float(
                recipe.parameters.min_liq_during_persistence_usd
            ),
            exit_at_inception_min=float(recipe.parameters.exit_at_inception_min),
            price_col=price_col,
            min_liq_at_entry_usd=(
                float(recipe.parameters.min_liq_at_entry_usd)
                if recipe.parameters.min_liq_at_entry_usd is not None
                else None
            ),
        )

    null_row_reason = (
        "no_realizable_peak"
        if all(pd.isna(value) for value in values.values())
        else None
    )
    return PoolTargetRow(
        pool_address=pool_address,
        values=values,
        null_row_reason=null_row_reason,
    )


def materialize_target_matrix(
    recipe: TargetRecipeSpec,
    *,
    dataset_id: str,
    export_id: str,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> TargetMatrixManifest:
    """Materialize one export-scoped target matrix from frozen raw tables only."""

    export_manifest = read_dataset_export_manifest(
        dataset_id,
        export_id,
        ml_lab_root=ml_lab_root,
    )
    if recipe.required_source_tables and (
        set(recipe.required_source_tables) - set(export_manifest.source_table_names)
    ):
        missing_tables = sorted(
            set(recipe.required_source_tables) - set(export_manifest.source_table_names)
        )
        raise TargetMatrixMaterializationError(
            f"export '{export_id}' is missing required source tables: {missing_tables}"
        )

    artifact_root = target_matrix_path(
        dataset_id,
        export_id,
        recipe.target_matrix_id,
        ml_lab_root=ml_lab_root,
    )
    ensure_path_absent(artifact_root)
    artifact_root.mkdir(parents=True, exist_ok=False)

    membership = _load_pool_membership(
        dataset_id=dataset_id,
        export_id=export_id,
        ml_lab_root=ml_lab_root,
    )
    pool_metadata_map = _load_pool_metadata_map(
        dataset_id=dataset_id,
        export_id=export_id,
        ml_lab_root=ml_lab_root,
    )
    timestamp_alignment_tolerance = _target_input_alignment_tolerance(export_manifest)
    target_input_alignment_policy = _target_input_alignment_policy(
        export_manifest,
        exit_at_inception_min=float(recipe.parameters.exit_at_inception_min),
    )

    pool_rows = [
        _compute_pool_targets(
            recipe,
            dataset_id=dataset_id,
            export_id=export_id,
            pool_address=pool_address,
            pool_metadata=pool_metadata_map.get(pool_address),
            timestamp_alignment_tolerance=timestamp_alignment_tolerance,
            ml_lab_root=ml_lab_root,
        )
        for pool_address in membership
    ]
    data_rows = [
        {
            "pool_address": pool_row.pool_address,
            **pool_row.values,
        }
        for pool_row in pool_rows
    ]
    target_frame = pd.DataFrame(data_rows)
    expected_columns = ["pool_address", *recipe.output_columns]
    target_frame = target_frame.loc[:, expected_columns]
    if len(target_frame) != len(membership):
        raise TargetMatrixMaterializationError(
            "target matrix row_count must match frozen membership row_count"
        )

    if target_frame["pool_address"].duplicated(keep=False).any():
        duplicates = sorted(
            str(value)
            for value in target_frame.loc[
                target_frame["pool_address"].duplicated(keep=False),
                "pool_address",
            ]
            .dropna()
            .unique()
            .tolist()
        )
        raise TargetMatrixMaterializationError(
            f"target matrix contains duplicate pool_address rows: {duplicates}"
        )

    write_parquet_dataframe(
        target_frame,
        target_matrix_data_path(
            dataset_id,
            export_id,
            recipe.target_matrix_id,
            ml_lab_root=ml_lab_root,
        ),
    )

    all_null_reason_counts = Counter(
        pool_row.null_row_reason
        for pool_row in pool_rows
        if pool_row.null_row_reason is not None
    )
    producer, producer_git_sha = build_producer_manifest(
        entrypoint_path=SCRIPTS_ROOT / "materialize_target_matrix.py",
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
    artifact_fingerprint = semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=normalize_semantic_payload(
                recipe.normalized_payload()
            ),
            upstream_artifact_fingerprints={
                "dataset_export": export_manifest.artifact_fingerprint,
            },
            execution_parameters={
                "export_id": export_id,
                "target_matrix_id": recipe.target_matrix_id,
                "target_input_alignment_policy": target_input_alignment_policy,
            },
            producer_code_fingerprint=producer.producer_code_fingerprint,
        )
    )
    upstream_artifacts = (
        UpstreamArtifactRef(
            artifact_kind=export_manifest.artifact_kind,
            artifact_id=export_manifest.export_id,
            artifact_fingerprint=export_manifest.artifact_fingerprint,
        ),
    )
    manifest = TargetMatrixManifest(
        dataset_id=dataset_id,
        export_id=export_id,
        target_matrix_id=recipe.target_matrix_id,
        target_recipe_id=recipe.target_recipe_id,
        recipe_kind=recipe.recipe_kind,
        target_input_source_kind=recipe.target_input_source_kind,
        output_columns=tuple(recipe.output_columns),
        recipe_parameters=recipe.parameters.model_dump(mode="json", exclude_none=True),
        required_source_tables=tuple(recipe.required_source_tables),
        target_input_alignment_policy=target_input_alignment_policy,
        upstream_artifacts=upstream_artifacts,
        membership_pool_count=int(len(membership)),
        row_count=int(len(target_frame)),
        all_null_row_count=int(
            sum(bool(pool_row.null_row_reason) for pool_row in pool_rows)
        ),
        all_null_reason_counts=dict(sorted(all_null_reason_counts.items())),
        produced_at_utc=utc_now_iso(),
        artifact_fingerprint=artifact_fingerprint,
        producer=producer,
        producer_git_sha=producer_git_sha,
    )
    write_manifest(
        manifest,
        target_matrix_manifest_path(
            dataset_id,
            export_id,
            recipe.target_matrix_id,
            ml_lab_root=ml_lab_root,
        ),
    )
    return manifest


def materialize_target_matrix_from_recipe_file(
    recipe_path: Path,
    *,
    dataset_id: str,
    export_id: str,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> TargetMatrixManifest:
    """Load one recipe source from disk and materialize its target matrix."""

    recipe = load_target_recipe_file(recipe_path)
    return materialize_target_matrix(
        recipe,
        dataset_id=dataset_id,
        export_id=export_id,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
