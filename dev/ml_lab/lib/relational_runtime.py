"""Shared relational-runtime execution for ML-lab prediction stages."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd

from dev.ml_lab.lib.relational_faiss import (
    FAISSExecutionError,
    apply_faiss_feature_matrices,
    fit_faiss_feature_matrices,
)
from dev.ml_lab.lib.fingerprints import (
    normalize_semantic_payload,
    sha256_hex,
    stable_json_dumps,
)
from dev.ml_lab.lib.relational_kmeans import (
    KMeansExecutionError,
    apply_kmeans_feature_matrices,
    fit_kmeans_feature_matrices,
)
from dev.ml_lab.lib.specs.relational import (
    RelationalRuntimeFeatureSpec,
    relational_contract_payload,
)
from dev.ml_lab.lib.specs.tasks import TaskSpec
from dev.ml_lab.lib.tasks import target_series


class RelationalRuntimeError(ValueError):
    """Raised when relational runtime execution fails closed."""


_LOCAL_DENSITY_EPSILON = 1e-9
_TASK_TARGET_SOURCE_PREFIX = "__relational_task_target__:"


@dataclass(frozen=True)
class FittedRelationalRuntimeState:
    """Frozen persisted fitted-state payload for one relational transform."""

    transform_id: str
    method: str
    input_columns: tuple[str, ...]
    output_columns: tuple[str, ...]
    output_kinds: tuple[str, ...]
    output_modes: tuple[str, ...]
    params_summary: dict[str, object]
    scaling_state: dict[str, object] | None
    backend_payload: dict[str, object] | None
    label_field: str | None
    target_task_id: str | None
    fit_population_label: str
    fit_row_count: int
    relational_state_fingerprint: str
    backend_status: str = "implemented_v1"

    def to_bundle_payload(self) -> dict[str, object]:
        """Return a persisted model-bundle payload for one fitted state."""

        return {
            "transform_id": self.transform_id,
            "method": self.method,
            "input_columns": list(self.input_columns),
            "output_columns": list(self.output_columns),
            "output_kinds": list(self.output_kinds),
            "output_modes": list(self.output_modes),
            "params_summary": dict(self.params_summary),
            "scaling_state": dict(self.scaling_state) if self.scaling_state else None,
            "backend_payload": (
                dict(self.backend_payload) if self.backend_payload else None
            ),
            "label_field": self.label_field,
            "target_task_id": self.target_task_id,
            "fit_population_label": self.fit_population_label,
            "fit_row_count": self.fit_row_count,
            "relational_state_fingerprint": self.relational_state_fingerprint,
            "backend_status": self.backend_status,
        }

    @classmethod
    def from_bundle_payload(
        cls,
        payload: Mapping[str, object],
    ) -> "FittedRelationalRuntimeState":
        """Hydrate one persisted state payload back into the frozen scaffold."""

        return cls(
            transform_id=_required_str(payload, key="transform_id"),
            method=_required_str(payload, key="method"),
            input_columns=tuple(_required_string_list(payload, key="input_columns")),
            output_columns=tuple(_required_string_list(payload, key="output_columns")),
            output_kinds=tuple(_required_string_list(payload, key="output_kinds")),
            output_modes=tuple(_required_string_list(payload, key="output_modes")),
            params_summary=_required_dict(payload, key="params_summary"),
            scaling_state=_optional_dict(payload, key="scaling_state"),
            backend_payload=_optional_dict(payload, key="backend_payload"),
            label_field=_optional_str(payload, key="label_field"),
            target_task_id=_optional_str(payload, key="target_task_id"),
            fit_population_label=_required_str(payload, key="fit_population_label"),
            fit_row_count=_required_int(payload, key="fit_row_count"),
            relational_state_fingerprint=_required_str(
                payload,
                key="relational_state_fingerprint",
            ),
            backend_status=_required_str(payload, key="backend_status"),
        )


@dataclass(frozen=True)
class PreparedRelationalRuntimeState:
    """Prepared relational-runtime state for one stage execution."""

    transformed_stage_frame: pd.DataFrame
    transformed_fit_frame: pd.DataFrame | None
    stage_feature_columns: tuple[str, ...]
    audit_only_columns: tuple[str, ...]
    fitted_states: tuple[FittedRelationalRuntimeState, ...]
    relational_state_fingerprint: str | None
    sidecar_frames: tuple["RelationalSidecarFrame", ...] = tuple()


@dataclass(frozen=True)
class RelationalSidecarFrame:
    """One transform-local audit frame that can later be materialized to disk."""

    transform_id: str
    method: str
    frame: pd.DataFrame


@dataclass(frozen=True)
class _TransformExecutionResult:
    """Internal execution result for one fitted or applied transform."""

    stage_output_frame: pd.DataFrame
    fit_output_frame: pd.DataFrame | None
    stage_feature_columns: tuple[str, ...]
    audit_only_columns: tuple[str, ...]
    fitted_state: FittedRelationalRuntimeState | None = None
    sidecar_frame: pd.DataFrame | None = None


@dataclass(frozen=True)
class _ResolvedFAISSLabelSource:
    """Resolved label source metadata for one FAISS transform."""

    label_field: str | None
    target_task_id: str | None
    task: TaskSpec | None

    @property
    def source_kind(self) -> str | None:
        """Return the configured FAISS label-source kind."""

        if self.target_task_id is not None:
            return "task_target"
        if self.label_field is not None:
            return "label_field"
        return None

    @property
    def source_key(self) -> str | None:
        """Return the persisted source key used for fit-label payloads."""

        return _faiss_source_key(
            label_field=self.label_field,
            target_task_id=self.target_task_id,
        )


def _required_str(payload: Mapping[str, object], *, key: str) -> str:
    """Return one required string field or raise on malformed payload."""

    raw_value = payload.get(key)
    if not isinstance(raw_value, str) or not raw_value:
        raise RelationalRuntimeError(
            f"persisted relational runtime field '{key}' must be a non-empty string"
        )
    return raw_value


def _optional_str(payload: Mapping[str, object], *, key: str) -> str | None:
    """Return one optional string field or raise on malformed payload."""

    raw_value = payload.get(key)
    if raw_value is None:
        return None
    if not isinstance(raw_value, str) or not raw_value:
        raise RelationalRuntimeError(
            f"persisted relational runtime field '{key}' must be a string or null"
        )
    return raw_value


def _required_int(payload: Mapping[str, object], *, key: str) -> int:
    """Return one required integer field or raise on malformed payload."""

    raw_value = payload.get(key)
    if not isinstance(raw_value, int):
        raise RelationalRuntimeError(
            f"persisted relational runtime field '{key}' must be an int"
        )
    return raw_value


def _required_string_list(payload: Mapping[str, object], *, key: str) -> list[str]:
    """Return one required string-list field or raise on malformed payload."""

    raw_value = payload.get(key)
    if not isinstance(raw_value, list) or not all(
        isinstance(item, str) and item for item in raw_value
    ):
        raise RelationalRuntimeError(
            f"persisted relational runtime field '{key}' must be a list[str]"
        )
    return list(raw_value)


def _required_dict(payload: Mapping[str, object], *, key: str) -> dict[str, object]:
    """Return one required dict field or raise on malformed payload."""

    raw_value = payload.get(key)
    if not isinstance(raw_value, dict):
        raise RelationalRuntimeError(
            f"persisted relational runtime field '{key}' must be a dict"
        )
    return {str(item_key): item_value for item_key, item_value in raw_value.items()}


def _optional_dict(
    payload: Mapping[str, object], *, key: str
) -> dict[str, object] | None:
    """Return one optional dict field or raise on malformed payload."""

    raw_value = payload.get(key)
    if raw_value is None:
        return None
    if not isinstance(raw_value, dict):
        raise RelationalRuntimeError(
            f"persisted relational runtime field '{key}' must be a dict or null"
        )
    return {str(item_key): item_value for item_key, item_value in raw_value.items()}


def _summary_int(payload: Mapping[str, object], *, key: str, default: int) -> int:
    """Return one integer summary field or raise on malformed persisted state."""

    raw_value = payload.get(key, default)
    if isinstance(raw_value, bool):
        raise RelationalRuntimeError(f"summary field '{key}' must be an integer")
    if isinstance(raw_value, int):
        return raw_value
    if isinstance(raw_value, float) and raw_value.is_integer():
        return int(raw_value)
    if isinstance(raw_value, str):
        try:
            return int(raw_value)
        except ValueError as exc:  # pragma: no cover - defensive persisted-state guard.
            raise RelationalRuntimeError(
                f"summary field '{key}' must be an integer"
            ) from exc
    raise RelationalRuntimeError(f"summary field '{key}' must be an integer")


def _faiss_source_key(
    *,
    label_field: str | None,
    target_task_id: str | None,
) -> str | None:
    """Return the persisted fit-label key for one FAISS label source."""

    if label_field is not None:
        return label_field
    if target_task_id is not None:
        return f"{_TASK_TARGET_SOURCE_PREFIX}{target_task_id}"
    return None


def _faiss_label_source_kind(
    *,
    label_field: str | None,
    target_task_id: str | None,
) -> str | None:
    """Return one stable label-source kind for provenance and sidecars."""

    if target_task_id is not None:
        return "task_target"
    if label_field is not None:
        return "label_field"
    return None


def _require_feature_columns(
    frame: pd.DataFrame,
    *,
    feature_columns: Sequence[str],
) -> None:
    """Require a frame to expose the declared feature columns."""

    missing_columns = sorted(set(feature_columns) - set(frame.columns))
    if missing_columns:
        raise RelationalRuntimeError(
            f"frame is missing declared relational input columns: {missing_columns}"
        )


def _require_numeric_columns(
    frame: pd.DataFrame,
    *,
    feature_columns: Sequence[str],
    allow_missing: bool = False,
) -> None:
    """Require the relational input surface to be numeric and null-free."""

    _require_feature_columns(frame, feature_columns=feature_columns)
    for column_name in feature_columns:
        if not pd.api.types.is_numeric_dtype(frame[column_name]):
            raise RelationalRuntimeError(
                "relational runtime requires numeric input columns after preprocessing "
                f"('{column_name}')"
            )
        if not allow_missing and bool(frame[column_name].isna().any()):
            raise RelationalRuntimeError(
                "relational runtime requires null-free input columns after preprocessing "
                f"('{column_name}')"
            )


def _fit_value_summaries(
    fit_frame: pd.DataFrame,
    *,
    input_columns: Sequence[str],
) -> dict[str, dict[str, float | int]]:
    """Return deterministic per-column summaries for fingerprinting."""

    summaries: dict[str, dict[str, float | int]] = {}
    for column_name in input_columns:
        values = pd.to_numeric(fit_frame[column_name], errors="coerce")
        summaries[column_name] = {
            "max": float(values.max()),
            "mean": float(values.mean()),
            "min": float(values.min()),
            "non_null_count": int(values.notna().sum()),
            "std": float(values.std(ddof=0)),
        }
    return dict(sorted(summaries.items()))


def _expanded_output_descriptors(
    transform_spec: RelationalRuntimeFeatureSpec,
) -> list[tuple[str, str, str]]:
    """Return concrete output descriptors for one transform."""

    descriptors: list[tuple[str, str, str]] = []
    for output_spec in transform_spec.output_columns:
        if output_spec.kind == "centroid_distance_vector":
            raw_cluster_count = transform_spec.params.get("n_clusters")
            if not isinstance(raw_cluster_count, int) or raw_cluster_count < 1:
                raise RelationalRuntimeError(
                    "centroid_distance_vector outputs require params.n_clusters >= 1"
                )
            assert output_spec.name_prefix is not None
            descriptors.extend(
                (
                    f"{output_spec.name_prefix}_{index}",
                    output_spec.kind,
                    output_spec.output_mode,
                )
                for index in range(int(raw_cluster_count))
            )
            continue
        assert output_spec.name is not None
        descriptors.append(
            (
                output_spec.name,
                output_spec.kind,
                output_spec.output_mode,
            )
        )
    return descriptors


def _output_descriptors_from_state(
    fitted_state: FittedRelationalRuntimeState,
) -> list[tuple[str, str, str]]:
    """Return concrete output descriptors from one persisted state."""

    return list(
        zip(
            fitted_state.output_columns,
            fitted_state.output_kinds,
            fitted_state.output_modes,
            strict=True,
        )
    )


def _transform_state_fingerprint(
    *,
    transform_id: str,
    method: str,
    input_columns: Sequence[str],
    output_columns: Sequence[str],
    params_summary: Mapping[str, object],
    fit_frame: pd.DataFrame,
    fit_population_label: str,
    producer_code_fingerprint: str,
    backend_state_summary: Mapping[str, object] | None = None,
) -> str:
    """Return the transform-state fingerprint for one fitted transform."""

    payload: dict[str, object] = {
        "fit_population_label": fit_population_label,
        "fit_row_count": int(len(fit_frame)),
        "method": method,
        "output_columns": list(output_columns),
        "params": normalize_semantic_payload(dict(params_summary)),
        "producer_code_fingerprint": producer_code_fingerprint,
        "transform_id": transform_id,
        "transform_input_columns": list(input_columns),
        "transform_input_summaries": _fit_value_summaries(
            fit_frame,
            input_columns=input_columns,
        ),
    }
    if backend_state_summary is not None:
        payload["backend_state_summary"] = normalize_semantic_payload(
            dict(backend_state_summary)
        )
    return sha256_hex(stable_json_dumps(payload))


def _aggregate_relational_state_fingerprint(
    fitted_states: Sequence[FittedRelationalRuntimeState],
    *,
    producer_code_fingerprint: str,
) -> str:
    """Return the aggregated relational-state fingerprint for one stage runtime."""

    payload = {
        "kind": "single_state_v1",
        "producer_code_fingerprint": producer_code_fingerprint,
        "state_fingerprints": [
            state.relational_state_fingerprint for state in fitted_states
        ],
    }
    return sha256_hex(stable_json_dumps(payload))


def _fit_runtime_guardrails(
    transform_spec: RelationalRuntimeFeatureSpec,
    *,
    fit_row_count: int,
) -> None:
    """Reject runtime-degenerate relational declarations that depend on fit rows."""

    if transform_spec.method == "faiss_neighbor_features":
        raw_k = transform_spec.params.get("k")
        if isinstance(raw_k, int) and raw_k >= fit_row_count:
            raise RelationalRuntimeError(
                "faiss_neighbor_features requires params.k to stay below fit_row_count"
            )
    if transform_spec.method == "kmeans_centroid_features":
        raw_cluster_count = transform_spec.params.get("n_clusters")
        if isinstance(raw_cluster_count, int) and raw_cluster_count >= fit_row_count:
            raise RelationalRuntimeError(
                "kmeans_centroid_features requires params.n_clusters to stay below fit_row_count"
            )


def _label_field_for_transform(
    transform_spec: RelationalRuntimeFeatureSpec,
) -> str | None:
    """Return the in-scope label field for one transform, if any."""

    for output_spec in transform_spec.output_columns:
        if output_spec.label_field is not None:
            return output_spec.label_field
    if transform_spec.sidecar is not None:
        return transform_spec.sidecar.label_field
    return None


def _resolved_faiss_label_source(
    transform_spec: RelationalRuntimeFeatureSpec,
    *,
    tasks_by_head: Mapping[str, TaskSpec] | None,
) -> _ResolvedFAISSLabelSource:
    """Return the single supported FAISS label source for one transform."""

    label_fields = {
        output_spec.label_field
        for output_spec in transform_spec.output_columns
        if output_spec.label_field is not None
    }
    target_task_ids = {
        output_spec.target_task_id
        for output_spec in transform_spec.output_columns
        if output_spec.target_task_id is not None
    }
    if transform_spec.sidecar is not None:
        if transform_spec.sidecar.label_field is not None:
            label_fields.add(transform_spec.sidecar.label_field)
        if transform_spec.sidecar.target_task_id is not None:
            target_task_ids.add(transform_spec.sidecar.target_task_id)
    if len(label_fields) > 1 or len(target_task_ids) > 1:
        raise RelationalRuntimeError(
            "Run 4B FAISS transforms may declare at most one label source per transform"
        )
    if label_fields and target_task_ids:
        raise RelationalRuntimeError(
            "Run 4B FAISS transforms may not mix label_field and target_task_id sources"
        )

    label_field = next(iter(label_fields)) if label_fields else None
    target_task_id = next(iter(target_task_ids)) if target_task_ids else None
    task: TaskSpec | None = None
    if target_task_id is not None:
        if tasks_by_head is None:
            raise RelationalRuntimeError(
                "FAISS task-target sources require tasks_by_head at runtime"
            )
        tasks_by_id = {task.task_id: task for task in tasks_by_head.values()}
        task = tasks_by_id.get(target_task_id)
        if task is None:
            raise RelationalRuntimeError(
                f"FAISS task-target source '{target_task_id}' is missing from the stage runtime"
            )
    return _ResolvedFAISSLabelSource(
        label_field=label_field,
        target_task_id=target_task_id,
        task=task,
    )


def _faiss_source_values_for_frame(
    frame: pd.DataFrame,
    *,
    label_source: _ResolvedFAISSLabelSource,
) -> pd.Series | None:
    """Return numeric source values for one FAISS label-conditioned frame."""

    if label_source.label_field is not None:
        if label_source.label_field not in frame.columns:
            raise RelationalRuntimeError(
                f"FAISS label field '{label_source.label_field}' is missing from the stage frame"
            )
        return pd.to_numeric(frame[label_source.label_field], errors="coerce")
    if label_source.task is not None:
        task_values = target_series(label_source.task, frame)
        if task_values is None:
            raise RelationalRuntimeError(
                f"FAISS task-target source '{label_source.target_task_id}' did not resolve a target series"
            )
        return pd.to_numeric(task_values, errors="coerce")
    return None


def _centroid_margins(distances: np.ndarray) -> np.ndarray:
    """Return second-nearest minus nearest centroid distance for each row."""

    if distances.shape[1] <= 1:
        return np.zeros(distances.shape[0], dtype=float)
    ordered_distances = np.sort(distances, axis=1)
    return ordered_distances[:, 1] - ordered_distances[:, 0]


def _materialize_kmeans_outputs(
    *,
    output_descriptors: Sequence[tuple[str, str, str]],
    distances: np.ndarray,
    labels: np.ndarray,
    frame_index: pd.Index,
) -> tuple[pd.DataFrame, tuple[str, ...], tuple[str, ...]]:
    """Return concrete K-means output columns for one frame."""

    payload: dict[str, object] = {}
    stage_feature_columns: list[str] = []
    audit_only_columns: list[str] = []
    margins = _centroid_margins(distances)

    for column_name, output_kind, output_mode in output_descriptors:
        if output_kind == "nearest_centroid_distance":
            payload[column_name] = distances.min(axis=1)
        elif output_kind == "centroid_margin":
            payload[column_name] = margins
        elif output_kind == "centroid_distance_vector":
            suffix = column_name.rsplit("_", 1)[-1]
            try:
                centroid_index = int(suffix)
            except ValueError as exc:  # pragma: no cover - validated upstream.
                raise RelationalRuntimeError(
                    f"invalid centroid-distance column name '{column_name}'"
                ) from exc
            payload[column_name] = distances[:, centroid_index]
        elif output_kind == "cluster_label":
            payload[column_name] = labels.astype(int)
        else:  # pragma: no cover - validation constrains K-means output kinds.
            raise RelationalRuntimeError(
                f"unsupported K-means output kind '{output_kind}'"
            )

        if output_mode == "stage_feature":
            stage_feature_columns.append(column_name)
        else:
            audit_only_columns.append(column_name)

    return (
        pd.DataFrame(payload, index=frame_index),
        tuple(stage_feature_columns),
        tuple(audit_only_columns),
    )


def _faiss_output_descriptors_from_transform(
    transform_spec: RelationalRuntimeFeatureSpec,
) -> list[tuple[str, str, str, str | None]]:
    """Return concrete FAISS output descriptors from one transform spec."""

    descriptors: list[tuple[str, str, str, str | None]] = []
    for output_spec in transform_spec.output_columns:
        assert output_spec.name is not None
        descriptors.append(
            (
                output_spec.name,
                output_spec.kind,
                output_spec.output_mode,
                _faiss_source_key(
                    label_field=output_spec.label_field,
                    target_task_id=output_spec.target_task_id,
                ),
            )
        )
    return descriptors


def _faiss_output_descriptors_from_state(
    fitted_state: FittedRelationalRuntimeState,
) -> list[tuple[str, str, str, str | None]]:
    """Return concrete FAISS output descriptors from one persisted state."""

    descriptors: list[tuple[str, str, str, str | None]] = []
    for column_name, output_kind, output_mode in _output_descriptors_from_state(
        fitted_state
    ):
        descriptors.append(
            (
                column_name,
                output_kind,
                output_mode,
                (
                    _faiss_source_key(
                        label_field=fitted_state.label_field,
                        target_task_id=fitted_state.target_task_id,
                    )
                    if output_kind == "neighbor_label_ratio"
                    else None
                ),
            )
        )
    return descriptors


def _neighbor_distance_summaries(
    neighbor_distances: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Return the per-row mean neighbor distance and reciprocal local density."""

    mean_neighbor_distance = neighbor_distances.mean(axis=1)
    local_density = 1.0 / np.maximum(
        mean_neighbor_distance,
        _LOCAL_DENSITY_EPSILON,
    )
    return mean_neighbor_distance, local_density


