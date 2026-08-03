"""Pipeline spec models for the ML lab workspace."""

from __future__ import annotations

from pydantic import Field, model_validator

from dev.ml_lab.lib.specs.base import IdentifiedSpec
from dev.ml_lab.lib.specs.stages import StageNodeSpec


class PipelineSpec(IdentifiedSpec):
    """Describe an acyclic ML pipeline."""

    pipeline_id: str
    dataset_id: str
    export_id: str
    default_label_view_id: str | None = None
    split_id: str
    nodes: list[StageNodeSpec] = Field(min_length=1)

    @property
    def spec_id(self) -> str:
        """Return the pipeline identifier."""

        return self.pipeline_id

    @model_validator(mode="after")
    def validate_unique_node_ids(self) -> "PipelineSpec":
        """Require node IDs to be unique within a pipeline."""

        node_ids = [node.id for node in self.nodes]
        if len(node_ids) != len(set(node_ids)):
            raise ValueError("pipeline node IDs must be unique")
        return self
