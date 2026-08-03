"""Model-fitting and prediction helpers for the ML lab executor."""

from __future__ import annotations

import json
import platform
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
from sklearn.dummy import DummyClassifier, DummyRegressor
from sklearn.ensemble import (
    HistGradientBoostingClassifier,
    HistGradientBoostingRegressor,
    IsolationForest,
    RandomForestClassifier,
    RandomForestRegressor,
)
from sklearn.linear_model import LogisticRegression
from sklearn.svm import OneClassSVM

try:
    import lightgbm as lgb
except (
    ImportError,
    OSError,
):  # pragma: no cover - dependency contract checked at runtime.
    lgb = None

try:
    import xgboost as xgb
except (
    ImportError,
    OSError,
):  # pragma: no cover - dependency contract checked at runtime.
    xgb = None

from dev.ml_lab.lib.specs.common import SampleWeightingSpec
from dev.ml_lab.lib.specs.models import ModelSpec
from dev.ml_lab.lib.specs.tasks import TaskSpec
from dev.ml_lab.lib.tasks import target_series, training_mask
from helios.utils.native_runtime import (
    guard_lightgbm_deserialization_after_faiss,
)


class ModelExecutionError(ValueError):
    """Raised when model fitting or prediction cannot complete cleanly."""


class UnsupportedTrainingPolicyError(ModelExecutionError):
    """Raised when a stage requests Phase 5 training behavior during Run 4."""


@dataclass(frozen=True)
class SampleWeightResult:
    """Computed sample weights and reviewer-legible provenance."""

    values: np.ndarray | None
    provenance: dict[str, object]


@dataclass(frozen=True)
class HeadPredictionOutput:
    """Typed container for one head's prediction payload columns."""

    primary_values: np.ndarray
    predicted_labels: list[int | float | str | None]
    aux_payload_json: list[str | None]
    prediction_sets: list[str | None]


def save_model_bundle(bundle: dict[str, Any], path: Path) -> None:
    """Serialize one stage-local model bundle to disk."""

    path.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(bundle, path)


def load_model_bundle(path: Path) -> dict[str, Any]:
    """Load one previously serialized stage-local model bundle."""

    # Keep LightGBM bundle reloads stable inside FAISS-guarded runtimes.
    guard_lightgbm_deserialization_after_faiss()
    loaded: Any = joblib.load(path)
    if not isinstance(loaded, dict):
        raise ModelExecutionError(f"{path}: expected a serialized dict model bundle")
    return dict(loaded)


def _xgboost_available() -> None:
    """Require XGBoost to exist in the current environment."""

    if xgb is None:
        raise ModelExecutionError(
            "xgboost model execution is not available in the current repo .venv"
        )


def _clean_model_params(model_spec: ModelSpec) -> dict[str, Any]:
    """Return sanitized model parameters safe for the selected backend."""

    cleaned = dict(model_spec.params)
    if model_spec.family != "one_class_svm":
        cleaned.setdefault("random_state", 42)
    if (
        model_spec.family == "lightgbm"
        and sys.platform == "darwin"
        and platform.machine() == "arm64"
        and "faiss" in sys.modules
        and "num_threads" not in cleaned
        and "n_jobs" not in cleaned
    ):
        # FAISS-first import order avoids the macOS ARM64 libomp conflict on
        # FAISS search, but LightGBM then becomes unstable with multithreaded
        # dataset / fit paths. Defaulting to one LightGBM thread keeps the
        # guarded runtime stable while still allowing an explicit override.
        cleaned["num_threads"] = 1
    return cleaned


def _sample_weighting_payload(
    sample_weighting: SampleWeightingSpec,
) -> dict[str, object]:
    """Return the JSON-compatible sample-weighting declaration."""

    return sample_weighting.model_dump(mode="json", exclude_none=True)


def _weight_summary(weights: pd.Series) -> dict[str, object]:
    """Return stable aggregate diagnostics for one weight vector."""

    if weights.empty:
        return {
            "row_count": 0,
            "min": None,
            "max": None,
            "mean": None,
            "non_default_count": 0,
        }
    return {
        "row_count": int(len(weights)),
        "min": float(weights.min()),
        "max": float(weights.max()),
        "mean": float(weights.mean()),
        "non_default_count": int((weights != 1.0).sum()),
    }