def _fit_label_values_by_field_from_backend_payload(
    backend_payload: Mapping[str, object] | None,
) -> dict[str, np.ndarray]:
    """Return fit-population label arrays persisted for one FAISS state."""

    if backend_payload is None:
        return {}
    raw_label_values = backend_payload.get("fit_label_values")
    if raw_label_values is None:
        return {}
    if not isinstance(raw_label_values, dict):
        raise RelationalRuntimeError(
            "persisted FAISS fit_label_values payload must be a dict"
        )

    label_values: dict[str, np.ndarray] = {}
    for label_field, raw_values in raw_label_values.items():
        if not isinstance(label_field, str) or not label_field:
            raise RelationalRuntimeError(
                "persisted FAISS fit_label_values keys must be non-empty strings"
            )
        if not isinstance(raw_values, list):
            raise RelationalRuntimeError(
                "persisted FAISS fit_label_values entries must be list payloads"
            )
        label_values[label_field] = np.asarray(raw_values, dtype=float)
    return label_values


def _materialize_faiss_outputs(
    *,
    output_descriptors: Sequence[tuple[str, str, str, str | None]],
    neighbor_distances: np.ndarray,
    neighbor_indices: np.ndarray,
    fit_label_values_by_field: Mapping[str, np.ndarray],
    frame_index: pd.Index,
) -> tuple[pd.DataFrame, tuple[str, ...], tuple[str, ...]]:
    """Return concrete FAISS output columns for one frame."""

    payload: dict[str, object] = {}
    stage_feature_columns: list[str] = []
    audit_only_columns: list[str] = []
    mean_neighbor_distance, local_density = _neighbor_distance_summaries(
        neighbor_distances
    )

    for column_name, output_kind, output_mode, source_key in output_descriptors:
        if output_kind == "mean_neighbor_distance":
            payload[column_name] = mean_neighbor_distance
        elif output_kind == "local_density":
            payload[column_name] = local_density
        elif output_kind == "neighbor_label_ratio":
            if source_key is None:
                raise RelationalRuntimeError(
                    "neighbor_label_ratio requires an explicit label source"
                )
            label_values = fit_label_values_by_field.get(source_key)
            if label_values is None:
                raise RelationalRuntimeError(
                    "neighbor_label_ratio is missing persisted fit labels for the configured source"
                )
            payload[column_name] = label_values[neighbor_indices].mean(axis=1)
        else:  # pragma: no cover - validation constrains FAISS output kinds.
            raise RelationalRuntimeError(
                f"unsupported FAISS output kind '{output_kind}'"
            )

        if output_mode == "stage_feature":
            stage_feature_columns.append(column_name)
        else:
            audit_only_columns.append(column_name)

    return (
        pd.DataFrame(payload, index=frame_index),
        tuple(stage_feature_columns),
        tuple(audit_only_columns),
    )


