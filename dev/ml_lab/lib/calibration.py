"""Narrow Phase 5 calibration support for prediction artifacts."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Mapping

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression

from dev.ml_lab.lib.specs.models import CalibrationWrapperSpec
from dev.ml_lab.lib.specs.tasks import TaskSpec
from dev.ml_lab.lib.tasks import target_series


class CalibrationError(ValueError):
    """Raised when calibration cannot be executed honestly."""


@dataclass(frozen=True)
class CalibrationResult:
    """Hold one calibrated prediction frame plus provenance."""

    prediction_frame: pd.DataFrame
    provenance: dict[str, object]


class _BinaryCalibrator:
    """Minimal protocol for binary calibration helpers."""

    def transform(self, scores: np.ndarray) -> np.ndarray:
        """Return calibrated positive-class scores."""

        raise NotImplementedError


@dataclass(frozen=True)
class _ConstantCalibrator(_BinaryCalibrator):
    """Fallback calibrator for degenerate one-class calibration slices."""

    positive_rate: float

    def transform(self, scores: np.ndarray) -> np.ndarray:
        """Return a constant calibrated score."""

        return np.full(len(scores), self.positive_rate, dtype=float)


@dataclass(frozen=True)
class _PlattCalibrator(_BinaryCalibrator):
    """Wrapper around logistic-regression score calibration."""

    model: LogisticRegression

    def transform(self, scores: np.ndarray) -> np.ndarray:
        """Return calibrated positive-class scores."""

        return self.model.predict_proba(scores.reshape(-1, 1))[:, 1].astype(float)


def _merge_payload(
    existing_payload_json: str | None,
    *,
    calibration_payload: dict[str, object],
) -> str:
    """Merge calibration metadata into one aux payload JSON string."""

    payload: dict[str, object]
    if existing_payload_json:
        loaded = json.loads(existing_payload_json)
        payload = loaded if isinstance(loaded, dict) else {"raw_payload": loaded}
    else:
        payload = {}
    payload["calibration"] = calibration_payload
    return json.dumps(payload, sort_keys=True)


def _fit_platt_calibrator(scores: pd.Series, targets: pd.Series) -> _BinaryCalibrator:
    """Fit one binary Platt calibrator or a constant fallback."""

    positive_rate = float(targets.mean())
    if targets.nunique(dropna=True) <= 1:
        return _ConstantCalibrator(positive_rate=positive_rate)
    model = LogisticRegression(random_state=42)
    model.fit(scores.to_numpy(dtype=float).reshape(-1, 1), targets.to_numpy(dtype=int))
    return _PlattCalibrator(model=model)


def _join_calibration_targets(
    prediction_frame: pd.DataFrame,
    *,
    task: TaskSpec,
    stage_frame: pd.DataFrame,
) -> pd.DataFrame:
    """Join calibration targets to one prediction head frame."""

    target = target_series(task, stage_frame)
    if target is None:
        raise CalibrationError(
            f"task '{task.task_id}' does not expose labels for calibration"
        )
    target_frame = stage_frame.loc[:, ["pool_address", "split"]].copy()
    target_frame["__target"] = target
    return prediction_frame.merge(
        target_frame,
        on=["pool_address", "split"],
        how="left",
    )


def apply_calibration(
    prediction_frame: pd.DataFrame,
    *,
    calibration_spec: CalibrationWrapperSpec,
    tasks_by_head: Mapping[str, TaskSpec],
    stage_frame: pd.DataFrame,
    training_mode: str,
) -> CalibrationResult:
    """Apply a narrow calibrated-score wrapper to supported heads."""

    if calibration_spec.method != "platt":
        raise CalibrationError(
            f"calibration method '{calibration_spec.method}' is not supported in Run 5"
        )
    if training_mode != "oof_kfold":
        raise CalibrationError(
            "calibration requires oof_kfold training so the calibration population is leakage-safe"
        )

    calibrated_frame = prediction_frame.copy()
    head_provenance: dict[str, object] = {}
    for head_id, task in tasks_by_head.items():
        if (
            task.default_output_kind != "binary_score"
            or task.supervision_mode == "unsupervised"
        ):
            raise CalibrationError(
                "Run 5 calibration only supports supervised binary_score heads"
            )
        head_mask = calibrated_frame["head_id"] == head_id
        head_frame = calibrated_frame.loc[head_mask].copy()
        labeled = _join_calibration_targets(
            head_frame,
            task=task,
            stage_frame=stage_frame,
        )
        calibration_rows = labeled.loc[
            (labeled["prediction_role"] == "train_oof") & labeled["__target"].notna()
        ].copy()
        if calibration_rows.empty:
            raise CalibrationError(
                f"head '{head_id}' resolved to zero train_oof rows for calibration"
            )
        numeric_target = pd.to_numeric(
            calibration_rows["__target"], errors="coerce"
        ).dropna()
        aligned_rows = calibration_rows.loc[numeric_target.index]
        calibrator = _fit_platt_calibrator(
            pd.to_numeric(aligned_rows["primary_value"], errors="coerce").fillna(0.0),
            numeric_target.astype(int),
        )

        raw_scores = pd.to_numeric(head_frame["primary_value"], errors="coerce").fillna(
            0.0
        )
        calibrated_scores = calibrator.transform(raw_scores.to_numpy(dtype=float))
        calibrated_frame.loc[head_mask, "raw_primary_value"] = raw_scores.to_numpy(
            dtype=float
        )
        calibrated_frame.loc[head_mask, "primary_value"] = calibrated_scores
        calibrated_frame.loc[head_mask, "predicted_label"] = [
            int(value >= 0.5) for value in calibrated_scores
        ]
        calibrated_frame.loc[head_mask, "aux_payload_json"] = [
            _merge_payload(
                existing_payload_json=existing_payload,
                calibration_payload={
                    "applied": True,
                    "method": calibration_spec.method,
                    "raw_primary_value": float(raw_value),
                },
            )
            for existing_payload, raw_value in zip(
                head_frame["aux_payload_json"].tolist(),
                raw_scores.tolist(),
                strict=True,
            )
        ]
        head_provenance[head_id] = {
            "method": calibration_spec.method,
            "population": "train_oof",
            "row_count": int(len(aligned_rows)),
            "positive_rate": float(numeric_target.mean()),
        }

    return CalibrationResult(
        prediction_frame=calibrated_frame,
        provenance={
            "method": calibration_spec.method,
            "population": "train_oof",
            "head_provenance": head_provenance,
        },
    )
