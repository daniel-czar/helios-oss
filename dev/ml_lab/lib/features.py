"""Feature-frame materialization and reuse helpers for the ML lab workspace."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, cast

import pandas as pd

from dev.ml_lab.lib.artifacts import read_manifest, write_manifest
from dev.ml_lab.lib.bootstrap_common import (
    build_producer_manifest,
    ensure_path_absent,
    load_feature_spec_file,
    load_task_spec_file,
    read_dataset_export_manifest,
    read_parquet,
    read_representation_manifest,
    read_split_manifest,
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
    DerivedRepresentationManifest,
    FeatureFrameManifest,
    ProducerCodeManifest,
    SidecarFrameManifest,
    SidecarPackageManifest,
    SplitManifest,
    UpstreamArtifactRef,
    sidecar_frame_artifact_id,
)
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    REPO_ROOT,
    SCRIPTS_ROOT,
    feature_frame_data_path,
    feature_frame_manifest_path,
    feature_frame_path,
    representation_pool_data_path,
    sidecar_frame_data_path,
    sidecar_frame_manifest_path,
    sidecar_package_manifest_path,
    split_data_path,
)
from dev.ml_lab.lib.preprocessing import (
    apply_materialization_safe_preprocessing,
    columns_with_missing_summary,
    materialization_preprocessing_spec_payload,
    resolved_preprocessing_contract,
)
from dev.ml_lab.lib.specs.features import (
    FeatureColumnSpec,
    FeatureSpec,
    SidecarFrameInputSpec,
)
from dev.ml_lab.lib.specs.loaders import load_all_specs
from dev.ml_lab.lib.specs.tasks import TaskSpec
from dev.ml_lab.lib.sidecar_packages import sidecar_package_manifest_fingerprint


class FeatureFrameMaterializationError(ValueError):
    """Raised when feature-frame materialization cannot complete cleanly."""


_SIDECAR_PACKAGE_VALIDATOR_ENTRYPOINT = "dev/ml_lab/scripts/validate_sidecar_package.py"


@dataclass(frozen=True)
class _ResolvedSidecarFrameInput:
    """Resolved sidecar frame manifest, payload, and output-column mapping."""

    input_spec: SidecarFrameInputSpec
    manifest: SidecarFrameManifest
    package_manifest: SidecarPackageManifest
    frame: pd.DataFrame
    output_column_names: tuple[str, ...]
    emitted_column_names: tuple[str, ...]


def build_feature_frame_producer_manifest(
    *,
    repo_root: Path = REPO_ROOT,
) -> tuple[ProducerCodeManifest, str | None]:
    """Return the producer manifest used for feature-frame identity."""

    return build_producer_manifest(
        entrypoint_path=SCRIPTS_ROOT / "build_feature_frame.py",
        producer_module_paths=(
            Path(__file__),
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "bootstrap_common.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "paths.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "manifests.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "artifacts.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "fingerprints.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "preprocessing.py",
        ),
        repo_root=repo_root,
    )


def validate_feature_task_cutoff_compatibility(
    feature_spec: FeatureSpec,
    task_spec: TaskSpec,
) -> None:
    """Reject mismatched cutoff-sensitive feature/task contracts."""

    if task_spec.cutoff_minutes is None:
        return
    if feature_spec.cutoff_minutes != task_spec.cutoff_minutes:
        raise FeatureFrameMaterializationError(
            f"feature frame '{feature_spec.feature_frame_id}' cutoff {feature_spec.cutoff_minutes}m "
            f"does not match task '{task_spec.task_id}' cutoff {task_spec.cutoff_minutes}m"
        )


def _parse_duration_to_seconds(duration: str) -> int:
    """Parse one compact duration such as 15s or 5m into seconds."""

    if duration.endswith("s"):
        return int(duration[:-1])
    if duration.endswith("m"):
        return int(duration[:-1]) * 60
    raise FeatureFrameMaterializationError(f"unsupported duration format: {duration}")


def _representation_frame_for_pool(
    *,
    dataset_id: str,
    export_id: str,
    representation_id: str,
    pool_address: str,
    ml_lab_root: Path,
) -> pd.DataFrame:
    """Load one per-pool representation frame when it exists."""

    pool_path = representation_pool_data_path(
        dataset_id,
        export_id,
        representation_id,
        pool_address,
        ml_lab_root=ml_lab_root,
    )
    if not pool_path.exists():
        return pd.DataFrame()
    frame = read_parquet(pool_path)
    if frame.empty:
        return frame
    normalized = frame.copy()
    normalized["window_end_dt"] = pd.to_datetime(normalized["window_end"], utc=True)
    inception_series = normalized.get("created_time")
    if inception_series is None or inception_series.isna().all():
        inception_series = normalized.get("inception_utc")
    if inception_series is None or inception_series.isna().all():
        raise FeatureFrameMaterializationError(
            f"representation '{representation_id}' for pool '{pool_address}' is missing created_time/inception_utc"
        )
    normalized["inception_dt"] = pd.to_datetime(inception_series, utc=True)
    normalized["elapsed_seconds"] = (
        normalized["window_end_dt"] - normalized["inception_dt"]
    ).dt.total_seconds()
    return normalized.sort_values("window_end_dt").reset_index(drop=True)


def _frame_up_to_cutoff(
    frame: pd.DataFrame,
    *,
    cutoff_minutes: int,
) -> pd.DataFrame:
    """Return only observations that stay within the declared cutoff."""

    if frame.empty:
        return frame
    cutoff_seconds = cutoff_minutes * 60
    return frame.loc[frame["elapsed_seconds"] <= cutoff_seconds].copy()


def _snapshot_row(frame: pd.DataFrame) -> pd.Series | None:
    """Return the latest row at or before cutoff."""

    if frame.empty:
        return None
    return frame.sort_values("window_end_dt").iloc[-1]


def _window_slice(
    frame: pd.DataFrame,
    *,
    snapshot_time: pd.Timestamp,
    window_seconds: int,
) -> pd.DataFrame:
    """Return rows that fall within the trailing window from the cutoff snapshot."""

    lower_bound = snapshot_time - pd.Timedelta(seconds=window_seconds)
    return frame.loc[frame["window_end_dt"] > lower_bound].copy()


def _numeric_value(row: pd.Series | None, column_name: str) -> float | None:
    """Return one numeric value from a snapshot row when present."""

    if row is None:
        return None
    value = row.get(column_name)
    if value is None or pd.isna(value):
        return None
    return float(value)


_CANONICAL_SNAPSHOT_COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "swap_count_15s": ("swap_count", "tx_count_15s"),
}

_CANONICAL_SNAPSHOT_DEFAULTS: dict[str, tuple[float, str]] = {
    "swap_count_15s": (0.0, "default_zero"),
}

_TRAJECTORY_COLUMN_PATTERN = re.compile(
    r"^(?P<channel_name>.+)_step_(?P<step_index>\d{2})$"
)

_TRAJECTORY_COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "price_state": (
        "price_state",
        "token1_price_vs_token2",
        "price_base_per_token",
        "closing_price",
        "price_last_swap",
    ),
    "liquidity_usd_locf": ("liquidity_usd_locf", "liquidity_usd"),
    "swap_count_15s": ("swap_count_15s", "swap_count", "tx_count_15s"),
    "volume_15s_usd": ("volume_15s_usd", "volume_usd"),
    "unique_traders_15s": ("unique_traders_15s", "unique_traders"),
}

_DENSE_GRID_SUMMARY_FEATURE_NAMES = frozenset(
    {
        "return_15m",
        "realized_vol_15s_mad_preT15",
        "jump_95p_abs_return_15s_preT15",
        "max_drawdown_preT15",
        "buy_pressure_15m",
        "buy_pressure_last120s",
        "net_buy_volume_usd_15m",
        "ofi_reversal_count",
        "liquidity_change_ratio_15m",
        "liquidity_growth_rate_last_5m",
        "volume_liquidity_ratio_15m",
    }
)
_SUMMARY_PRICE_COLUMN_ALIASES = ("closing_price", "price_base_per_token")
_SUMMARY_BUY_VOLUME_COLUMN_ALIASES = ("buy_volume_usd", "buy_volume_15s_usd")
_SUMMARY_SELL_VOLUME_COLUMN_ALIASES = ("sell_volume_usd", "sell_volume_15s_usd")
_SUMMARY_LIQUIDITY_COLUMN_ALIASES = ("liquidity_usd_locf", "liquidity_usd")
_SUMMARY_TOTAL_VOLUME_COLUMN_ALIASES = ("volume_usd", "volume_15s_usd")


def _aliased_row_value(
    requested_name: str,
    *,
    row: pd.Series | None,
    alias_map: Mapping[str, tuple[str, ...]],
    default_map: Mapping[str, tuple[float, str]],
    descriptor_suffix: str,
) -> tuple[float | None, str] | None:
    """Resolve one canonical field through ordered aliases for any single row."""

    candidate_columns = alias_map.get(requested_name)
    if candidate_columns is None:
        return None

    if row is not None:
        for candidate_column in candidate_columns:
            if candidate_column not in row.index:
                continue
            candidate_value = _numeric_value(row, candidate_column)
            if candidate_value is None:
                continue
            return candidate_value, f"{candidate_column}@{descriptor_suffix}"

    default_value = default_map.get(requested_name)
    if default_value is not None:
        default_numeric, default_descriptor = default_value
        return default_numeric, f"{default_descriptor}@{descriptor_suffix}"
    return None, f"{candidate_columns[0]}@{descriptor_suffix}"


def _aliased_snapshot_value(
    requested_name: str,
    *,
    snapshot: pd.Series | None,
) -> tuple[float | None, str] | None:
    """Resolve one canonical snapshot field through stable aliases when needed."""

    return _aliased_row_value(
        requested_name,
        row=snapshot,
        alias_map=_CANONICAL_SNAPSHOT_COLUMN_ALIASES,
        default_map=_CANONICAL_SNAPSHOT_DEFAULTS,
        descriptor_suffix="cutoff",
    )


def _trajectory_feature_request(
    column_name: str,
) -> tuple[str, int] | None:
    """Return the canonical trajectory channel and ordered step when requested."""

    match = _TRAJECTORY_COLUMN_PATTERN.fullmatch(column_name)
    if match is None:
        return None
    channel_name = match.group("channel_name")
    if channel_name not in _TRAJECTORY_COLUMN_ALIASES:
        return None
    return channel_name, int(match.group("step_index"))


def _trajectory_step_count(feature_spec: FeatureSpec) -> int | None:
    """Return the declared fixed-horizon length when a trajectory family is present."""

    channel_steps: dict[str, set[int]] = {}
    for feature_column in feature_spec.feature_columns:
        request = _trajectory_feature_request(feature_column.name)
        if request is None:
            continue
        channel_name, step_index = request
        channel_steps.setdefault(channel_name, set()).add(step_index)

    if not channel_steps:
        return None

    max_step_index = max(
        step_index for steps in channel_steps.values() for step_index in steps
    )
    expected_steps = set(range(max_step_index + 1))
    for channel_name, observed_steps in sorted(channel_steps.items()):
        if observed_steps != expected_steps:
            raise FeatureFrameMaterializationError(
                "trajectory feature family must declare the same contiguous step set "
                f"for every channel; channel '{channel_name}' has steps {sorted(observed_steps)} "
                f"but expected {sorted(expected_steps)}"
            )
    return max_step_index + 1


def _ordered_trajectory_rows(
    frame: pd.DataFrame,
    *,
    step_count: int,
) -> pd.DataFrame:
    """Return the fixed-horizon trailing slice in stable oldest-to-newest order."""

    if frame.empty:
        return frame
    return frame.sort_values("window_end_dt").tail(step_count).reset_index(drop=True)


def _trajectory_feature_value(
    *,
    truncated_frame: pd.DataFrame,
    channel_name: str,
    step_index: int,
    step_count: int,
) -> tuple[float | None, str]:
    """Return one deterministic fixed-horizon trajectory value plus its descriptor."""

    descriptor_suffix = f"step_{step_index:02d}"
    ordered_rows = _ordered_trajectory_rows(truncated_frame, step_count=step_count)
    missing_lead_steps = max(step_count - len(ordered_rows), 0)
    if step_index < missing_lead_steps:
        aliased_missing = _aliased_row_value(
            channel_name,
            row=None,
            alias_map=_TRAJECTORY_COLUMN_ALIASES,
            default_map={},
            descriptor_suffix=descriptor_suffix,
        )
        if aliased_missing is not None:
            return aliased_missing
        return None, f"{channel_name}@{descriptor_suffix}"

    row_index = step_index - missing_lead_steps
    if row_index < 0 or row_index >= len(ordered_rows):
        raise FeatureFrameMaterializationError(
            f"trajectory step {step_index} is out of range for channel '{channel_name}'"
        )

    row = ordered_rows.iloc[row_index]
    aliased_value = _aliased_row_value(
        channel_name,
        row=row,
        alias_map=_TRAJECTORY_COLUMN_ALIASES,
        default_map={},
        descriptor_suffix=descriptor_suffix,
    )
    if aliased_value is not None:
        return aliased_value
    if channel_name in row.index:
        return _numeric_value(row, channel_name), f"{channel_name}@{descriptor_suffix}"
    raise FeatureFrameMaterializationError(
        f"unsupported trajectory channel '{channel_name}'"
    )


def _rolling_sum(
    frame: pd.DataFrame,
    *,
    source_column: str,
    snapshot_time: pd.Timestamp,
    window_seconds: int,
) -> float | None:
    """Compute one trailing-window sum."""

    if source_column not in frame.columns:
        return None
    sliced = _window_slice(
        frame,
        snapshot_time=snapshot_time,
        window_seconds=window_seconds,
    )
    if sliced.empty:
        return None
    values = pd.to_numeric(sliced[source_column], errors="coerce").dropna()
    if values.empty:
        return None
    return float(values.sum())


def _summary_descriptor(
    *,
    source_columns: tuple[str, ...],
    feature_name: str,
) -> str:
    """Return one stable descriptor for a summary-stat source family."""

    return f"{'|'.join(source_columns)}@{feature_name}"


def _coalesced_numeric_series(
    frame: pd.DataFrame,
    *,
    candidate_columns: tuple[str, ...],
) -> pd.Series:
    """Return one per-row numeric series through a stable alias order."""

    resolved = pd.Series(float("nan"), index=frame.index, dtype="float64")
    for candidate_column in candidate_columns:
        if candidate_column not in frame.columns:
            continue
        candidate_values = pd.to_numeric(frame[candidate_column], errors="coerce")
        resolved = resolved.combine_first(candidate_values)
    return resolved


def _valid_positive_series(series: pd.Series) -> pd.Series:
    """Return only positive numeric values in their original order."""

    return series.loc[series.notna() & (series > 0)]


def _change_ratio_from_series(series: pd.Series) -> float | None:
    """Return first-to-last ratio minus one for one positive-valued path."""

    valid_series = _valid_positive_series(series)
    if valid_series.empty:
        return None
    first_value = float(valid_series.iloc[0])
    last_value = float(valid_series.iloc[-1])
    return (last_value / first_value) - 1.0


def _adjacent_simple_returns(series: pd.Series) -> pd.Series:
    """Return adjacent simple returns without bridging across missing rows."""

    previous_values = series.shift(1)
    valid_pairs = (
        series.notna() & previous_values.notna() & (series > 0) & (previous_values > 0)
    )
    if not valid_pairs.any():
        return pd.Series(dtype="float64")
    returns = (series / previous_values) - 1.0
    return returns.loc[valid_pairs].astype("float64")


def _summary_window_frame(
    frame: pd.DataFrame,
    *,
    snapshot: pd.Series | None,
    window_seconds: int,
) -> pd.DataFrame:
    """Return one trailing summary window from the cutoff snapshot."""

    if snapshot is None:
        return frame.iloc[0:0].copy()
    return _window_slice(
        frame,
        snapshot_time=snapshot["window_end_dt"],
        window_seconds=window_seconds,
    )


def _summary_feature_value(
    feature_name: str,
    *,
    truncated_frame: pd.DataFrame,
    snapshot: pd.Series | None,
    cutoff_minutes: int,
) -> tuple[float | None, str] | None:
    """Return one supported dense-grid summary-stat value plus descriptor."""

    if feature_name not in _DENSE_GRID_SUMMARY_FEATURE_NAMES:
        return None
    if cutoff_minutes != 15:
        raise FeatureFrameMaterializationError(
            f"summary feature column '{feature_name}' requires cutoff t15"
        )

    summary_frame_15m = _summary_window_frame(
        truncated_frame,
        snapshot=snapshot,
        window_seconds=15 * 60,
    )

    if feature_name in {
        "return_15m",
        "realized_vol_15s_mad_preT15",
        "jump_95p_abs_return_15s_preT15",
        "max_drawdown_preT15",
    }:
        price_series = _coalesced_numeric_series(
            summary_frame_15m,
            candidate_columns=_SUMMARY_PRICE_COLUMN_ALIASES,
        )
        valid_prices = _valid_positive_series(price_series)
        descriptor = _summary_descriptor(
            source_columns=_SUMMARY_PRICE_COLUMN_ALIASES,
            feature_name=feature_name,
        )
        if feature_name == "return_15m":
            return _change_ratio_from_series(price_series), descriptor
        if valid_prices.empty:
            return None, descriptor
        if feature_name == "max_drawdown_preT15":
            running_peak = valid_prices.cummax()
            drawdown = 1.0 - (valid_prices / running_peak)
            return float(drawdown.max()), descriptor

        returns = _adjacent_simple_returns(price_series)
        if returns.empty:
            return 0.0, descriptor
        if feature_name == "realized_vol_15s_mad_preT15":
            median_return = float(returns.median())
            mad_value = (returns - median_return).abs().median()
            return float(mad_value), descriptor
        jump_value = returns.abs().quantile(0.95)
        return float(jump_value), descriptor

    if feature_name in {
        "buy_pressure_15m",
        "buy_pressure_last120s",
        "net_buy_volume_usd_15m",
        "ofi_reversal_count",
    }:
        window_seconds = 120 if feature_name == "buy_pressure_last120s" else 15 * 60
        summary_frame = _summary_window_frame(
            truncated_frame,
            snapshot=snapshot,
            window_seconds=window_seconds,
        )
        buy_series = _coalesced_numeric_series(
            summary_frame,
            candidate_columns=_SUMMARY_BUY_VOLUME_COLUMN_ALIASES,
        )
        sell_series = _coalesced_numeric_series(
            summary_frame,
            candidate_columns=_SUMMARY_SELL_VOLUME_COLUMN_ALIASES,
        )
        valid_pairs = buy_series.notna() & sell_series.notna()
        descriptor = (
            _summary_descriptor(
                source_columns=_SUMMARY_BUY_VOLUME_COLUMN_ALIASES,
                feature_name=feature_name,
            )
            + "+"
            + _summary_descriptor(
                source_columns=_SUMMARY_SELL_VOLUME_COLUMN_ALIASES,
                feature_name=feature_name,
            )
        )
        if not valid_pairs.any():
            return None, descriptor

        paired_buy = buy_series.loc[valid_pairs]
        paired_sell = sell_series.loc[valid_pairs]
        if feature_name in {"buy_pressure_15m", "buy_pressure_last120s"}:
            total_flow = float(paired_buy.sum() + paired_sell.sum())
            if total_flow <= 0.0:
                return None, descriptor
            return float(paired_buy.sum() / total_flow), descriptor
        if feature_name == "net_buy_volume_usd_15m":
            net_buy_volume = (paired_buy - paired_sell).sum()
            return float(net_buy_volume), descriptor

        imbalance_signs = [
            1 if value > 0 else -1
            for value in (paired_buy - paired_sell).tolist()
            if value != 0
        ]
        reversal_count = sum(
            1
            for previous_sign, current_sign in zip(
                imbalance_signs,
                imbalance_signs[1:],
            )
            if previous_sign != current_sign
        )
        return float(reversal_count), descriptor

    if feature_name in {
        "liquidity_change_ratio_15m",
        "liquidity_growth_rate_last_5m",
        "volume_liquidity_ratio_15m",
    }:
        window_seconds = (
            5 * 60 if feature_name == "liquidity_growth_rate_last_5m" else 15 * 60
        )
        summary_frame = _summary_window_frame(
            truncated_frame,
            snapshot=snapshot,
            window_seconds=window_seconds,
        )
        liquidity_series = _coalesced_numeric_series(
            summary_frame,
            candidate_columns=_SUMMARY_LIQUIDITY_COLUMN_ALIASES,
        )
        liquidity_descriptor = _summary_descriptor(
            source_columns=_SUMMARY_LIQUIDITY_COLUMN_ALIASES,
            feature_name=feature_name,
        )
        if feature_name in {
            "liquidity_change_ratio_15m",
            "liquidity_growth_rate_last_5m",
        }:
            return _change_ratio_from_series(liquidity_series), liquidity_descriptor

        volume_series = _coalesced_numeric_series(
            summary_frame,
            candidate_columns=_SUMMARY_TOTAL_VOLUME_COLUMN_ALIASES,
        )
        valid_liquidity = _valid_positive_series(liquidity_series)
        valid_volume = volume_series.dropna()
        if valid_liquidity.empty or valid_volume.empty:
            return (
                None,
                liquidity_descriptor
                + "+"
                + _summary_descriptor(
                    source_columns=_SUMMARY_TOTAL_VOLUME_COLUMN_ALIASES,
                    feature_name=feature_name,
                ),
            )
        return (
            float(valid_volume.sum() / valid_liquidity.mean()),
            liquidity_descriptor
            + "+"
            + _summary_descriptor(
                source_columns=_SUMMARY_TOTAL_VOLUME_COLUMN_ALIASES,
                feature_name=feature_name,
            ),
        )

    raise FeatureFrameMaterializationError(
        f"unsupported feature column '{feature_name}' from source 'dense_grid_15s_v1'"
    )


def _compute_feature_value(
    feature_column: FeatureColumnSpec,
    *,
    truncated_frame: pd.DataFrame,
    snapshot: pd.Series | None,
    trajectory_step_count: int | None,
    cutoff_minutes: int,
) -> tuple[float | None, str]:
    """Compute one supported feature value plus its source descriptor."""

    trajectory_request = _trajectory_feature_request(feature_column.name)
    if trajectory_request is not None:
        if trajectory_step_count is None:
            raise FeatureFrameMaterializationError(
                f"trajectory column '{feature_column.name}' is missing a fixed horizon"
            )
        channel_name, step_index = trajectory_request
        return _trajectory_feature_value(
            truncated_frame=truncated_frame,
            channel_name=channel_name,
            step_index=step_index,
            step_count=trajectory_step_count,
        )

    summary_value = _summary_feature_value(
        feature_column.name,
        truncated_frame=truncated_frame,
        snapshot=snapshot,
        cutoff_minutes=cutoff_minutes,
    )
    if summary_value is not None:
        return summary_value

    if feature_column.name == "pool_age_seconds":
        return _numeric_value(snapshot, "elapsed_seconds"), "elapsed_seconds@cutoff"
    if feature_column.name == "liquidity_usd":
        if snapshot is None:
            return None, "liquidity_usd_locf@cutoff"
        if "liquidity_usd_locf" in snapshot.index and pd.notna(
            snapshot["liquidity_usd_locf"]
        ):
            return float(snapshot["liquidity_usd_locf"]), "liquidity_usd_locf@cutoff"
        return _numeric_value(snapshot, "liquidity_usd"), "liquidity_usd@cutoff"
    if feature_column.name == "volume_15s":
        volume_at_cutoff = _numeric_value(snapshot, "volume_15s_usd")
        if volume_at_cutoff is not None:
            return volume_at_cutoff, "volume_15s_usd@cutoff"
        return _numeric_value(snapshot, "volume_usd"), "volume_usd@cutoff"
    if feature_column.name.startswith("volume_") and feature_column.name.endswith("s"):
        if snapshot is None:
            return None, f"volume_15s_usd@{feature_column.name.split('_', 1)[1]}"
        window_seconds = _parse_duration_to_seconds(
            feature_column.name.split("_", 1)[1]
        )
        return (
            _rolling_sum(
                truncated_frame,
                source_column="volume_15s_usd",
                snapshot_time=snapshot["window_end_dt"],
                window_seconds=window_seconds,
            ),
            f"volume_15s_usd@{window_seconds}s_window",
        )
    if feature_column.name.startswith("tx_count_") and feature_column.name.endswith(
        "s"
    ):
        if snapshot is None:
            return None, f"tx_count_15s@{feature_column.name.split('_', 2)[2]}"
        window_seconds = _parse_duration_to_seconds(
            feature_column.name.split("_", 2)[2]
        )
        return (
            _rolling_sum(
                truncated_frame,
                source_column="tx_count_15s",
                snapshot_time=snapshot["window_end_dt"],
                window_seconds=window_seconds,
            ),
            f"tx_count_15s@{window_seconds}s_window",
        )
    if feature_column.name.startswith(
        "unique_traders_"
    ) and feature_column.name.endswith("s"):
        if snapshot is None:
            return None, f"unique_traders_15s@{feature_column.name.split('_', 2)[2]}"
        window_seconds = _parse_duration_to_seconds(
            feature_column.name.split("_", 2)[2]
        )
        return (
            _rolling_sum(
                truncated_frame,
                source_column="unique_traders_15s",
                snapshot_time=snapshot["window_end_dt"],
                window_seconds=window_seconds,
            ),
            f"unique_traders_15s@{window_seconds}s_window",
        )
    aliased_snapshot_value = _aliased_snapshot_value(
        feature_column.name,
        snapshot=snapshot,
    )
    if aliased_snapshot_value is not None:
        return aliased_snapshot_value
    if snapshot is not None and feature_column.name in snapshot.index:
        return (
            _numeric_value(snapshot, feature_column.name),
            f"{feature_column.name}@cutoff",
        )
    raise FeatureFrameMaterializationError(
        f"unsupported feature column '{feature_column.name}' from source '{feature_column.source}'"
    )


def _build_pool_feature_row(
    *,
    feature_spec: FeatureSpec,
    pool_address: str,
    split_name: str,
    representation_frames: dict[str, pd.DataFrame],
) -> tuple[dict[str, Any], list[str]]:
    """Build one feature row from frozen representations only."""

    row: dict[str, Any] = {
        "pool_address": pool_address,
        "split": split_name,
        "cutoff_minutes": feature_spec.cutoff_minutes,
    }
    source_descriptors: list[str] = []
    trajectory_step_count = _trajectory_step_count(feature_spec)

    for feature_column in feature_spec.feature_columns:
        representation_frame = representation_frames.get(feature_column.source)
        if representation_frame is None:
            raise FeatureFrameMaterializationError(
                f"feature source '{feature_column.source}' was not materialized"
            )
        truncated_frame = _frame_up_to_cutoff(
            representation_frame,
            cutoff_minutes=feature_spec.cutoff_minutes,
        )
        snapshot = _snapshot_row(truncated_frame)
        feature_value, descriptor = _compute_feature_value(
            feature_column,
            truncated_frame=truncated_frame,
            snapshot=snapshot,
            trajectory_step_count=trajectory_step_count,
            cutoff_minutes=feature_spec.cutoff_minutes,
        )
        row[feature_column.name] = feature_value
        source_descriptors.append(f"{feature_column.source}:{descriptor}")
    return row, source_descriptors


def _feature_frame_upstream_contract(
    *,
    export_manifest: DatasetExportManifest,
    split_manifest: SplitManifest,
    representation_manifests: Mapping[str, DerivedRepresentationManifest],
    sidecar_frame_manifests: Mapping[str, SidecarFrameManifest] | None = None,
    sidecar_package_manifests: Mapping[str, SidecarPackageManifest] | None = None,
) -> tuple[tuple[UpstreamArtifactRef, ...], dict[str, str]]:
    """Return the canonical upstream lineage contract for one feature frame."""

    upstream_artifacts = [
        UpstreamArtifactRef(
            artifact_kind=export_manifest.artifact_kind,
            artifact_id=export_manifest.export_id,
            artifact_fingerprint=export_manifest.artifact_fingerprint,
        ),
        UpstreamArtifactRef(
            artifact_kind=split_manifest.artifact_kind,
            artifact_id=split_manifest.split_id,
            artifact_fingerprint=split_manifest.artifact_fingerprint,
        ),
    ]
    upstream_fingerprints = {
        "dataset_export": export_manifest.artifact_fingerprint,
        "split": split_manifest.artifact_fingerprint,
    }
    for representation_id, representation_manifest in representation_manifests.items():
        upstream_artifacts.append(
            UpstreamArtifactRef(
                artifact_kind=representation_manifest.artifact_kind,
                artifact_id=representation_manifest.representation_id,
                artifact_fingerprint=representation_manifest.artifact_fingerprint,
            )
        )
        upstream_fingerprints[f"derived_representation:{representation_id}"] = (
            representation_manifest.artifact_fingerprint
        )
    for frame_key, sidecar_manifest in (sidecar_frame_manifests or {}).items():
        upstream_artifacts.append(
            UpstreamArtifactRef(
                artifact_kind=sidecar_manifest.artifact_kind,
                artifact_id=sidecar_manifest.artifact_id,
                artifact_fingerprint=sidecar_manifest.artifact_fingerprint,
            )
        )
        upstream_fingerprints[f"sidecar_frame:{frame_key}"] = (
            sidecar_manifest.artifact_fingerprint
        )
    for package_id, package_manifest in (sidecar_package_manifests or {}).items():
        upstream_artifacts.append(
            UpstreamArtifactRef(
                artifact_kind=package_manifest.artifact_kind,
                artifact_id=package_manifest.artifact_id,
                artifact_fingerprint=package_manifest.artifact_fingerprint,
            )
        )
        upstream_fingerprints[f"sidecar_package:{package_id}"] = (
            package_manifest.artifact_fingerprint
        )
    return tuple(upstream_artifacts), upstream_fingerprints


def _sidecar_input_dataset_id(
    input_spec: SidecarFrameInputSpec,
    *,
    feature_dataset_id: str,
) -> str:
    """Return the dataset ID for one sidecar input declaration."""

    return input_spec.dataset_id or feature_dataset_id


def _require_unique_join_keys(
    frame: pd.DataFrame,
    *,
    join_keys: tuple[str, ...],
    context: str,
) -> None:
    """Reject duplicate join keys in a frame that must join one-to-one."""

    missing_columns = sorted(set(join_keys) - set(frame.columns))
    if missing_columns:
        raise FeatureFrameMaterializationError(
            f"{context} is missing join columns: {missing_columns}"
        )
    duplicate_count = int(frame.duplicated(list(join_keys), keep=False).sum())
    if duplicate_count:
        raise FeatureFrameMaterializationError(
            f"{context} has duplicate join keys: {duplicate_count}"
        )


def _join_key_tuples(
    frame: pd.DataFrame,
    *,
    join_keys: tuple[str, ...],
) -> set[tuple[object, ...]]:
    """Return comparable join-key tuples for row-set drift checks."""

    return {
        tuple(row[column] for column in join_keys)
        for row in frame.loc[:, list(join_keys)].to_dict(orient="records")
    }


def _split_counts(frame: pd.DataFrame) -> dict[str, int]:
    """Return split counts for a feature or sidecar frame."""

    if "split" not in frame.columns:
        return {"all": int(len(frame))}
    return {
        str(split_name): int(count)
        for split_name, count in frame["split"].value_counts().sort_index().items()
    }


def _resolve_sidecar_frame_inputs(
    feature_spec: FeatureSpec,
    *,
    dataset_id: str,
    export_id: str,
    split_id: str,
    ml_lab_root: Path,
) -> tuple[_ResolvedSidecarFrameInput, ...]:
    """Load declared sidecar frames and validate their local input contracts."""

    resolved_inputs: list[_ResolvedSidecarFrameInput] = []
    for input_spec in feature_spec.sidecar_frame_inputs:
        input_dataset_id = _sidecar_input_dataset_id(
            input_spec,
            feature_dataset_id=dataset_id,
        )
        manifest_path = sidecar_frame_manifest_path(
            input_dataset_id,
            input_spec.sidecar_frame_id,
            ml_lab_root=ml_lab_root,
        )
        manifest = read_manifest(manifest_path)
        if not isinstance(manifest, SidecarFrameManifest):
            raise FeatureFrameMaterializationError(
                f"sidecar input '{input_spec.sidecar_frame_id}' is not a sidecar-frame manifest"
            )
        if manifest.dataset_id != input_dataset_id:
            raise FeatureFrameMaterializationError(
                f"sidecar input '{input_spec.sidecar_frame_id}' dataset mismatch"
            )
        if manifest.sidecar_frame_id != input_spec.sidecar_frame_id:
            raise FeatureFrameMaterializationError(
                f"sidecar input '{input_spec.sidecar_frame_id}' ID mismatch"
            )
        if manifest.export_id != export_id:
            raise FeatureFrameMaterializationError(
                f"sidecar input '{input_spec.sidecar_frame_id}' export mismatch"
            )
        if (
            manifest.score_corpus_ref.split_id is not None
            and manifest.score_corpus_ref.split_id != split_id
        ):
            raise FeatureFrameMaterializationError(
                f"sidecar input '{input_spec.sidecar_frame_id}' split mismatch"
            )
        if tuple(input_spec.join_keys) != tuple(manifest.join_keys):
            raise FeatureFrameMaterializationError(
                f"sidecar input '{input_spec.sidecar_frame_id}' join keys do not match manifest"
            )
        if manifest.target_access_audit.passed is not True:
            raise FeatureFrameMaterializationError(
                f"sidecar input '{input_spec.sidecar_frame_id}' target-access audit did not pass"
            )
        _validate_sidecar_frame_recipe_contract(manifest, ml_lab_root=ml_lab_root)
        package_manifest = _validate_sidecar_input_package_gate(
            input_spec,
            manifest,
            input_dataset_id=input_dataset_id,
            ml_lab_root=ml_lab_root,
        )

        output_column_names = tuple(column.name for column in manifest.output_columns)
        required_outputs = input_spec.required_output_columns or output_column_names
        missing_outputs = sorted(set(required_outputs) - set(output_column_names))
        if missing_outputs:
            raise FeatureFrameMaterializationError(
                f"sidecar input '{input_spec.sidecar_frame_id}' is missing declared outputs: {missing_outputs}"
            )
        unknown_rename_sources = sorted(
            set(input_spec.column_renames) - set(required_outputs)
        )
        if unknown_rename_sources:
            raise FeatureFrameMaterializationError(
                f"sidecar input '{input_spec.sidecar_frame_id}' has unknown rename sources: {unknown_rename_sources}"
            )
        emitted_names = tuple(
            input_spec.column_renames.get(column_name, column_name)
            for column_name in required_outputs
        )
        duplicate_emitted_names = sorted(
            {name for name in emitted_names if emitted_names.count(name) > 1}
        )
        if duplicate_emitted_names:
            raise FeatureFrameMaterializationError(
                f"sidecar input '{input_spec.sidecar_frame_id}' emits duplicate columns: {duplicate_emitted_names}"
            )
        frame = read_parquet(
            sidecar_frame_data_path(
                input_dataset_id,
                input_spec.sidecar_frame_id,
                ml_lab_root=ml_lab_root,
            )
        )
        _require_unique_join_keys(
            frame,
            join_keys=input_spec.join_keys,
            context=f"sidecar input '{input_spec.sidecar_frame_id}'",
        )
        if int(len(frame)) != manifest.row_count:
            raise FeatureFrameMaterializationError(
                f"sidecar input '{input_spec.sidecar_frame_id}' row count does not match manifest"
            )
        if manifest.split_counts and "split" not in frame.columns:
            raise FeatureFrameMaterializationError(
                f"sidecar input '{input_spec.sidecar_frame_id}' payload is missing split counts column"
            )
        if manifest.split_counts:
            payload_split_counts = _split_counts(frame)
            if payload_split_counts != manifest.split_counts:
                raise FeatureFrameMaterializationError(
                    f"sidecar input '{input_spec.sidecar_frame_id}' split counts do not match manifest"
                )
        missing_frame_outputs = sorted(set(required_outputs) - set(frame.columns))
        if missing_frame_outputs:
            raise FeatureFrameMaterializationError(
                f"sidecar input '{input_spec.sidecar_frame_id}' payload is missing outputs: {missing_frame_outputs}"
            )
        _validate_sidecar_frame_fingerprint(
            manifest,
            frame,
            ml_lab_root=ml_lab_root,
        )
        resolved_inputs.append(
            _ResolvedSidecarFrameInput(
                input_spec=input_spec,
                manifest=manifest,
                package_manifest=package_manifest,
                frame=frame,
                output_column_names=tuple(required_outputs),
                emitted_column_names=emitted_names,
            )
        )
    return tuple(resolved_inputs)


def _validate_sidecar_input_package_gate(
    input_spec: SidecarFrameInputSpec,
    manifest: SidecarFrameManifest,
    *,
    input_dataset_id: str,
    ml_lab_root: Path,
) -> SidecarPackageManifest:
    """Require sidecar feature inputs to be backed by a passed P4 package."""

    expected_package_path = (
        ml_lab_root.resolve()
        / "artifacts"
        / "sidecar_packages"
        / input_spec.sidecar_package_id
        / "manifest.json"
    )
    package_path = sidecar_package_manifest_path(
        input_spec.sidecar_package_id,
        ml_lab_root=ml_lab_root,
    )
    if package_path.resolve() != expected_package_path:
        raise FeatureFrameMaterializationError(
            f"sidecar input '{input_spec.sidecar_frame_id}' package ID is not canonical"
        )
    try:
        package_manifest = read_manifest(package_path)
    except (OSError, ValueError) as exc:
        raise FeatureFrameMaterializationError(
            f"sidecar input '{input_spec.sidecar_frame_id}' package manifest is missing or invalid: {exc}"
        ) from exc
    if not isinstance(package_manifest, SidecarPackageManifest):
        raise FeatureFrameMaterializationError(
            f"sidecar input '{input_spec.sidecar_frame_id}' package manifest is missing"
        )
    if package_manifest.sidecar_package_id != input_spec.sidecar_package_id:
        raise FeatureFrameMaterializationError(
            f"sidecar input '{input_spec.sidecar_frame_id}' package ID mismatch"
        )
    if package_manifest.package_validation_status != "passed":
        raise FeatureFrameMaterializationError(
            f"sidecar input '{input_spec.sidecar_frame_id}' package did not pass validation"
        )
    if (
        Path(package_manifest.producer.entrypoint_path).as_posix()
        != _SIDECAR_PACKAGE_VALIDATOR_ENTRYPOINT
    ):
        raise FeatureFrameMaterializationError(
            f"sidecar input '{input_spec.sidecar_frame_id}' package was not produced by the official package validator"
        )
    if (
        sidecar_package_manifest_fingerprint(package_manifest)
        != package_manifest.artifact_fingerprint
    ):
        raise FeatureFrameMaterializationError(
            f"sidecar input '{input_spec.sidecar_frame_id}' package artifact fingerprint is stale"
        )
    matching_frame_refs = [
        frame_ref
        for frame_ref in package_manifest.required_sidecar_frame_refs
        if frame_ref.dataset_id == input_dataset_id
        and frame_ref.sidecar_frame_id == manifest.sidecar_frame_id
    ]
    if not matching_frame_refs:
        raise FeatureFrameMaterializationError(
            f"sidecar input '{input_spec.sidecar_frame_id}' is not covered by its package manifest"
        )
    if not any(
        frame_ref.artifact_fingerprint == manifest.artifact_fingerprint
        for frame_ref in matching_frame_refs
    ):
        raise FeatureFrameMaterializationError(
            f"sidecar input '{input_spec.sidecar_frame_id}' package fingerprint does not match manifest"
        )
    return package_manifest


def _sidecar_package_manifests_by_id(
    sidecar_inputs: tuple[_ResolvedSidecarFrameInput, ...],
) -> dict[str, SidecarPackageManifest]:
    """Return resolved sidecar package manifests keyed by package ID."""

    return {
        str(sidecar_input.package_manifest.sidecar_package_id): (
            sidecar_input.package_manifest
        )
        for sidecar_input in sidecar_inputs
    }


def _append_sidecar_frame_inputs(
    feature_frame: pd.DataFrame,
    *,
    sidecar_inputs: tuple[_ResolvedSidecarFrameInput, ...],
) -> tuple[pd.DataFrame, tuple[str, ...], tuple[str, ...]]:
    """Append declared sidecar columns through one-to-one feature-frame joins."""

    joined_frame = feature_frame.copy()
    emitted_columns: list[str] = []
    source_descriptors: list[str] = []
    for sidecar_input in sidecar_inputs:
        join_keys = tuple(sidecar_input.input_spec.join_keys)
        _require_unique_join_keys(
            joined_frame,
            join_keys=join_keys,
            context="feature frame before sidecar join",
        )
        base_keys = _join_key_tuples(joined_frame, join_keys=join_keys)
        sidecar_keys = _join_key_tuples(sidecar_input.frame, join_keys=join_keys)
        if base_keys != sidecar_keys:
            raise FeatureFrameMaterializationError(
                f"sidecar input '{sidecar_input.input_spec.sidecar_frame_id}' row set drifted from feature frame"
            )
        if "split" in joined_frame.columns:
            base_split_counts = _split_counts(joined_frame)
            if (
                sidecar_input.manifest.split_counts
                and sidecar_input.manifest.split_counts != base_split_counts
            ):
                raise FeatureFrameMaterializationError(
                    f"sidecar input '{sidecar_input.input_spec.sidecar_frame_id}' split counts drifted from feature frame"
                )
            if "split" not in sidecar_input.frame.columns:
                raise FeatureFrameMaterializationError(
                    f"sidecar input '{sidecar_input.input_spec.sidecar_frame_id}' payload is missing split counts column"
                )
            split_join_keys = tuple(dict.fromkeys((*join_keys, "split")))
            if _join_key_tuples(
                joined_frame,
                join_keys=split_join_keys,
            ) != _join_key_tuples(sidecar_input.frame, join_keys=split_join_keys):
                raise FeatureFrameMaterializationError(
                    f"sidecar input '{sidecar_input.input_spec.sidecar_frame_id}' split assignments drifted from feature frame"
                )
        elif sidecar_input.manifest.split_counts:
            raise FeatureFrameMaterializationError(
                f"sidecar input '{sidecar_input.input_spec.sidecar_frame_id}' manifest has split counts but feature frame has no split column"
            )

        collisions = sorted(set(sidecar_input.emitted_column_names) & set(joined_frame))
        if collisions:
            raise FeatureFrameMaterializationError(
                f"sidecar input '{sidecar_input.input_spec.sidecar_frame_id}' column collisions: {collisions}"
            )

        sidecar_subset = sidecar_input.frame.loc[
            :, [*join_keys, *sidecar_input.output_column_names]
        ].rename(
            columns=dict(
                zip(
                    sidecar_input.output_column_names,
                    sidecar_input.emitted_column_names,
                )
            )
        )
        joined_frame = joined_frame.merge(
            sidecar_subset,
            on=list(join_keys),
            how="left",
            validate="one_to_one",
            sort=False,
        )
        emitted_columns.extend(sidecar_input.emitted_column_names)
        frame_key = sidecar_frame_artifact_id(
            sidecar_input.manifest.dataset_id,
            sidecar_input.manifest.sidecar_frame_id,
        )
        source_descriptors.extend(
            f"sidecar_frame:{frame_key}:{source}->{emitted}"
            for source, emitted in zip(
                sidecar_input.output_column_names,
                sidecar_input.emitted_column_names,
            )
        )
    return joined_frame, tuple(emitted_columns), tuple(source_descriptors)


def _validate_sidecar_frame_fingerprint(
    manifest: SidecarFrameManifest,
    frame: pd.DataFrame,
    *,
    ml_lab_root: Path,
) -> None:
    """Reject sidecar payload bytes that no longer match their manifest."""

    loaded_specs = load_all_specs(ml_lab_root / "specs")
    recipe_spec = loaded_specs.sidecar_recipes.get(str(manifest.sidecar_recipe_id))
    if recipe_spec is None:
        raise FeatureFrameMaterializationError(
            f"sidecar input '{manifest.sidecar_frame_id}' recipe is not loaded"
        )
    expected_fingerprint = semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=cast(
                dict[str, object],
                recipe_spec.normalized_payload(),
            ),
            upstream_artifact_fingerprints=_materializer_upstream_fingerprints(
                manifest.upstream_artifacts
            ),
            execution_parameters={
                "artifact_kind": "sidecar_frame",
                "sidecar_frame_id": str(manifest.sidecar_frame_id),
                "materialization_mode": manifest.materialization_mode,
                "score_corpus_ref": manifest.score_corpus_ref.model_dump(
                    mode="json",
                    exclude_none=True,
                ),
                "row_count": int(len(frame)),
                "split_counts": manifest.split_counts,
                "data_fingerprint": _sidecar_frame_payload_fingerprint(frame),
                "target_access_audit": manifest.target_access_audit.model_dump(
                    mode="json",
                    exclude_none=True,
                ),
            },
            producer_code_fingerprint=manifest.producer.producer_code_fingerprint,
        )
    )
    if expected_fingerprint != manifest.artifact_fingerprint:
        raise FeatureFrameMaterializationError(
            f"sidecar input '{manifest.sidecar_frame_id}' payload fingerprint does not match manifest"
        )


def _validate_sidecar_frame_recipe_contract(
    manifest: SidecarFrameManifest,
    *,
    ml_lab_root: Path,
) -> None:
    """Require sidecar manifest schema fields to match the loaded recipe."""

    loaded_specs = load_all_specs(ml_lab_root / "specs")
    recipe_spec = loaded_specs.sidecar_recipes.get(str(manifest.sidecar_recipe_id))
    if recipe_spec is None:
        raise FeatureFrameMaterializationError(
            f"sidecar input '{manifest.sidecar_frame_id}' recipe is not loaded"
        )
    if manifest.row_grain != recipe_spec.row_grain:
        raise FeatureFrameMaterializationError(
            f"sidecar input '{manifest.sidecar_frame_id}' row_grain does not match recipe"
        )
    if manifest.join_keys != recipe_spec.join_keys:
        raise FeatureFrameMaterializationError(
            f"sidecar input '{manifest.sidecar_frame_id}' join keys do not match recipe"
        )
    if manifest.output_columns != recipe_spec.output_columns:
        raise FeatureFrameMaterializationError(
            f"sidecar input '{manifest.sidecar_frame_id}' output columns do not match recipe"
        )


def _sidecar_frame_payload_fingerprint(frame: pd.DataFrame) -> str:
    """Return the sidecar materializer's deterministic frame payload fingerprint."""

    json_records = frame.to_json(orient="records", double_precision=12)
    return hashlib.sha256(json_records.encode("utf-8")).hexdigest()


