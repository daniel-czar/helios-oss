"""Built-in sidecar recipe resolver and deterministic proving recipes."""

from __future__ import annotations

import hashlib
import importlib
from pathlib import Path
from types import ModuleType
from typing import Protocol, cast

import joblib
import numpy as np
import pandas as pd
from numpy.typing import NDArray
from sklearn.ensemble import ExtraTreesClassifier, HistGradientBoostingClassifier
from sklearn.linear_model import SGDClassifier
from sklearn.preprocessing import StandardScaler

from dev.ml_lab.lib.paths import ML_LAB_ROOT, REPO_ROOT, repo_relative_path
from dev.ml_lab.lib.sidecars.protocol import (
    FittedSidecarState,
    ResolvedSidecarRecipe,
    SidecarFitContext,
    SidecarFitFunction,
    SidecarScoreContext,
    SidecarTransformFunction,
)
from dev.ml_lab.lib.specs.sidecar_recipes import SidecarRecipeSpec

_ALLOWED_RECIPE_MODULE_PREFIX = "dev.ml_lab.lib.sidecars."
_T3_NOTOUCH_THRESHOLD = 0.0580296896086369
_T3_NOTOUCH_SEED = 20260511
_T3_NOTOUCH_MODEL_BUNDLE_FILE = "model_bundle.joblib"
_T3_NOTOUCH_SCORE_COLUMN = "fresh_pumpswap_t3_notouch_family_sequence_score"
_T3_NOTOUCH_FLAG_COLUMN = "fresh_pumpswap_t3_notouch_family_sequence_no_touch"
_T3_NOTOUCH_REASON_COLUMN = "fresh_pumpswap_t3_notouch_family_sequence_terminal_reason"


class _PredictProbaEstimator(Protocol):
    """Minimal scoring protocol for classifiers exposing probabilities."""

    def predict_proba(self, x_frame: NDArray[np.float32]) -> NDArray[np.float64]:
        """Return class probabilities."""
        ...


class _DecisionFunctionEstimator(Protocol):
    """Minimal scoring protocol for classifiers exposing decision scores."""

    def decision_function(self, x_frame: NDArray[np.float32]) -> NDArray[np.float64]:
        """Return decision scores."""
        ...


class _FitEstimator(Protocol):
    """Minimal fit protocol shared by the packaged sklearn estimators."""

    def fit(
        self,
        x_frame: NDArray[np.float32],
        y_frame: NDArray[np.int64],
    ) -> object:
        """Fit the estimator and return itself."""
        ...


class SidecarRecipeResolutionError(ValueError):
    """Raised when a sidecar recipe implementation cannot be resolved safely."""


def resolve_recipe_functions(recipe_spec: SidecarRecipeSpec) -> ResolvedSidecarRecipe:
    """Resolve fit/transform callables from a sidecar recipe spec."""

    module_name = recipe_spec.implementation.module
    if not module_name.startswith(_ALLOWED_RECIPE_MODULE_PREFIX):
        raise SidecarRecipeResolutionError(
            "sidecar recipe modules must live under dev.ml_lab.lib.sidecars"
        )
    module = _import_recipe_module(module_name)
    fit_function = _resolve_callable(module, recipe_spec.implementation.fit_function)
    transform_function = _resolve_callable(
        module,
        recipe_spec.implementation.transform_function,
    )
    return ResolvedSidecarRecipe(
        fit=cast(SidecarFitFunction, fit_function),
        transform=cast(SidecarTransformFunction, transform_function),
        module_path=module_name,
    )


def fit_mean_centered_score(
    fit_frame: pd.DataFrame,
    fit_labels_if_allowed: pd.DataFrame | None,
    recipe_spec: SidecarRecipeSpec,
    fit_context: SidecarFitContext,
) -> FittedSidecarState:
    """Fit a tiny deterministic state for P2 lifecycle tests."""

    numeric_means: dict[str, float] = {}
    for column in recipe_spec.input_columns:
        numeric_series = pd.to_numeric(fit_frame[column], errors="coerce")
        mean_value = numeric_series.mean()
        numeric_means[column] = 0.0 if pd.isna(mean_value) else float(mean_value)
    payload = {
        "recipe_id": str(recipe_spec.sidecar_recipe_id),
        "state_id": str(fit_context.sidecar_state_id),
        "state_generation": fit_context.state_generation,
        "fit_row_count": int(len(fit_frame)),
        "input_means": numeric_means,
        "fit_label_columns": (
            []
            if fit_labels_if_allowed is None
            else [str(column) for column in fit_labels_if_allowed.columns]
        ),
        "fit_label_row_count": (
            0 if fit_labels_if_allowed is None else int(len(fit_labels_if_allowed))
        ),
    }
    return FittedSidecarState(payload=payload)


