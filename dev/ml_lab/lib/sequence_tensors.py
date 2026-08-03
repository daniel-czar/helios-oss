"""Strict T3 sequence-tensor materialization for neural sidecar lanes."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Sequence, cast

import numpy as np
from numpy.typing import NDArray
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from dev.ml_lab.lib.artifacts import write_manifest
from dev.ml_lab.lib.bootstrap_common import (
    RAW_POOL_MEMBERSHIP_TABLE,
    build_producer_manifest,
    ensure_path_absent,
    read_dataset_export_manifest,
    read_representation_manifest,
    read_parquet,
    utc_now_iso,
    write_json_file,
    write_parquet_dataframe,
)
from dev.ml_lab.lib.manifests import (
    DerivedRepresentationManifest,
    ProducerCodeManifest,
    RunArtifactRef,
    RunManifest,
)
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    REPO_ROOT,
    SCRIPTS_ROOT,
    dataset_export_manifest_path,
    dataset_export_table_file_path,
    representation_manifest_path,
    repo_relative_path,
    representation_pool_data_path,
    run_manifest_path,
)


class SequenceTensorMaterializationError(ValueError):
    """Raised when strict sequence tensor materialization cannot complete."""


class IncompleteSequenceWindowError(SequenceTensorMaterializationError):
    """Raised when one pool has fewer T3 windows than required."""


FeatureTransform = Literal["identity", "log1p", "buy_sell_imbalance"]


class SequenceFeatureSpec(BaseModel):
    """Describe one ordered feature emitted into a sequence tensor."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    source_columns: tuple[str, ...] = Field(min_length=1)
    transform: FeatureTransform = "identity"


class SequenceTensorManifest(BaseModel):
    """Manifest for one strict T3 sequence-tensor artifact."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["v1"] = "v1"
    artifact_kind: Literal["sequence_tensor"] = "sequence_tensor"
    artifact_fingerprint: str
    dataset_id: str
    export_id: str
    representation_id: str
    output_id: str
    cutoff_minutes: int
    expected_windows: int
    tensor_shape: tuple[int, int, int]
    feature_names: tuple[str, ...]
    allow_incomplete_windows: bool
    produced_at_utc: str
    tensor_path: str
    pool_index_path: str
    feature_index_path: str
    summary_path: str
    source_export_fingerprint: str | None
    source_representation_fingerprint: str | None
    payload_file_fingerprints: dict[str, str]
    producer: ProducerCodeManifest
    producer_git_sha: str | None = None


@dataclass(frozen=True)
class PoolSequenceTensor:
    """One pool's strict T3 tensor payload and masks."""

    pool_address: str
    created_time: str
    tensor: NDArray[np.float64]
    feature_observed_mask: NDArray[np.bool_]
    window_observed_mask: NDArray[np.bool_]
    window_end_values: tuple[str | None, ...]
    post_cutoff_row_count: int
    source_columns_by_feature: tuple[str | None, ...]


@dataclass(frozen=True)
class SequenceTensorMaterializationResult:
    """Paths and manifest returned by sequence tensor materialization."""

    manifest: SequenceTensorManifest
    output_root: Path


DEFAULT_SEQUENCE_FEATURES: tuple[SequenceFeatureSpec, ...] = (
    SequenceFeatureSpec(
        name="swap_count_log1p",
        source_columns=("swap_count",),
        transform="log1p",
    ),
    SequenceFeatureSpec(
        name="unique_traders_log1p",
        source_columns=("unique_traders",),
        transform="log1p",
    ),
    SequenceFeatureSpec(
        name="volume_usd_log1p",
        source_columns=("volume_usd",),
        transform="log1p",
    ),
    SequenceFeatureSpec(
        name="buy_volume_usd_log1p",
        source_columns=("buy_volume_usd",),
        transform="log1p",
    ),
    SequenceFeatureSpec(
        name="sell_volume_usd_log1p",
        source_columns=("sell_volume_usd",),
        transform="log1p",
    ),
    SequenceFeatureSpec(
        name="closing_price",
        source_columns=("closing_price",),
    ),
    SequenceFeatureSpec(
        name="liquidity_usd_log1p",
        source_columns=("liquidity_usd_locf", "liquidity_usd"),
        transform="log1p",
    ),
    SequenceFeatureSpec(
        name="buy_sell_imbalance",
        source_columns=(
            "buy_volume_usd",
            "sell_volume_usd",
        ),
        transform="buy_sell_imbalance",
    ),
)


