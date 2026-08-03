"""FAISS backend helpers for ML-lab relational runtime features."""

from __future__ import annotations

import importlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import ModuleType
from typing import TypedDict

import numpy as np
import pandas as pd

_faiss_module: ModuleType | None = None


class FAISSExecutionError(ValueError):
    """Raised when FAISS relational execution cannot complete cleanly."""


@dataclass(frozen=True)
class FAISSFeatureMatrices:
    """Resolved FAISS outputs plus persisted backend state."""

    stage_neighbor_distances: np.ndarray
    stage_neighbor_indices: np.ndarray
    fit_neighbor_distances: np.ndarray
    fit_neighbor_indices: np.ndarray
    params_summary: dict[str, object]
    scaling_state: dict[str, object] | None
    backend_payload: dict[str, object]


_SUPPORTED_FAISS_PARAM_KEYS = frozenset(
    {"backend", "distance_metric", "input_scaling", "k", "self_exclusion"}
)


class FAISSParams(TypedDict):
    """Normalized supported FAISS params for runtime execution."""

    backend: str
    distance_metric: str
    input_scaling: str
    k: int
    self_exclusion: bool


def _require_faiss_available() -> ModuleType:
    """Return the live FAISS module or fail closed if it is unavailable."""

    global _faiss_module
    if _faiss_module is None:
        try:
            _faiss_module = importlib.import_module("faiss")
        except (
            ImportError,
            OSError,
        ) as exc:  # pragma: no cover - dependency contract checked at runtime.
            raise FAISSExecutionError(
                "faiss-cpu is not available in the current repo .venv"
            ) from exc
    return _faiss_module


def _require_int_param(
    params: Mapping[str, object],
    *,
    key: str,
    minimum: int = 1,
    required: bool = False,
) -> int | None:
    """Return one validated integer parameter."""

    raw_value = params.get(key)
    if raw_value is None:
        if required:
            raise FAISSExecutionError(f"FAISS params.{key} is required")
        return None
    if not isinstance(raw_value, int) or raw_value < minimum:
        raise FAISSExecutionError(f"FAISS params.{key} must be an int >= {minimum}")
    return int(raw_value)


def _require_bool_param(
    params: Mapping[str, object],
    *,
    key: str,
    required: bool = False,
) -> bool | None:
    """Return one validated boolean parameter."""

    raw_value = params.get(key)
    if raw_value is None:
        if required:
            raise FAISSExecutionError(f"FAISS params.{key} is required")
        return None
    if not isinstance(raw_value, bool):
        raise FAISSExecutionError(f"FAISS params.{key} must be a bool")
    return raw_value


def _backend_name(params: Mapping[str, object]) -> str:
    """Return the supported FAISS backend name."""

    raw_value = params.get("backend")
    if raw_value is None:
        return "flat"
    if raw_value not in {"flat", "faiss_flat"}:
        raise FAISSExecutionError("FAISS params.backend must be 'flat'")
    return "flat"


def _distance_metric(params: Mapping[str, object]) -> str:
    """Return the supported FAISS distance metric."""

    raw_value = params.get("distance_metric")
    if raw_value is None:
        return "l2"
    if raw_value != "l2":
        raise FAISSExecutionError("FAISS params.distance_metric must be 'l2'")
    return str(raw_value)


def _input_scaling_mode(params: Mapping[str, object]) -> str:
    """Return the supported FAISS input-scaling mode."""

    raw_value = params.get("input_scaling")
    if raw_value is None:
        return "none"
    if raw_value not in {"none", "zscore_train_only"}:
        raise FAISSExecutionError(
            "FAISS params.input_scaling must be 'none' or 'zscore_train_only'"
        )
    return str(raw_value)


def _validated_faiss_params(params: Mapping[str, object]) -> FAISSParams:
    """Return one normalized supported FAISS parameter payload."""

    unsupported_keys = sorted(set(params) - _SUPPORTED_FAISS_PARAM_KEYS)
    if unsupported_keys:
        raise FAISSExecutionError(
            f"FAISS received unsupported params {unsupported_keys}"
        )

    k_value = _require_int_param(params, key="k", minimum=1, required=True)
    if k_value is None:
        raise FAISSExecutionError("FAISS params.k is required")

    self_exclusion = _require_bool_param(
        params,
        key="self_exclusion",
        required=True,
    )
    if self_exclusion is None:
        raise FAISSExecutionError("FAISS params.self_exclusion is required")

    return {
        "backend": _backend_name(params),
        "distance_metric": _distance_metric(params),
        "input_scaling": _input_scaling_mode(params),
        "k": k_value,
        "self_exclusion": self_exclusion,
    }


def _numeric_matrix(
    frame: pd.DataFrame,
    *,
    input_columns: Sequence[str],
) -> np.ndarray:
    """Return one numeric matrix in declared input-column order."""

    return frame.loc[:, list(input_columns)].to_numpy(dtype=float, copy=True)


