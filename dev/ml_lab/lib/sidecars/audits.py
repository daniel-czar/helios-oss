"""Target-blind transform helpers for sidecar materialization."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from dev.ml_lab.lib.specs.common import TargetAccessAudit
from dev.ml_lab.lib.specs.sidecar_recipes import (
    SidecarRecipeSpec,
    target_like_input_columns,
)


@dataclass(frozen=True)
class TargetBlindTransformFrame:
    """A transform input frame plus the audit describing loaded sources."""

    frame: pd.DataFrame
    audit: TargetAccessAudit


def target_blind_transform_frame(
    *,
    source_frame: pd.DataFrame,
    recipe_spec: SidecarRecipeSpec,
    loaded_feature_sources: tuple[str, ...],
) -> TargetBlindTransformFrame:
    """Return the exact feature-only frame passed into recipe transform."""

    stripped_frame = source_frame.drop(
        columns=[
            column
            for column in recipe_spec.forbidden_transform_columns
            if column in source_frame.columns
        ],
        errors="ignore",
    )
    remaining_forbidden_columns = sorted(
        set(recipe_spec.forbidden_transform_columns) & set(stripped_frame.columns)
    )
    if remaining_forbidden_columns:
        raise ValueError(
            "forbidden transform columns remained after stripping: "
            f"{remaining_forbidden_columns}"
        )

    required_columns = _unique_ordered_columns(
        (*recipe_spec.join_keys, *recipe_spec.input_columns)
    )
    forbidden_required_columns = sorted(
        set(required_columns) & set(recipe_spec.forbidden_transform_columns)
    )
    if forbidden_required_columns:
        raise ValueError(
            "target-blind transform inputs include forbidden columns: "
            f"{forbidden_required_columns}"
        )
    target_like_inputs = target_like_input_columns(tuple(required_columns))
    if target_like_inputs:
        raise ValueError(
            "target-blind transform inputs include target-like columns: "
            f"{target_like_inputs}"
        )
    missing_columns = [
        column for column in required_columns if column not in stripped_frame.columns
    ]
    if missing_columns:
        raise ValueError(
            f"transform input is missing required columns: {missing_columns}"
        )

    audit = TargetAccessAudit(
        forbidden_transform_columns=recipe_spec.forbidden_transform_columns,
        loaded_feature_sources=loaded_feature_sources,
        loaded_label_sources=(),
        loaded_target_sources=(),
        evaluation_deferred_until_after_freeze=True,
        passed=True,
    )
    return TargetBlindTransformFrame(
        frame=stripped_frame.loc[:, required_columns].copy(),
        audit=audit,
    )


def _unique_ordered_columns(columns: tuple[str, ...]) -> list[str]:
    """Return columns once in first-seen order."""

    seen: set[str] = set()
    ordered: list[str] = []
    for column in columns:
        if column in seen:
            continue
        seen.add(column)
        ordered.append(column)
    return ordered