def sequence_tensor_run_root(
    output_id: str, *, ml_lab_root: Path = ML_LAB_ROOT
) -> Path:
    """Return the canonical run output directory for one sequence tensor."""

    return ml_lab_root / "runs" / output_id / "sequence_tensor"


def load_sequence_feature_specs(path: Path | None) -> tuple[SequenceFeatureSpec, ...]:
    """Load feature specs from JSON or return the default T3 feature set."""

    if path is None:
        return DEFAULT_SEQUENCE_FEATURES
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SequenceTensorMaterializationError(
            f"{path}: invalid JSON feature config: {exc}"
        ) from exc
    if not isinstance(payload, list):
        raise SequenceTensorMaterializationError(
            f"{path}: expected a JSON list of feature specs"
        )
    try:
        return tuple(SequenceFeatureSpec.model_validate(item) for item in payload)
    except ValidationError as exc:
        raise SequenceTensorMaterializationError(
            f"{path}: invalid sequence feature spec: {exc}"
        ) from exc


def _load_pool_membership(
    *,
    dataset_id: str,
    export_id: str,
    ml_lab_root: Path,
) -> list[str]:
    """Load the frozen export membership pool addresses."""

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
        raise SequenceTensorMaterializationError(
            "frozen membership table is missing 'pool_address'"
        )
    return [str(value) for value in frame["pool_address"].dropna().tolist()]


def _validated_representation_manifest(
    *,
    dataset_id: str,
    export_id: str,
    representation_id: str,
    cutoff_minutes: int,
    expected_windows: int,
    ml_lab_root: Path,
) -> DerivedRepresentationManifest:
    """Load and validate the dense representation contract for one tensor run."""

    manifest = read_representation_manifest(
        dataset_id,
        export_id,
        representation_id,
        ml_lab_root=ml_lab_root,
    )
    if manifest.representation_kind != "dense_grid_15s":
        raise SequenceTensorMaterializationError(
            f"representation '{representation_id}' is not dense_grid_15s"
        )
    cadence_value = manifest.build_parameters.get("cadence_seconds")
    if not isinstance(cadence_value, int) or cadence_value <= 0:
        raise SequenceTensorMaterializationError(
            f"representation '{representation_id}' is missing positive cadence_seconds"
        )
    if cadence_value != 15:
        raise SequenceTensorMaterializationError(
            f"representation '{representation_id}' cadence is {cadence_value}s, expected 15s"
        )
    cutoff_seconds = cutoff_minutes * 60
    if cutoff_seconds % cadence_value != 0:
        raise SequenceTensorMaterializationError(
            f"cutoff_minutes={cutoff_minutes} is not divisible by cadence_seconds={cadence_value}"
        )
    derived_expected_windows = cutoff_seconds // cadence_value
    if expected_windows != derived_expected_windows:
        raise SequenceTensorMaterializationError(
            f"expected_windows={expected_windows} does not match cutoff/cadence-derived "
            f"window count {derived_expected_windows}"
        )
    state_join_policy = manifest.build_parameters.get("state_join_policy")
    if state_join_policy is not None and state_join_policy not in {
        "exact_window_end",
        "asof_lte_window_end",
    }:
        raise SequenceTensorMaterializationError(
            f"representation '{representation_id}' has unsupported state_join_policy={state_join_policy!r}"
        )
    return manifest


def _run_root(output_id: str, *, ml_lab_root: Path = ML_LAB_ROOT) -> Path:
    """Return the canonical run root for one sequence tensor output."""

    return ml_lab_root / "runs" / output_id


