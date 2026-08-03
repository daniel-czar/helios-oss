"""Sidecar recipe spec models for the ML lab control plane."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import Field, model_validator

from dev.ml_lab.lib.specs.base import IdentifiedSpec, SpecBaseModel
from dev.ml_lab.lib.specs.common import OutputColumnDescriptor
from dev.ml_lab.lib.types import (
    SidecarPromotionStatus,
    SidecarRecipeId,
    TargetDependency,
)

_VERSIONED_RECIPE_ID_PATTERN = re.compile(r"^.+_v\d+$")
_TARGET_LIKE_INPUT_COLUMN_PATTERNS = (
    re.compile(r"(^|_)target($|_)", re.IGNORECASE),
    re.compile(r"(^|_)label($|_)", re.IGNORECASE),
    re.compile(r"(^|_)outcome($|_)", re.IGNORECASE),
    re.compile(r"(^|_)future($|_)", re.IGNORECASE),
    re.compile(r"(^|_)posthoc($|_)", re.IGNORECASE),
    re.compile(r"(^|_)realizable($|_)", re.IGNORECASE),
    re.compile(r"^r_", re.IGNORECASE),
)


class SidecarRecipeImplementationRef(SpecBaseModel):
    """Reference the implementation entrypoints for one sidecar recipe."""

    module: str = Field(min_length=1)
    fit_function: str = Field(min_length=1)
    transform_function: str = Field(min_length=1)


class SidecarRecipeSpec(IdentifiedSpec):
    """Describe a reusable sidecar algorithm/schema contract.

    The recipe identifies the implementation and schema. Concrete fit and score
    corpora belong to sidecar state and frame manifests, not to the recipe.
    """

    sidecar_recipe_id: SidecarRecipeId
    recipe_kind: Literal[
        "deterministic_transform",
        "supervised_transform",
        "unsupervised_transform",
        "score_blend",
    ]
    implementation: SidecarRecipeImplementationRef
    cutoff_minutes: int = Field(ge=0)
    row_grain: str = Field(min_length=1)
    join_keys: tuple[str, ...] = Field(min_length=1)
    input_columns: tuple[str, ...] = Field(min_length=1)
    forbidden_transform_columns: tuple[str, ...]
    target_dependency: TargetDependency
    fit_label_view_id: str | None = None
    fit_label_fields: tuple[str, ...] = Field(default_factory=tuple)
    output_columns: tuple[OutputColumnDescriptor, ...] = Field(min_length=1)
    promotion_status_floor: SidecarPromotionStatus

    @property
    def spec_id(self) -> str:
        """Return the sidecar recipe identifier."""

        return str(self.sidecar_recipe_id)

    @model_validator(mode="after")
    def validate_recipe_contract(self) -> "SidecarRecipeSpec":
        """Validate local mechanical invariants for one recipe."""

        recipe_id = str(self.sidecar_recipe_id)
        if _VERSIONED_RECIPE_ID_PATTERN.fullmatch(recipe_id) is None:
            raise ValueError("sidecar_recipe_id must be stable and versioned")

        duplicate_join_keys = _duplicates(self.join_keys)
        if duplicate_join_keys:
            raise ValueError(f"join_keys must be unique: {duplicate_join_keys}")
        forbidden_join_keys = sorted(
            set(self.join_keys) & set(self.forbidden_transform_columns)
        )
        if forbidden_join_keys:
            raise ValueError(
                "join_keys must not include forbidden transform columns: "
                f"{forbidden_join_keys}"
            )
        target_like_join_keys = target_like_input_columns(self.join_keys)
        if target_like_join_keys:
            raise ValueError(
                "join_keys look target/label/research-derived and cannot be "
                f"used in target-blind transforms: {target_like_join_keys}"
            )

        duplicate_input_columns = _duplicates(self.input_columns)
        if duplicate_input_columns:
            raise ValueError(f"input_columns must be unique: {duplicate_input_columns}")

        duplicate_forbidden_columns = _duplicates(self.forbidden_transform_columns)
        if duplicate_forbidden_columns:
            raise ValueError(
                "forbidden_transform_columns must be unique: "
                f"{duplicate_forbidden_columns}"
            )
        forbidden_inputs = sorted(
            set(self.input_columns) & set(self.forbidden_transform_columns)
        )
        if forbidden_inputs:
            raise ValueError(
                "input_columns must not include forbidden transform columns: "
                f"{forbidden_inputs}"
            )
        target_like_inputs = target_like_input_columns(self.input_columns)
        if target_like_inputs:
            raise ValueError(
                "input_columns look target/label/research-derived and cannot be "
                f"used in target-blind transforms: {target_like_inputs}"
            )

        output_column_names = tuple(column.name for column in self.output_columns)
        duplicate_output_columns = _duplicates(output_column_names)
        if duplicate_output_columns:
            raise ValueError(
                f"output_columns must be unique: {duplicate_output_columns}"
            )

        join_key_collisions = sorted(set(output_column_names) & set(self.join_keys))
        if join_key_collisions:
            raise ValueError(
                f"output_columns must not collide with join_keys: {join_key_collisions}"
            )

        if self.fit_label_fields and self.fit_label_view_id is None:
            raise ValueError("fit_label_fields require fit_label_view_id")
        if self.target_dependency == "none":
            if self.fit_label_view_id is not None or self.fit_label_fields:
                raise ValueError("target_dependency='none' forbids fit label fields")
        if (
            self.target_dependency == "diagnostic_only"
            and self.promotion_status_floor != "diagnostic_only"
        ):
            raise ValueError(
                "target_dependency='diagnostic_only' requires "
                "promotion_status_floor='diagnostic_only'"
            )
        return self


def _duplicates(values: tuple[str, ...]) -> list[str]:
    """Return duplicate strings in stable sorted order."""

    return sorted({value for value in values if values.count(value) > 1})


def target_like_input_columns(columns: tuple[str, ...]) -> list[str]:
    """Return columns that look like target, label, or future outcome inputs."""

    return sorted(
        column
        for column in columns
        if any(
            pattern.search(column) is not None
            for pattern in _TARGET_LIKE_INPUT_COLUMN_PATTERNS
        )
    )
