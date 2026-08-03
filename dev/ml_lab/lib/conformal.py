"""Narrow Phase 5 conformal helpers for prediction artifacts."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Mapping

import numpy as np
import pandas as pd

from dev.ml_lab.lib.specs.models import ConformalWrapperSpec
from dev.ml_lab.lib.specs.tasks import TaskSpec
from dev.ml_lab.lib.tasks import target_series

DEFAULT_CONFORMAL_ALPHA = 0.1


class ConformalError(ValueError):
    """Raised when conformal prediction cannot be executed honestly."""


@dataclass(frozen=True)
class ConformalResult:
    """Hold one conformalized prediction frame plus provenance."""

    prediction_frame: pd.DataFrame
    provenance: dict[str, object]


def _merge_payload(
    existing_payload_json: str | None,
    *,
    conformal_payload: dict[str, object],
) -> str:
    """Merge conformal metadata into one aux payload JSON string."""

    payload: dict[str, object]
    if existing_payload_json:
        loaded = json.loads(existing_payload_json)
        payload = loaded if isinstance(loaded, dict) else {"raw_payload": loaded}
    else:
        payload = {}
    payload["conformal"] = conformal_payload
    return json.dumps(payload, sort_keys=True)


def _join_targets(
    prediction_frame: pd.DataFrame,
    *,
    task: TaskSpec,
    stage_frame: pd.DataFrame,
) -> pd.DataFrame:
    """Join task targets onto one head frame."""

    target = target_series(task, stage_frame)
    if target is None:
        raise ConformalError(
            f"task '{task.task_id}' does not expose labels for conformal scoring"
        )
    target_frame = stage_frame.loc[:, ["pool_address", "split"]].copy()
    target_frame["__target"] = target
    return prediction_frame.merge(
        target_frame, on=["pool_address", "split"], how="left"
    )


def _score_quantile(scores: np.ndarray, *, alpha: float) -> float:
    """Return the split-conformal quantile threshold."""

    if len(scores) == 0:
        raise ConformalError("conformal calibration population resolved to zero rows")
    quantile = math.ceil((len(scores) + 1) * (1.0 - alpha)) / len(scores)
    quantile = min(max(quantile, 0.0), 1.0)
    return float(np.quantile(scores, quantile, method="higher"))


def apply_conformal(
    prediction_frame: pd.DataFrame,
    *,
    conformal_spec: ConformalWrapperSpec,
    tasks_by_head: Mapping[str, TaskSpec],
    stage_frame: pd.DataFrame,
    training_mode: str,
) -> ConformalResult:
    """Apply a narrow split-conformal wrapper to supported heads."""

    if conformal_spec.method != "split_conformal":
        raise ConformalError(
            f"conformal method '{conformal_spec.method}' is not supported in Run 5"
        )
    if training_mode != "oof_kfold":
        raise ConformalError(
            "split conformal requires oof_kfold training so the calibration population is leakage-safe"
        )

    conformed_frame = prediction_frame.copy()
    head_provenance: dict[str, object] = {}
    for head_id, task in tasks_by_head.items():
        if (
            task.default_output_kind != "binary_score"
            or task.supervision_mode == "unsupervised"
        ):
            raise ConformalError(
                "Run 5 conformal support only covers supervised binary_score heads"
            )
        head_mask = conformed_frame["head_id"] == head_id
        head_frame = conformed_frame.loc[head_mask].copy()
        labeled = _join_targets(head_frame, task=task, stage_frame=stage_frame)
        calibration_rows = labeled.loc[
            (labeled["prediction_role"] == "train_oof") & labeled["__target"].notna()
        ].copy()
        if calibration_rows.empty:
            raise ConformalError(
                f"head '{head_id}' resolved to zero train_oof rows for conformal calibration"
            )
        targets = pd.to_numeric(calibration_rows["__target"], errors="coerce").astype(
            int
        )
        scores = pd.to_numeric(
            calibration_rows["primary_value"], errors="coerce"
        ).fillna(0.0)
        nonconformity = np.where(targets.to_numpy(dtype=int) == 1, 1.0 - scores, scores)
        qhat = _score_quantile(nonconformity, alpha=DEFAULT_CONFORMAL_ALPHA)

        all_scores = pd.to_numeric(head_frame["primary_value"], errors="coerce").fillna(
            0.0
        )
        prediction_sets: list[str] = []
        set_sizes: list[int] = []
        for score in all_scores.to_list():
            label_set: list[int] = []
            if (1.0 - float(score)) <= qhat:
                label_set.append(1)
            if float(score) <= qhat:
                label_set.append(0)
            if not label_set:
                label_set = [int(float(score) >= 0.5)]
            label_set = sorted(set(label_set))
            prediction_sets.append(json.dumps(label_set))
            set_sizes.append(len(label_set))

        conformed_frame.loc[head_mask, "prediction_set"] = prediction_sets
        conformed_frame.loc[head_mask, "aux_payload_json"] = [
            _merge_payload(
                existing_payload_json=existing_payload,
                conformal_payload={
                    "applied": True,
                    "method": conformal_spec.method,
                    "alpha": DEFAULT_CONFORMAL_ALPHA,
                    "qhat": qhat,
                    "prediction_set_size": set_size,
                },
            )
            for existing_payload, set_size in zip(
                head_frame["aux_payload_json"].tolist(),
                set_sizes,
                strict=True,
            )
        ]
        head_provenance[head_id] = {
            "method": conformal_spec.method,
            "population": "train_oof",
            "row_count": int(len(calibration_rows)),
            "alpha": DEFAULT_CONFORMAL_ALPHA,
            "qhat": qhat,
            "mean_prediction_set_size": float(np.mean(set_sizes)) if set_sizes else 0.0,
        }

    return ConformalResult(
        prediction_frame=conformed_frame,
        provenance={
            "method": conformal_spec.method,
            "population": "train_oof",
            "alpha": DEFAULT_CONFORMAL_ALPHA,
            "head_provenance": head_provenance,
        },
    )
