"""Split spec models for the ML lab workspace."""

from __future__ import annotations

from datetime import datetime
from math import isclose
from typing import Annotated, Any, Literal

from pydantic import ConfigDict, Field, model_validator

from dev.ml_lab.lib.specs.base import IdentifiedSpec, SpecBaseModel
from dev.ml_lab.lib.types import SplitAssignmentPolicy


class SplitPartitionSpec(SpecBaseModel):
    """Describe one named split partition."""

    name: str
    ratio: float | None = Field(default=None, gt=0.0, lt=1.0)


class TemporalTimestampSourceSpec(SpecBaseModel):
    """Declare the non-target timestamp source for chronological assignment."""

    source_kind: Literal["raw_table"]
    table_name: Literal["pool_metadata"]
    column: Literal["created_time"]
    join_key: Literal["pool_address"]

    @property
    def source_ref(self) -> str:
        """Return the durable source reference used in manifest evidence."""

        return f"raw.{self.table_name}.{self.column}"


class TemporalBoundarySpec(SpecBaseModel):
    """Declare one half-open fixed UTC split boundary."""

    partition: str
    end_exclusive_utc: datetime | None = None

    @model_validator(mode="after")
    def validate_boundary_timestamp(self) -> "TemporalBoundarySpec":
        """Require explicit timezone evidence on finite UTC boundaries."""

        if self.end_exclusive_utc is None:
            return self
        if (
            self.end_exclusive_utc.tzinfo is None
            or self.end_exclusive_utc.utcoffset() is None
        ):
            raise ValueError("temporal boundary timestamps must be timezone-aware")
        return self


class TemporalBoundaryPolicySpec(SpecBaseModel):
    """Declare the fixed timestamp boundaries for chronological assignment."""

    mode: Literal["fixed_utc"]
    boundaries: list[TemporalBoundarySpec] = Field(min_length=2)
    minimum_partition_counts: dict[str, Annotated[int, Field(gt=0)]] = Field(
        default_factory=dict
    )

    @model_validator(mode="after")
    def validate_minimum_counts(self) -> "TemporalBoundaryPolicySpec":
        """Require declared minimum partition counts to be positive."""

        return self


class TemporalSplitSpec(SpecBaseModel):
    """Declare the V1 chronological split contract."""

    timestamp_source: TemporalTimestampSourceSpec
    boundary_policy: TemporalBoundaryPolicySpec
    null_timestamp_policy: Literal["fail"]


def _split_json_schema_extra(schema: dict[str, Any]) -> None:
    """Add conditional seeded/temporal requirements that validators enforce."""

    schema.setdefault("allOf", [])
    all_of = schema["allOf"]
    if not isinstance(all_of, list):
        return
    ratio_schema = {
        "exclusiveMaximum": 1.0,
        "exclusiveMinimum": 0.0,
        "type": "number",
    }
    all_of.extend(
        [
            {
                "if": {
                    "anyOf": [
                        {"not": {"required": ["assignment_policy"]}},
                        {
                            "properties": {
                                "assignment_policy": {
                                    "const": "seeded_hash_ratio",
                                }
                            },
                            "required": ["assignment_policy"],
                        },
                    ]
                },
                "then": {
                    "required": ["seed"],
                    "properties": {
                        "seed": {"type": "integer"},
                        "temporal": {"type": "null"},
                        "partitions": {
                            "items": {
                                "required": ["ratio"],
                                "properties": {"ratio": ratio_schema},
                            }
                        },
                    },
                },
            },
            {
                "if": {
                    "properties": {"assignment_policy": {"const": "chronological_cut"}},
                    "required": ["assignment_policy"],
                },
                "then": {
                    "required": ["temporal"],
                    "properties": {
                        "temporal": {"not": {"type": "null"}},
                        "seed": {"type": "null"},
                        "label_view_id": {"type": "null"},
                        "stratify_fields": {"maxItems": 0},
                        "partitions": {
                            "items": {
                                "properties": {"ratio": {"type": "null"}},
                            }
                        },
                    },
                },
            },
        ]
    )