def _column_value_weights(
    fit_frame: pd.DataFrame,
    sample_weighting: SampleWeightingSpec,
) -> tuple[pd.Series, dict[str, object]]:
    """Return row weights derived from a configured column-value map."""

    column_value = sample_weighting.column_value
    if column_value is None:
        raise ModelExecutionError(
            f"sample weighting mode '{sample_weighting.mode}' requires column_value"
        )
    if column_value.column not in fit_frame.columns:
        raise ModelExecutionError(
            f"sample weighting column '{column_value.column}' is missing from the fit frame"
        )

    raw_values = fit_frame[column_value.column]
    weights: list[float] = []
    matched_counts: dict[str, int] = {}
    default_count = 0
    missing_count = 0
    for raw_value in raw_values.tolist():
        if pd.isna(raw_value):
            missing_count += 1
            weights.append(
                column_value.missing_weight
                if column_value.missing_weight is not None
                else column_value.default_weight
            )
            continue
        value_key = str(raw_value)
        if value_key in column_value.weights:
            matched_counts[value_key] = matched_counts.get(value_key, 0) + 1
            weights.append(column_value.weights[value_key])
        else:
            default_count += 1
            weights.append(column_value.default_weight)

    return (
        pd.Series(weights, index=fit_frame.index, dtype="float64"),
        {
            "status": "applied",
            "column": column_value.column,
            "configured_weights": dict(sorted(column_value.weights.items())),
            "default_weight": float(column_value.default_weight),
            "missing_weight": (
                float(column_value.missing_weight)
                if column_value.missing_weight is not None
                else None
            ),
            "matched_counts": dict(sorted(matched_counts.items())),
            "default_count": int(default_count),
            "missing_count": int(missing_count),
        },
    )


def _balanced_binary_weights(
    *,
    task: TaskSpec | None,
    target: pd.Series | None,
) -> tuple[pd.Series, dict[str, object]]:
    """Return scale-pos-weight-style binary class weights."""

    if task is None or target is None:
        raise ModelExecutionError(
            "balanced_binary sample weighting requires a supervised binary task"
        )
    if task.target_kind != "binary":
        raise ModelExecutionError(
            f"balanced_binary sample weighting requires binary targets; "
            f"task '{task.task_id}' has target_kind '{task.target_kind}'"
        )

    numeric_target = pd.to_numeric(target, errors="coerce")
    if numeric_target.isna().any():
        raise ModelExecutionError(
            f"task '{task.task_id}' has non-numeric labels after fit filtering"
        )
    unique_values = {float(value) for value in numeric_target.unique().tolist()}
    if not unique_values.issubset({0.0, 1.0}):
        raise ModelExecutionError(
            f"task '{task.task_id}' must resolve to 0/1 labels for balanced_binary weighting"
        )

    positive_mask = numeric_target.astype(float) == 1.0
    positive_count = int(positive_mask.sum())
    negative_count = int((~positive_mask).sum())
    if positive_count <= 0 or negative_count <= 0:
        raise ModelExecutionError(
            f"balanced_binary sample weighting requires both classes for task '{task.task_id}'"
        )

    positive_weight = float(negative_count / positive_count)
    weights = pd.Series(1.0, index=target.index, dtype="float64")
    weights.loc[positive_mask] = positive_weight
    return (
        weights,
        {
            "status": "applied",
            "strategy": "scale_pos_weight",
            "positive_count": positive_count,
            "negative_count": negative_count,
            "negative_weight": 1.0,
            "positive_weight": positive_weight,
        },
    )