def _faiss_retrieval_rows_frame(
    *,
    stage_frame: pd.DataFrame,
    output_frame: pd.DataFrame,
    transform_id: str,
    method: str,
    label_field: str | None,
    target_task_id: str | None,
    source_key: str | None,
    query_source_values: np.ndarray | None,
    neighbor_distances: np.ndarray,
    neighbor_indices: np.ndarray,
    fit_pool_addresses: Sequence[str],
    fit_splits: Sequence[str],
    fit_label_values_by_field: Mapping[str, np.ndarray],
    relational_state_fingerprint: str,
    fit_population_label: str,
    requested_fit_row_count: int,
    eligible_fit_row_count: int,
    excluded_fit_row_count: int,
) -> pd.DataFrame:
    """Return one row-level FAISS retrieval sidecar frame."""

    if "pool_address" not in stage_frame.columns:
        raise RelationalRuntimeError(
            "FAISS retrieval sidecars require stage_frame['pool_address']"
        )

    stage_pool_addresses = stage_frame["pool_address"].astype(str).tolist()
    stage_splits = (
        stage_frame["split"].astype(str).tolist()
        if "split" in stage_frame.columns
        else ["unknown"] * len(stage_frame)
    )
    neighbor_label_values = (
        fit_label_values_by_field.get(source_key) if source_key is not None else None
    )
    output_columns = list(output_frame.columns)

    rows: list[dict[str, object]] = []
    for query_position, query_index in enumerate(stage_frame.index):
        base_row: dict[str, object] = {
            "pool_address": stage_pool_addresses[query_position],
            "split": stage_splits[query_position],
            "transform_id": transform_id,
            "method": method,
            "relational_state_fingerprint": relational_state_fingerprint,
            "relational_fit_population_label": fit_population_label,
            "relational_fit_requested_row_count": int(requested_fit_row_count),
            "relational_fit_eligible_row_count": int(eligible_fit_row_count),
            "relational_fit_excluded_row_count": int(excluded_fit_row_count),
            "relational_archive_row_count": int(len(fit_pool_addresses)),
        }
        label_source_kind = _faiss_label_source_kind(
            label_field=label_field,
            target_task_id=target_task_id,
        )
        if label_source_kind is not None:
            base_row["label_source_kind"] = label_source_kind
        if label_field is not None:
            base_row["label_field"] = label_field
        if target_task_id is not None:
            base_row["target_task_id"] = target_task_id
        if query_source_values is not None:
            query_label_value = query_source_values[query_position]
            if not np.isnan(query_label_value):
                base_row["query_label_value"] = float(query_label_value)
                if label_field is not None:
                    base_row[label_field] = float(query_label_value)
                if target_task_id is not None:
                    base_row["query_target_value"] = float(query_label_value)
        output_row = output_frame.loc[query_index]
        for output_column in output_columns:
            output_value = output_row[output_column]
            if pd.isna(output_value):
                continue
            base_row[output_column] = (
                output_value.item() if hasattr(output_value, "item") else output_value
            )

        for neighbor_rank in range(neighbor_indices.shape[1]):
            fit_index = int(neighbor_indices[query_position, neighbor_rank])
            row = dict(base_row)
            row["neighbor_rank"] = int(neighbor_rank + 1)
            row["neighbor_distance"] = float(
                neighbor_distances[query_position, neighbor_rank]
            )
            row["neighbor_pool_address"] = str(fit_pool_addresses[fit_index])
            if fit_splits:
                row["neighbor_split"] = str(fit_splits[fit_index])
            if neighbor_label_values is not None:
                neighbor_label_value = float(neighbor_label_values[fit_index])
                row["neighbor_label_value"] = neighbor_label_value
                if label_field is not None:
                    row[f"neighbor_{label_field}"] = neighbor_label_value
                if target_task_id is not None:
                    row["neighbor_target_value"] = neighbor_label_value
            rows.append(row)

    return pd.DataFrame(rows)


