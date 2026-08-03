"""Runtime companion helpers for promoted frontier artifacts."""

from __future__ import annotations

from typing import Any, Mapping

import numpy as np
import pandas as pd


class RuntimeCompanionError(ValueError):
    """Raised when a runtime companion payload is invalid."""


def _validated_probability_matrix(
    estimator: Any,
    features: pd.DataFrame,
    *,
    positive_class_index: int,
) -> np.ndarray:
    """Return one validated 2D probability matrix from the wrapped estimator."""

    probabilities = np.asarray(estimator.predict_proba(features), dtype=float)
    if probabilities.ndim != 2:
        raise RuntimeCompanionError(
            "predict_proba must return a 2D array for runtime companion serving"
        )
    if positive_class_index >= probabilities.shape[1]:
        raise RuntimeCompanionError(
            "positive_class_index exceeds predict_proba output width"
        )
    return probabilities


def _parse_runtime_labels(payload: Mapping[str, object]) -> tuple[int, int]:
    """Return validated negative/positive labels for runtime prediction sets."""

    try:
        positive_label = int(str(payload.get("positive_label", 1)))
        negative_label = int(str(payload.get("negative_label", 0)))
    except (TypeError, ValueError) as exc:
        raise RuntimeCompanionError(
            "runtime companion contains non-numeric label values"
        ) from exc

    if positive_label == negative_label:
        raise RuntimeCompanionError("positive_label and negative_label must differ")
    if {positive_label, negative_label} != {0, 1}:
        raise RuntimeCompanionError(
            "runtime companion labels must be the binary pair {0, 1}"
        )
    return positive_label, negative_label