def _fit_scaling_state(
    fit_matrix: np.ndarray,
    *,
    input_columns: Sequence[str],
    input_scaling: str,
) -> dict[str, object]:
    """Fit the requested train-only input state, including missing-value fill."""

    fill_values: dict[str, float] = {}
    all_null_columns: list[str] = []
    imputed_fit_matrix = fit_matrix.copy()
    for column_index, column_name in enumerate(input_columns):
        column_values = imputed_fit_matrix[:, column_index]
        non_null_values = column_values[~np.isnan(column_values)]
        if non_null_values.size == 0:
            fill_value = 0.0
            all_null_columns.append(str(column_name))
        else:
            fill_value = float(np.median(non_null_values))
        fill_values[str(column_name)] = fill_value
        missing_mask = np.isnan(column_values)
        if np.any(missing_mask):
            imputed_fit_matrix[missing_mask, column_index] = fill_value

    scaling_state: dict[str, object] = {
        "input_scaling": input_scaling,
        "fill_values": fill_values,
        "all_null_columns": all_null_columns,
    }
    if input_scaling == "none":
        return scaling_state

    means = imputed_fit_matrix.mean(axis=0)
    stds = imputed_fit_matrix.std(axis=0, ddof=0)
    zero_variance_columns = [
        str(column_name)
        for column_name, std_value in zip(input_columns, stds.tolist(), strict=True)
        if float(std_value) == 0.0
    ]
    scaling_state.update(
        {
            "means": {
                str(column_name): float(value)
                for column_name, value in zip(
                    input_columns, means.tolist(), strict=True
                )
            },
            "stds": {
                str(column_name): float(value)
                for column_name, value in zip(input_columns, stds.tolist(), strict=True)
            },
            "zero_variance_columns": zero_variance_columns,
        }
    )
    return scaling_state


def _apply_scaling(
    matrix: np.ndarray,
    *,
    input_columns: Sequence[str],
    scaling_state: Mapping[str, object],
) -> np.ndarray:
    """Apply the persisted train-only fill/scaling state to one matrix."""

    fill_values_payload = scaling_state.get("fill_values")
    if not isinstance(fill_values_payload, dict):
        raise FAISSExecutionError(
            "persisted FAISS scaling state is missing fill_values"
        )

    prepared = matrix.copy()
    for column_index, column_name in enumerate(input_columns):
        fill_value = fill_values_payload.get(str(column_name))
        if fill_value is None:
            raise FAISSExecutionError(
                "persisted FAISS scaling state is missing a fill value for "
                f"'{column_name}'"
            )
        missing_mask = np.isnan(prepared[:, column_index])
        if np.any(missing_mask):
            prepared[missing_mask, column_index] = float(fill_value)

    means_payload = scaling_state.get("means")
    stds_payload = scaling_state.get("stds")
    if means_payload is None and stds_payload is None:
        return prepared
    if not isinstance(means_payload, dict) or not isinstance(stds_payload, dict):
        raise FAISSExecutionError("persisted FAISS scaling state is malformed")

    means = np.array(
        [float(means_payload[str(column_name)]) for column_name in input_columns],
        dtype=float,
    )
    stds = np.array(
        [float(stds_payload[str(column_name)]) for column_name in input_columns],
        dtype=float,
    )
    safe_stds = np.where(stds == 0.0, 1.0, stds)
    scaled = (prepared - means) / safe_stds
    if np.any(stds == 0.0):
        scaled[:, stds == 0.0] = 0.0
    return scaled


def _required_pool_addresses(
    frame: pd.DataFrame,
    *,
    context: str,
) -> list[str]:
    """Return one unique pool-address series for self-exclusion and sidecars."""

    if "pool_address" not in frame.columns:
        raise FAISSExecutionError(
            f"{context} is missing required column 'pool_address'"
        )
    pool_addresses = frame["pool_address"].astype(str).tolist()
    if len(pool_addresses) != len(set(pool_addresses)):
        raise FAISSExecutionError(
            f"{context} must expose unique pool_address values for FAISS runtime"
        )
    return pool_addresses


def _fit_label_values(
    fit_frame: pd.DataFrame,
    *,
    label_fields: Sequence[str],
) -> dict[str, list[float]]:
    """Return fit-population label payloads for optional neighbor-label outputs."""

    label_values: dict[str, list[float]] = {}
    for label_field in sorted(set(label_fields)):
        if label_field not in fit_frame.columns:
            raise FAISSExecutionError(
                f"FAISS label field '{label_field}' is missing from the fit population"
            )
        raw_values = pd.to_numeric(fit_frame[label_field], errors="coerce")
        if bool(raw_values.isna().any()):
            raise FAISSExecutionError(
                f"FAISS label field '{label_field}' contains null or non-numeric fit labels"
            )
        label_values[label_field] = raw_values.astype(float).tolist()
    return label_values