def _sample_weights_for_fit(
    *,
    sample_weighting: SampleWeightingSpec,
    fit_frame: pd.DataFrame,
    task: TaskSpec | None,
    target: pd.Series | None,
) -> SampleWeightResult:
    """Compute optional sample weights for one estimator fit."""

    if sample_weighting.mode == "none":
        return SampleWeightResult(
            values=None,
            provenance={
                "mode": "none",
                "applied": False,
                "declaration": _sample_weighting_payload(sample_weighting),
            },
        )

    weights = pd.Series(1.0, index=fit_frame.index, dtype="float64")
    provenance: dict[str, object] = {
        "mode": sample_weighting.mode,
        "applied": True,
        "declaration": _sample_weighting_payload(sample_weighting),
    }
    if sample_weighting.mode in {
        "balanced_binary",
        "balanced_binary_x_column_value",
    }:
        balance_weights, balance_provenance = _balanced_binary_weights(
            task=task,
            target=target,
        )
        weights = weights * balance_weights
        provenance["class_balance"] = balance_provenance
    else:
        provenance["class_balance"] = {"status": "not_requested"}

    if sample_weighting.mode in {
        "column_value",
        "balanced_binary_x_column_value",
    }:
        column_weights, column_provenance = _column_value_weights(
            fit_frame,
            sample_weighting,
        )
        weights = weights * column_weights
        provenance["column_value"] = column_provenance
    else:
        provenance["column_value"] = {"status": "not_requested"}

    provenance["summary"] = _weight_summary(weights)
    return SampleWeightResult(
        values=weights.to_numpy(dtype=float),
        provenance=provenance,
    )


def _fit_with_optional_sample_weight(
    estimator: Any,
    features: pd.DataFrame,
    target: pd.Series | np.ndarray,
    sample_weight: np.ndarray | None,
) -> object:
    """Fit a supervised estimator, passing sample weights when declared."""

    if sample_weight is None:
        estimator.fit(features, target)
    else:
        estimator.fit(features, target, sample_weight=sample_weight)
    return estimator


