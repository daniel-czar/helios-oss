"""Validated pipeline loading and topological ordering for Phase 4 execution."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from dev.ml_lab.lib.specs.loaders import LoadedSpecSet, load_yaml_file
from dev.ml_lab.lib.specs.pipelines import PipelineSpec
from dev.ml_lab.lib.specs.stages import StageNodeSpec
from dev.ml_lab.lib.specs.validation import (
    SpecValidationError,
    topological_node_ids,
    validate_pipeline_spec,
    validate_spec_tree,
)


class PipelineDagError(ValueError):
    """Raised when a pipeline DAG cannot be loaded or ordered cleanly."""


@dataclass(frozen=True)
class LoadedPipeline:
    """Validated pipeline spec plus the loaded spec registry it resolved against."""

    pipeline_spec_path: Path
    pipeline: PipelineSpec
    loaded_specs: LoadedSpecSet
    ordered_node_ids: tuple[str, ...]
    ordered_nodes: tuple[StageNodeSpec, ...]


def load_validated_pipeline(
    pipeline_spec_path: Path,
    *,
    spec_root: Path,
) -> LoadedPipeline:
    """Load one pipeline spec and validate it against the full spec tree."""

    try:
        loaded_specs = validate_spec_tree(spec_root)
        pipeline = PipelineSpec.model_validate(load_yaml_file(pipeline_spec_path))
        ordered_node_ids = validate_pipeline_spec(pipeline, loaded_specs)
    except SpecValidationError as exc:
        raise PipelineDagError(str(exc)) from exc

    node_map = {node.id: node for node in pipeline.nodes}
    ordered_nodes = tuple(node_map[node_id] for node_id in ordered_node_ids)
    return LoadedPipeline(
        pipeline_spec_path=pipeline_spec_path,
        pipeline=pipeline,
        loaded_specs=loaded_specs,
        ordered_node_ids=ordered_node_ids,
        ordered_nodes=ordered_nodes,
    )


def ordered_nodes_from_pipeline(pipeline: PipelineSpec) -> tuple[StageNodeSpec, ...]:
    """Return one pipeline's nodes in validated topological order."""

    ordered_ids = topological_node_ids(pipeline)
    node_map = {node.id: node for node in pipeline.nodes}
    return tuple(node_map[node_id] for node_id in ordered_ids)