def _raw_search(
    *,
    fit_matrix: np.ndarray,
    query_matrix: np.ndarray,
    search_k: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Run exact flat squared-L2 search through the live FAISS backend."""

    faiss_module = _require_faiss_available()
    fit_vectors = np.ascontiguousarray(np.asarray(fit_matrix, dtype=np.float32))
    query_vectors = np.ascontiguousarray(np.asarray(query_matrix, dtype=np.float32))
    if fit_vectors.ndim != 2 or query_vectors.ndim != 2:
        raise FAISSExecutionError("FAISS search expects 2D fit/query matrices")
    if fit_vectors.shape[1] != query_vectors.shape[1]:
        raise FAISSExecutionError(
            "FAISS search fit/query matrices must share the same feature count"
        )
    if search_k < 1 or search_k > int(fit_vectors.shape[0]):
        raise FAISSExecutionError(
            "FAISS search_k must be between 1 and the fit population size"
        )

    feature_count = int(fit_vectors.shape[1])
    index = faiss_module.IndexFlatL2(feature_count)
    index.add(fit_vectors)
    squared_distances, neighbor_indices = index.search(query_vectors, search_k)
    return np.asarray(squared_distances, dtype=float), np.asarray(
        neighbor_indices,
        dtype=int,
    )


def _trim_neighbor_results(
    raw_distances: np.ndarray,
    raw_indices: np.ndarray,
    *,
    k: int,
    query_pool_addresses: Sequence[str],
    fit_pool_addresses: Sequence[str],
    self_exclusion: bool,
) -> tuple[np.ndarray, np.ndarray]:
    """Drop self-neighbors when required and return exactly k Euclidean neighbors."""

    fit_index_by_pool_address = {
        pool_address: index for index, pool_address in enumerate(fit_pool_addresses)
    }
    neighbor_distances = np.empty((len(query_pool_addresses), k), dtype=float)
    neighbor_indices = np.empty((len(query_pool_addresses), k), dtype=int)

    for query_index, query_pool_address in enumerate(query_pool_addresses):
        self_index = (
            fit_index_by_pool_address.get(query_pool_address)
            if self_exclusion
            else None
        )
        resolved_count = 0
        for distance_value, neighbor_index in zip(
            raw_distances[query_index],
            raw_indices[query_index],
            strict=True,
        ):
            if int(neighbor_index) < 0:
                continue
            if self_index is not None and int(neighbor_index) == int(self_index):
                continue
            neighbor_indices[query_index, resolved_count] = int(neighbor_index)
            neighbor_distances[query_index, resolved_count] = float(
                np.sqrt(max(float(distance_value), 0.0))
            )
            resolved_count += 1
            if resolved_count == k:
                break
        if resolved_count != k:
            raise FAISSExecutionError(
                "FAISS search could not resolve the requested non-self neighbor count"
            )

    return neighbor_distances, neighbor_indices


def fit_faiss_feature_matrices(
    stage_frame: pd.DataFrame,
    *,
    fit_frame: pd.DataFrame,
    input_columns: Sequence[str],
    params: Mapping[str, object],
    label_fields: Sequence[str] = (),
) -> FAISSFeatureMatrices:
    """Fit FAISS on the fit population and transform fit plus stage rows."""

    normalized_params = _validated_faiss_params(params)
    fit_matrix = _numeric_matrix(fit_frame, input_columns=input_columns)
    stage_matrix = _numeric_matrix(stage_frame, input_columns=input_columns)
    fit_pool_addresses = _required_pool_addresses(fit_frame, context="fit_frame")
    stage_pool_addresses = _required_pool_addresses(stage_frame, context="stage_frame")
    scaling_state = _fit_scaling_state(
        fit_matrix,
        input_columns=input_columns,
        input_scaling=normalized_params["input_scaling"],
    )
    scaled_fit_matrix = _apply_scaling(
        fit_matrix,
        input_columns=input_columns,
        scaling_state=scaling_state,
    )
    scaled_stage_matrix = _apply_scaling(
        stage_matrix,
        input_columns=input_columns,
        scaling_state=scaling_state,
    )
    search_k = normalized_params["k"] + (
        1 if normalized_params["self_exclusion"] else 0
    )
    raw_stage_distances, raw_stage_indices = _raw_search(
        fit_matrix=scaled_fit_matrix,
        query_matrix=scaled_stage_matrix,
        search_k=search_k,
    )
    raw_fit_distances, raw_fit_indices = _raw_search(
        fit_matrix=scaled_fit_matrix,
        query_matrix=scaled_fit_matrix,
        search_k=search_k,
    )
    stage_neighbor_distances, stage_neighbor_indices = _trim_neighbor_results(
        raw_stage_distances,
        raw_stage_indices,
        k=normalized_params["k"],
        query_pool_addresses=stage_pool_addresses,
        fit_pool_addresses=fit_pool_addresses,
        self_exclusion=normalized_params["self_exclusion"],
    )
    fit_neighbor_distances, fit_neighbor_indices = _trim_neighbor_results(
        raw_fit_distances,
        raw_fit_indices,
        k=normalized_params["k"],
        query_pool_addresses=fit_pool_addresses,
        fit_pool_addresses=fit_pool_addresses,
        self_exclusion=normalized_params["self_exclusion"],
    )

    label_values = _fit_label_values(fit_frame, label_fields=label_fields)
    params_summary = dict(normalized_params)
    params_summary["feature_count"] = int(scaled_fit_matrix.shape[1])
    params_summary["fit_vector_count"] = int(scaled_fit_matrix.shape[0])

    fit_splits: list[str] = []
    if "split" in fit_frame.columns:
        fit_splits = fit_frame["split"].astype(str).tolist()

    backend_payload: dict[str, object] = {
        "backend": normalized_params["backend"],
        "distance_metric": normalized_params["distance_metric"],
        "index_kind": "IndexFlatL2",
        "fit_vectors": np.asarray(scaled_fit_matrix, dtype=float).tolist(),
        "fit_pool_addresses": fit_pool_addresses,
        "fit_splits": fit_splits,
    }
    if label_values:
        backend_payload["fit_label_values"] = label_values

    return FAISSFeatureMatrices(
        stage_neighbor_distances=stage_neighbor_distances,
        stage_neighbor_indices=stage_neighbor_indices,
        fit_neighbor_distances=fit_neighbor_distances,
        fit_neighbor_indices=fit_neighbor_indices,
        params_summary=params_summary,
        scaling_state=scaling_state,
        backend_payload=backend_payload,
    )


def apply_faiss_feature_matrices(
    stage_frame: pd.DataFrame,
    *,
    input_columns: Sequence[str],
    params_summary: Mapping[str, object],
    scaling_state: Mapping[str, object] | None,
    backend_payload: Mapping[str, object],
) -> tuple[np.ndarray, np.ndarray]:
    """Apply a persisted FAISS state to one stage frame."""

    if scaling_state is None:
        raise FAISSExecutionError("persisted FAISS scaling state is missing")

    raw_fit_vectors = backend_payload.get("fit_vectors")
    if not isinstance(raw_fit_vectors, list) or not raw_fit_vectors:
        raise FAISSExecutionError(
            "persisted FAISS backend payload is missing fit_vectors"
        )
    raw_fit_pool_addresses = backend_payload.get("fit_pool_addresses")
    if not isinstance(raw_fit_pool_addresses, list) or not raw_fit_pool_addresses:
        raise FAISSExecutionError(
            "persisted FAISS backend payload is missing fit_pool_addresses"
        )
    fit_pool_addresses = [
        str(pool_address) for pool_address in raw_fit_pool_addresses if pool_address
    ]
    if len(fit_pool_addresses) != len(raw_fit_pool_addresses):
        raise FAISSExecutionError(
            "persisted FAISS fit_pool_addresses must be non-empty"
        )

    fit_matrix = np.asarray(raw_fit_vectors, dtype=float)
    if fit_matrix.ndim != 2 or fit_matrix.shape[1] != len(input_columns):
        raise FAISSExecutionError(
            "persisted FAISS fit_vectors do not match declared input columns"
        )

    raw_k = params_summary.get("k")
    if not isinstance(raw_k, int) or raw_k < 1:
        raise FAISSExecutionError("persisted FAISS params_summary is missing valid k")
    raw_self_exclusion = params_summary.get("self_exclusion")
    if not isinstance(raw_self_exclusion, bool):
        raise FAISSExecutionError(
            "persisted FAISS params_summary is missing valid self_exclusion"
        )

    query_matrix = _numeric_matrix(stage_frame, input_columns=input_columns)
    scaled_query_matrix = _apply_scaling(
        query_matrix,
        input_columns=input_columns,
        scaling_state=scaling_state,
    )
    query_pool_addresses = _required_pool_addresses(stage_frame, context="stage_frame")
    search_k = raw_k + (1 if raw_self_exclusion else 0)
    raw_stage_distances, raw_stage_indices = _raw_search(
        fit_matrix=fit_matrix,
        query_matrix=scaled_query_matrix,
        search_k=search_k,
    )
    return _trim_neighbor_results(
        raw_stage_distances,
        raw_stage_indices,
        k=raw_k,
        query_pool_addresses=query_pool_addresses,
        fit_pool_addresses=fit_pool_addresses,
        self_exclusion=raw_self_exclusion,
    )