def _fit_supervised_estimator(
    model_spec: ModelSpec,
    task: TaskSpec,
    train_features: pd.DataFrame,
    fit_frame: pd.DataFrame,
    train_target: pd.Series,
    *,
    sample_weighting: SampleWeightingSpec,
) -> tuple[object, dict[str, object]]:
    """Fit one supervised estimator for a single head contract."""

    non_null_mask = train_target.notna()
    filtered_features = train_features.loc[non_null_mask]
    filtered_fit_frame = fit_frame.loc[non_null_mask]
    filtered_target = train_target.loc[non_null_mask]
    if filtered_features.empty:
        raise ModelExecutionError(
            f"task '{task.task_id}' resolved to zero labeled rows"
        )

    unique_target_count = int(filtered_target.nunique(dropna=True))
    if task.target_kind in {"binary", "multiclass"} and unique_target_count <= 1:
        estimator = DummyClassifier(strategy="most_frequent")
        estimator.fit(filtered_features, filtered_target.astype(int))
        return estimator, {
            "mode": sample_weighting.mode,
            "applied": False,
            "reason": "single_class_dummy_fallback",
            "declaration": _sample_weighting_payload(sample_weighting),
        }
    if task.target_kind == "regression" and len(filtered_target) <= 1:
        estimator = DummyRegressor(strategy="mean")
        estimator.fit(filtered_features, filtered_target.astype(float))
        return estimator, {
            "mode": sample_weighting.mode,
            "applied": False,
            "reason": "single_row_regression_dummy_fallback",
            "declaration": _sample_weighting_payload(sample_weighting),
        }

    params = _clean_model_params(model_spec)
    sample_weight_result = _sample_weights_for_fit(
        sample_weighting=sample_weighting,
        fit_frame=filtered_fit_frame,
        task=task,
        target=filtered_target,
    )
    if model_spec.family == "lightgbm":
        if lgb is not None:
            if task.target_kind == "regression":
                estimator = lgb.LGBMRegressor(**params)
                return (
                    _fit_with_optional_sample_weight(
                        estimator,
                        filtered_features,
                        filtered_target.astype(float),
                        sample_weight_result.values,
                    ),
                    sample_weight_result.provenance,
                )
            estimator = lgb.LGBMClassifier(**params)
            return (
                _fit_with_optional_sample_weight(
                    estimator,
                    filtered_features,
                    filtered_target.astype(int),
                    sample_weight_result.values,
                ),
                sample_weight_result.provenance,
            )
        if task.target_kind == "regression":
            estimator = HistGradientBoostingRegressor(random_state=42, max_depth=3)
            return (
                _fit_with_optional_sample_weight(
                    estimator,
                    filtered_features,
                    filtered_target.astype(float),
                    sample_weight_result.values,
                ),
                sample_weight_result.provenance,
            )
        estimator = HistGradientBoostingClassifier(random_state=42, max_depth=3)
        return (
            _fit_with_optional_sample_weight(
                estimator,
                filtered_features,
                filtered_target.astype(int),
                sample_weight_result.values,
            ),
            sample_weight_result.provenance,
        )
    if model_spec.family == "xgboost":
        _xgboost_available()
        if task.target_kind == "regression":
            estimator = xgb.XGBRegressor(**params)
            return (
                _fit_with_optional_sample_weight(
                    estimator,
                    filtered_features,
                    filtered_target.astype(float),
                    sample_weight_result.values,
                ),
                sample_weight_result.provenance,
            )
        estimator = xgb.XGBClassifier(**params)
        return (
            _fit_with_optional_sample_weight(
                estimator,
                filtered_features,
                filtered_target.astype(int),
                sample_weight_result.values,
            ),
            sample_weight_result.provenance,
        )
    if model_spec.family == "logistic_regression":
        estimator = LogisticRegression(max_iter=1000, random_state=42)
        return (
            _fit_with_optional_sample_weight(
                estimator,
                filtered_features,
                filtered_target.astype(int),
                sample_weight_result.values,
            ),
            sample_weight_result.provenance,
        )
    if model_spec.family == "random_forest":
        if task.target_kind == "regression":
            estimator = RandomForestRegressor(**params)
            return (
                _fit_with_optional_sample_weight(
                    estimator,
                    filtered_features,
                    filtered_target.astype(float),
                    sample_weight_result.values,
                ),
                sample_weight_result.provenance,
            )
        estimator = RandomForestClassifier(**params)
        return (
            _fit_with_optional_sample_weight(
                estimator,
                filtered_features,
                filtered_target.astype(int),
                sample_weight_result.values,
            ),
            sample_weight_result.provenance,
        )
    if model_spec.family == "dummy":
        if task.target_kind == "regression":
            estimator = DummyRegressor(strategy="mean")
            return (
                _fit_with_optional_sample_weight(
                    estimator,
                    filtered_features,
                    filtered_target.astype(float),
                    sample_weight_result.values,
                ),
                sample_weight_result.provenance,
            )
        estimator = DummyClassifier(strategy="prior")
        return (
            _fit_with_optional_sample_weight(
                estimator,
                filtered_features,
                filtered_target.astype(int),
                sample_weight_result.values,
            ),
            sample_weight_result.provenance,
        )
    raise ModelExecutionError(
        f"model family '{model_spec.family}' is not supported for supervised execution"
    )


def _fit_unsupervised_estimator(
    model_spec: ModelSpec,
    train_features: pd.DataFrame,
    *,
    fit_frame: pd.DataFrame,
    sample_weighting: SampleWeightingSpec,
) -> tuple[object, dict[str, object]]:
    """Fit one unsupervised estimator for an anomaly-screen task."""

    if train_features.empty:
        raise ModelExecutionError("unsupervised stage resolved to zero training rows")
    params = _clean_model_params(model_spec)
    sample_weight_result = _sample_weights_for_fit(
        sample_weighting=sample_weighting,
        fit_frame=fit_frame,
        task=None,
        target=None,
    )
    if model_spec.family == "isolation_forest":
        estimator = IsolationForest(**params)
        if sample_weight_result.values is None:
            estimator.fit(train_features)
        else:
            estimator.fit(train_features, sample_weight=sample_weight_result.values)
        return estimator, sample_weight_result.provenance
    if model_spec.family == "one_class_svm":
        estimator = OneClassSVM(**params)
        if sample_weight_result.values is None:
            estimator.fit(train_features)
        else:
            estimator.fit(train_features, sample_weight=sample_weight_result.values)
        return estimator, sample_weight_result.provenance
    if model_spec.family == "dummy":
        estimator = DummyRegressor(strategy="mean")
        target = np.zeros(len(train_features), dtype=float)
        if sample_weight_result.values is None:
            estimator.fit(train_features, target)
        else:
            estimator.fit(
                train_features,
                target,
                sample_weight=sample_weight_result.values,
            )
        return estimator, sample_weight_result.provenance
    raise ModelExecutionError(
        f"model family '{model_spec.family}' is not supported for anomaly-screen execution"
    )