class BinaryThresholdConformalClassifier:
    """Serve split-conformal semantics from a lineage-derived threshold payload."""

    def __init__(
        self,
        *,
        estimator: Any,
        positive_class_index: int,
        positive_label: int,
        negative_label: int,
        positive_class_threshold: float,
        negative_class_threshold: float,
    ) -> None:
        self.estimator = estimator
        self.positive_class_index = positive_class_index
        self.positive_label = positive_label
        self.negative_label = negative_label
        self.positive_class_threshold = positive_class_threshold
        self.negative_class_threshold = negative_class_threshold

    @classmethod
    def from_payload(
        cls,
        *,
        estimator: Any,
        payload: Mapping[str, object],
        positive_class_index: int,
    ) -> "BinaryThresholdConformalClassifier":
        """Create a runtime conformal classifier from one validated payload."""

        companion_kind = str(payload.get("companion_kind", "")).strip()
        if companion_kind != "binary_threshold_conformal_v1":
            raise RuntimeCompanionError(
                "unsupported runtime companion "
                f"kind '{companion_kind or '<missing>'}'"
            )

        try:
            positive_threshold = float(str(payload["positive_class_threshold"]))
            negative_threshold = float(str(payload["negative_class_threshold"]))
        except KeyError as exc:
            raise RuntimeCompanionError(
                f"missing required runtime companion field '{exc.args[0]}'"
            ) from exc
        except (TypeError, ValueError) as exc:
            raise RuntimeCompanionError(
                "runtime companion contains non-numeric threshold values"
            ) from exc

        for label_name, threshold in (
            ("positive_class_threshold", positive_threshold),
            ("negative_class_threshold", negative_threshold),
        ):
            if threshold < 0.0 or threshold > 1.0:
                raise RuntimeCompanionError(
                    f"{label_name} must be within [0.0, 1.0], got {threshold}"
                )

        positive_label, negative_label = _parse_runtime_labels(payload)

        return cls(
            estimator=estimator,
            positive_class_index=positive_class_index,
            positive_label=positive_label,
            negative_label=negative_label,
            positive_class_threshold=positive_threshold,
            negative_class_threshold=negative_threshold,
        )

    def predict_set(self, features: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
        """Return MAPIE-compatible `(y_pred, y_pred_set)` tuples."""

        probabilities = _validated_probability_matrix(
            self.estimator,
            features,
            positive_class_index=self.positive_class_index,
        )
        positive_scores = probabilities[:, self.positive_class_index]
        y_pred = (positive_scores >= 0.5).astype(int)
        y_pred_set = np.zeros((len(positive_scores), 2, 1), dtype=bool)

        for row_index, score in enumerate(positive_scores.tolist()):
            include_negative = score <= self.negative_class_threshold
            include_positive = score >= self.positive_class_threshold

            if include_negative:
                y_pred_set[row_index, self.negative_label, 0] = True
            if include_positive:
                y_pred_set[row_index, self.positive_label, 0] = True
            if not include_negative and not include_positive:
                # Preserve the historical split-conformal middle band as
                # ambiguous instead of collapsing it back to singleton MAP.
                y_pred_set[row_index, self.negative_label, 0] = True
                y_pred_set[row_index, self.positive_label, 0] = True

        return y_pred, y_pred_set


class BinaryThresholdGateClassifier:
    """Serve one honest raw-threshold gate from a lineage-derived payload."""

    def __init__(
        self,
        *,
        estimator: Any,
        positive_class_index: int,
        positive_label: int,
        negative_label: int,
        threshold: float,
    ) -> None:
        self.estimator = estimator
        self.positive_class_index = positive_class_index
        self.positive_label = positive_label
        self.negative_label = negative_label
        self.threshold = threshold

    @classmethod
    def from_payload(
        cls,
        *,
        estimator: Any,
        payload: Mapping[str, object],
        positive_class_index: int,
    ) -> "BinaryThresholdGateClassifier":
        """Create a runtime gate classifier from one validated payload."""

        companion_kind = str(payload.get("companion_kind", "")).strip()
        if companion_kind != "binary_threshold_gate_v1":
            raise RuntimeCompanionError(
                "unsupported runtime companion "
                f"kind '{companion_kind or '<missing>'}'"
            )

        try:
            threshold = float(str(payload["threshold"]))
        except KeyError as exc:
            raise RuntimeCompanionError(
                f"missing required runtime companion field '{exc.args[0]}'"
            ) from exc
        except (TypeError, ValueError) as exc:
            raise RuntimeCompanionError(
                "runtime companion contains a non-numeric threshold value"
            ) from exc

        if threshold < 0.0 or threshold > 1.0:
            raise RuntimeCompanionError(
                f"threshold must be within [0.0, 1.0], got {threshold}"
            )

        positive_label, negative_label = _parse_runtime_labels(payload)

        return cls(
            estimator=estimator,
            positive_class_index=positive_class_index,
            positive_label=positive_label,
            negative_label=negative_label,
            threshold=threshold,
        )

    def predict_set(self, features: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
        """Return singleton buy/reject sets from one raw score threshold."""

        probabilities = _validated_probability_matrix(
            self.estimator,
            features,
            positive_class_index=self.positive_class_index,
        )
        positive_scores = probabilities[:, self.positive_class_index]
        y_pred = (positive_scores >= self.threshold).astype(int)
        y_pred_set = np.zeros((len(positive_scores), 2, 1), dtype=bool)

        for row_index, score in enumerate(positive_scores.tolist()):
            chosen_label = (
                self.positive_label if score >= self.threshold else self.negative_label
            )
            y_pred_set[row_index, chosen_label, 0] = True

        return y_pred, y_pred_set


RuntimePredictionSetClassifier = (
    BinaryThresholdConformalClassifier | BinaryThresholdGateClassifier
)


def build_runtime_prediction_set_classifier(
    *,
    estimator: Any,
    payload: Mapping[str, object],
    positive_class_index: int,
) -> RuntimePredictionSetClassifier:
    """Build the runtime prediction-set classifier declared by one payload."""

    companion_kind = str(payload.get("companion_kind", "")).strip()
    if companion_kind == "binary_threshold_conformal_v1":
        return BinaryThresholdConformalClassifier.from_payload(
            estimator=estimator,
            payload=payload,
            positive_class_index=positive_class_index,
        )
    if companion_kind == "binary_threshold_gate_v1":
        return BinaryThresholdGateClassifier.from_payload(
            estimator=estimator,
            payload=payload,
            positive_class_index=positive_class_index,
        )
    raise RuntimeCompanionError(
        "unsupported runtime companion " f"kind '{companion_kind or '<missing>'}'"
    )