def _fit_kmeans_transform(
    stage_frame: pd.DataFrame,
    *,
    fit_frame: pd.DataFrame,
    transform_spec: RelationalRuntimeFeatureSpec,
    fit_population_label: str,
    producer_code_fingerprint: str,
) -> _TransformExecutionResult:
    """Fit one K-means transform and materialize stage plus fit outputs."""

    try:
        matrices = fit_kmeans_feature_matrices(
            stage_frame,
            fit_frame=fit_frame,
            input_columns=transform_spec.input_columns,
            params=transform_spec.params,
        )
    except KMeansExecutionError as exc:
        raise RelationalRuntimeError(str(exc)) from exc

    output_descriptors = _expanded_output_descriptors(transform_spec)
    stage_output_frame, stage_feature_columns, audit_only_columns = (
        _materialize_kmeans_outputs(
            output_descriptors=output_descriptors,
            distances=matrices.stage_distances,
            labels=matrices.stage_labels,
            frame_index=stage_frame.index,
        )
    )
    fit_output_frame, _, _ = _materialize_kmeans_outputs(
        output_descriptors=output_descriptors,
        distances=matrices.fit_distances,
        labels=matrices.fit_labels,
        frame_index=fit_frame.index,
    )
    fitted_state = FittedRelationalRuntimeState(
        transform_id=transform_spec.transform_id,
        method=transform_spec.method,
        input_columns=tuple(transform_spec.input_columns),
        output_columns=tuple(column_name for column_name, _, _ in output_descriptors),
        output_kinds=tuple(output_kind for _, output_kind, _ in output_descriptors),
        output_modes=tuple(output_mode for _, _, output_mode in output_descriptors),
        params_summary=dict(matrices.params_summary),
        scaling_state=matrices.scaling_state,
        backend_payload=dict(matrices.backend_payload),
        label_field=_label_field_for_transform(transform_spec),
        target_task_id=None,
        fit_population_label=fit_population_label,
        fit_row_count=int(len(fit_frame)),
        relational_state_fingerprint=_transform_state_fingerprint(
            transform_id=transform_spec.transform_id,
            method=transform_spec.method,
            input_columns=transform_spec.input_columns,
            output_columns=tuple(
                column_name for column_name, _, _ in output_descriptors
            ),
            params_summary=matrices.params_summary,
            fit_frame=fit_frame,
            fit_population_label=fit_population_label,
            producer_code_fingerprint=producer_code_fingerprint,
            backend_state_summary={
                "backend_payload": matrices.backend_payload,
                "scaling_state": matrices.scaling_state,
            },
        ),
    )
    return _TransformExecutionResult(
        stage_output_frame=stage_output_frame,
        fit_output_frame=fit_output_frame,
        stage_feature_columns=stage_feature_columns,
        audit_only_columns=audit_only_columns,
        fitted_state=fitted_state,
    )