def fit_model_bundle(
    *,
    model_spec: ModelSpec,
    tasks_by_head: dict[str, TaskSpec],
    stage_frame: pd.DataFrame,
    feature_columns: list[str],
    sample_weighting: SampleWeightingSpec | None = None,
) -> dict[str, Any]:
    """Fit one stage-local model bundle keyed by head identifier."""

    fit_mask = training_mask(stage_frame)
    fit_frame = stage_frame.loc[fit_mask].copy()
    return fit_model_bundle_from_frame(
        model_spec=model_spec,
        tasks_by_head=tasks_by_head,
        fit_frame=fit_frame,
        feature_columns=feature_columns,
        sample_weighting=sample_weighting,
    )


def fit_model_bundle_from_frame(
    *,
    model_spec: ModelSpec,
    tasks_by_head: dict[str, TaskSpec],
    fit_frame: pd.DataFrame,
    feature_columns: list[str],
    sample_weighting: SampleWeightingSpec | None = None,
) -> dict[str, Any]:
    """Fit one stage-local model bundle from an explicit fit frame."""

    resolved_sample_weighting = sample_weighting or SampleWeightingSpec()
    stage_features = fit_frame.loc[:, feature_columns]
    models_by_head: dict[str, Any] = {}
    sample_weighting_by_head: dict[str, dict[str, object]] = {}
    bundle: dict[str, Any] = {
        "models_by_head": models_by_head,
        "feature_columns": feature_columns,
        "sample_weighting_by_head": sample_weighting_by_head,
    }

    for head_id, task in tasks_by_head.items():
        if task.supervision_mode == "unsupervised":
            estimator, sample_weighting_provenance = _fit_unsupervised_estimator(
                model_spec,
                stage_features,
                fit_frame=fit_frame,
                sample_weighting=resolved_sample_weighting,
            )
        else:
            train_target = target_series(task, fit_frame)
            if train_target is None:
                raise ModelExecutionError(
                    f"task '{task.task_id}' did not resolve a fit target"
                )
            estimator, sample_weighting_provenance = _fit_supervised_estimator(
                model_spec,
                task,
                stage_features,
                fit_frame,
                train_target,
                sample_weighting=resolved_sample_weighting,
            )
        models_by_head[head_id] = estimator
        sample_weighting_by_head[head_id] = sample_weighting_provenance
    return bundle


def _positive_class_probability(estimator: Any, features: pd.DataFrame) -> np.ndarray:
    """Return a positive-class probability-like score from a classifier."""

    if hasattr(estimator, "predict_proba"):
        probabilities = estimator.predict_proba(features)
        if probabilities.ndim != 2:
            raise ModelExecutionError("predict_proba returned an unexpected shape")
        if probabilities.shape[1] == 1:
            classes = getattr(estimator, "classes_", [0])
            return (
                np.ones(len(features), dtype=float)
                if int(classes[0]) == 1
                else np.zeros(len(features), dtype=float)
            )
        classes = list(getattr(estimator, "classes_", [0, 1]))
        positive_index = (
            classes.index(1) if 1 in classes else probabilities.shape[1] - 1
        )
        return probabilities[:, positive_index].astype(float)
    if hasattr(estimator, "decision_function"):
        decision_values = estimator.decision_function(features)
        return 1.0 / (1.0 + np.exp(-np.asarray(decision_values, dtype=float)))
    predicted = estimator.predict(features)
    return np.asarray(predicted, dtype=float)


