"""Label spec models for the ML lab workspace."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import Field, model_validator

from dev.ml_lab.lib.specs.base import IdentifiedSpec, SpecBaseModel
from dev.ml_lab.lib.types import JSONScalar

_CUTOFF_TARGET_FIELD_RE = re.compile(r"^r_realizable_[a-z0-9_]+_at_(?P<cutoff>\d+)min$")


class TargetColumnSemanticsSpec(SpecBaseModel):
    """Bind one target-derived label column to its source target semantics."""

    target_recipe_id: str
    source_target_matrix_id: str
    cutoff_minutes: int = Field(ge=1)


class TargetMatrixLabelSourceRef(SpecBaseModel):
    """Reference target-matrix columns consumed by a label view."""

    target_matrix_id: str
    columns: list[str] = Field(min_length=1, json_schema_extra={"uniqueItems": True})
    merge_semantics: Literal["left_join_frozen_membership"] = (
        "left_join_frozen_membership"
    )

    @model_validator(mode="after")
    def validate_columns(self) -> "TargetMatrixLabelSourceRef":
        """Reject duplicate target-matrix column references."""

        if len(self.columns) != len(set(self.columns)):
            raise ValueError("target matrix source columns must be unique")
        return self


class ImportedLabelSourceRef(SpecBaseModel):
    """Reference imported label-source artifact columns consumed by a label view."""

    label_source_id: str
    columns: list[str] = Field(min_length=1, json_schema_extra={"uniqueItems": True})
    fill_values: dict[str, JSONScalar] = Field(default_factory=dict)
    unmatched_row_policy: Literal["fail", "ignore_with_provenance"] = "fail"
    merge_semantics: Literal["left_join_frozen_membership"] = (
        "left_join_frozen_membership"
    )

    @model_validator(mode="after")
    def validate_columns(self) -> "ImportedLabelSourceRef":
        """Reject duplicate imported columns and unresolved fill-value keys."""

        if len(self.columns) != len(set(self.columns)):
            raise ValueError("imported label-source columns must be unique")
        missing_fill_columns = sorted(set(self.fill_values) - set(self.columns))
        if missing_fill_columns:
            raise ValueError(
                "fill_values reference undeclared imported columns: "
                f"{missing_fill_columns}"
            )
        return self


class LabelColumnSpec(SpecBaseModel):
    """Describe one column exposed by a label view."""

    name: str
    kind: Literal["binary", "numeric", "bucket", "flag", "string", "timestamp"]
    description: str | None = None
    target_semantics: TargetColumnSemanticsSpec | None = None


class LabelSpec(IdentifiedSpec):
    """Describe a materialized label view contract."""

    label_view_id: str
    dataset_id: str
    export_id: str
    source_columns: list[str] = Field(min_length=1)
    manual_override_sources: list[str] = Field(default_factory=list)
    target_matrix_sources: list[TargetMatrixLabelSourceRef] = Field(
        default_factory=list
    )
    imported_label_sources: list[ImportedLabelSourceRef] = Field(default_factory=list)
    output_columns: list[LabelColumnSpec] = Field(min_length=1)
    primary_outcome_field: str | None = None
    weak_label_fields: list[str] = Field(default_factory=list)

    @property
    def spec_id(self) -> str:
        """Return the label-view identifier."""

        return self.label_view_id

    @model_validator(mode="after")
    def validate_columns(self) -> "LabelSpec":
        """Ensure declared fields exist in the output shape."""

        output_names = [column.name for column in self.output_columns]
        output_name_set = set(output_names)
        if len(output_names) != len(output_name_set):
            raise ValueError("output_columns must not contain duplicate names")
        if self.primary_outcome_field is not None and (
            self.primary_outcome_field not in output_name_set
        ):
            raise ValueError("primary_outcome_field must exist in output_columns")
        missing_source_fields = sorted(set(self.source_columns) - output_name_set)
        if missing_source_fields:
            raise ValueError(
                f"source_columns must exist in output_columns: {missing_source_fields}"
            )
        missing_weak_fields = sorted(set(self.weak_label_fields) - output_name_set)
        if missing_weak_fields:
            raise ValueError(
                f"weak_label_fields must exist in output_columns: {missing_weak_fields}"
            )
        target_matrix_ids = [
            source.target_matrix_id for source in self.target_matrix_sources
        ]
        if len(target_matrix_ids) != len(set(target_matrix_ids)):
            raise ValueError("target_matrix_sources must not contain duplicate ids")
        imported_label_source_ids = [
            source.label_source_id for source in self.imported_label_sources
        ]
        if len(imported_label_source_ids) != len(set(imported_label_source_ids)):
            raise ValueError("imported_label_sources must not contain duplicate ids")

        target_source_columns_by_matrix: dict[str, set[str]] = {
            source.target_matrix_id: set(source.columns)
            for source in self.target_matrix_sources
        }
        missing_target_columns = sorted(
            {
                column
                for source in self.target_matrix_sources
                for column in source.columns
                if column not in output_name_set
            }
        )
        if missing_target_columns:
            raise ValueError(
                "target_matrix_sources reference missing output columns: "
                f"{missing_target_columns}"
            )
        missing_imported_columns = sorted(
            {
                column
                for source in self.imported_label_sources
                for column in source.columns
                if column not in output_name_set
            }
        )
        if missing_imported_columns:
            raise ValueError(
                "imported_label_sources reference missing output columns: "
                f"{missing_imported_columns}"
            )

        for column in self.output_columns:
            target_match = _CUTOFF_TARGET_FIELD_RE.match(column.name)
            if target_match is not None and column.target_semantics is None:
                raise ValueError(
                    f"cutoff-sensitive target column '{column.name}' requires target_semantics"
                )
            if column.target_semantics is None:
                continue
            declared_target_columns = target_source_columns_by_matrix.get(
                column.target_semantics.source_target_matrix_id
            )
            if declared_target_columns is None:
                raise ValueError(
                    f"target_semantics for '{column.name}' references undeclared target matrix "
                    f"'{column.target_semantics.source_target_matrix_id}'"
                )
            if column.name not in declared_target_columns:
                raise ValueError(
                    f"target_semantics for '{column.name}' is not declared in target_matrix_sources"
                )
            if target_match is not None and int(target_match.group("cutoff")) != (
                column.target_semantics.cutoff_minutes
            ):
                raise ValueError(
                    f"target_semantics cutoff_minutes for '{column.name}' must match its field name"
                )
            if column.target_semantics.target_recipe_id != (
                column.target_semantics.source_target_matrix_id
            ):
                raise ValueError(
                    "target_semantics target_recipe_id must match source_target_matrix_id for v1 target matrices"
                )
        return self
