"""Task-resolution and target-derivation helpers for the ML lab executor."""

from __future__ import annotations

import math
import re
from typing import Mapping

import pandas as pd

from dev.ml_lab.lib.manifests import FeatureFrameManifest
from dev.ml_lab.lib.specs.common import PredictionHeadSpec
from dev.ml_lab.lib.specs.loaders import LoadedSpecSet
from dev.ml_lab.lib.specs.tasks import TaskSpec
from dev.ml_lab.lib.specs.validation import task_requires_labels

_COMPARATOR_PATTERN = re.compile(
    r"(?P<field>[A-Za-z_][A-Za-z0-9_]*)\s*(?P<op>>=|<=|==|>|<)\s*(?P<value>-?\d+(?:\.\d+)?)"
)
_EQUALS_PATTERN = re.compile(
    r"(?P<field>[A-Za-z_][A-Za-z0-9_]*)\s+equals\s+(?P<value>-?\d+(?:\.\d+)?)"
)


class TaskExecutionError(ValueError):
    """Raised when a task contract cannot be executed with the current runtime."""


def resolve_stage_tasks(
    output_heads: list[PredictionHeadSpec],
    *,
    loaded_specs: LoadedSpecSet,
) -> dict[str, TaskSpec]:
    """Resolve the task contract for each emitted prediction head."""

    resolved: dict[str, TaskSpec] = {}
    for head in output_heads:
        task = loaded_specs.tasks.get(head.task_id)
        if task is None:
            raise TaskExecutionError(f"missing task spec '{head.task_id}'")
        resolved[head.head_id] = task
    return resolved


def required_label_view_ids(
    tasks_by_head: Mapping[str, TaskSpec],
    *,
    pipeline_default_label_view_id: str | None,
) -> set[str]:
    """Return the label-view identifiers required for a set of task contracts."""

    required_ids: set[str] = set()
    for task in tasks_by_head.values():
        label_view_id = resolved_label_view_id(
            task,
            pipeline_default_label_view_id=pipeline_default_label_view_id,
        )
        if label_view_id is not None:
            required_ids.add(label_view_id)
    return required_ids


def resolved_label_view_id(
    task: TaskSpec,
    *,
    pipeline_default_label_view_id: str | None,
) -> str | None:
    """Return the concrete label-view identifier a task should consume."""

    if task.label_view_id is not None:
        return task.label_view_id
    if task_requires_labels(task):
        if pipeline_default_label_view_id is None:
            raise TaskExecutionError(
                f"task '{task.task_id}' requires a label view but none was resolved"
            )
        return pipeline_default_label_view_id
    return pipeline_default_label_view_id


def feature_columns(feature_manifest: FeatureFrameManifest) -> list[str]:
    """Return the ordered feature columns for one reusable feature frame."""

    return list(feature_manifest.feature_columns)


def prepare_stage_frame(
    feature_frame: pd.DataFrame,
    *,
    tasks_by_head: Mapping[str, TaskSpec],
    label_frames_by_id: Mapping[str, pd.DataFrame],
    pipeline_default_label_view_id: str | None,
    allowed_pool_addresses: set[str] | None,
) -> pd.DataFrame:
    """Join one feature frame with any label views required by the stage."""

    working = feature_frame.copy()
    if allowed_pool_addresses is not None:
        working = working.loc[
            working["pool_address"].astype(str).isin(allowed_pool_addresses)
        ].copy()

    for label_view_id in required_label_view_ids(
        tasks_by_head,
        pipeline_default_label_view_id=pipeline_default_label_view_id,
    ):
        label_frame = label_frames_by_id.get(label_view_id)
        if label_frame is None:
            raise TaskExecutionError(f"missing label frame '{label_view_id}'")
        label_subset = label_frame.drop_duplicates(subset=["pool_address"]).copy()
        label_columns = [
            column_name
            for column_name in label_subset.columns
            if column_name != "pool_address" and column_name not in working.columns
        ]
        if label_columns:
            working = working.merge(
                label_subset.loc[:, ["pool_address", *label_columns]],
                on="pool_address",
                how="left",
            )

    if working.empty:
        raise TaskExecutionError("stage input population resolved to zero rows")

    return working.sort_values(
        ["split", "pool_address"],
        ascending=[True, True],
        kind="mergesort",
    ).reset_index(drop=True)