def transform_mean_centered_score(
    fitted_state: FittedSidecarState,
    scoring_frame_without_targets: pd.DataFrame,
    recipe_spec: SidecarRecipeSpec,
    score_context: SidecarScoreContext,
) -> pd.DataFrame:
    """Emit declared numeric score columns from target-blind feature inputs."""

    _reject_forbidden_columns(scoring_frame_without_targets, recipe_spec)
    base_score = _mean_centered_score(
        fitted_state,
        scoring_frame_without_targets,
        recipe_spec,
    )
    output = scoring_frame_without_targets.loc[:, list(recipe_spec.join_keys)].copy()
    for offset, output_column in enumerate(recipe_spec.output_columns):
        output[output_column.name] = base_score + float(offset)
    return output


def transform_missing_declared_output(
    fitted_state: FittedSidecarState,
    scoring_frame_without_targets: pd.DataFrame,
    recipe_spec: SidecarRecipeSpec,
    score_context: SidecarScoreContext,
) -> pd.DataFrame:
    """Return a bad frame missing declared outputs for validation tests."""

    _reject_forbidden_columns(scoring_frame_without_targets, recipe_spec)
    return scoring_frame_without_targets.loc[:, list(recipe_spec.join_keys)].copy()


def transform_with_extra_output(
    fitted_state: FittedSidecarState,
    scoring_frame_without_targets: pd.DataFrame,
    recipe_spec: SidecarRecipeSpec,
    score_context: SidecarScoreContext,
) -> pd.DataFrame:
    """Return a bad frame with one undeclared output column."""

    output = transform_mean_centered_score(
        fitted_state,
        scoring_frame_without_targets,
        recipe_spec,
        score_context,
    )
    output["undeclared_extra_score"] = 1.0
    return output


def transform_with_row_drift(
    fitted_state: FittedSidecarState,
    scoring_frame_without_targets: pd.DataFrame,
    recipe_spec: SidecarRecipeSpec,
    score_context: SidecarScoreContext,
) -> pd.DataFrame:
    """Return a bad frame with one score row missing."""

    output = transform_mean_centered_score(
        fitted_state,
        scoring_frame_without_targets,
        recipe_spec,
        score_context,
    )
    return output.iloc[:-1].copy()