def _created_time_series(frame: pd.DataFrame) -> pd.Series:
    """Return the created-time series from one dense representation frame."""

    for column_name in ("created_time", "inception_utc"):
        if column_name in frame.columns and not frame[column_name].isna().all():
            return pd.to_datetime(frame[column_name], utc=True)
    raise SequenceTensorMaterializationError(
        "dense representation frame is missing created_time/inception_utc"
    )


def _normalized_time_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """Return a dense frame with normalized timestamp helper columns."""

    if "window_end" not in frame.columns:
        raise SequenceTensorMaterializationError(
            "dense representation frame is missing 'window_end'"
        )
    normalized = frame.copy()
    normalized["window_end_dt"] = pd.to_datetime(normalized["window_end"], utc=True)
    normalized["created_time_dt"] = _created_time_series(normalized)
    created_unique = normalized["created_time_dt"].dropna().drop_duplicates()
    if created_unique.empty:
        raise SequenceTensorMaterializationError(
            "dense representation frame has no non-null created_time"
        )
    if len(created_unique) > 1:
        raise SequenceTensorMaterializationError(
            "dense representation frame has multiple created_time values"
        )
    return normalized.sort_values("window_end_dt").reset_index(drop=True)


def _validate_t3_window_cadence(
    frame: pd.DataFrame,
    *,
    pool_address: str,
) -> None:
    """Require selected T3 rows to remain on a strict 15s cadence."""

    if len(frame) <= 1:
        return
    cadence_seconds = frame["window_end_dt"].diff().dropna().dt.total_seconds()
    if not cadence_seconds.eq(15).all():
        raise SequenceTensorMaterializationError(
            f"pool '{pool_address}' has non-15s T3 window_end cadence"
        )


def _choose_source_column(frame: pd.DataFrame, candidates: Sequence[str]) -> str | None:
    """Return the first candidate column present in one frame."""

    for column_name in candidates:
        if column_name in frame.columns:
            return column_name
    return None


def _numeric_series(frame: pd.DataFrame, column_name: str | None) -> pd.Series:
    """Return one numeric series or an all-null series when unavailable."""

    if column_name is None:
        return pd.Series(np.nan, index=frame.index, dtype="float64")
    return pd.to_numeric(frame[column_name], errors="coerce")


def _feature_values(
    frame: pd.DataFrame,
    feature_spec: SequenceFeatureSpec,
) -> tuple[pd.Series, pd.Series, str | None]:
    """Compute one feature vector, observation mask, and source description."""

    if feature_spec.transform == "buy_sell_imbalance":
        if len(feature_spec.source_columns) != 2:
            raise SequenceTensorMaterializationError(
                f"feature '{feature_spec.name}' buy_sell_imbalance transform requires exactly two source columns"
            )
        buy_column = feature_spec.source_columns[0]
        sell_column = feature_spec.source_columns[1]
        missing_columns = [
            column_name
            for column_name in (buy_column, sell_column)
            if column_name not in frame.columns
        ]
        if missing_columns:
            raise SequenceTensorMaterializationError(
                f"feature '{feature_spec.name}' missing required source columns: {missing_columns}"
            )
        buy_values = _numeric_series(frame, buy_column)
        sell_values = _numeric_series(frame, sell_column)
        denominator = buy_values + sell_values
        values = (buy_values - sell_values) / denominator.replace(0, np.nan)
        values = values.fillna(0.0)
        observed = buy_values.notna() & sell_values.notna()
        source = (
            f"{buy_column}|{sell_column}"
            if buy_column is not None and sell_column is not None
            else None
        )
        return values.astype("float64"), observed, source

    source_column = _choose_source_column(frame, feature_spec.source_columns)
    if source_column is None:
        raise SequenceTensorMaterializationError(
            f"feature '{feature_spec.name}' missing required source columns: "
            f"{list(feature_spec.source_columns)}"
        )
    raw_values = _numeric_series(frame, source_column)
    observed = raw_values.notna()
    if feature_spec.transform == "log1p":
        transformed = np.log1p(raw_values.clip(lower=0.0))
        return transformed.astype("float64"), observed, source_column
    return raw_values.astype("float64"), observed, source_column


