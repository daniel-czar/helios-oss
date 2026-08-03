"""Focused tests for task-target derivation helpers."""

from __future__ import annotations

import pandas as pd

from dev.ml_lab.lib.specs.tasks import TaskSpec
from dev.ml_lab.lib.tasks import positive_class_rate, target_series


def _buy_binary_task() -> TaskSpec:
    """Return the canonical buy-binary task contract used in frontier experiments."""

    return TaskSpec(
        task_id="buy_binary",
        title="Buy Binary",
        framing="discriminator",
        supervision_mode="supervised",
        label_role="target",
        target_kind="binary",
        label_view_id="labels_v1",
        label_fields=["r_realizable"],
        target_field="r_realizable",
        target_definition="r_realizable >= 2.0",
        default_output_kind="binary_score",
        primary_metric="roc_auc",
        evaluation_metrics=["roc_auc"],
    )


def test_target_series_preserves_missing_binary_targets() -> None:
    """Binary target derivation should keep unlabeled rows missing, not negative."""

    target = target_series(
        _buy_binary_task(),
        pd.DataFrame({"r_realizable": [3.0, 1.0, None]}),
    )

    assert target is not None
    assert str(target.dtype) == "Int64"
    assert target.iloc[0] == 1
    assert target.iloc[1] == 0
    assert pd.isna(target.iloc[2])
    assert positive_class_rate(target) == 0.5