def fit_fresh_pumpswap_t3_notouch_family_sequence(
    fit_frame: pd.DataFrame,
    fit_labels_if_allowed: pd.DataFrame | None,
    recipe_spec: SidecarRecipeSpec,
    fit_context: SidecarFitContext,
) -> FittedSidecarState:
    """Fit the strict T+3 Fresh PumpSwap no-touch sequence-family scorer."""

    _reject_forbidden_columns(fit_frame, recipe_spec)
    if fit_labels_if_allowed is None:
        raise ValueError("T3 no-touch fit requires fit-only label columns")
    for label_column in ("positive_red", "reliable_negative_protected"):
        if label_column not in fit_labels_if_allowed.columns:
            raise ValueError(f"T3 no-touch fit label missing: {label_column}")

    labels = fit_labels_if_allowed.loc[
        :, [*recipe_spec.join_keys, "positive_red", "reliable_negative_protected"]
    ].copy()
    fit_data = fit_frame.merge(
        labels,
        on=list(recipe_spec.join_keys),
        how="inner",
        validate="one_to_one",
    )
    if len(fit_data) != len(fit_frame):
        raise ValueError("T3 no-touch fit labels do not cover the fit frame")

    feature_columns = tuple(str(column) for column in recipe_spec.input_columns)
    x_frame = _numeric_feature_frame(fit_data, feature_columns)
    positive_mask = _bool_array(fit_data["positive_red"])
    protected_mask = _bool_array(fit_data["reliable_negative_protected"])
    anchor_mask = positive_mask | protected_mask
    if bool((positive_mask & protected_mask).any()):
        raise ValueError("T3 no-touch positive/protected labels overlap")
    if int(anchor_mask.sum()) == 0 or len(np.unique(positive_mask[anchor_mask])) < 2:
        raise ValueError("T3 no-touch fit requires red and protected anchors")

    scaler = StandardScaler()
    x_all = scaler.fit_transform(x_frame).astype(np.float32)
    x_anchor = x_all[anchor_mask]
    y_anchor = positive_mask[anchor_mask].astype(np.int64)

    models: dict[str, object] = {}
    rank_references: dict[str, NDArray[np.float64]] = {}
    ranked_scores: list[NDArray[np.float64]] = []
    raw_fit_scores: dict[str, NDArray[np.float64]] = {}
    for model_name, estimator in _t3_notouch_sequence_models().items():
        estimator.fit(x_anchor, y_anchor)
        raw_score = _positive_scores_for_t3_notouch(estimator, x_all)
        models[model_name] = estimator
        raw_fit_scores[model_name] = raw_score
        rank_references[model_name] = np.sort(raw_score.astype(np.float64))
        ranked_scores.append(_training_rank_percentile(raw_score))

    family_score = np.mean(np.vstack(ranked_scores), axis=0)
    no_touch_count = int((family_score >= _T3_NOTOUCH_THRESHOLD).sum())
    model_bundle = {
        "schema_version": "v1",
        "score_protocol": "t3_notouch_01_sequence_family_final_fit_v1",
        "feature_columns": feature_columns,
        "threshold": _T3_NOTOUCH_THRESHOLD,
        "scaler": scaler,
        "models": models,
        "rank_references": rank_references,
    }
    bundle_path = (
        ML_LAB_ROOT
        / "artifacts"
        / "sidecar_states"
        / str(fit_context.sidecar_state_id)
        / "data"
        / _T3_NOTOUCH_MODEL_BUNDLE_FILE
    )
    bundle_path.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(model_bundle, bundle_path)
    bundle_fingerprint = _file_sha256(bundle_path)

    payload = {
        "recipe_id": str(recipe_spec.sidecar_recipe_id),
        "state_id": str(fit_context.sidecar_state_id),
        "state_generation": fit_context.state_generation,
        "score_protocol": "t3_notouch_01_sequence_family_final_fit_v1",
        "threshold": _T3_NOTOUCH_THRESHOLD,
        "threshold_policy": "score_gte_threshold_is_no_touch",
        "fit_row_count": int(len(fit_frame)),
        "anchor_row_count": int(anchor_mask.sum()),
        "positive_red_anchor_count": int(positive_mask.sum()),
        "reliable_negative_protected_anchor_count": int(protected_mask.sum()),
        "feature_count": int(len(feature_columns)),
        "model_names": sorted(models),
        "model_bundle_path": repo_relative_path(bundle_path, repo_root=REPO_ROOT),
        "model_bundle_sha256": bundle_fingerprint,
        "fit_score_min": float(np.min(family_score)),
        "fit_score_max": float(np.max(family_score)),
        "fit_no_touch_count_at_threshold": no_touch_count,
        "raw_model_score_minmax": {
            model_name: {
                "min": float(np.min(raw_score)),
                "max": float(np.max(raw_score)),
            }
            for model_name, raw_score in raw_fit_scores.items()
        },
    }
    return FittedSidecarState(payload=payload)