def _materializer_upstream_fingerprints(
    upstream_artifacts: tuple[UpstreamArtifactRef, ...],
) -> dict[str, str]:
    """Return upstream fingerprint keys as the sidecar materializer hashed them."""

    fingerprints: dict[str, str] = {}
    for ref in upstream_artifacts:
        artifact_id = str(ref.artifact_id)
        key_artifact_id = (
            artifact_id.removesuffix(":train_eligibility")
            if ref.artifact_kind == "train_eligibility"
            else artifact_id
        )
        fingerprints[f"{ref.artifact_kind}:{key_artifact_id}"] = (
            ref.artifact_fingerprint
        )
    return fingerprints


def resolved_columns_with_missing(
    manifest: FeatureFrameManifest,
    *,
    dataset_id: str,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> dict[str, int]:
    """Return truthful feature-column missingness for a current or historical manifest."""

    if manifest.columns_with_missing is not None:
        return dict(manifest.columns_with_missing)

    feature_frame = read_parquet(
        feature_frame_data_path(
            dataset_id,
            manifest.feature_frame_id,
            ml_lab_root=ml_lab_root,
        )
    )
    return dict(
        columns_with_missing_summary(
            feature_frame,
            feature_columns=manifest.feature_columns,
        )
        or {}
    )


def _materialization_safe_preprocessing_contract(
    preprocessing_contract: Mapping[str, object],
) -> dict[str, object]:
    """Return only the preprocessing semantics that affect feature payloads."""

    return materialization_preprocessing_spec_payload(preprocessing_contract)


def _feature_frame_normalized_spec_payload(
    feature_spec: FeatureSpec,
    *,
    preprocessing_contract: Mapping[str, object],
) -> dict[str, object]:
    """Return the payload-affecting semantic identity for one feature frame."""

    payload = feature_spec.model_dump(mode="json", exclude_none=True)
    payload["preprocessing"] = _materialization_safe_preprocessing_contract(
        preprocessing_contract
    )
    return normalize_semantic_payload(payload)


def _feature_frame_artifact_fingerprint(
    feature_spec: FeatureSpec,
    *,
    preprocessing_contract: Mapping[str, object],
    upstream_fingerprints: Mapping[str, str],
    export_id: str,
    split_id: str,
    row_count: int,
    column_count: int,
    source_descriptors: tuple[str, ...],
    producer_code_fingerprint: str,
) -> str:
    """Return the semantic fingerprint for one immutable feature payload."""

    return semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=_feature_frame_normalized_spec_payload(
                feature_spec,
                preprocessing_contract=preprocessing_contract,
            ),
            upstream_artifact_fingerprints=dict(upstream_fingerprints),
            execution_parameters={
                "export_id": export_id,
                "split_id": split_id,
                "cutoff_minutes": feature_spec.cutoff_minutes,
                "row_count": row_count,
                "column_count": column_count,
                "source_descriptors": list(source_descriptors),
            },
            producer_code_fingerprint=producer_code_fingerprint,
        )
    )