def build_pool_sequence_tensor(
    frame: pd.DataFrame,
    *,
    pool_address: str,
    feature_specs: Sequence[SequenceFeatureSpec] = DEFAULT_SEQUENCE_FEATURES,
    cutoff_minutes: int = 3,
    expected_windows: int = 12,
    allow_incomplete_windows: bool = False,
) -> PoolSequenceTensor:
    """Build one strict T3 tensor from a per-pool dense representation frame.

    Args:
        frame: Per-pool dense 15s representation frame.
        pool_address: Pool address used for diagnostics.
        feature_specs: Ordered sequence feature specs.
        cutoff_minutes: Decision cutoff in minutes after pool creation.
        expected_windows: Required 15s window count at the cutoff.
        allow_incomplete_windows: Whether to emit padded tensors for incomplete pools.

    Returns:
        PoolSequenceTensor: The tensor and observation masks for one pool.

    Raises:
        SequenceTensorMaterializationError: If the frame violates strict T3 rules.
    """

    normalized = _normalized_time_frame(frame)
    created_time = cast(pd.Timestamp, normalized["created_time_dt"].iloc[0])
    cutoff_time = created_time + pd.Timedelta(minutes=cutoff_minutes)
    t3_frame = normalized.loc[
        (normalized["window_end_dt"] > created_time)
        & (normalized["window_end_dt"] <= cutoff_time)
    ].copy()
    post_cutoff_row_count = int((normalized["window_end_dt"] > cutoff_time).sum())

    if t3_frame["window_end_dt"].duplicated().any():
        raise SequenceTensorMaterializationError(
            f"pool '{pool_address}' has duplicate T3 window_end values"
        )
    if len(t3_frame) > expected_windows:
        raise SequenceTensorMaterializationError(
            f"pool '{pool_address}' has {len(t3_frame)} T3 windows; expected at most {expected_windows}"
        )
    if len(t3_frame) < expected_windows and not allow_incomplete_windows:
        raise IncompleteSequenceWindowError(
            f"pool '{pool_address}' has {len(t3_frame)} T3 windows; expected {expected_windows}"
        )
    _validate_t3_window_cadence(t3_frame, pool_address=pool_address)

    tensor = np.full(
        (expected_windows, len(feature_specs)),
        np.nan,
        dtype=np.float64,
    )
    feature_observed_mask = np.zeros(
        (expected_windows, len(feature_specs)),
        dtype=np.bool_,
    )
    window_observed_mask = np.zeros(expected_windows, dtype=np.bool_)
    window_end_values: list[str | None] = [None] * expected_windows
    source_columns_by_feature: list[str | None] = []

    for feature_index, feature_spec in enumerate(feature_specs):
        values, observed, source_column = _feature_values(t3_frame, feature_spec)
        source_columns_by_feature.append(source_column)
        row_count = len(t3_frame)
        if row_count:
            tensor[:row_count, feature_index] = values.to_numpy(dtype=np.float64)
            feature_observed_mask[:row_count, feature_index] = observed.to_numpy(
                dtype=np.bool_
            )

    for row_index, value in enumerate(t3_frame["window_end_dt"].tolist()):
        timestamp = cast(pd.Timestamp, value)
        window_observed_mask[row_index] = True
        window_end_values[row_index] = timestamp.isoformat()

    return PoolSequenceTensor(
        pool_address=pool_address,
        created_time=created_time.isoformat(),
        tensor=tensor,
        feature_observed_mask=feature_observed_mask,
        window_observed_mask=window_observed_mask,
        window_end_values=tuple(window_end_values),
        post_cutoff_row_count=post_cutoff_row_count,
        source_columns_by_feature=tuple(source_columns_by_feature),
    )