def transform_fresh_pumpswap_t3_notouch_family_sequence(
    fitted_state: FittedSidecarState,
    scoring_frame_without_targets: pd.DataFrame,
    recipe_spec: SidecarRecipeSpec,
    score_context: SidecarScoreContext,
) -> pd.DataFrame:
    """Score strict T+3 sequence features with the packaged no-touch state."""

    _reject_forbidden_columns(scoring_frame_without_targets, recipe_spec)
    bundle = _load_t3_notouch_bundle(fitted_state)
    raw_feature_columns = bundle.get("feature_columns")
    if not isinstance(raw_feature_columns, (list, tuple)):
        raise ValueError("T3 no-touch model bundle feature columns are invalid")
    feature_columns = tuple(str(column) for column in raw_feature_columns)
    expected_columns = tuple(str(column) for column in recipe_spec.input_columns)
    if feature_columns != expected_columns:
        raise ValueError("T3 no-touch model bundle feature contract mismatch")

    x_frame = _numeric_feature_frame(scoring_frame_without_targets, feature_columns)
    scaler = cast(StandardScaler, bundle["scaler"])
    x_all = scaler.transform(x_frame).astype(np.float32)
    ranked_scores: list[NDArray[np.float64]] = []
    models = cast(dict[str, object], bundle["models"])
    references = cast(dict[str, NDArray[np.float64]], bundle["rank_references"])
    for model_name in sorted(models):
        raw_score = _positive_scores_for_t3_notouch(models[model_name], x_all)
        ranked_scores.append(
            _empirical_rank_percentile(raw_score, references[model_name])
        )

    family_score = np.mean(np.vstack(ranked_scores), axis=0)
    threshold = float(fitted_state.payload.get("threshold", _T3_NOTOUCH_THRESHOLD))
    no_touch = family_score >= threshold
    output = scoring_frame_without_targets.loc[:, list(recipe_spec.join_keys)].copy()
    output[_T3_NOTOUCH_SCORE_COLUMN] = family_score.astype(float)
    declared_outputs = {column.name for column in recipe_spec.output_columns}
    if _T3_NOTOUCH_FLAG_COLUMN in declared_outputs:
        output[_T3_NOTOUCH_FLAG_COLUMN] = no_touch.astype(bool)
    if _T3_NOTOUCH_REASON_COLUMN in declared_outputs:
        output[_T3_NOTOUCH_REASON_COLUMN] = np.where(
            no_touch,
            "terminal_no_touch",
            "pass_to_buy_models",
        )
    return output


def _import_recipe_module(module_name: str) -> ModuleType:
    """Import one allowed recipe module with an operator-facing error."""

    try:
        return importlib.import_module(module_name)
    except ImportError as exc:
        raise SidecarRecipeResolutionError(
            f"sidecar recipe module not found: {module_name}"
        ) from exc


def _resolve_callable(module: ModuleType, function_name: str) -> object:
    """Resolve one recipe function and require it to be callable."""

    try:
        candidate = getattr(module, function_name)
    except AttributeError as exc:
        raise SidecarRecipeResolutionError(
            f"sidecar recipe function not found: {module.__name__}.{function_name}"
        ) from exc
    if not callable(candidate):
        raise SidecarRecipeResolutionError(
            f"sidecar recipe attribute is not callable: {module.__name__}.{function_name}"
        )
    return candidate


def _mean_centered_score(
    fitted_state: FittedSidecarState,
    scoring_frame: pd.DataFrame,
    recipe_spec: SidecarRecipeSpec,
) -> pd.Series:
    """Return one deterministic numeric score for every scoring row."""

    raw_means = fitted_state.payload.get("input_means", {})
    means = raw_means if isinstance(raw_means, dict) else {}
    score = pd.Series(0.0, index=scoring_frame.index, dtype="float64")
    for column in recipe_spec.input_columns:
        numeric_values = pd.to_numeric(scoring_frame[column], errors="coerce").fillna(
            0.0
        )
        mean_value = means.get(column, 0.0)
        numeric_mean = (
            float(mean_value) if isinstance(mean_value, (int, float)) else 0.0
        )
        score = score + numeric_values - numeric_mean
    return score


def _reject_forbidden_columns(
    scoring_frame: pd.DataFrame,
    recipe_spec: SidecarRecipeSpec,
) -> None:
    """Fail loudly if the runner passed target-bearing columns into transform."""

    leaked_columns = sorted(
        set(recipe_spec.forbidden_transform_columns) & set(scoring_frame.columns)
    )
    if leaked_columns:
        raise ValueError(f"forbidden transform columns leaked: {leaked_columns}")


def _t3_notouch_sequence_models() -> dict[str, _FitEstimator]:
    """Return the deterministic strict-T3 sequence-family model slate."""

    return {
        "seq_logistic_sgd": SGDClassifier(
            loss="log_loss",
            penalty="elasticnet",
            alpha=1e-4,
            l1_ratio=0.15,
            class_weight="balanced",
            max_iter=2500,
            tol=1e-4,
            random_state=_T3_NOTOUCH_SEED + 99,
        ),
        "seq_extra_trees": ExtraTreesClassifier(
            n_estimators=300,
            max_features="sqrt",
            min_samples_leaf=2,
            class_weight="balanced",
            n_jobs=-1,
            random_state=_T3_NOTOUCH_SEED + 99,
        ),
        "seq_hist_gradient_boosting": HistGradientBoostingClassifier(
            max_iter=160,
            learning_rate=0.05,
            max_leaf_nodes=31,
            l2_regularization=0.1,
            class_weight="balanced",
            random_state=_T3_NOTOUCH_SEED + 99,
        ),
    }