def feature_frame_manifest_requires_refresh(
    existing_manifest: FeatureFrameManifest,
    *,
    feature_spec: FeatureSpec,
    export_manifest: DatasetExportManifest,
    split_manifest: SplitManifest,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> bool:
    """Return whether a reusable feature frame needs a manifest-only refresh."""

    resolved_contract = resolved_preprocessing_contract(feature_spec.preprocessing)
    if existing_manifest.preprocessing_contract != resolved_contract.contract:
        return True
    if existing_manifest.fit_on_train_only != resolved_contract.fit_on_train_only:
        return True
    if existing_manifest.columns_with_missing is None:
        return True

    current_representation_manifests = {
        representation_id: read_representation_manifest(
            feature_spec.dataset_id,
            export_manifest.export_id,
            representation_id,
            ml_lab_root=ml_lab_root,
        )
        for representation_id in feature_spec.representation_ids
    }
    sidecar_inputs = _resolve_sidecar_frame_inputs(
        feature_spec,
        dataset_id=feature_spec.dataset_id,
        export_id=export_manifest.export_id,
        split_id=split_manifest.split_id,
        ml_lab_root=ml_lab_root,
    )
    sidecar_frame_manifests = {
        sidecar_frame_artifact_id(
            sidecar_input.manifest.dataset_id,
            sidecar_input.manifest.sidecar_frame_id,
        ): sidecar_input.manifest
        for sidecar_input in sidecar_inputs
    }
    _, upstream_fingerprints = _feature_frame_upstream_contract(
        export_manifest=export_manifest,
        split_manifest=split_manifest,
        representation_manifests=current_representation_manifests,
        sidecar_frame_manifests=sidecar_frame_manifests,
        sidecar_package_manifests=_sidecar_package_manifests_by_id(sidecar_inputs),
    )
    feature_column_names = tuple(
        column.name for column in feature_spec.feature_columns
    ) + tuple(
        emitted_column
        for sidecar_input in sidecar_inputs
        for emitted_column in sidecar_input.emitted_column_names
    )
    producer, _ = build_feature_frame_producer_manifest(repo_root=repo_root)
    expected_fingerprint = _feature_frame_artifact_fingerprint(
        feature_spec,
        preprocessing_contract=resolved_contract.contract,
        upstream_fingerprints=upstream_fingerprints,
        export_id=export_manifest.export_id,
        split_id=split_manifest.split_id,
        row_count=existing_manifest.row_count or 0,
        column_count=len(feature_column_names),
        source_descriptors=existing_manifest.source_column_descriptors,
        producer_code_fingerprint=producer.producer_code_fingerprint,
    )
    return existing_manifest.artifact_fingerprint != expected_fingerprint


def refresh_feature_frame_manifest(
    existing_manifest: FeatureFrameManifest,
    *,
    feature_spec: FeatureSpec,
    export_manifest: DatasetExportManifest,
    split_manifest: SplitManifest,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> FeatureFrameManifest:
    """Refresh a feature manifest when the immutable payload is still reusable."""

    feature_frame = read_parquet(
        feature_frame_data_path(
            feature_spec.dataset_id,
            feature_spec.feature_frame_id,
            ml_lab_root=ml_lab_root,
        )
    )
    feature_column_names = tuple(
        feature_column.name for feature_column in feature_spec.feature_columns
    )
    sidecar_inputs = _resolve_sidecar_frame_inputs(
        feature_spec,
        dataset_id=feature_spec.dataset_id,
        export_id=export_manifest.export_id,
        split_id=split_manifest.split_id,
        ml_lab_root=ml_lab_root,
    )
    sidecar_column_names = tuple(
        emitted_column
        for sidecar_input in sidecar_inputs
        for emitted_column in sidecar_input.emitted_column_names
    )
    final_feature_column_names = (*feature_column_names, *sidecar_column_names)
    columns_with_missing = columns_with_missing_summary(
        feature_frame,
        feature_columns=final_feature_column_names,
    )
    resolved_contract = resolved_preprocessing_contract(feature_spec.preprocessing)
    representation_manifests = {
        representation_id: read_representation_manifest(
            feature_spec.dataset_id,
            export_manifest.export_id,
            representation_id,
            ml_lab_root=ml_lab_root,
        )
        for representation_id in feature_spec.representation_ids
    }
    sidecar_frame_manifests = {
        sidecar_frame_artifact_id(
            sidecar_input.manifest.dataset_id,
            sidecar_input.manifest.sidecar_frame_id,
        ): sidecar_input.manifest
        for sidecar_input in sidecar_inputs
    }
    upstream_artifacts, upstream_fingerprints = _feature_frame_upstream_contract(
        export_manifest=export_manifest,
        split_manifest=split_manifest,
        representation_manifests=representation_manifests,
        sidecar_frame_manifests=sidecar_frame_manifests,
        sidecar_package_manifests=_sidecar_package_manifests_by_id(sidecar_inputs),
    )
    producer, producer_git_sha = build_feature_frame_producer_manifest(
        repo_root=repo_root
    )
    refreshed_manifest = FeatureFrameManifest(
        dataset_id=feature_spec.dataset_id,
        export_id=export_manifest.export_id,
        feature_frame_id=feature_spec.feature_frame_id,
        split_id=split_manifest.split_id,
        source_representation_ids=tuple(feature_spec.representation_ids),
        feature_columns=final_feature_column_names,
        source_column_descriptors=existing_manifest.source_column_descriptors,
        cutoff_minutes=feature_spec.cutoff_minutes,
        preprocessing_contract=resolved_contract.contract,
        columns_with_missing=columns_with_missing,
        fit_on_train_only=resolved_contract.fit_on_train_only,
        upstream_artifacts=upstream_artifacts,
        row_count=int(len(feature_frame)),
        column_count=len(final_feature_column_names),
        produced_at_utc=existing_manifest.produced_at_utc,
        artifact_fingerprint=_feature_frame_artifact_fingerprint(
            feature_spec,
            preprocessing_contract=resolved_contract.contract,
            upstream_fingerprints=upstream_fingerprints,
            export_id=export_manifest.export_id,
            split_id=split_manifest.split_id,
            row_count=int(len(feature_frame)),
            column_count=len(final_feature_column_names),
            source_descriptors=existing_manifest.source_column_descriptors,
            producer_code_fingerprint=producer.producer_code_fingerprint,
        ),
        producer=producer,
        producer_git_sha=producer_git_sha,
    )
    write_manifest(
        refreshed_manifest,
        feature_frame_manifest_path(
            feature_spec.dataset_id,
            feature_spec.feature_frame_id,
            ml_lab_root=ml_lab_root,
        ),
    )
    return refreshed_manifest


def feature_frame_manifest_matches_contract(
    existing_manifest: FeatureFrameManifest,
    *,
    feature_spec: FeatureSpec,
    export_manifest: DatasetExportManifest,
    split_manifest: SplitManifest,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> bool:
    """Return whether an existing feature frame still matches the live contract."""

    if not feature_frame_data_path(
        feature_spec.dataset_id,
        feature_spec.feature_frame_id,
        ml_lab_root=ml_lab_root,
    ).exists():
        return False

    if existing_manifest.dataset_id != feature_spec.dataset_id:
        return False
    if existing_manifest.export_id != export_manifest.export_id:
        return False
    if existing_manifest.feature_frame_id != feature_spec.feature_frame_id:
        return False
    if existing_manifest.split_id != split_manifest.split_id:
        return False
    if existing_manifest.source_representation_ids != tuple(
        feature_spec.representation_ids
    ):
        return False

    feature_column_names = tuple(
        feature_column.name for feature_column in feature_spec.feature_columns
    )
    try:
        sidecar_inputs = _resolve_sidecar_frame_inputs(
            feature_spec,
            dataset_id=feature_spec.dataset_id,
            export_id=export_manifest.export_id,
            split_id=split_manifest.split_id,
            ml_lab_root=ml_lab_root,
        )
    except (FileNotFoundError, FeatureFrameMaterializationError, ValueError):
        return False
    sidecar_column_names = tuple(
        emitted_column
        for sidecar_input in sidecar_inputs
        for emitted_column in sidecar_input.emitted_column_names
    )
    final_feature_column_names = (*feature_column_names, *sidecar_column_names)
    if existing_manifest.feature_columns != final_feature_column_names:
        return False
    if existing_manifest.column_count != len(final_feature_column_names):
        return False
    if existing_manifest.cutoff_minutes != feature_spec.cutoff_minutes:
        return False

    resolved_contract = resolved_preprocessing_contract(feature_spec.preprocessing)
    if _materialization_safe_preprocessing_contract(
        existing_manifest.preprocessing_contract
    ) != _materialization_safe_preprocessing_contract(resolved_contract.contract):
        return False

    current_representation_manifests = {
        representation_id: read_representation_manifest(
            feature_spec.dataset_id,
            export_manifest.export_id,
            representation_id,
            ml_lab_root=ml_lab_root,
        )
        for representation_id in feature_spec.representation_ids
    }
    sidecar_frame_manifests = {
        sidecar_frame_artifact_id(
            sidecar_input.manifest.dataset_id,
            sidecar_input.manifest.sidecar_frame_id,
        ): sidecar_input.manifest
        for sidecar_input in sidecar_inputs
    }
    expected_upstreams, _ = _feature_frame_upstream_contract(
        export_manifest=export_manifest,
        split_manifest=split_manifest,
        representation_manifests=current_representation_manifests,
        sidecar_frame_manifests=sidecar_frame_manifests,
        sidecar_package_manifests=_sidecar_package_manifests_by_id(sidecar_inputs),
    )
    existing_upstream_fingerprints = {
        (ref.artifact_kind, ref.artifact_id): ref.artifact_fingerprint
        for ref in existing_manifest.upstream_artifacts
    }
    expected_upstream_fingerprints = {
        (ref.artifact_kind, ref.artifact_id): ref.artifact_fingerprint
        for ref in expected_upstreams
    }
    if existing_upstream_fingerprints != expected_upstream_fingerprints:
        return False

    producer, _ = build_feature_frame_producer_manifest(repo_root=repo_root)
    return (
        existing_manifest.producer.producer_code_fingerprint
        == producer.producer_code_fingerprint
    )


def build_feature_frame(
    feature_spec: FeatureSpec,
    *,
    dataset_id: str,
    export_id: str,
    split_id: str,
    task_spec: TaskSpec | None = None,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> FeatureFrameManifest:
    """Materialize one immutable feature frame from frozen artifacts."""

    if dataset_id != feature_spec.dataset_id:
        raise FeatureFrameMaterializationError(
            f"dataset override '{dataset_id}' does not match feature spec '{feature_spec.dataset_id}'"
        )
    if export_id != feature_spec.export_id:
        raise FeatureFrameMaterializationError(
            f"export override '{export_id}' does not match feature spec '{feature_spec.export_id}'"
        )
    if task_spec is not None:
        validate_feature_task_cutoff_compatibility(feature_spec, task_spec)

    export_manifest = read_dataset_export_manifest(
        dataset_id,
        export_id,
        ml_lab_root=ml_lab_root,
    )
    split_manifest = read_split_manifest(
        dataset_id,
        split_id,
        ml_lab_root=ml_lab_root,
    )
    if split_manifest.export_id != export_id:
        raise FeatureFrameMaterializationError(
            f"split '{split_id}' is rooted on export '{split_manifest.export_id}', not '{export_id}'"
        )

    representation_manifests = {
        representation_id: read_representation_manifest(
            dataset_id,
            export_id,
            representation_id,
            ml_lab_root=ml_lab_root,
        )
        for representation_id in feature_spec.representation_ids
    }
    sidecar_inputs = _resolve_sidecar_frame_inputs(
        feature_spec,
        dataset_id=dataset_id,
        export_id=export_id,
        split_id=split_id,
        ml_lab_root=ml_lab_root,
    )
    sidecar_frame_manifests = {
        sidecar_frame_artifact_id(
            sidecar_input.manifest.dataset_id,
            sidecar_input.manifest.sidecar_frame_id,
        ): sidecar_input.manifest
        for sidecar_input in sidecar_inputs
    }

    feature_root = feature_frame_path(
        dataset_id,
        feature_spec.feature_frame_id,
        ml_lab_root=ml_lab_root,
    )
    ensure_path_absent(feature_root)
    feature_root.mkdir(parents=True, exist_ok=False)

    split_frame = read_parquet(
        split_data_path(
            dataset_id,
            split_id,
            ml_lab_root=ml_lab_root,
        )
    )
    required_split_columns = {"pool_address", "split"}
    missing_split_columns = sorted(required_split_columns - set(split_frame.columns))
    if missing_split_columns:
        raise FeatureFrameMaterializationError(
            f"split artifact '{split_id}' is missing required columns: {missing_split_columns}"
        )
    ordered_split_frame = split_frame.loc[:, ["pool_address", "split"]].sort_values(
        ["split", "pool_address"],
        ascending=[True, True],
        kind="mergesort",
    )

    rows: list[dict[str, Any]] = []
    source_descriptors: set[str] = set()
    for split_row in ordered_split_frame.to_dict(orient="records"):
        pool_address = str(split_row["pool_address"])
        representation_frames = {
            representation_id: _representation_frame_for_pool(
                dataset_id=dataset_id,
                export_id=export_id,
                representation_id=representation_id,
                pool_address=pool_address,
                ml_lab_root=ml_lab_root,
            )
            for representation_id in feature_spec.representation_ids
        }
        feature_row, feature_row_descriptors = _build_pool_feature_row(
            feature_spec=feature_spec,
            pool_address=pool_address,
            split_name=str(split_row["split"]),
            representation_frames=representation_frames,
        )
        rows.append(feature_row)
        source_descriptors.update(feature_row_descriptors)

    feature_frame = pd.DataFrame(rows)
    feature_column_names = [column.name for column in feature_spec.feature_columns]
    feature_frame, sidecar_column_names, sidecar_source_descriptors = (
        _append_sidecar_frame_inputs(
            feature_frame,
            sidecar_inputs=sidecar_inputs,
        )
    )
    final_feature_column_names = [*feature_column_names, *sidecar_column_names]
    source_descriptors.update(sidecar_source_descriptors)
    transformed_frame, preprocessing_contract = (
        apply_materialization_safe_preprocessing(
            feature_frame,
            feature_columns=final_feature_column_names,
            policy=feature_spec.preprocessing,
        )
    )
    columns_with_missing = columns_with_missing_summary(
        transformed_frame,
        feature_columns=final_feature_column_names,
    )
    transformed_frame.insert(0, "feature_frame_id", feature_spec.feature_frame_id)
    transformed_frame.insert(1, "dataset_id", dataset_id)
    transformed_frame.insert(2, "export_id", export_id)
    transformed_frame.insert(3, "split_id", split_id)
    write_parquet_dataframe(
        transformed_frame,
        feature_frame_data_path(
            dataset_id,
            feature_spec.feature_frame_id,
            ml_lab_root=ml_lab_root,
        ),
    )

    producer, producer_git_sha = build_feature_frame_producer_manifest(
        repo_root=repo_root
    )
    upstream_artifacts, upstream_fingerprints = _feature_frame_upstream_contract(
        export_manifest=export_manifest,
        split_manifest=split_manifest,
        representation_manifests=representation_manifests,
        sidecar_frame_manifests=sidecar_frame_manifests,
        sidecar_package_manifests=_sidecar_package_manifests_by_id(sidecar_inputs),
    )

    artifact_fingerprint = _feature_frame_artifact_fingerprint(
        feature_spec,
        preprocessing_contract=preprocessing_contract.contract,
        upstream_fingerprints=upstream_fingerprints,
        export_id=export_id,
        split_id=split_id,
        row_count=int(len(transformed_frame)),
        column_count=len(final_feature_column_names),
        source_descriptors=tuple(sorted(source_descriptors)),
        producer_code_fingerprint=producer.producer_code_fingerprint,
    )

    manifest = FeatureFrameManifest(
        dataset_id=dataset_id,
        export_id=export_id,
        feature_frame_id=feature_spec.feature_frame_id,
        split_id=split_id,
        source_representation_ids=tuple(feature_spec.representation_ids),
        feature_columns=tuple(final_feature_column_names),
        source_column_descriptors=tuple(sorted(source_descriptors)),
        cutoff_minutes=feature_spec.cutoff_minutes,
        preprocessing_contract=preprocessing_contract.contract,
        columns_with_missing=columns_with_missing,
        fit_on_train_only=preprocessing_contract.fit_on_train_only,
        upstream_artifacts=upstream_artifacts,
        row_count=int(len(transformed_frame)),
        column_count=len(final_feature_column_names),
        produced_at_utc=utc_now_iso(),
        artifact_fingerprint=artifact_fingerprint,
        producer=producer,
        producer_git_sha=producer_git_sha,
    )
    write_manifest(
        manifest,
        feature_frame_manifest_path(
            dataset_id,
            feature_spec.feature_frame_id,
            ml_lab_root=ml_lab_root,
        ),
    )
    return manifest


def build_feature_frame_from_spec_file(
    feature_spec_path: Path,
    *,
    dataset_id: str,
    export_id: str,
    split_id: str,
    task_spec_path: Path | None = None,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> FeatureFrameManifest:
    """Load a feature spec from disk and materialize the feature frame."""

    feature_spec = load_feature_spec_file(feature_spec_path)
    task_spec = (
        load_task_spec_file(task_spec_path) if task_spec_path is not None else None
    )
    return build_feature_frame(
        feature_spec,
        dataset_id=dataset_id,
        export_id=export_id,
        split_id=split_id,
        task_spec=task_spec,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