class SplitSpec(IdentifiedSpec):
    """Describe a deterministic split contract."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        json_schema_extra=_split_json_schema_extra,
    )

    split_id: str
    dataset_id: str
    export_id: str
    group_key: str = "pool_address"
    assignment_policy: SplitAssignmentPolicy = "seeded_hash_ratio"
    seed: int | None = None
    partitions: list[SplitPartitionSpec] = Field(min_length=1)
    stratify_fields: list[str] = Field(default_factory=list)
    label_view_id: str | None = None
    temporal: TemporalSplitSpec | None = None

    @property
    def spec_id(self) -> str:
        """Return the split identifier."""

        return self.split_id

    @model_validator(mode="after")
    def validate_assignment_policy(self) -> "SplitSpec":
        """Validate seeded and chronological split policy shapes."""

        if self.group_key != "pool_address":
            raise ValueError("split group_key must be 'pool_address'")
        partition_names = [partition.name for partition in self.partitions]
        if len(partition_names) != len(set(partition_names)):
            raise ValueError("split partition names must be unique")

        if self.assignment_policy == "seeded_hash_ratio":
            self._validate_seeded_partitions()
        else:
            self._validate_chronological_partitions(partition_names)
        return self

    def _validate_seeded_partitions(self) -> None:
        """Require the legacy seed-plus-ratio shape for seeded splits."""

        if self.seed is None:
            raise ValueError("seeded_hash_ratio splits require seed")
        if self.temporal is not None:
            raise ValueError("seeded_hash_ratio splits must not declare temporal")
        missing_ratio_partitions = [
            partition.name for partition in self.partitions if partition.ratio is None
        ]
        if missing_ratio_partitions:
            raise ValueError(
                "seeded_hash_ratio partitions require ratios: "
                f"{missing_ratio_partitions}"
            )
        total_ratio = sum(
            partition.ratio
            for partition in self.partitions
            if partition.ratio is not None
        )
        if not isclose(total_ratio, 1.0, rel_tol=0.0, abs_tol=1e-9):
            raise ValueError("split partition ratios must sum to 1.0")

    def _validate_chronological_partitions(self, partition_names: list[str]) -> None:
        """Require the V1 chronological fixed-boundary shape."""

        if self.temporal is None:
            raise ValueError("chronological_cut splits require temporal config")
        if self.seed is not None:
            raise ValueError("chronological_cut splits must not declare seed")
        if self.label_view_id is not None:
            raise ValueError("chronological_cut splits must not declare label_view_id")
        if self.stratify_fields:
            raise ValueError(
                "chronological_cut splits must not declare stratify_fields"
            )
        ratio_partitions = [
            partition.name
            for partition in self.partitions
            if partition.ratio is not None
        ]
        if ratio_partitions:
            raise ValueError(
                "chronological_cut partitions must not declare ratios: "
                f"{ratio_partitions}"
            )

        boundaries = self.temporal.boundary_policy.boundaries
        boundary_partitions = [boundary.partition for boundary in boundaries]
        if boundary_partitions != partition_names:
            raise ValueError(
                "temporal boundary partitions must match declared partitions in order"
            )
        minimum_count_partitions = set(
            self.temporal.boundary_policy.minimum_partition_counts
        )
        undeclared_minimums = sorted(
            set(minimum_count_partitions) - set(partition_names)
        )
        if undeclared_minimums:
            raise ValueError(
                "temporal minimum_partition_counts references undeclared partitions: "
                f"{undeclared_minimums}"
            )

        previous_boundary: datetime | None = None
        for index, boundary in enumerate(boundaries):
            boundary_timestamp = boundary.end_exclusive_utc
            if boundary_timestamp is None:
                if index != len(boundaries) - 1:
                    raise ValueError(
                        "only the final temporal boundary may be open-ended"
                    )
                continue
            if (
                previous_boundary is not None
                and boundary_timestamp <= previous_boundary
            ):
                raise ValueError(
                    "temporal boundary timestamps must be strictly increasing"
                )
            previous_boundary = boundary_timestamp