def _numeric_feature_frame(
    frame: pd.DataFrame,
    feature_columns: tuple[str, ...],
) -> pd.DataFrame:
    """Return finite numeric feature inputs in declared order."""

    missing_columns = [column for column in feature_columns if column not in frame]
    if missing_columns:
        raise ValueError(f"T3 no-touch frame missing features: {missing_columns}")
    numeric = frame.loc[:, list(feature_columns)].apply(pd.to_numeric, errors="coerce")
    return numeric.replace([np.inf, -np.inf], np.nan).fillna(0.0)


def _bool_array(series: pd.Series) -> NDArray[np.bool_]:
    """Return a strict boolean numpy array from one label series."""

    return series.astype("boolean").fillna(False).to_numpy(dtype=np.bool_)


def _positive_scores_for_t3_notouch(
    estimator: object,
    x_frame: NDArray[np.float32],
) -> NDArray[np.float64]:
    """Return positive-class scores for one fitted estimator."""

    if hasattr(estimator, "predict_proba"):
        probabilities = cast(_PredictProbaEstimator, estimator).predict_proba(x_frame)
        return np.asarray(probabilities[:, 1], dtype=np.float64)
    if hasattr(estimator, "decision_function"):
        raw_scores = np.asarray(
            cast(_DecisionFunctionEstimator, estimator).decision_function(x_frame),
            dtype=np.float64,
        )
        return 1.0 / (1.0 + np.exp(-np.clip(raw_scores, -40.0, 40.0)))
    raise TypeError("T3 no-touch estimator exposes no score method")


def _training_rank_percentile(values: NDArray[np.float64]) -> NDArray[np.float64]:
    """Match pandas average-tie percentile ranks for fitted training scores."""

    return pd.Series(values).rank(pct=True).to_numpy(dtype=np.float64)


def _empirical_rank_percentile(
    values: NDArray[np.float64],
    sorted_reference: NDArray[np.float64],
) -> NDArray[np.float64]:
    """Map raw model scores to the training empirical percentile scale."""

    if len(sorted_reference) == 0:
        raise ValueError("T3 no-touch rank reference is empty")
    left = np.searchsorted(sorted_reference, values, side="left")
    right = np.searchsorted(sorted_reference, values, side="right")
    exact_match = right > left
    percentile: NDArray[np.float64] = right.astype(np.float64) / float(
        len(sorted_reference)
    )
    average_tie_rank: NDArray[np.float64] = (
        (left + 1 + right).astype(np.float64) / 2.0
    ) / float(len(sorted_reference))
    percentile[exact_match] = average_tie_rank[exact_match]
    return np.clip(percentile, 0.0, 1.0)


def _load_t3_notouch_bundle(fitted_state: FittedSidecarState) -> dict[str, object]:
    """Load and verify the external model bundle referenced by state JSON."""

    path_value = fitted_state.payload.get("model_bundle_path")
    fingerprint_value = fitted_state.payload.get("model_bundle_sha256")
    if not isinstance(path_value, str) or not isinstance(fingerprint_value, str):
        raise ValueError("T3 no-touch state payload is missing model bundle metadata")
    bundle_path = Path(path_value)
    if not bundle_path.is_absolute():
        bundle_path = REPO_ROOT / bundle_path
    if not bundle_path.exists():
        raise ValueError(f"T3 no-touch model bundle is missing: {bundle_path}")
    actual_fingerprint = _file_sha256(bundle_path)
    if actual_fingerprint != fingerprint_value:
        raise ValueError("T3 no-touch model bundle fingerprint mismatch")
    loaded = joblib.load(bundle_path)
    if not isinstance(loaded, dict):
        raise ValueError("T3 no-touch model bundle must be a dictionary")
    return cast(dict[str, object], loaded)


def _file_sha256(path: Path) -> str:
    """Return the SHA-256 hex digest for one file."""

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
