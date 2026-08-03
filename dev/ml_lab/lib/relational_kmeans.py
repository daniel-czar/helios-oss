"""K-means backend helpers for ML-lab relational runtime features."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TypedDict

import numpy as np
import pandas as pd
from sklearn.cluster import KMeans


class KMeansExecutionError(ValueError):
    """Raised when K-means relational execution cannot complete cleanly."""


@dataclass(frozen=True)
class KMeansFeatureMatrices:
    """Resolved K-means outputs plus persisted backend state."""

    stage_distances: np.ndarray
    fit_distances: np.ndarray
    stage_labels: np.ndarray
    fit_labels: np.ndarray
    params_summary: dict[str, object]
    scaling_state: dict[str, object] | None
    backend_payload: dict[str, object]


_SUPPORTED_KMEANS_PARAM_KEYS = frozenset(
    {"input_scaling", "max_iter", "n_clusters", "n_init", "random_state"}
)


class KMeansParams(TypedDict):
    """Normalized supported K-means params for runtime execution."""

    n_clusters: int
    random_state: int
    input_scaling: str
    n_init: int | None
    max_iter: int | None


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
            raise KMeansExecutionError(f"kmeans params.{key} is required")
        return None
    if not isinstance(raw_value, int) or raw_value < minimum:
        raise KMeansExecutionError(f"kmeans params.{key} must be an int >= {minimum}")
    return int(raw_value)


def _require_random_state(params: Mapping[str, object]) -> int:
    """Return the required deterministic random_state parameter."""

    raw_value = params.get("random_state")
    if not isinstance(raw_value, int):
        raise KMeansExecutionError(
            "kmeans params.random_state must be provided as an int"
        )
    return int(raw_value)


def _input_scaling_mode(params: Mapping[str, object]) -> str:
    """Return the supported K-means input-scaling mode."""

    raw_value = params.get("input_scaling")
    if raw_value is None:
        return "none"
    if raw_value not in {"none", "zscore_train_only"}:
        raise KMeansExecutionError(
            "kmeans params.input_scaling must be 'none' or 'zscore_train_only'"
        )
    return str(raw_value)


def _validated_kmeans_params(params: Mapping[str, object]) -> KMeansParams:
    """Return one normalized supported K-means parameter payload."""

    unsupported_keys = sorted(set(params) - _SUPPORTED_KMEANS_PARAM_KEYS)
    if unsupported_keys:
        raise KMeansExecutionError(
            f"kmeans received unsupported params {unsupported_keys}"
        )

    n_clusters = _require_int_param(
        params,
        key="n_clusters",
        minimum=1,
        required=True,
    )
    if n_clusters is None:
        raise KMeansExecutionError("kmeans params.n_clusters is required")

    normalized: KMeansParams = {
        "n_clusters": n_clusters,
        "random_state": _require_random_state(params),
        "input_scaling": _input_scaling_mode(params),
        "n_init": _require_int_param(params, key="n_init", minimum=1),
        "max_iter": _require_int_param(params, key="max_iter", minimum=1),
    }
    return normalized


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
) -> dict[str, object] | None:
    """Fit the requested train-only scaling state."""

    if input_scaling == "none":
        return None

    means = fit_matrix.mean(axis=0)
    stds = fit_matrix.std(axis=0, ddof=0)
    zero_variance_columns = [
        str(column_name)
        for column_name, std_value in zip(input_columns, stds.tolist(), strict=True)
        if float(std_value) == 0.0
    ]
    return {
        "input_scaling": input_scaling,
        "means": {
            str(column_name): float(value)
            for column_name, value in zip(input_columns, means.tolist(), strict=True)
        },
        "stds": {
            str(column_name): float(value)
            for column_name, value in zip(input_columns, stds.tolist(), strict=True)
        },
        "zero_variance_columns": zero_variance_columns,
    }


def _apply_scaling(
    matrix: np.ndarray,
    *,
    input_columns: Sequence[str],
    scaling_state: Mapping[str, object] | None,
) -> np.ndarray:
    """Apply the persisted train-only scaling state to one matrix."""

    if scaling_state is None:
        return matrix.copy()

    means_payload = scaling_state.get("means")
    stds_payload = scaling_state.get("stds")
    if not isinstance(means_payload, dict) or not isinstance(stds_payload, dict):
        raise KMeansExecutionError("persisted K-means scaling state is malformed")

    means = np.array(
        [float(means_payload[str(column_name)]) for column_name in input_columns],
        dtype=float,
    )
    stds = np.array(
        [float(stds_payload[str(column_name)]) for column_name in input_columns],
        dtype=float,
    )
    safe_stds = np.where(stds == 0.0, 1.0, stds)
    scaled = (matrix - means) / safe_stds
    if np.any(stds == 0.0):
        scaled[:, stds == 0.0] = 0.0
    return scaled


def _pairwise_centroid_distances(
    matrix: np.ndarray,
    *,
    centroids: np.ndarray,
) -> np.ndarray:
    """Return Euclidean distances from each row to each centroid."""

    differences = matrix[:, np.newaxis, :] - centroids[np.newaxis, :, :]
    return np.sqrt(np.sum(differences * differences, axis=2))


def fit_kmeans_feature_matrices(
    stage_frame: pd.DataFrame,
    *,
    fit_frame: pd.DataFrame,
    input_columns: Sequence[str],
    params: Mapping[str, object],
) -> KMeansFeatureMatrices:
    """Fit K-means on the fit population and transform fit plus stage rows."""

    normalized_params = _validated_kmeans_params(params)
    fit_matrix = _numeric_matrix(fit_frame, input_columns=input_columns)
    stage_matrix = _numeric_matrix(stage_frame, input_columns=input_columns)
    scaling_state = _fit_scaling_state(
        fit_matrix,
        input_columns=input_columns,
        input_scaling=str(normalized_params["input_scaling"]),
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

    kmeans = KMeans(
        n_clusters=int(normalized_params["n_clusters"]),
        random_state=normalized_params["random_state"],
        n_init=(
            int(normalized_params["n_init"])
            if normalized_params["n_init"] is not None
            else "auto"
        ),
        max_iter=(
            int(normalized_params["max_iter"])
            if normalized_params["max_iter"] is not None
            else 300
        ),
    )
    kmeans.fit(scaled_fit_matrix)
    centroids = np.asarray(kmeans.cluster_centers_, dtype=float)

    fit_distances = _pairwise_centroid_distances(
        scaled_fit_matrix,
        centroids=centroids,
    )
    stage_distances = _pairwise_centroid_distances(
        scaled_stage_matrix,
        centroids=centroids,
    )
    fit_labels = np.argmin(fit_distances, axis=1)
    stage_labels = np.argmin(stage_distances, axis=1)

    params_summary = {
        key: value for key, value in normalized_params.items() if value is not None
    }
    params_summary["cluster_count"] = int(centroids.shape[0])
    params_summary["feature_count"] = int(centroids.shape[1])

    return KMeansFeatureMatrices(
        stage_distances=stage_distances,
        fit_distances=fit_distances,
        stage_labels=stage_labels,
        fit_labels=fit_labels,
        params_summary=params_summary,
        scaling_state=scaling_state,
        backend_payload={
            "centroids": centroids.tolist(),
            "inertia": float(kmeans.inertia_),
        },
    )


def apply_kmeans_feature_matrices(
    stage_frame: pd.DataFrame,
    *,
    input_columns: Sequence[str],
    scaling_state: Mapping[str, object] | None,
    backend_payload: Mapping[str, object],
) -> tuple[np.ndarray, np.ndarray]:
    """Apply a persisted K-means state to one stage frame."""

    raw_centroids = backend_payload.get("centroids")
    if not isinstance(raw_centroids, list) or not raw_centroids:
        raise KMeansExecutionError(
            "persisted K-means backend payload is missing centroids"
        )

    centroids = np.asarray(raw_centroids, dtype=float)
    if centroids.ndim != 2 or centroids.shape[1] != len(input_columns):
        raise KMeansExecutionError(
            "persisted K-means centroids do not match input columns"
        )

    stage_matrix = _numeric_matrix(stage_frame, input_columns=input_columns)
    scaled_stage_matrix = _apply_scaling(
        stage_matrix,
        input_columns=input_columns,
        scaling_state=scaling_state,
    )
    stage_distances = _pairwise_centroid_distances(
        scaled_stage_matrix,
        centroids=centroids,
    )
    stage_labels = np.argmin(stage_distances, axis=1)
    return stage_distances, stage_labels