def _apply_kmeans_transform(
    stage_frame: pd.DataFrame,
    *,
    fitted_state: FittedRelationalRuntimeState,
) -> _TransformExecutionResult:
    """Apply one persisted K-means transform to a stage frame."""

    if fitted_state.backend_payload is None:
        raise RelationalRuntimeError(
            f"persisted transform '{fitted_state.transform_id}' is missing backend_payload"
        )
    try:
        stage_distances, stage_labels = apply_kmeans_feature_matrices(
            stage_frame,
            input_columns=fitted_state.input_columns,
            scaling_state=fitted_state.scaling_state,
            backend_payload=fitted_state.backend_payload,
        )
    except KMeansExecutionError as exc:
        raise RelationalRuntimeError(str(exc)) from exc

    stage_output_frame, stage_feature_columns, audit_only_columns = (
        _materialize_kmeans_outputs(
            output_descriptors=_output_descriptors_from_state(fitted_state),
            distances=stage_distances,
            labels=stage_labels,
            frame_index=stage_frame.index,
        )
    )
    return _TransformExecutionResult(
        stage_output_frame=stage_output_frame,
        fit_output_frame=None,
        stage_feature_columns=stage_feature_columns,
        audit_only_columns=audit_only_columns,
    )


def _fit_faiss_transform(
    stage_frame: pd.DataFrame,
    *,
    fit_frame: pd.DataFrame,
    transform_spec: RelationalRuntimeFeatureSpec,
    fit_population_label: str,
    producer_code_fingerprint: str,
    tasks_by_head: Mapping[str, TaskSpec] | None,
) -> _TransformExecutionResult:
    """Fit one FAISS transform and materialize stage plus fit outputs."""

    label_source = _resolved_faiss_label_source(
        transform_spec,
        tasks_by_head=tasks_by_head,
    )
    source_key = label_source.source_key
    requested_fit_row_count = int(len(fit_frame))
    stage_frame_for_transform = stage_frame.copy()
    fit_frame_for_transform = fit_frame.copy()
    eligible_fit_row_count = requested_fit_row_count
    excluded_fit_row_count = 0
    query_source_values: np.ndarray | None = None

    fit_source_values = _faiss_source_values_for_frame(
        fit_frame_for_transform,
        label_source=label_source,
    )
    stage_source_values = _faiss_source_values_for_frame(
        stage_frame_for_transform,
        label_source=label_source,
    )
    if source_key is not None and fit_source_values is not None:
        fit_frame_for_transform[source_key] = fit_source_values
        if stage_source_values is not None:
            stage_frame_for_transform[source_key] = stage_source_values
            query_source_values = stage_source_values.to_numpy(dtype=float)
        eligible_mask = fit_source_values.notna()
        eligible_fit_row_count = int(eligible_mask.sum())
        excluded_fit_row_count = int(requested_fit_row_count - eligible_fit_row_count)
        fit_frame_for_transform = fit_frame_for_transform.loc[eligible_mask].copy()
        if fit_frame_for_transform.empty:
            source_description = (
                f"task-target '{label_source.target_task_id}'"
                if label_source.target_task_id is not None
                else f"label field '{label_source.label_field}'"
            )
            raise RelationalRuntimeError(
                f"FAISS source {source_description} resolved to zero eligible fit rows"
            )

    _fit_runtime_guardrails(
        transform_spec,
        fit_row_count=eligible_fit_row_count,
    )
    try:
        matrices = fit_faiss_feature_matrices(
            stage_frame_for_transform,
            fit_frame=fit_frame_for_transform,
            input_columns=transform_spec.input_columns,
            params=transform_spec.params,
            label_fields=[source_key] if source_key is not None else [],
        )
    except FAISSExecutionError as exc:
        raise RelationalRuntimeError(str(exc)) from exc

    params_summary = dict(matrices.params_summary)
    backend_payload = dict(matrices.backend_payload)
    params_summary["requested_fit_row_count"] = requested_fit_row_count
    params_summary["eligible_fit_row_count"] = eligible_fit_row_count
    params_summary["excluded_fit_row_count"] = excluded_fit_row_count
    params_summary["archive_row_count"] = int(len(fit_frame_for_transform))
    label_source_kind = label_source.source_kind
    if label_source_kind is not None:
        params_summary["label_source_kind"] = label_source_kind
        backend_payload["label_source_kind"] = label_source_kind
    if label_source.label_field is not None:
        params_summary["label_field"] = label_source.label_field
        backend_payload["label_field"] = label_source.label_field
    if label_source.target_task_id is not None:
        params_summary["target_task_id"] = label_source.target_task_id
        backend_payload["target_task_id"] = label_source.target_task_id
    backend_payload["requested_fit_row_count"] = requested_fit_row_count
    backend_payload["eligible_fit_row_count"] = eligible_fit_row_count
    backend_payload["excluded_fit_row_count"] = excluded_fit_row_count
    backend_payload["archive_row_count"] = int(len(fit_frame_for_transform))

    output_descriptors = _faiss_output_descriptors_from_transform(transform_spec)
    fit_label_values_by_field = _fit_label_values_by_field_from_backend_payload(
        backend_payload
    )
    stage_output_frame, stage_feature_columns, audit_only_columns = (
        _materialize_faiss_outputs(
            output_descriptors=output_descriptors,
            neighbor_distances=matrices.stage_neighbor_distances,
            neighbor_indices=matrices.stage_neighbor_indices,
            fit_label_values_by_field=fit_label_values_by_field,
            frame_index=stage_frame.index,
        )
    )
    fit_output_frame, _, _ = _materialize_faiss_outputs(
        output_descriptors=output_descriptors,
        neighbor_distances=matrices.fit_neighbor_distances,
        neighbor_indices=matrices.fit_neighbor_indices,
        fit_label_values_by_field=fit_label_values_by_field,
        frame_index=fit_frame_for_transform.index,
    )
    fitted_state = FittedRelationalRuntimeState(
        transform_id=transform_spec.transform_id,
        method=transform_spec.method,
        input_columns=tuple(transform_spec.input_columns),
        output_columns=tuple(
            column_name for column_name, _, _, _ in output_descriptors
        ),
        output_kinds=tuple(output_kind for _, output_kind, _, _ in output_descriptors),
        output_modes=tuple(output_mode for _, _, output_mode, _ in output_descriptors),
        params_summary=params_summary,
        scaling_state=matrices.scaling_state,
        backend_payload=backend_payload,
        label_field=label_source.label_field,
        target_task_id=label_source.target_task_id,
        fit_population_label=fit_population_label,
        fit_row_count=requested_fit_row_count,
        relational_state_fingerprint=_transform_state_fingerprint(
            transform_id=transform_spec.transform_id,
            method=transform_spec.method,
            input_columns=transform_spec.input_columns,
            output_columns=tuple(
                column_name for column_name, _, _, _ in output_descriptors
            ),
            params_summary=params_summary,
            fit_frame=fit_frame_for_transform,
            fit_population_label=fit_population_label,
            producer_code_fingerprint=producer_code_fingerprint,
            backend_state_summary={
                "backend": backend_payload.get("backend"),
                "distance_metric": backend_payload.get("distance_metric"),
                "feature_count": len(transform_spec.input_columns),
                "fit_vector_count": int(len(fit_frame_for_transform)),
                "label_field": label_source.label_field,
                "target_task_id": label_source.target_task_id,
                "label_source_kind": label_source_kind,
                "requested_fit_row_count": requested_fit_row_count,
                "eligible_fit_row_count": eligible_fit_row_count,
                "excluded_fit_row_count": excluded_fit_row_count,
                "scaling_state": matrices.scaling_state,
            },
        ),
    )
    sidecar_frame: pd.DataFrame | None = None
    if (
        transform_spec.sidecar is not None
        and transform_spec.sidecar.kind == "retrieval_rows"
    ):
        raw_fit_pool_addresses = backend_payload.get("fit_pool_addresses")
        raw_fit_splits = backend_payload.get("fit_splits")
        fit_pool_addresses = (
            [str(pool_address) for pool_address in raw_fit_pool_addresses]
            if isinstance(raw_fit_pool_addresses, list)
            else []
        )
        fit_splits = (
            [str(split_name) for split_name in raw_fit_splits]
            if isinstance(raw_fit_splits, list)
            else []
        )
        sidecar_frame = _faiss_retrieval_rows_frame(
            stage_frame=stage_frame,
            output_frame=stage_output_frame,
            transform_id=transform_spec.transform_id,
            method=transform_spec.method,
            label_field=label_source.label_field,
            target_task_id=label_source.target_task_id,
            source_key=source_key,
            query_source_values=query_source_values,
            neighbor_distances=matrices.stage_neighbor_distances,
            neighbor_indices=matrices.stage_neighbor_indices,
            fit_pool_addresses=fit_pool_addresses,
            fit_splits=fit_splits,
            fit_label_values_by_field=fit_label_values_by_field,
            relational_state_fingerprint=fitted_state.relational_state_fingerprint,
            fit_population_label=fit_population_label,
            requested_fit_row_count=requested_fit_row_count,
            eligible_fit_row_count=eligible_fit_row_count,
            excluded_fit_row_count=excluded_fit_row_count,
        )
    return _TransformExecutionResult(
        stage_output_frame=stage_output_frame,
        fit_output_frame=fit_output_frame,
        stage_feature_columns=stage_feature_columns,
        audit_only_columns=audit_only_columns,
        fitted_state=fitted_state,
        sidecar_frame=sidecar_frame,
    )