def training_mask(stage_frame: pd.DataFrame) -> pd.Series:
    """Return the rows used for fitting under the Phase 4 full-fit contract."""

    if "split" not in stage_frame.columns:
        raise TaskExecutionError("stage frame is missing split assignments")
    if (stage_frame["split"] == "train").any():
        return stage_frame["split"] == "train"
    return pd.Series([True] * len(stage_frame), index=stage_frame.index)


def _numeric_series(frame: pd.DataFrame, column_name: str) -> pd.Series:
    """Return one numeric series or raise when the field is unavailable."""

    if column_name not in frame.columns:
        raise TaskExecutionError(f"missing task field '{column_name}'")
    return pd.to_numeric(frame[column_name], errors="coerce")


def _binary_target_from_definition(
    task: TaskSpec, stage_frame: pd.DataFrame
) -> pd.Series:
    """Derive a binary target from a narrow accepted comparator contract."""

    if task.target_field is None:
        raise TaskExecutionError(f"task '{task.task_id}' is missing target_field")
    definition = task.target_definition or ""
    comparator_match = _COMPARATOR_PATTERN.search(definition)
    equals_match = _EQUALS_PATTERN.search(definition)

    values = _numeric_series(stage_frame, task.target_field)
    result = pd.Series(pd.NA, index=values.index, dtype="Int64")
    non_null_mask = values.notna()
    non_null_values = values.loc[non_null_mask]

    if comparator_match is not None:
        threshold = float(comparator_match.group("value"))
        comparator = comparator_match.group("op")
        if comparator == ">=":
            result.loc[non_null_mask] = (non_null_values >= threshold).astype("Int64")
            return result
        if comparator == ">":
            result.loc[non_null_mask] = (non_null_values > threshold).astype("Int64")
            return result
        if comparator == "<=":
            result.loc[non_null_mask] = (non_null_values <= threshold).astype("Int64")
            return result
        if comparator == "<":
            result.loc[non_null_mask] = (non_null_values < threshold).astype("Int64")
            return result
        if comparator == "==":
            result.loc[non_null_mask] = (non_null_values == threshold).astype("Int64")
            return result
    if equals_match is not None:
        threshold = float(equals_match.group("value"))
        result.loc[non_null_mask] = (non_null_values == threshold).astype("Int64")
        return result
    raise TaskExecutionError(
        f"task '{task.task_id}' uses an unsupported binary target definition: {definition!r}"
    )


def _bucketize_realized_multiple(values: pd.Series) -> pd.Series:
    """Bucket a realized multiple into the accepted exit-multiple bins."""

    buckets = pd.Series(index=values.index, dtype="Int64")
    buckets.loc[values < 2.0] = 0
    buckets.loc[(values >= 2.0) & (values < 5.0)] = 1
    buckets.loc[(values >= 5.0) & (values < 10.0)] = 2
    buckets.loc[values >= 10.0] = 3
    return buckets


def target_series(task: TaskSpec, stage_frame: pd.DataFrame) -> pd.Series | None:
    """Return the runtime target series for one task contract."""

    if not task_requires_labels(task):
        return None
    if task.target_kind == "binary":
        return _binary_target_from_definition(task, stage_frame)
    if task.target_kind == "multiclass":
        if task.target_field is None:
            raise TaskExecutionError(f"task '{task.task_id}' is missing target_field")
        values = _numeric_series(stage_frame, task.target_field)
        return _bucketize_realized_multiple(values)
    if task.target_kind == "regression":
        if task.target_field is None:
            raise TaskExecutionError(f"task '{task.task_id}' is missing target_field")
        return _numeric_series(stage_frame, task.target_field)
    raise TaskExecutionError(
        f"task '{task.task_id}' target_kind '{task.target_kind}' is not executable in Phase 4"
    )


def positive_class_rate(target: pd.Series) -> float | None:
    """Return the positive-class rate when it can be computed."""

    numeric = pd.to_numeric(target, errors="coerce").dropna()
    if numeric.empty:
        return None
    return float(numeric.mean())


def top_k_cutoff(size: int, *, fraction: float = 0.1) -> int:
    """Return a conservative top-k cutoff for lightweight phase-4 reporting."""

    return max(1, math.ceil(size * fraction))
