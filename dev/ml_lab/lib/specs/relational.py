"""Shared relational-runtime spec models for ML lab prediction stages."""

from __future__ import annotations

from typing import Literal

from pydantic import ConfigDict, Field, model_validator

from dev.ml_lab.lib.specs.base import SpecBaseModel
from dev.ml_lab.lib.types import JSONValue

RelationalMethod = Literal["kmeans_centroid_features", "faiss_neighbor_features"]
RelationalOutputKind = Literal[
    "nearest_centroid_distance",
    "centroid_distance_vector",
    "centroid_margin",
    "cluster_label",
    "mean_neighbor_distance",
    "local_density",
    "neighbor_label_ratio",
]
RelationalOutputMode = Literal["stage_feature", "audit_only"]
RelationalSidecarKind = Literal["cohort_report", "retrieval_rows"]
RelationalSidecarSink = Literal["run_local", "stage_evaluator_only"]

_KMEANS_OUTPUT_KINDS = frozenset(
    {
        "nearest_centroid_distance",
        "centroid_distance_vector",
        "centroid_margin",
        "cluster_label",
    }
)
_FAISS_OUTPUT_KINDS = frozenset(
    {
        "mean_neighbor_distance",
        "local_density",
        "neighbor_label_ratio",
    }
)
_ALLOWED_OUTPUT_KINDS_BY_METHOD: dict[str, frozenset[str]] = {
    "kmeans_centroid_features": _KMEANS_OUTPUT_KINDS,
    "faiss_neighbor_features": _FAISS_OUTPUT_KINDS,
}


class RelationalSidecarSpec(SpecBaseModel):
    """Declare one analysis-only relational sidecar output."""

    kind: RelationalSidecarKind
    sink: RelationalSidecarSink
    label_field: str | None = None
    target_task_id: str | None = None

    @model_validator(mode="after")
    def validate_source_reference(self) -> "RelationalSidecarSpec":
        """Allow at most one label source declaration per sidecar."""

        if self.label_field is not None and self.target_task_id is not None:
            raise ValueError(
                "relational sidecars may declare at most one of label_field or target_task_id"
            )
        return self

    @property
    def writes_run_local_files(self) -> bool:
        """Return whether this sidecar should materialize run-local files."""

        return self.sink == "run_local"