def _multiclass_probabilities(
    estimator: Any,
    features: pd.DataFrame,
) -> tuple[np.ndarray, list[object]]:
    """Return class probabilities for a multiclass estimator."""

    if not hasattr(estimator, "predict_proba"):
        raise ModelExecutionError(
            "multiclass prediction requires predict_proba support"
        )
    probabilities = estimator.predict_proba(features)
    if probabilities.ndim != 2:
        raise ModelExecutionError("predict_proba returned an unexpected shape")
    classes = list(getattr(estimator, "classes_", range(probabilities.shape[1])))
    return probabilities.astype(float), classes


def _normalized_anomaly_scores(estimator: Any, features: pd.DataFrame) -> np.ndarray:
    """Return a 0-1 anomaly score where larger values mean more anomalous."""

    if hasattr(estimator, "score_samples"):
        raw_scores = -np.asarray(estimator.score_samples(features), dtype=float)
    else:
        predicted = estimator.predict(features)
        raw_scores = np.asarray(predicted, dtype=float)
    minimum = float(raw_scores.min()) if len(raw_scores) else 0.0
    maximum = float(raw_scores.max()) if len(raw_scores) else 0.0
    if maximum <= minimum:
        return np.zeros(len(raw_scores), dtype=float)
    return (raw_scores - minimum) / (maximum - minimum)


def predict_heads(
    *,
    bundle: dict[str, Any],
    tasks_by_head: dict[str, TaskSpec],
    stage_frame: pd.DataFrame,
    feature_columns: list[str],
) -> dict[str, HeadPredictionOutput]:
    """Generate prediction payload columns for each stage head."""

    features = stage_frame.loc[:, feature_columns]
    models_by_head = bundle.get("models_by_head")
    if not isinstance(models_by_head, dict):
        raise ModelExecutionError("model bundle is missing models_by_head")

    outputs: dict[str, HeadPredictionOutput] = {}
    for head_id, task in tasks_by_head.items():
        estimator = models_by_head.get(head_id)
        if estimator is None:
            raise ModelExecutionError(
                f"model bundle is missing estimator for head '{head_id}'"
            )

        if task.default_output_kind == "binary_score":
            primary_values = _positive_class_probability(estimator, features)
            predicted_labels: list[int | float | str | None] = [
                int(value >= 0.5) for value in primary_values
            ]
            aux_payload_json: list[str | None] = [None] * len(primary_values)
            prediction_sets: list[str | None] = [None] * len(primary_values)
        elif task.default_output_kind == "multiclass_distribution":
            probabilities, classes = _multiclass_probabilities(estimator, features)
            predicted_index = probabilities.argmax(axis=1)
            primary_values = probabilities.max(axis=1)
            predicted_labels = [int(classes[index]) for index in predicted_index]
            aux_payload_json = [
                json.dumps(
                    {
                        "classes": [str(label) for label in classes],
                        "probabilities": probability_row.tolist(),
                    },
                    sort_keys=True,
                )
                for probability_row in probabilities
            ]
            prediction_sets = [None] * len(primary_values)
        elif task.default_output_kind in {"regression_value", "rank_score"}:
            primary_values = np.asarray(estimator.predict(features), dtype=float)
            predicted_labels = [None for _ in range(len(primary_values))]
            aux_payload_json = [None for _ in range(len(primary_values))]
            prediction_sets = [None for _ in range(len(primary_values))]
        elif task.default_output_kind == "anomaly_score":
            primary_values = _normalized_anomaly_scores(estimator, features)
            predicted_labels = [int(value >= 0.5) for value in primary_values]
            aux_payload_json = [None for _ in range(len(primary_values))]
            prediction_sets = [None for _ in range(len(primary_values))]
        else:
            raise ModelExecutionError(
                f"output kind '{task.default_output_kind}' is not executable in Phase 4"
            )

        outputs[head_id] = HeadPredictionOutput(
            primary_values=np.asarray(primary_values, dtype=float),
            predicted_labels=predicted_labels,
            aux_payload_json=aux_payload_json,
            prediction_sets=prediction_sets,
        )

    return outputs
