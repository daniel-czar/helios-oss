"""External label-source import spec models for the ML lab workspace."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from dev.ml_lab.lib.specs.base import IdentifiedSpec, SpecBaseModel

LabelSourceKind = Literal["membership_txt", "csv_column_mapping"]
LabelSourceDedupePolicy = Literal["fail"]
LabelSourceColumnKind = Literal[
    "binary",
    "numeric",
    "bucket",
    "flag",
    "string",
    "timestamp",
]


class LabelSourceOutputColumnSpec(SpecBaseModel):
    """Describe one normalized output column emitted by an imported label source."""

    name: str
    kind: LabelSourceColumnKind
    description: str | None = None


class LabelSourceColumnMappingSpec(SpecBaseModel):
    """Map one raw CSV column into a normalized label-source output column."""

    source_column: str
    output_column: str
    kind: LabelSourceColumnKind
    description: str | None = None


class LabelSourceSpec(IdentifiedSpec):
    """Describe one explicit import of an external pool-address keyed label source."""

    label_source_id: str
    dataset_id: str
    export_id: str
    source_kind: LabelSourceKind
    source_path: str = Field(min_length=1)
    join_key: Literal["pool_address"] = "pool_address"
    csv_join_key_column: str = "pool_address"
    dedupe_policy: LabelSourceDedupePolicy = "fail"
    parser_version: str = Field(min_length=1)
    membership_output_column: LabelSourceOutputColumnSpec | None = None
    column_mapping: list[LabelSourceColumnMappingSpec] = Field(default_factory=list)

    @property
    def spec_id(self) -> str:
        """Return the label-source identifier."""

        return self.label_source_id

    @property
    def output_column_names(self) -> tuple[str, ...]:
        """Return normalized output column names in declared order."""

        if self.source_kind == "membership_txt":
            assert self.membership_output_column is not None
            return (self.membership_output_column.name,)
        return tuple(mapping.output_column for mapping in self.column_mapping)

    @property
    def output_column_kinds(self) -> dict[str, LabelSourceColumnKind]:
        """Return normalized output column kinds keyed by column name."""

        if self.source_kind == "membership_txt":
            assert self.membership_output_column is not None
            return {
                self.membership_output_column.name: self.membership_output_column.kind
            }
        return {mapping.output_column: mapping.kind for mapping in self.column_mapping}

    @model_validator(mode="after")
    def validate_import_contract(self) -> "LabelSourceSpec":
        """Require source-kind-specific contracts and unique normalized outputs."""

        if self.source_kind == "membership_txt":
            if self.membership_output_column is None:
                raise ValueError(
                    "membership_txt label sources require membership_output_column"
                )
            if self.column_mapping:
                raise ValueError(
                    "membership_txt label sources cannot declare column_mapping"
                )
        elif self.source_kind == "csv_column_mapping":
            if self.membership_output_column is not None:
                raise ValueError(
                    "csv_column_mapping label sources cannot declare membership_output_column"
                )
            if not self.column_mapping:
                raise ValueError(
                    "csv_column_mapping label sources require column_mapping"
                )

        output_columns = list(self.output_column_names)
        if len(output_columns) != len(set(output_columns)):
            raise ValueError("normalized output columns must be unique")
        if self.join_key in output_columns:
            raise ValueError("normalized output columns cannot reuse join_key")

        source_columns = [mapping.source_column for mapping in self.column_mapping]
        if len(source_columns) != len(set(source_columns)):
            raise ValueError("source columns in column_mapping must be unique")
        if self.source_kind == "csv_column_mapping" and not self.csv_join_key_column:
            raise ValueError(
                "csv_column_mapping label sources require csv_join_key_column"
            )
        return self