def _fingerprint_payload(payload: dict[str, object]) -> str:
    """Return a stable SHA256 fingerprint for one JSON-like payload."""

    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _file_sha256(path: Path) -> str:
    """Return the SHA256 fingerprint for one written artifact file."""

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_manifest(path: Path, manifest: SequenceTensorManifest) -> None:
    """Write one sequence tensor manifest as deterministic JSON."""

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            manifest.model_dump(mode="json", exclude_none=True),
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )


def materialize_sequence_tensor(
    *,
    dataset_id: str,
    export_id: str,
    representation_id: str,
    output_id: str,
    feature_specs: Sequence[SequenceFeatureSpec] = DEFAULT_SEQUENCE_FEATURES,
    cutoff_minutes: int = 3,
    expected_windows: int = 12,
    allow_incomplete_windows: bool = False,
    allow_skipped_pools: bool = False,
    pool_limit: int | None = None,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> SequenceTensorMaterializationResult:
    """Materialize a strict T3 sequence tensor run artifact.

    Args:
        dataset_id: Dataset ID that owns the export.
        export_id: Frozen export ID to consume.
        representation_id: Dense representation ID to consume.
        output_id: Run output ID under `dev/ml_lab/runs`.
        feature_specs: Ordered feature specs for the tensor's feature axis.
        cutoff_minutes: Cutoff minute for the entry decision.
        expected_windows: Expected 15s windows at the cutoff.
        allow_incomplete_windows: Whether incomplete pools are padded instead of skipped.
        allow_skipped_pools: Whether missing/incomplete pools may shrink the denominator.
        pool_limit: Optional deterministic pool-address limit for smoke runs.
        ml_lab_root: ML-lab root override for tests.

    Returns:
        SequenceTensorMaterializationResult: Written manifest and output root.

    Raises:
        FileExistsError: If the output path already exists.
        FileNotFoundError: If required input artifacts are missing.
        SequenceTensorMaterializationError: If no tensors can be emitted.
    """

    run_root = _run_root(output_id, ml_lab_root=ml_lab_root)
    output_root = sequence_tensor_run_root(output_id, ml_lab_root=ml_lab_root)
    ensure_path_absent(run_root)

    export_manifest = read_dataset_export_manifest(
        dataset_id,
        export_id,
        ml_lab_root=ml_lab_root,
    )
    representation_manifest = _validated_representation_manifest(
        dataset_id=dataset_id,
        export_id=export_id,
        representation_id=representation_id,
        cutoff_minutes=cutoff_minutes,
        expected_windows=expected_windows,
        ml_lab_root=ml_lab_root,
    )

    pool_addresses = _load_pool_membership(
        dataset_id=dataset_id,
        export_id=export_id,
        ml_lab_root=ml_lab_root,
    )
    if pool_limit is not None:
        pool_addresses = pool_addresses[:pool_limit]

    tensors: list[NDArray[np.float64]] = []
    feature_masks: list[NDArray[np.bool_]] = []
    window_masks: list[NDArray[np.bool_]] = []
    pool_rows: list[dict[str, object]] = []
    source_column_counts: dict[str, dict[str, int]] = {
        feature.name: {} for feature in feature_specs
    }
    skipped_missing_representation = 0
    skipped_incomplete_windows = 0
    post_cutoff_rows_total = 0

    for pool_address in pool_addresses:
        pool_path = representation_pool_data_path(
            dataset_id,
            export_id,
            representation_id,
            pool_address,
            ml_lab_root=ml_lab_root,
        )
        if not pool_path.exists():
            skipped_missing_representation += 1
            continue
        frame = read_parquet(pool_path)
        try:
            pool_tensor = build_pool_sequence_tensor(
                frame,
                pool_address=pool_address,
                feature_specs=feature_specs,
                cutoff_minutes=cutoff_minutes,
                expected_windows=expected_windows,
                allow_incomplete_windows=allow_incomplete_windows,
            )
        except IncompleteSequenceWindowError:
            skipped_incomplete_windows += 1
            continue

        tensor_row = len(tensors)
        tensors.append(pool_tensor.tensor)
        feature_masks.append(pool_tensor.feature_observed_mask)
        window_masks.append(pool_tensor.window_observed_mask)
        post_cutoff_rows_total += pool_tensor.post_cutoff_row_count
        pool_rows.append(
            {
                "tensor_row": tensor_row,
                "pool_address": pool_tensor.pool_address,
                "created_time": pool_tensor.created_time,
                "observed_window_count": int(pool_tensor.window_observed_mask.sum()),
                "post_cutoff_row_count": pool_tensor.post_cutoff_row_count,
                "window_end_values_json": json.dumps(pool_tensor.window_end_values),
            }
        )
        for feature, source_column in zip(
            feature_specs,
            pool_tensor.source_columns_by_feature,
        ):
            source_key = source_column or "__missing__"
            feature_counts = source_column_counts[feature.name]
            feature_counts[source_key] = feature_counts.get(source_key, 0) + 1

    if not tensors:
        raise SequenceTensorMaterializationError(
            "no sequence tensors were materialized"
        )
    skipped_pool_count = skipped_missing_representation + skipped_incomplete_windows
    if skipped_pool_count and not allow_skipped_pools:
        raise SequenceTensorMaterializationError(
            "sequence tensor denominator would shrink: "
            f"{skipped_missing_representation} missing representations, "
            f"{skipped_incomplete_windows} incomplete T3 windows. "
            "Rerun with allow_skipped_pools=True or --allow-skipped-pools "
            "only for explicit exploratory use."
        )

    output_root.mkdir(parents=True, exist_ok=True)
    tensor_array = np.stack(tensors).astype(np.float64)
    feature_mask_array = np.stack(feature_masks).astype(np.bool_)
    window_mask_array = np.stack(window_masks).astype(np.bool_)

    tensor_path = output_root / "tensor.npz"
    np.savez_compressed(
        tensor_path,
        X=tensor_array,
        feature_observed_mask=feature_mask_array,
        window_observed_mask=window_mask_array,
    )

    pool_index_path = output_root / "pool_index.parquet"
    write_parquet_dataframe(pd.DataFrame(pool_rows), pool_index_path)

    feature_index_path = output_root / "feature_index.json"
    feature_index_payload: dict[str, object] = {
        "features": [
            {
                "feature_index": index,
                **feature.model_dump(mode="json"),
                "source_column_counts": source_column_counts[feature.name],
            }
            for index, feature in enumerate(feature_specs)
        ]
    }
    write_json_file(feature_index_path, feature_index_payload)

    source_export_fingerprint = export_manifest.artifact_fingerprint
    source_representation_fingerprint = representation_manifest.artifact_fingerprint

    summary_path = output_root / "summary.json"
    summary_payload: dict[str, object] = {
        "dataset_id": dataset_id,
        "export_id": export_id,
        "representation_id": representation_id,
        "output_id": output_id,
        "cutoff_minutes": cutoff_minutes,
        "expected_windows": expected_windows,
        "allow_incomplete_windows": allow_incomplete_windows,
        "allow_skipped_pools": allow_skipped_pools,
        "pool_membership_count": len(pool_addresses),
        "emitted_pool_count": len(pool_rows),
        "skipped_missing_representation_count": skipped_missing_representation,
        "skipped_incomplete_window_count": skipped_incomplete_windows,
        "post_cutoff_rows_seen_count": post_cutoff_rows_total,
        "tensor_shape": list(tensor_array.shape),
        "feature_names": [feature.name for feature in feature_specs],
        "feature_source_column_counts": source_column_counts,
        "source_export_fingerprint": source_export_fingerprint,
        "source_representation_fingerprint": source_representation_fingerprint,
        "representation_build_parameters": representation_manifest.build_parameters,
    }
    write_json_file(summary_path, summary_payload)

    producer, producer_git_sha = build_producer_manifest(
        entrypoint_path=SCRIPTS_ROOT / "materialize_sequence_tensor.py",
        producer_module_paths=(
            Path(__file__),
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "bootstrap_common.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "paths.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "artifacts.py",
        ),
        repo_root=REPO_ROOT,
    )
    payload_file_fingerprints = {
        "tensor_npz": _file_sha256(tensor_path),
        "pool_index_parquet": _file_sha256(pool_index_path),
        "feature_index_json": _file_sha256(feature_index_path),
        "summary_json": _file_sha256(summary_path),
    }
    artifact_fingerprint = _fingerprint_payload(
        {
            "summary": summary_payload,
            "feature_index": feature_index_payload,
            "payload_file_fingerprints": payload_file_fingerprints,
            "source_export_fingerprint": source_export_fingerprint,
            "source_representation_fingerprint": source_representation_fingerprint,
            "producer_code_fingerprint": producer.producer_code_fingerprint,
        }
    )
    manifest = SequenceTensorManifest(
        artifact_fingerprint=artifact_fingerprint,
        dataset_id=dataset_id,
        export_id=export_id,
        representation_id=representation_id,
        output_id=output_id,
        cutoff_minutes=cutoff_minutes,
        expected_windows=expected_windows,
        tensor_shape=cast(tuple[int, int, int], tuple(tensor_array.shape)),
        feature_names=tuple(feature.name for feature in feature_specs),
        allow_incomplete_windows=allow_incomplete_windows,
        produced_at_utc=utc_now_iso(),
        tensor_path=repo_relative_path(tensor_path),
        pool_index_path=repo_relative_path(pool_index_path),
        feature_index_path=repo_relative_path(feature_index_path),
        summary_path=repo_relative_path(summary_path),
        source_export_fingerprint=source_export_fingerprint,
        source_representation_fingerprint=source_representation_fingerprint,
        payload_file_fingerprints=payload_file_fingerprints,
        producer=producer,
        producer_git_sha=producer_git_sha,
    )
    _write_manifest(output_root / "manifest.json", manifest)
    run_manifest = RunManifest(
        artifact_fingerprint=artifact_fingerprint,
        producer=producer,
        producer_git_sha=producer_git_sha,
        run_id=output_id,
        dataset_id=dataset_id,
        export_id=export_id,
        pipeline_id="sequence_tensor_materialization_v1",
        source_spec_paths=tuple(),
        consumed_artifacts=(
            RunArtifactRef(
                artifact_kind="dataset_export",
                artifact_id=export_id,
                artifact_fingerprint=source_export_fingerprint,
                canonical_path=repo_relative_path(
                    dataset_export_manifest_path(
                        dataset_id,
                        export_id,
                        ml_lab_root=ml_lab_root,
                    )
                ),
                materialization_status="reused",
            ),
            RunArtifactRef(
                artifact_kind="derived_representation",
                artifact_id=representation_id,
                artifact_fingerprint=source_representation_fingerprint,
                canonical_path=repo_relative_path(
                    representation_manifest_path(
                        dataset_id,
                        export_id,
                        representation_id,
                        ml_lab_root=ml_lab_root,
                    )
                ),
                materialization_status="reused",
            ),
        ),
        produced_artifacts=(
            RunArtifactRef(
                artifact_kind="derived_representation",
                artifact_id=f"{dataset_id}:{export_id}:{output_id}:sequence_tensor",
                artifact_fingerprint=artifact_fingerprint,
                canonical_path=repo_relative_path(output_root / "manifest.json"),
                materialization_status="built",
            ),
        ),
        started_at_utc=None,
        completed_at_utc=manifest.produced_at_utc,
    )
    write_manifest(
        run_manifest,
        run_manifest_path(output_id, ml_lab_root=ml_lab_root),
    )
    return SequenceTensorMaterializationResult(
        manifest=manifest,
        output_root=output_root,
    )
