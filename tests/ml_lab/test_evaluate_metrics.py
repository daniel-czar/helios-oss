"""Focused tests for ML lab evaluation metric helpers."""

from __future__ import annotations

import pandas as pd
import pytest

from dev.ml_lab.lib.evaluate import (
    _confusion_metrics,
    _conformal_metrics,
    default_stage_local_report,
)
from dev.ml_lab.lib.specs.tasks import TaskSpec


def test_confusion_metrics_count_labeled_binary_rows_at_default_threshold() -> None:
    """Binary confusion should use labeled rows and the default score threshold."""

    frame = pd.DataFrame(
        {
            "__target": [1, 0, 1, 0, None, 1],
            "primary_value": [0.9, 0.7, 0.4, 0.2, 0.99, None],
        }
    )

    assert _confusion_metrics(frame) == {"tp": 1, "fp": 1, "fn": 1, "tn": 1}


def test_confusion_metrics_return_none_without_valid_labeled_scores() -> None:
    """Confusion should stay absent when no labeled row has a valid score."""

    frame = pd.DataFrame(
        {
            "__target": [None, 1],
            "primary_value": [0.9, None],
        }
    )

    assert _confusion_metrics(frame) is None
    assert _confusion_metrics(pd.DataFrame({"primary_value": [0.5]})) is None


def test_conformal_metrics_include_singleton_and_empty_rates() -> None:
    """Conformal reports should expose prediction-set concentration rates."""

    frame = pd.DataFrame(
        {
            "__target": [1, 1, 0],
            "prediction_set": ["[1]", "[]", "[0, 1]"],
        }
    )

    metrics = _conformal_metrics(frame)

    assert metrics["mean_prediction_set_size"] == pytest.approx(1.0)
    assert metrics["empirical_coverage"] == pytest.approx(2 / 3)
    assert metrics["singleton_rate"] == pytest.approx(1 / 3)
    assert metrics["empty_rate"] == pytest.approx(1 / 3)


def test_conformal_metrics_return_empty_without_prediction_sets() -> None:
    """Conformal reports should preserve empty output for missing prediction sets."""

    frame = pd.DataFrame({"prediction_set": [None, None]})

    assert _conformal_metrics(frame) == {}


def test_stage_local_report_emits_binary_confusion_per_split() -> None:
    """Stage reports should expose confusion where labels and scores are joined."""

    task = TaskSpec(
        task_id="buy_binary_v1",
        title="Buy Binary",
        framing="discriminator",
        supervision_mode="supervised",
        label_role="target",
        target_kind="binary",
        label_view_id="labels_v1",
        label_fields=["outcome"],
        target_field="outcome",
        target_definition="outcome >= 1",
        default_output_kind="binary_score",
        primary_metric="roc_auc",
        evaluation_metrics=["roc_auc"],
    )
    prediction_frame = pd.DataFrame(
        {
            "pool_address": ["pool_a", "pool_b", "pool_c", "pool_d"],
            "head_id": ["buy_binary", "buy_binary", "buy_binary", "buy_binary"],
            "split": ["test", "test", "test", "test"],
            "prediction_role": ["test_heldout"] * 4,
            "primary_value": [0.9, 0.8, 0.3, 0.2],
            "predicted_label": [1, 1, 0, 0],
            "aux_payload_json": [None, None, None, None],
            "prediction_set": [None, None, None, None],
        }
    )
    label_frame = pd.DataFrame(
        {
            "pool_address": ["pool_a", "pool_b", "pool_c", "pool_d"],
            "outcome": [1, 0, 1, 0],
        }
    )

    report = default_stage_local_report(
        stage_id="buy_stage",
        prediction_frame=prediction_frame,
        tasks_by_head={"buy_binary": task},
        label_frames_by_id={"labels_v1": label_frame},
        pipeline_default_label_view_id=None,
    )

    split_report = report["heads"]["buy_binary"]["per_split"]["test"]
    assert split_report["confusion"] == {"tp": 1, "fp": 1, "fn": 1, "tn": 1}
    assert "metrics" in split_report
    assert "unavailable_metrics" in split_report