def _apply_faiss_transform(
    stage_frame: pd.DataFrame,
    *,
    fitted_state: FittedRelationalRuntimeState,
    tasks_by_head: Mapping[str, TaskSpec] | None,
) -> _TransformExecutionResult:
    """Apply one persisted FAISS transform to a stage frame."""

    if fitted_state.backend_payload is None:
        raise RelationalRuntimeError(
            f"persisted transform '{fitted_state.transform_id}' is missing backend_payload"
        )
    try:
        stage_neighbor_distances, stage_neighbor_indices = apply_faiss_feature_matrices(
            stage_frame,
            input_columns=fitted_state.input_columns,
            params_summary=fitted_state.params_summary,
            scaling_state=fitted_state.scaling_state,
            backend_payload=fitted_state.backend_payload,
        )
    except FAISSExecutionError as exc:
        raise RelationalRuntimeError(str(exc)) from exc

    fit_label_values_by_field = _fit_label_values_by_field_from_backend_payload(
        fitted_state.backend_payload
    )
    tasks_by_id = (
        {task.task_id: task for task in tasks_by_head.values()}
        if tasks_by_head is not None
        else {}
    )
    label_source = _ResolvedFAISSLabelSource(
        label_field=fitted_state.label_field,
        target_task_id=fitted_state.target_task_id,
        task=(
            tasks_by_id.get(fitted_state.target_task_id)
            if fitted_state.target_task_id is not None
            else None
        ),
    )
    stage_source_values = _faiss_source_values_for_frame(
        stage_frame,
        label_source=label_source,
    )
    query_source_values = (
        stage_source_values.to_numpy(dtype=float)
        if stage_source_values is not None
        else None
    )
    stage_output_frame, stage_feature_columns, audit_only_columns = (
        _materialize_faiss_outputs(
            output_descriptors=_faiss_output_descriptors_from_state(fitted_state),
            neighbor_distances=stage_neighbor_distances,
            neighbor_indices=stage_neighbor_indices,
            fit_label_values_by_field=fit_label_values_by_field,
            frame_index=stage_frame.index,
        )
    )
    raw_fit_pool_addresses = fitted_state.backend_payload.get("fit_pool_addresses")
    raw_fit_splits = fitted_state.backend_payload.get("fit_splits")
    fit_pool_addresses = (
        [str(pool_address) for pool_address in raw_fit_pool_addresses]
        if isinstance(raw_fit_pool_addresses, list)
        else []
    )
    fit_splits = (
        [str(split_name) for split_name in raw_fit_splits]
        if isinstance(raw_fit_splits, list)
        else []
    )
    requested_fit_row_count = _summary_int(
        fitted_state.params_summary,
        key="requested_fit_row_count",
        default=fitted_state.fit_row_count,
    )
    eligible_fit_row_count = _summary_int(
        fitted_state.params_summary,
        key="eligible_fit_row_count",
        default=len(fit_pool_addresses),
    )
    excluded_fit_row_count = _summary_int(
        fitted_state.params_summary,
        key="excluded_fit_row_count",
        default=max(requested_fit_row_count - eligible_fit_row_count, 0),
    )
    return _TransformExecutionResult(
        stage_output_frame=stage_output_frame,
        fit_output_frame=None,
        stage_feature_columns=stage_feature_columns,
        audit_only_columns=audit_only_columns,
        sidecar_frame=_faiss_retrieval_rows_frame(
            stage_frame=stage_frame,
            output_frame=stage_output_frame,
            transform_id=fitted_state.transform_id,
            method=fitted_state.method,
            label_field=fitted_state.label_field,
            target_task_id=fitted_state.target_task_id,
            source_key=_faiss_source_key(
                label_field=fitted_state.label_field,
                target_task_id=fitted_state.target_task_id,
            ),
            query_source_values=query_source_values,
            neighbor_distances=stage_neighbor_distances,
            neighbor_indices=stage_neighbor_indices,
            fit_pool_addresses=fit_pool_addresses,
            fit_splits=fit_splits,
            fit_label_values_by_field=fit_label_values_by_field,
            relational_state_fingerprint=fitted_state.relational_state_fingerprint,
            fit_population_label=fitted_state.fit_population_label,
            requested_fit_row_count=requested_fit_row_count,
            eligible_fit_row_count=eligible_fit_row_count,
            excluded_fit_row_count=excluded_fit_row_count,
        ),
    )