class RelationalOutputColumnSpec(SpecBaseModel):
    """Declare one relational output column or output-column family."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        json_schema_extra={
            "allOf": [
                {
                    "if": {
                        "properties": {"kind": {"const": "cluster_label"}},
                        "required": ["kind"],
                    },
                    "then": {"properties": {"output_mode": {"const": "audit_only"}}},
                }
            ]
        },
    )

    name: str | None = None
    name_prefix: str | None = None
    kind: RelationalOutputKind
    output_mode: RelationalOutputMode = "stage_feature"
    label_field: str | None = None
    target_task_id: str | None = None

    @model_validator(mode="after")
    def validate_output_shape(self) -> "RelationalOutputColumnSpec":
        """Require a valid naming mode and audit-only cluster labels."""

        is_vector_kind = self.kind == "centroid_distance_vector"
        if is_vector_kind:
            if self.name_prefix is None or self.name is not None:
                raise ValueError(
                    "centroid_distance_vector outputs require name_prefix and forbid name"
                )
        elif self.name is None or self.name_prefix is not None:
            raise ValueError(
                "scalar relational outputs require name and forbid name_prefix"
            )

        if self.kind == "cluster_label" and self.output_mode != "audit_only":
            raise ValueError("cluster_label outputs must use output_mode='audit_only'")

        expects_label_source = self.kind == "neighbor_label_ratio"
        source_reference_count = int(self.label_field is not None) + int(
            self.target_task_id is not None
        )
        if expects_label_source and source_reference_count != 1:
            raise ValueError(
                "neighbor_label_ratio outputs require exactly one of label_field or target_task_id"
            )
        if not expects_label_source and source_reference_count != 0:
            raise ValueError(
                "label_field and target_task_id are only supported for neighbor_label_ratio outputs"
            )
        return self


class RelationalRuntimeFeatureSpec(SpecBaseModel):
    """Declare one backend-neutral relational runtime transform."""

    transform_id: str
    method: RelationalMethod
    input_columns: list[str] = Field(min_length=1)
    params: dict[str, JSONValue] = Field(default_factory=dict)
    output_columns: list[RelationalOutputColumnSpec] = Field(min_length=1)
    sidecar: RelationalSidecarSpec | None = None

    @model_validator(mode="after")
    def validate_transform_contract(self) -> "RelationalRuntimeFeatureSpec":
        """Reject malformed shared-contract declarations."""

        if len(self.input_columns) != len(set(self.input_columns)):
            raise ValueError("input_columns must be unique")

        explicit_output_names = expanded_relational_output_column_names(self)
        if len(explicit_output_names) != len(set(explicit_output_names)):
            raise ValueError("output column names must be unique within one transform")

        if self.method == "faiss_neighbor_features":
            if self.params.get("self_exclusion") is not True:
                raise ValueError(
                    "faiss_neighbor_features requires params.self_exclusion=true"
                )
            if "k" in self.params and (
                not isinstance(self.params["k"], int) or int(self.params["k"]) < 1
            ):
                raise ValueError("faiss_neighbor_features params.k must be an int >= 1")

        if self.method == "kmeans_centroid_features" and "n_clusters" in self.params:
            if (
                not isinstance(self.params["n_clusters"], int)
                or int(self.params["n_clusters"]) < 1
            ):
                raise ValueError(
                    "kmeans_centroid_features params.n_clusters must be an int >= 1"
                )
        if self.method == "kmeans_centroid_features":
            random_state = self.params.get("random_state")
            if not isinstance(random_state, int):
                raise ValueError(
                    "kmeans_centroid_features requires params.random_state as an int"
                )
        invalid_output_kinds = invalid_relational_output_kinds(self)
        if invalid_output_kinds:
            allowed_output_kinds = sorted(_ALLOWED_OUTPUT_KINDS_BY_METHOD[self.method])
            raise ValueError(
                f"{self.method} cannot declare output kinds {invalid_output_kinds}; "
                f"allowed kinds are {allowed_output_kinds}"
            )
        return self


def invalid_relational_output_kinds(
    transform_spec: RelationalRuntimeFeatureSpec,
) -> list[str]:
    """Return the output kinds that do not match a transform method."""

    allowed_output_kinds = _ALLOWED_OUTPUT_KINDS_BY_METHOD[transform_spec.method]
    return sorted(
        {
            output_spec.kind
            for output_spec in transform_spec.output_columns
            if output_spec.kind not in allowed_output_kinds
        }
    )


def expanded_relational_output_column_names(
    transform_spec: RelationalRuntimeFeatureSpec,
) -> list[str]:
    """Return the concrete output-column names for one transform spec."""

    expanded_names: list[str] = []
    for output_spec in transform_spec.output_columns:
        if output_spec.kind == "centroid_distance_vector":
            raw_cluster_count = transform_spec.params.get("n_clusters")
            if not isinstance(raw_cluster_count, int) or raw_cluster_count < 1:
                raise ValueError(
                    "centroid_distance_vector outputs require params.n_clusters >= 1"
                )
            assert output_spec.name_prefix is not None
            expanded_names.extend(
                f"{output_spec.name_prefix}_{index}"
                for index in range(int(raw_cluster_count))
            )
            continue
        assert output_spec.name is not None
        expanded_names.append(output_spec.name)
    return expanded_names


def relational_contract_payload(
    transform_specs: (
        list[RelationalRuntimeFeatureSpec] | tuple[RelationalRuntimeFeatureSpec, ...]
    ),
) -> tuple[dict[str, object], ...]:
    """Return one manifest-safe relational contract payload."""

    return tuple(
        transform_spec.model_dump(mode="json", exclude_none=True)
        for transform_spec in transform_specs
    )