def fit_and_apply_relational_runtime_features(
    stage_frame: pd.DataFrame,
    *,
    fit_frame: pd.DataFrame,
    feature_columns: list[str],
    transform_specs: list[RelationalRuntimeFeatureSpec],
    fit_population_label: str,
    producer_code_fingerprint: str,
    tasks_by_head: Mapping[str, TaskSpec] | None = None,
) -> PreparedRelationalRuntimeState:
    """Fit declared relational transforms and apply them to fit plus stage rows."""

    _require_feature_columns(stage_frame, feature_columns=feature_columns)
    _require_feature_columns(fit_frame, feature_columns=feature_columns)
    if not transform_specs:
        return PreparedRelationalRuntimeState(
            transformed_stage_frame=stage_frame.copy(),
            transformed_fit_frame=fit_frame.copy(),
            stage_feature_columns=tuple(feature_columns),
            audit_only_columns=tuple(),
            fitted_states=tuple(),
            relational_state_fingerprint=None,
            sidecar_frames=tuple(),
        )

    transformed_stage_frame = stage_frame.copy()
    transformed_fit_frame = fit_frame.copy()
    stage_feature_columns = list(feature_columns)
    audit_only_columns: list[str] = []
    fitted_states: list[FittedRelationalRuntimeState] = []
    sidecar_frames: list[RelationalSidecarFrame] = []

    for transform_spec in transform_specs:
        allow_missing_inputs = transform_spec.method == "faiss_neighbor_features"
        _require_numeric_columns(
            fit_frame,
            feature_columns=transform_spec.input_columns,
            allow_missing=allow_missing_inputs,
        )
        _require_numeric_columns(
            stage_frame,
            feature_columns=transform_spec.input_columns,
            allow_missing=allow_missing_inputs,
        )

        if transform_spec.method == "kmeans_centroid_features":
            _fit_runtime_guardrails(
                transform_spec,
                fit_row_count=int(len(fit_frame)),
            )
            execution_result = _fit_kmeans_transform(
                stage_frame,
                fit_frame=fit_frame,
                transform_spec=transform_spec,
                fit_population_label=fit_population_label,
                producer_code_fingerprint=producer_code_fingerprint,
            )
        elif transform_spec.method == "faiss_neighbor_features":
            execution_result = _fit_faiss_transform(
                stage_frame,
                fit_frame=fit_frame,
                transform_spec=transform_spec,
                fit_population_label=fit_population_label,
                producer_code_fingerprint=producer_code_fingerprint,
                tasks_by_head=tasks_by_head,
            )
        else:
            raise RelationalRuntimeError(
                f"unsupported relational runtime method '{transform_spec.method}'"
            )

        transformed_stage_frame = transformed_stage_frame.join(
            execution_result.stage_output_frame
        )
        assert execution_result.fit_output_frame is not None
        transformed_fit_frame = transformed_fit_frame.join(
            execution_result.fit_output_frame
        )
        stage_feature_columns.extend(execution_result.stage_feature_columns)
        audit_only_columns.extend(execution_result.audit_only_columns)
        assert execution_result.fitted_state is not None
        fitted_states.append(execution_result.fitted_state)
        if execution_result.sidecar_frame is not None:
            sidecar_frames.append(
                RelationalSidecarFrame(
                    transform_id=transform_spec.transform_id,
                    method=transform_spec.method,
                    frame=execution_result.sidecar_frame,
                )
            )

    return PreparedRelationalRuntimeState(
        transformed_stage_frame=transformed_stage_frame,
        transformed_fit_frame=transformed_fit_frame,
        stage_feature_columns=tuple(stage_feature_columns),
        audit_only_columns=tuple(audit_only_columns),
        fitted_states=tuple(fitted_states),
        relational_state_fingerprint=_aggregate_relational_state_fingerprint(
            fitted_states,
            producer_code_fingerprint=producer_code_fingerprint,
        ),
        sidecar_frames=tuple(sidecar_frames),
    )


def apply_fitted_relational_runtime_features(
    stage_frame: pd.DataFrame,
    *,
    fitted_states: Sequence[FittedRelationalRuntimeState],
    feature_columns: list[str],
    producer_code_fingerprint: str,
    tasks_by_head: Mapping[str, TaskSpec] | None = None,
) -> PreparedRelationalRuntimeState:
    """Apply persisted relational runtime states to one stage frame."""

    _require_feature_columns(stage_frame, feature_columns=feature_columns)
    if not fitted_states:
        return PreparedRelationalRuntimeState(
            transformed_stage_frame=stage_frame.copy(),
            transformed_fit_frame=None,
            stage_feature_columns=tuple(feature_columns),
            audit_only_columns=tuple(),
            fitted_states=tuple(),
            relational_state_fingerprint=None,
            sidecar_frames=tuple(),
        )

    transformed_stage_frame = stage_frame.copy()
    stage_feature_columns = list(feature_columns)
    audit_only_columns: list[str] = []
    sidecar_frames: list[RelationalSidecarFrame] = []

    for fitted_state in fitted_states:
        allow_missing_inputs = fitted_state.method == "faiss_neighbor_features"
        _require_numeric_columns(
            stage_frame,
            feature_columns=fitted_state.input_columns,
            allow_missing=allow_missing_inputs,
        )
        if fitted_state.method == "kmeans_centroid_features":
            execution_result = _apply_kmeans_transform(
                stage_frame,
                fitted_state=fitted_state,
            )
        elif fitted_state.method == "faiss_neighbor_features":
            execution_result = _apply_faiss_transform(
                stage_frame,
                fitted_state=fitted_state,
                tasks_by_head=tasks_by_head,
            )
        else:
            raise RelationalRuntimeError(
                f"unsupported relational runtime method '{fitted_state.method}'"
            )
        transformed_stage_frame = transformed_stage_frame.join(
            execution_result.stage_output_frame
        )
        stage_feature_columns.extend(execution_result.stage_feature_columns)
        audit_only_columns.extend(execution_result.audit_only_columns)
        if execution_result.sidecar_frame is not None:
            sidecar_frames.append(
                RelationalSidecarFrame(
                    transform_id=fitted_state.transform_id,
                    method=fitted_state.method,
                    frame=execution_result.sidecar_frame,
                )
            )

    return PreparedRelationalRuntimeState(
        transformed_stage_frame=transformed_stage_frame,
        transformed_fit_frame=None,
        stage_feature_columns=tuple(stage_feature_columns),
        audit_only_columns=tuple(audit_only_columns),
        fitted_states=tuple(fitted_states),
        relational_state_fingerprint=_aggregate_relational_state_fingerprint(
            fitted_states,
            producer_code_fingerprint=producer_code_fingerprint,
        ),
        sidecar_frames=tuple(sidecar_frames),
    )


def fitted_relational_states_payload(
    fitted_states: Sequence[FittedRelationalRuntimeState],
) -> tuple[dict[str, object], ...]:
    """Return manifest-safe persisted payloads for fitted relational states."""

    return tuple(state.to_bundle_payload() for state in fitted_states)


def load_fitted_relational_states(
    payload: Sequence[Mapping[str, object]],
) -> tuple[FittedRelationalRuntimeState, ...]:
    """Hydrate persisted relational states from a model-bundle payload."""

    return tuple(
        FittedRelationalRuntimeState.from_bundle_payload(item) for item in payload
    )


def _transform_state_provenance(
    state: FittedRelationalRuntimeState,
) -> dict[str, object]:
    """Return one manifest-safe transform-state provenance payload."""

    provenance = {
        "backend_status": state.backend_status,
        "fit_population_label": state.fit_population_label,
        "fit_row_count": state.fit_row_count,
        "input_columns": list(state.input_columns),
        "label_field": state.label_field,
        "label_source_kind": _faiss_label_source_kind(
            label_field=state.label_field,
            target_task_id=state.target_task_id,
        ),
        "method": state.method,
        "output_columns": list(state.output_columns),
        "output_kinds": list(state.output_kinds),
        "output_modes": list(state.output_modes),
        "params_summary": dict(state.params_summary),
        "relational_state_fingerprint": state.relational_state_fingerprint,
        "target_task_id": state.target_task_id,
        "transform_id": state.transform_id,
    }
    if state.scaling_state is not None:
        provenance["scaling_state"] = dict(state.scaling_state)
    if state.backend_payload is not None:
        backend_payload_summary = {
            key: value
            for key, value in state.backend_payload.items()
            if key
            not in {
                "centroids",
                "fit_label_values",
                "fit_pool_addresses",
                "fit_splits",
                "fit_vectors",
            }
        }
        if "centroids" in state.backend_payload:
            raw_centroids = state.backend_payload["centroids"]
            if isinstance(raw_centroids, list):
                backend_payload_summary["centroid_count"] = len(raw_centroids)
        if "fit_pool_addresses" in state.backend_payload:
            raw_fit_pool_addresses = state.backend_payload["fit_pool_addresses"]
            if isinstance(raw_fit_pool_addresses, list):
                backend_payload_summary["fit_vector_count"] = len(
                    raw_fit_pool_addresses
                )
        provenance["backend_payload_summary"] = backend_payload_summary
    return provenance


def _common_single_state_provenance(
    fitted_states: Sequence[FittedRelationalRuntimeState],
) -> tuple[str, int, list[dict[str, object]]]:
    """Return top-level single-state provenance fields from one fitted-state set."""

    if not fitted_states:
        raise RelationalRuntimeError(
            "relational provenance requires at least one fitted state"
        )
    fit_population_labels = {state.fit_population_label for state in fitted_states}
    fit_row_counts = {state.fit_row_count for state in fitted_states}
    if len(fit_population_labels) != 1 or len(fit_row_counts) != 1:
        raise RelationalRuntimeError(
            "all fitted relational states must share one fit population contract"
        )
    return (
        next(iter(fit_population_labels)),
        next(iter(fit_row_counts)),
        [_transform_state_provenance(state) for state in fitted_states],
    )


def model_relational_provenance(
    fitted_states: Sequence[FittedRelationalRuntimeState],
) -> dict[str, object]:
    """Return model-artifact provenance for one held-out-safe relational state set."""

    fit_population_label, fit_row_count, transform_states = (
        _common_single_state_provenance(fitted_states)
    )
    return {
        "fit_population_label": fit_population_label,
        "fit_row_count": fit_row_count,
        "kind": "single_state_v1",
        "transform_states": transform_states,
    }


def single_state_prediction_relational_provenance(
    fitted_states: Sequence[FittedRelationalRuntimeState],
    *,
    relational_state_fingerprint: str,
    produced_splits: Sequence[str],
    declared_split_order: Sequence[str] | None = None,
) -> dict[str, object]:
    """Return prediction-artifact provenance for one held-out-safe relational state."""

    from dev.ml_lab.lib.preprocessing import stable_split_order

    provenance = model_relational_provenance(fitted_states)
    provenance["produced_partition_kind"] = "heldout_safe"
    provenance["produced_splits"] = stable_split_order(
        produced_splits,
        declared_split_order=declared_split_order,
    )
    provenance["relational_state_fingerprint"] = relational_state_fingerprint
    return provenance


def oof_fold_relational_provenance(
    fitted_states: Sequence[FittedRelationalRuntimeState],
    *,
    fold_index: int,
    relational_state_fingerprint: str,
) -> dict[str, object]:
    """Return one fold-local relational provenance entry for unified OOF output."""

    fit_population_label, fit_row_count, transform_states = (
        _common_single_state_provenance(fitted_states)
    )
    return {
        "fit_population_label": fit_population_label,
        "fit_row_count": fit_row_count,
        "fold_index": int(fold_index),
        "produced_partition_kind": "train_oof",
        "produced_split": "train",
        "relational_state_fingerprint": relational_state_fingerprint,
        "transform_states": transform_states,
    }


def heldout_safe_relational_provenance(
    fitted_states: Sequence[FittedRelationalRuntimeState],
    *,
    relational_state_fingerprint: str,
    produced_splits: Sequence[str],
    declared_split_order: Sequence[str] | None = None,
) -> dict[str, object]:
    """Return the held-out-safe relational provenance entry for unified OOF output."""

    return single_state_prediction_relational_provenance(
        fitted_states,
        relational_state_fingerprint=relational_state_fingerprint,
        produced_splits=produced_splits,
        declared_split_order=declared_split_order,
    )


def oof_unified_relational_provenance(
    *,
    partition_safety_by_split: Mapping[str, str],
    oof_fold_relational_states: Sequence[Mapping[str, object]],
    heldout_safe_relational_state: Mapping[str, object],
) -> dict[str, object]:
    """Return the unified provenance payload for one OOF relational contract."""

    return {
        "heldout_safe_relational_state": dict(heldout_safe_relational_state),
        "kind": "oof_unified_v1",
        "oof_fold_relational_states": [
            dict(state)
            for state in sorted(
                oof_fold_relational_states,
                key=lambda state: _required_int(state, key="fold_index"),
            )
        ],
        "partition_safety_by_split": dict(sorted(partition_safety_by_split.items())),
    }


def oof_unified_relational_state_fingerprint(
    *,
    transform_specs: Sequence[RelationalRuntimeFeatureSpec],
    oof_fold_relational_states: Sequence[Mapping[str, object]],
    heldout_safe_relational_state: Mapping[str, object],
    producer_code_fingerprint: str,
) -> str:
    """Return the artifact-level relational fingerprint for unified OOF output."""

    payload = {
        "heldout_safe_relational_state": normalize_semantic_payload(
            dict(heldout_safe_relational_state)
        ),
        "kind": "oof_unified_v1",
        "oof_fold_relational_states": [
            normalize_semantic_payload(dict(state))
            for state in sorted(
                oof_fold_relational_states,
                key=lambda state: _required_int(state, key="fold_index"),
            )
        ],
        "producer_code_fingerprint": producer_code_fingerprint,
        "relational_contract": list(
            relational_contract_payload(tuple(transform_specs))
        ),
    }
    return sha256_hex(stable_json_dumps(payload))
