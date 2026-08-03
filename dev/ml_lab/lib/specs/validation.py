"""Shared spec-tree validation for ML lab schemas and cross-spec contracts."""

from __future__ import annotations

import hashlib
import json
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, Sequence, cast

import pandas as pd

from pydantic import BaseModel

from dev.ml_lab.lib.paths import (
    feature_frame_data_path,
    feature_frame_manifest_path,
    REPO_ROOT,
    schema_output_path,
    split_data_path,
    split_manifest_path,
)
from dev.ml_lab.lib.preprocessing import (
    resolved_preprocessing_contract,
)
from dev.ml_lab.lib.specs.common import DenominatorAccountingContract, HeadRef
from dev.ml_lab.lib.specs.datasets import DatasetSpec
from dev.ml_lab.lib.specs.decision_stacks import (
    DecisionStackContract,
    StackStageContract,
)
from dev.ml_lab.lib.specs.decisions import (
    BudgetPolicySpec,
    RulePolicySpec,
    ThresholdPolicySpec,
    TopKPolicySpec,
)
from dev.ml_lab.lib.specs.ensembles import WeightedScoreEnsemblePolicySpec
from dev.ml_lab.lib.specs.features import FeatureSpec
from dev.ml_lab.lib.specs.filtered_universes import (
    FilteredUniverseFilterSpec,
    FilteredUniverseSpec,
    filtered_universe_cohort_fingerprint,
    filtered_universe_fingerprint,
)
from dev.ml_lab.lib.specs.hard_gate_rule_sets import HardGateRuleSetSpec
from dev.ml_lab.lib.specs.labels import LabelColumnSpec, LabelSpec
from dev.ml_lab.lib.specs.label_sources import LabelSourceSpec
from dev.ml_lab.lib.specs.loaders import (
    LoadedSpecSet,
    SpecLoaderError,
    load_all_specs,
    load_yaml_file,
)
from dev.ml_lab.lib.specs.models import ModelSpec
from dev.ml_lab.lib.specs.pipelines import PipelineSpec
from dev.ml_lab.lib.specs.policy_validations import (
    PolicyValidationContractSpec,
    selection_rule_columns,
)
from dev.ml_lab.lib.specs.research_families import ResearchFamilySpec
from dev.ml_lab.lib.specs.replay_contracts import (
    ExpectedReplayPanelSpec,
    ReplayConditionSpec,
    ReplayContractSpec,
    ThresholdReplayPanelSpec,
    ThresholdReplayResultSetSpec,
)
from dev.ml_lab.lib.specs.relational import (
    expanded_relational_output_column_names,
    invalid_relational_output_kinds,
)
from dev.ml_lab.lib.specs.review_queues import ReviewQueueSpec
from dev.ml_lab.lib.specs.semantic_contracts import SemanticContractSpec
from dev.ml_lab.lib.specs.sidecar_recipes import SidecarRecipeSpec
from dev.ml_lab.lib.specs.splits import SplitSpec
from dev.ml_lab.lib.specs.stages import (
    DecisionStageSpec,
    EnsembleStageSpec,
    PipelineEvaluatorSpec,
    PredictionStageSpec,
    StageEvaluatorSpec,
)
from dev.ml_lab.lib.specs.sweeps import SweepSpec
from dev.ml_lab.lib.specs.tasks import TaskBundleSpec, TaskSpec
from dev.ml_lab.lib.specs.targets import TargetRecipeSpec

if TYPE_CHECKING:
    from dev.ml_lab.lib.runtime_inputs import (
        PipelineRuntimeInputs,
        ResolvedFeatureFrame,
    )


class SpecValidationError(ValueError):
    """Raised when cross-spec validation fails."""


def _duplicates(values: tuple[str, ...]) -> list[str]:
    """Return duplicate strings in stable sorted order."""

    return sorted({value for value in values if values.count(value) > 1})


_NATIVE_MISSING_SAFE_MODEL_FAMILIES = frozenset({"lightgbm", "xgboost"})
_NORMALIZATION_COMPATIBLE_MODEL_FAMILIES = frozenset(
    {
        "lightgbm",
        "xgboost",
        "logistic_regression",
        "random_forest",
        "isolation_forest",
        "one_class_svm",
        "dummy",
    }
)
_RESERVED_MODEL_PREPROCESSING_KEYS = frozenset(
    {"preprocessing", "normalize", "normalization", "imputation"}
)
_GENERATED_SPEC_FAMILIES = ("splits", "tasks", "features", "pipelines")
_RESEARCH_FAMILY_MANIFEST_SCHEMA_VERSION = "v1"
_RESEARCH_FAMILY_RENDERER_ID = "research_family_renderer_v1"


def _require(condition: bool, message: str) -> None:
    """Raise a validation error when a required condition is false."""

    if not condition:
        raise SpecValidationError(message)


def _reject_symlink_components(
    path: Path,
    *,
    specs_root: Path,
    context: str,
) -> None:
    """Reject specs-root-relative paths that traverse symlink components."""

    try:
        relative_path = path.relative_to(specs_root)
    except ValueError as exc:
        raise SpecValidationError(f"{context} escapes the spec root: {path}") from exc

    current_path = specs_root
    for part in relative_path.parts:
        current_path = current_path / part
        if current_path.is_symlink():
            raise SpecValidationError(
                f"{context} must not contain symlink components: {current_path}"
            )


def _research_family_source_fingerprint(source: ResearchFamilySpec) -> str:
    """Return the renderer-compatible fingerprint for a research-family source."""

    payload = json.dumps(
        source.model_dump(mode="json", exclude_none=True),
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _validate_research_family_source_fingerprint(
    *,
    family_id: str,
    expected_fingerprint: str,
    specs_root: Path,
    manifest_path: Path,
) -> None:
    """Validate source-to-generated lineage when the non-loaded source is present."""

    source_path = (
        specs_root.parent / "spec_sources" / "research_families" / f"{family_id}.yaml"
    )
    if not source_path.exists():
        return
    try:
        source = ResearchFamilySpec.model_validate(load_yaml_file(source_path))
    except (SpecLoaderError, ValueError) as exc:
        raise SpecValidationError(
            f"{manifest_path}: research-family source '{source_path}' failed validation: {exc}"
        ) from exc
    actual_fingerprint = _research_family_source_fingerprint(source)
    _require(
        actual_fingerprint == expected_fingerprint,
        f"{manifest_path}: source_fingerprint drifted from research-family source '{source_path}'",
    )


def _validate_generated_output_record(
    raw_output: object,
    *,
    family_id: str,
    specs_root: Path,
    manifest_path: Path,
) -> Path:
    """Validate one generated-output manifest record and return its path."""

    _require(
        isinstance(raw_output, dict),
        f"{manifest_path}: output records must be objects",
    )
    output = cast(dict[str, object], raw_output)
    raw_family = output.get("family")
    _require(
        raw_family in _GENERATED_SPEC_FAMILIES,
        f"{manifest_path}: output record family is unsupported: {raw_family!r}",
    )
    family = cast(str, raw_family)
    raw_spec_id = output.get("spec_id")
    _require(
        isinstance(raw_spec_id, str) and bool(raw_spec_id),
        f"{manifest_path}: output record spec_id must be a non-empty string",
    )
    spec_id = cast(str, raw_spec_id)
    raw_path = output.get("path")
    _require(
        isinstance(raw_path, str) and bool(raw_path),
        f"{manifest_path}: output record path must be a non-empty string",
    )
    raw_sha256 = output.get("sha256")
    _require(
        isinstance(raw_sha256, str) and len(raw_sha256) == 64,
        f"{manifest_path}: output record sha256 must be a hex digest string",
    )
    expected_sha256 = cast(str, raw_sha256)

    relative_path = Path(cast(str, raw_path))
    _require(
        not relative_path.is_absolute() and ".." not in relative_path.parts,
        f"{manifest_path}: owned output path must stay relative to the spec root: {raw_path}",
    )
    expected_parts = (family, "generated", family_id, f"{spec_id}.yaml")
    _require(
        relative_path.parts == expected_parts,
        f"{manifest_path}: owned output path does not match its family/spec_id: {raw_path}",
    )
    output_path = specs_root / relative_path
    _reject_symlink_components(
        output_path,
        specs_root=specs_root,
        context=f"{manifest_path}: owned output path",
    )
    _require(
        output_path.exists() and output_path.is_file(),
        f"{manifest_path}: owned generated output is missing: {raw_path}",
    )
    actual_sha256 = _sha256_file(output_path)
    _require(
        actual_sha256 == expected_sha256,
        f"{manifest_path}: owned output hash drifted for {raw_path}",
    )
    return output_path


def _generated_yaml_paths_for_family(
    *,
    specs_root: Path,
    family: str,
    family_id: str,
) -> set[Path]:
    """Return YAML files under one generated family directory."""

    family_root = specs_root / family / "generated" / family_id
    if not family_root.exists():
        return set()
    _reject_symlink_components(
        family_root,
        specs_root=specs_root,
        context=f"generated research-family directory '{family_id}'",
    )
    paths: set[Path] = set()
    for path in family_root.rglob("*"):
        if path.suffix not in {".yaml", ".yml"}:
            continue
        if path.is_file():
            _reject_symlink_components(
                path,
                specs_root=specs_root,
                context=f"generated research-family output '{family_id}'",
            )
            paths.add(path)
    return paths


def _validate_research_family_ownership_manifests(specs_root: Path) -> None:
    """Validate generated research-family ownership manifests and output hashes."""

    manifest_root = specs_root / "generated" / "research_families"
    owned_paths_by_family: dict[str, set[Path]] = {}
    if manifest_root.exists():
        _reject_symlink_components(
            manifest_root,
            specs_root=specs_root,
            context="research-family ownership manifest directory",
        )
        for manifest_path in sorted(manifest_root.glob("*.json")):
            _reject_symlink_components(
                manifest_path,
                specs_root=specs_root,
                context="research-family ownership manifest",
            )
            payload = _load_json_object(
                manifest_path,
                context="research-family ownership manifest",
            )
            _require(
                payload.get("schema_version")
                == _RESEARCH_FAMILY_MANIFEST_SCHEMA_VERSION,
                f"{manifest_path}: unsupported ownership manifest schema_version",
            )
            _require(
                payload.get("renderer_id") == _RESEARCH_FAMILY_RENDERER_ID,
                f"{manifest_path}: unsupported ownership manifest renderer_id",
            )
            raw_family_id = payload.get("family_id")
            _require(
                isinstance(raw_family_id, str) and bool(raw_family_id),
                f"{manifest_path}: family_id must be a non-empty string",
            )
            family_id = cast(str, raw_family_id)
            _require(
                manifest_path.name == f"{family_id}.json",
                f"{manifest_path}: ownership manifest file name must match family_id",
            )
            raw_source_fingerprint = payload.get("source_fingerprint")
            _require(
                isinstance(raw_source_fingerprint, str)
                and len(raw_source_fingerprint) == 64,
                f"{manifest_path}: source_fingerprint must be a hex digest string",
            )
            _validate_research_family_source_fingerprint(
                family_id=family_id,
                expected_fingerprint=cast(str, raw_source_fingerprint),
                specs_root=specs_root,
                manifest_path=manifest_path,
            )
            raw_outputs = payload.get("outputs")
            _require(
                isinstance(raw_outputs, list),
                f"{manifest_path}: outputs must be a list",
            )
            output_paths = {
                _validate_generated_output_record(
                    raw_output,
                    family_id=family_id,
                    specs_root=specs_root,
                    manifest_path=manifest_path,
                )
                for raw_output in cast(list[object], raw_outputs)
            }
            _require(
                len(output_paths) == len(cast(list[object], raw_outputs)),
                f"{manifest_path}: outputs must not contain duplicate paths",
            )
            _require(
                family_id not in owned_paths_by_family,
                f"{manifest_path}: duplicate ownership manifest for family_id '{family_id}'",
            )
            owned_paths_by_family[family_id] = output_paths

    for family in _GENERATED_SPEC_FAMILIES:
        generated_root = specs_root / family / "generated"
        if not generated_root.exists():
            continue
        _reject_symlink_components(
            generated_root,
            specs_root=specs_root,
            context=f"generated spec family directory '{family}'",
        )
        for family_dir in sorted(generated_root.iterdir()):
            if family_dir.is_symlink():
                raise SpecValidationError(
                    f"generated research-family directory must not be a symlink: {family_dir}"
                )
            if not family_dir.is_dir():
                continue
            family_id = family_dir.name
            existing_yaml_paths = _generated_yaml_paths_for_family(
                specs_root=specs_root,
                family=family,
                family_id=family_id,
            )
            if not existing_yaml_paths:
                continue
            owned_paths = owned_paths_by_family.get(family_id)
            _require(
                owned_paths is not None,
                "generated YAML exists without a research-family ownership manifest: "
                + ", ".join(
                    sorted(
                        path.relative_to(specs_root).as_posix()
                        for path in existing_yaml_paths
                    )
                ),
            )
            assert owned_paths is not None
            unowned_paths = existing_yaml_paths - owned_paths
            _require(
                not unowned_paths,
                "generated YAML exists outside its ownership manifest: "
                + ", ".join(
                    sorted(
                        path.relative_to(specs_root).as_posix()
                        for path in unowned_paths
                    )
                ),
            )


def task_requires_labels(task: TaskSpec) -> bool:
    """Return whether a task contract requires a resolved label view."""

    return task.supervision_mode != "unsupervised" and task.label_role != "none"


def _validate_dataset_alignment(
    loaded_specs: LoadedSpecSet,
) -> None:
    """Validate cross-spec references anchored directly to dataset contracts."""

    for label in loaded_specs.labels.values():
        dataset = loaded_specs.datasets.get(label.dataset_id)
        if dataset is None:
            raise SpecValidationError(
                f"label '{label.label_view_id}' references missing dataset '{label.dataset_id}'"
            )
        _require(
            label.export_id in dataset.export_ids,
            f"label '{label.label_view_id}' references unknown export_id '{label.export_id}'",
        )
    for review_queue in loaded_specs.review_queues.values():
        _require(
            review_queue.dataset_id in loaded_specs.datasets,
            f"review queue '{review_queue.review_queue_id}' references missing dataset '{review_queue.dataset_id}'",
        )
        label = loaded_specs.labels.get(review_queue.label_view_id)
        if label is None:
            raise SpecValidationError(
                f"review queue '{review_queue.review_queue_id}' references missing label view '{review_queue.label_view_id}'"
            )
        _require(
            label.dataset_id == review_queue.dataset_id,
            f"review queue '{review_queue.review_queue_id}' does not match label dataset",
        )
        label_output_columns = {column.name for column in label.output_columns}
        missing_selection_fields = sorted(
            {
                rule.field
                for rule in review_queue.selection
                if rule.field not in label_output_columns
            }
        )
        _require(
            not missing_selection_fields,
            f"review queue '{review_queue.review_queue_id}' references missing selection fields on label view '{review_queue.label_view_id}': {missing_selection_fields}",
        )
        missing_priority_fields = sorted(
            {
                rule.field
                for rule in review_queue.priority_order
                if rule.field not in label_output_columns
            }
        )
        _require(
            not missing_priority_fields,
            f"review queue '{review_queue.review_queue_id}' references missing priority fields on label view '{review_queue.label_view_id}': {missing_priority_fields}",
        )
        missing_summary_fields = sorted(
            set(review_queue.summary_fields) - label_output_columns
        )
        _require(
            not missing_summary_fields,
            f"review queue '{review_queue.review_queue_id}' references missing summary fields on label view '{review_queue.label_view_id}': {missing_summary_fields}",
        )
    for split in loaded_specs.splits.values():
        dataset = loaded_specs.datasets.get(split.dataset_id)
        if dataset is None:
            raise SpecValidationError(
                f"split '{split.split_id}' references missing dataset '{split.dataset_id}'"
            )
        _require(
            split.export_id in dataset.export_ids,
            f"split '{split.split_id}' references unknown export_id '{split.export_id}'",
        )
        if split.label_view_id is not None:
            label = loaded_specs.labels.get(split.label_view_id)
            _require(
                label is not None,
                f"split '{split.split_id}' references missing label view '{split.label_view_id}'",
            )
            label = cast(LabelSpec, label)
            _require(
                label.dataset_id == split.dataset_id,
                f"split '{split.split_id}' references label view '{split.label_view_id}' from a different dataset",
            )
            _require(
                label.export_id == split.export_id,
                f"split '{split.split_id}' references label view '{split.label_view_id}' from a different export",
            )
            missing_stratify_fields = sorted(
                set(split.stratify_fields)
                - {column.name for column in label.output_columns}
            )
            _require(
                not missing_stratify_fields,
                f"split '{split.split_id}' references missing stratify fields on label view '{split.label_view_id}': {missing_stratify_fields}",
            )
        else:
            _require(
                not split.stratify_fields,
                f"split '{split.split_id}' declares stratify_fields without a label_view_id",
            )
    for feature in loaded_specs.features.values():
        dataset = loaded_specs.datasets.get(feature.dataset_id)
        if dataset is None:
            raise SpecValidationError(
                f"feature frame '{feature.feature_frame_id}' references missing dataset '{feature.dataset_id}'"
            )
        _require(
            feature.export_id in dataset.export_ids,
            f"feature frame '{feature.feature_frame_id}' references unknown export_id '{feature.export_id}'",
        )
        for representation_id in feature.representation_ids:
            _require(
                representation_id in dataset.representation_ids,
                f"feature frame '{feature.feature_frame_id}' references unknown representation_id '{representation_id}'",
            )
        if feature.representation_ids:
            declared_sources = set(feature.representation_ids)
            missing_sources = sorted(
                {
                    feature_column.source
                    for feature_column in feature.feature_columns
                    if feature_column.source not in declared_sources
                }
            )
            _require(
                not missing_sources,
                f"feature frame '{feature.feature_frame_id}' references undeclared feature sources: {missing_sources}",
            )
    for task in loaded_specs.tasks.values():
        if task.label_view_id is not None:
            label = loaded_specs.labels.get(task.label_view_id)
            _require(
                label is not None,
                f"task '{task.task_id}' references missing label view '{task.label_view_id}'",
            )
            label = cast(LabelSpec, label)
            missing_label_fields = sorted(
                set(task.label_fields)
                - {column.name for column in label.output_columns}
            )
            _require(
                not missing_label_fields,
                f"task '{task.task_id}' references missing label fields on label view '{task.label_view_id}': {missing_label_fields}",
            )
            output_columns_by_name = {
                column.name: column for column in label.output_columns
            }
            if task.target_field is not None:
                target_column = output_columns_by_name.get(task.target_field)
                _require(
                    target_column is not None,
                    f"task '{task.task_id}' references missing target_field '{task.target_field}' on label view '{task.label_view_id}'",
                )
                assert target_column is not None
                if target_column.target_semantics is not None:
                    _require(
                        task.cutoff_minutes is not None,
                        f"task '{task.task_id}' consumes cutoff-sensitive target_field '{task.target_field}' without cutoff_minutes",
                    )
                    assert task.cutoff_minutes is not None
                    _require(
                        task.cutoff_minutes
                        == target_column.target_semantics.cutoff_minutes,
                        f"task '{task.task_id}' cutoff {task.cutoff_minutes}m does not match target_field '{task.target_field}' cutoff {target_column.target_semantics.cutoff_minutes}m",
                    )
    for task_bundle in loaded_specs.task_bundles.values():
        for task_id in task_bundle.task_ids:
            _require(
                task_id in loaded_specs.tasks,
                f"task bundle '{task_bundle.task_bundle_id}' references missing task '{task_id}'",
            )
        for head in task_bundle.heads:
            _require(
                head.task_id in loaded_specs.tasks,
                f"task bundle '{task_bundle.task_bundle_id}' references missing task '{head.task_id}'",
            )


def _collect_stage_heads(pipeline: PipelineSpec) -> dict[str, dict[str, str]]:
    """Collect output heads keyed by stage and head identifiers."""

    stage_heads: dict[str, dict[str, str]] = {}
    for node in pipeline.nodes:
        if isinstance(node, PredictionStageSpec):
            stage_heads[node.id] = {
                output_head.head_id: output_head.output_kind
                for output_head in node.output_heads
            }
        elif isinstance(node, EnsembleStageSpec):
            stage_heads[node.id] = {
                node.output_head.head_id: node.output_head.output_kind
            }
    return stage_heads


def _resolve_head_ref(
    stage_heads: dict[str, dict[str, str]],
    head_ref: HeadRef,
    *,
    pipeline_id: str,
) -> str:
    """Resolve one head reference and return its output kind."""

    heads_for_stage = stage_heads.get(head_ref.stage_id)
    if heads_for_stage is None:
        raise SpecValidationError(
            f"pipeline '{pipeline_id}' references missing stage '{head_ref.stage_id}' in head ref"
        )
    if head_ref.head_id not in heads_for_stage:
        raise SpecValidationError(
            f"pipeline '{pipeline_id}' references missing head '{head_ref.head_id}' on stage '{head_ref.stage_id}'"
        )
    return heads_for_stage[head_ref.head_id]


def topological_node_ids(pipeline: PipelineSpec) -> tuple[str, ...]:
    """Return node identifiers in topological order or raise on cycles."""

    incoming_edge_count: dict[str, int] = {node.id: 0 for node in pipeline.nodes}
    adjacency: dict[str, list[str]] = {node.id: [] for node in pipeline.nodes}

    for node in pipeline.nodes:
        for dependency_id in node.depends_on:
            incoming_edge_count[node.id] += 1
            adjacency[dependency_id].append(node.id)

    ready = deque(
        sorted(
            node_id for node_id, degree in incoming_edge_count.items() if degree == 0
        )
    )
    ordered_node_ids: list[str] = []
    while ready:
        node_id = ready.popleft()
        ordered_node_ids.append(node_id)
        for child_id in sorted(adjacency[node_id]):
            incoming_edge_count[child_id] -= 1
            if incoming_edge_count[child_id] == 0:
                ready.append(child_id)

    _require(
        len(ordered_node_ids) == len(pipeline.nodes),
        f"pipeline '{pipeline.pipeline_id}' contains a cycle",
    )
    return tuple(ordered_node_ids)


def _transitive_upstream_nodes(pipeline: PipelineSpec) -> dict[str, set[str]]:
    """Return the transitive upstream dependency closure for each node."""

    node_map = {node.id: node for node in pipeline.nodes}
    upstream_by_node: dict[str, set[str]] = {}

    def collect(node_id: str) -> set[str]:
        if node_id in upstream_by_node:
            return upstream_by_node[node_id]
        upstream: set[str] = set()
        for dependency_id in node_map[node_id].depends_on:
            upstream.add(dependency_id)
            upstream.update(collect(dependency_id))
        upstream_by_node[node_id] = upstream
        return upstream

    for node_id in node_map:
        collect(node_id)
    return upstream_by_node


def _transitive_downstream_nodes(pipeline: PipelineSpec) -> dict[str, set[str]]:
    """Return the transitive downstream dependency closure for each node."""

    adjacency: dict[str, set[str]] = {node.id: set() for node in pipeline.nodes}
    for node in pipeline.nodes:
        for dependency_id in node.depends_on:
            adjacency[dependency_id].add(node.id)

    downstream_by_node: dict[str, set[str]] = {}

    def collect(node_id: str) -> set[str]:
        if node_id in downstream_by_node:
            return downstream_by_node[node_id]
        downstream: set[str] = set()
        for child_id in adjacency[node_id]:
            downstream.add(child_id)
            downstream.update(collect(child_id))
        downstream_by_node[node_id] = downstream
        return downstream

    for node_id in adjacency:
        collect(node_id)
    return downstream_by_node


def _stage_label_columns(
    pipeline: PipelineSpec,
    node: PredictionStageSpec,
    loaded_specs: LoadedSpecSet,
) -> dict[str, LabelColumnSpec]:
    """Return the label columns that are in scope for one prediction stage."""

    label_view_ids: set[str] = set()
    if pipeline.default_label_view_id is not None:
        label_view_ids.add(pipeline.default_label_view_id)
    for output_head in node.output_heads:
        task = loaded_specs.tasks[output_head.task_id]
        if task.label_view_id is not None:
            label_view_ids.add(task.label_view_id)
    label_columns: dict[str, LabelColumnSpec] = {}
    for label_view_id in label_view_ids:
        label = loaded_specs.labels.get(label_view_id)
        if label is None:
            continue
        for column in label.output_columns:
            label_columns[column.name] = column
    return label_columns


def _stage_label_fields(
    pipeline: PipelineSpec,
    node: PredictionStageSpec,
    loaded_specs: LoadedSpecSet,
) -> set[str]:
    """Return the label fields that are in scope for one prediction stage."""

    return set(_stage_label_columns(pipeline, node, loaded_specs))


def _validate_relational_runtime_contract(
    *,
    pipeline: PipelineSpec,
    node: PredictionStageSpec,
    loaded_specs: LoadedSpecSet,
    feature: FeatureSpec,
) -> None:
    """Reject invalid shared relational declarations at spec-validation time."""

    if not node.relational_runtime_features:
        return

    base_feature_columns = {column.name for column in feature.feature_columns}
    output_tasks = [loaded_specs.tasks[head.task_id] for head in node.output_heads]
    stage_tasks_by_id = {task.task_id: task for task in output_tasks}
    stage_is_unsupervised = all(
        task.supervision_mode == "unsupervised" for task in output_tasks
    )
    label_columns = _stage_label_columns(pipeline, node, loaded_specs)
    label_fields = set(label_columns)
    declared_output_columns_by_transform: dict[str, set[str]] = {}
    all_declared_output_columns: set[str] = set()
    for transform_spec in node.relational_runtime_features:
        try:
            transform_output_columns = set(
                expanded_relational_output_column_names(transform_spec)
            )
        except ValueError as exc:
            raise SpecValidationError(
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' relational transform "
                f"'{transform_spec.transform_id}' has an invalid output contract: {exc}"
            ) from exc
        declared_output_columns_by_transform[transform_spec.transform_id] = (
            transform_output_columns
        )
        all_declared_output_columns.update(transform_output_columns)
    sibling_output_columns: set[str] = set()

    for transform_spec in node.relational_runtime_features:
        own_output_columns = declared_output_columns_by_transform[
            transform_spec.transform_id
        ]
        cross_transform_inputs = sorted(
            set(transform_spec.input_columns)
            & (all_declared_output_columns - own_output_columns)
        )
        _require(
            not cross_transform_inputs,
            f"pipeline '{pipeline.pipeline_id}' node '{node.id}' relational transform "
            f"'{transform_spec.transform_id}' cannot depend on sibling relational outputs {cross_transform_inputs}",
        )
        unresolved_inputs = sorted(
            set(transform_spec.input_columns) - base_feature_columns
        )
        _require(
            not unresolved_inputs,
            f"pipeline '{pipeline.pipeline_id}' node '{node.id}' relational transform "
            f"'{transform_spec.transform_id}' references missing input_columns {unresolved_inputs}",
        )
        output_columns = list(own_output_columns)

        base_collisions = sorted(set(output_columns) & base_feature_columns)
        _require(
            not base_collisions,
            f"pipeline '{pipeline.pipeline_id}' node '{node.id}' relational transform "
            f"'{transform_spec.transform_id}' collides with feature-frame columns {base_collisions}",
        )
        sibling_collisions = sorted(set(output_columns) & sibling_output_columns)
        _require(
            not sibling_collisions,
            f"pipeline '{pipeline.pipeline_id}' node '{node.id}' relational transform "
            f"'{transform_spec.transform_id}' collides with sibling relational outputs {sibling_collisions}",
        )
        if transform_spec.method == "kmeans_centroid_features":
            _require(
                isinstance(transform_spec.params.get("random_state"), int),
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' relational transform "
                f"'{transform_spec.transform_id}' must declare params.random_state as an int",
            )
        if transform_spec.method == "faiss_neighbor_features":
            _require(
                transform_spec.params.get("self_exclusion") is True,
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' relational transform "
                f"'{transform_spec.transform_id}' must declare params.self_exclusion=true",
            )
        invalid_output_kinds = invalid_relational_output_kinds(transform_spec)
        _require(
            not invalid_output_kinds,
            f"pipeline '{pipeline.pipeline_id}' node '{node.id}' relational transform "
            f"'{transform_spec.transform_id}' uses method '{transform_spec.method}' with "
            f"incompatible output kinds {invalid_output_kinds}",
        )
        for output_column in transform_spec.output_columns:
            if output_column.kind == "neighbor_label_ratio":
                _require(
                    not stage_is_unsupervised,
                    f"pipeline '{pipeline.pipeline_id}' node '{node.id}' relational transform "
                    f"'{transform_spec.transform_id}' cannot declare neighbor_label_ratio on an unsupervised stage",
                )
                if output_column.label_field is not None:
                    _require(
                        output_column.label_field in label_fields,
                        f"pipeline '{pipeline.pipeline_id}' node '{node.id}' relational transform "
                        f"'{transform_spec.transform_id}' references missing label field '{output_column.label_field}'",
                    )
                if output_column.target_task_id is not None:
                    target_task = stage_tasks_by_id.get(output_column.target_task_id)
                    _require(
                        target_task is not None,
                        f"pipeline '{pipeline.pipeline_id}' node '{node.id}' relational transform "
                        f"'{transform_spec.transform_id}' references missing stage task '{output_column.target_task_id}'",
                    )
                    assert target_task is not None
                    _require(
                        target_task.target_kind == "binary",
                        f"pipeline '{pipeline.pipeline_id}' node '{node.id}' relational transform "
                        f"'{transform_spec.transform_id}' requires a binary task target, got "
                        f"'{target_task.target_kind}' for '{output_column.target_task_id}'",
                    )
        if transform_spec.sidecar is not None:
            if transform_spec.sidecar.label_field:
                _require(
                    transform_spec.sidecar.label_field in label_fields,
                    f"pipeline '{pipeline.pipeline_id}' node '{node.id}' relational transform "
                    f"'{transform_spec.transform_id}' sidecar references missing label field "
                    f"'{transform_spec.sidecar.label_field}'",
                )
                if (
                    transform_spec.method == "kmeans_centroid_features"
                    and transform_spec.sidecar.kind == "cohort_report"
                ):
                    sidecar_label_column = label_columns[
                        transform_spec.sidecar.label_field
                    ]
                    _require(
                        sidecar_label_column.kind in {"binary", "flag"},
                        f"pipeline '{pipeline.pipeline_id}' node '{node.id}' relational transform "
                        f"'{transform_spec.transform_id}' K-means cohort_report only supports "
                        "binary/flag label overlays, got "
                        f"'{sidecar_label_column.kind}' for "
                        f"'{transform_spec.sidecar.label_field}'",
                    )
            if transform_spec.sidecar.target_task_id is not None:
                _require(
                    transform_spec.method == "faiss_neighbor_features",
                    f"pipeline '{pipeline.pipeline_id}' node '{node.id}' relational transform "
                    f"'{transform_spec.transform_id}' sidecar target_task_id is only supported for faiss_neighbor_features",
                )
                target_task = stage_tasks_by_id.get(
                    transform_spec.sidecar.target_task_id
                )
                _require(
                    target_task is not None,
                    f"pipeline '{pipeline.pipeline_id}' node '{node.id}' relational transform "
                    f"'{transform_spec.transform_id}' sidecar references missing stage task "
                    f"'{transform_spec.sidecar.target_task_id}'",
                )
                assert target_task is not None
                _require(
                    target_task.target_kind == "binary",
                    f"pipeline '{pipeline.pipeline_id}' node '{node.id}' relational transform "
                    f"'{transform_spec.transform_id}' sidecar requires a binary task target, got "
                    f"'{target_task.target_kind}' for '{transform_spec.sidecar.target_task_id}'",
                )
        sibling_output_columns.update(output_columns)


def _validate_pipeline_nodes(
    pipeline: PipelineSpec,
    loaded_specs: LoadedSpecSet,
) -> None:
    """Validate all node-local contracts for one pipeline."""

    dataset = loaded_specs.datasets.get(pipeline.dataset_id)
    if dataset is None:
        raise SpecValidationError(
            f"pipeline '{pipeline.pipeline_id}' references missing dataset '{pipeline.dataset_id}'"
        )
    _require(
        pipeline.export_id in dataset.export_ids,
        f"pipeline '{pipeline.pipeline_id}' references unknown export_id '{pipeline.export_id}'",
    )
    split = loaded_specs.splits.get(pipeline.split_id)
    _require(
        split is not None,
        f"pipeline '{pipeline.pipeline_id}' references missing split '{pipeline.split_id}'",
    )
    split = cast(SplitSpec, split)
    _require(
        split.dataset_id == pipeline.dataset_id,
        f"pipeline '{pipeline.pipeline_id}' references split '{pipeline.split_id}' from a different dataset",
    )
    _require(
        split.export_id == pipeline.export_id,
        f"pipeline '{pipeline.pipeline_id}' references split '{pipeline.split_id}' from a different export",
    )
    if pipeline.default_label_view_id is not None:
        label = loaded_specs.labels.get(pipeline.default_label_view_id)
        _require(
            label is not None,
            f"pipeline '{pipeline.pipeline_id}' references missing default label view '{pipeline.default_label_view_id}'",
        )
        label = cast(LabelSpec, label)
        _require(
            label.dataset_id == pipeline.dataset_id,
            f"pipeline '{pipeline.pipeline_id}' references default label view '{pipeline.default_label_view_id}' from a different dataset",
        )
        _require(
            label.export_id == pipeline.export_id,
            f"pipeline '{pipeline.pipeline_id}' references default label view '{pipeline.default_label_view_id}' from a different export",
        )

    node_ids = {node.id for node in pipeline.nodes}
    stage_heads = _collect_stage_heads(pipeline)
    upstream_by_node = _transitive_upstream_nodes(pipeline)
    decision_node_ids = {
        node.id for node in pipeline.nodes if isinstance(node, DecisionStageSpec)
    }

    for node in pipeline.nodes:
        for dependency_id in node.depends_on:
            _require(
                dependency_id in node_ids,
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' depends on missing node '{dependency_id}'",
            )
            _require(
                dependency_id != node.id,
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' cannot depend on itself",
            )

        if isinstance(node, PredictionStageSpec):
            feature = loaded_specs.features.get(node.feature_frame_id)
            _require(
                feature is not None,
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' references missing feature frame '{node.feature_frame_id}'",
            )
            _require(
                node.model_id in loaded_specs.models,
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' references missing model '{node.model_id}'",
            )
            feature = cast(FeatureSpec, feature)
            _require(
                feature.dataset_id == pipeline.dataset_id,
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' uses feature frame from a different dataset",
            )
            _require(
                feature.export_id == pipeline.export_id,
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' uses feature frame from a different export",
            )
            for output_head in node.output_heads:
                task = loaded_specs.tasks.get(output_head.task_id)
                _require(
                    task is not None,
                    f"pipeline '{pipeline.pipeline_id}' node '{node.id}' references missing task '{output_head.task_id}'",
                )
                task = cast(TaskSpec, task)
                _require(
                    task.default_output_kind == output_head.output_kind,
                    f"pipeline '{pipeline.pipeline_id}' node '{node.id}' head '{output_head.head_id}' uses output kind '{output_head.output_kind}' but task '{task.task_id}' expects '{task.default_output_kind}'",
                )
                if task.cutoff_minutes is not None:
                    _require(
                        feature.cutoff_minutes == task.cutoff_minutes,
                        f"pipeline '{pipeline.pipeline_id}' node '{node.id}' pairs feature frame '{feature.feature_frame_id}' cutoff {feature.cutoff_minutes}m with task '{task.task_id}' cutoff {task.cutoff_minutes}m",
                    )
                if task.label_view_id is not None:
                    label = loaded_specs.labels.get(task.label_view_id)
                    _require(
                        label is not None,
                        f"pipeline '{pipeline.pipeline_id}' node '{node.id}' task '{task.task_id}' references missing label view '{task.label_view_id}'",
                    )
                    label = cast(LabelSpec, label)
                    _require(
                        label.dataset_id == pipeline.dataset_id,
                        f"pipeline '{pipeline.pipeline_id}' node '{node.id}' task '{task.task_id}' uses label view from a different dataset",
                    )
                    _require(
                        label.export_id == pipeline.export_id,
                        f"pipeline '{pipeline.pipeline_id}' node '{node.id}' task '{task.task_id}' uses label view from a different export",
                    )
                if task_requires_labels(task):
                    _require(
                        task.label_view_id is not None
                        or pipeline.default_label_view_id is not None,
                        f"pipeline '{pipeline.pipeline_id}' node '{node.id}' task '{task.task_id}' requires a label view",
                    )
            _validate_relational_runtime_contract(
                pipeline=pipeline,
                node=node,
                loaded_specs=loaded_specs,
                feature=feature,
            )

        elif isinstance(node, DecisionStageSpec):
            policy = node.policy
            if isinstance(
                policy,
                (ThresholdPolicySpec, TopKPolicySpec, BudgetPolicySpec, RulePolicySpec),
            ):
                _resolve_head_ref(
                    stage_heads, policy.input_head, pipeline_id=pipeline.pipeline_id
                )
                _require(
                    policy.input_head.stage_id in upstream_by_node[node.id],
                    f"pipeline '{pipeline.pipeline_id}' node '{node.id}' references head '{policy.input_head.head_id}' on non-upstream stage '{policy.input_head.stage_id}'",
                )
            if isinstance(policy, RulePolicySpec):
                _require(
                    bool(policy.expression.strip()),
                    f"pipeline '{pipeline.pipeline_id}' node '{node.id}' has an empty rule expression",
                )

        elif isinstance(node, EnsembleStageSpec):
            _require(
                node.output_head.task_id in loaded_specs.tasks,
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' references missing ensemble task '{node.output_head.task_id}'",
            )
            input_task_ids: set[str] = set()
            input_output_kinds: set[str] = set()
            input_stage_ids: list[str] = []
            for head_ref in node.inputs:
                _require(
                    head_ref.stage_id in upstream_by_node[node.id],
                    f"pipeline '{pipeline.pipeline_id}' node '{node.id}' references head '{head_ref.head_id}' on non-upstream stage '{head_ref.stage_id}'",
                )
                input_stage_ids.append(head_ref.stage_id)
                input_output_kinds.add(
                    _resolve_head_ref(
                        stage_heads, head_ref, pipeline_id=pipeline.pipeline_id
                    )
                )
                input_stage = next(
                    candidate
                    for candidate in pipeline.nodes
                    if candidate.id == head_ref.stage_id
                )
                if isinstance(input_stage, PredictionStageSpec):
                    for output_head in input_stage.output_heads:
                        if output_head.head_id == head_ref.head_id:
                            input_task_ids.add(output_head.task_id)
                elif isinstance(input_stage, EnsembleStageSpec):
                    if input_stage.output_head.head_id == head_ref.head_id:
                        input_task_ids.add(input_stage.output_head.task_id)
            _require(
                len(input_output_kinds) == 1,
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' mixes incompatible output kinds",
            )
            _require(
                len(input_task_ids) == 1,
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' mixes incompatible task IDs",
            )
            expected_output_kind = next(iter(input_output_kinds))
            expected_task_id = next(iter(input_task_ids))
            _require(
                node.output_head.output_kind == expected_output_kind,
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' output kind does not match ensemble inputs",
            )
            _require(
                node.output_head.task_id == expected_task_id,
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' task ID does not match ensemble inputs",
            )
            if isinstance(node.policy, WeightedScoreEnsemblePolicySpec):
                _require(
                    set(node.policy.weights) == set(input_stage_ids),
                    f"pipeline '{pipeline.pipeline_id}' node '{node.id}' weighted_score policy must define one weight per input stage",
                )

        elif isinstance(node, StageEvaluatorSpec):
            _require(
                node.target_stage_id in stage_heads,
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' targets missing predictive stage '{node.target_stage_id}'",
            )
            _require(
                node.target_stage_id in upstream_by_node[node.id],
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' must depend on target stage '{node.target_stage_id}'",
            )
            if node.label_view_id is not None:
                label = loaded_specs.labels.get(node.label_view_id)
                _require(
                    label is not None,
                    f"pipeline '{pipeline.pipeline_id}' node '{node.id}' references missing label view '{node.label_view_id}'",
                )
                label = cast(LabelSpec, label)
                _require(
                    label.dataset_id == pipeline.dataset_id,
                    f"pipeline '{pipeline.pipeline_id}' node '{node.id}' uses label view from a different dataset",
                )
                _require(
                    label.export_id == pipeline.export_id,
                    f"pipeline '{pipeline.pipeline_id}' node '{node.id}' uses label view from a different export",
                )

        elif isinstance(node, PipelineEvaluatorSpec):
            upstream_evaluable_nodes = upstream_by_node[node.id] & (
                set(stage_heads) | decision_node_ids
            )
            _require(
                bool(upstream_evaluable_nodes),
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' must depend on at least one upstream predictive or decision node",
            )
        else:
            raise AssertionError(f"unhandled pipeline node type: {type(node)!r}")


def validate_pipeline_spec(
    pipeline: PipelineSpec,
    loaded_specs: LoadedSpecSet,
) -> tuple[str, ...]:
    """Validate one pipeline and return its topological node order."""

    ordered_node_ids = topological_node_ids(pipeline)
    _validate_pipeline_nodes(pipeline, loaded_specs)
    return ordered_node_ids


def validate_pipeline_execution_preflight(
    pipeline: PipelineSpec,
    loaded_specs: LoadedSpecSet,
    *,
    runtime_inputs: "PipelineRuntimeInputs",
    ml_lab_root: Path,
) -> None:
    """Reject unsupported or leakage-unsafe execution surfaces before runtime."""

    node_map = {node.id: node for node in pipeline.nodes}
    downstream_by_node = _transitive_downstream_nodes(pipeline)
    for node in pipeline.nodes:
        if not isinstance(node, PredictionStageSpec):
            continue
        model = loaded_specs.models.get(node.model_id)
        if model is None:
            raise SpecValidationError(
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' references missing model '{node.model_id}'"
            )
        _validate_model_local_preprocessing_contract(
            pipeline=pipeline,
            node=node,
            model=model,
        )
        decision_descendants = [
            descendant_id
            for descendant_id in sorted(downstream_by_node[node.id])
            if isinstance(node_map[descendant_id], DecisionStageSpec)
        ]
        if decision_descendants and node.training_policy.mode != "oof_kfold":
            raise SpecValidationError(
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' must use oof_kfold "
                f"because downstream decision filtering is leakage-sensitive "
                f"(decision descendants: {decision_descendants})"
            )
        if model.conformal is not None:
            if model.conformal.method != "split_conformal":
                raise SpecValidationError(
                    f"pipeline '{pipeline.pipeline_id}' node '{node.id}' uses unsupported "
                    f"Run 5 conformal method '{model.conformal.method}'"
                )
        if model.calibration is not None:
            if model.calibration.method != "platt":
                raise SpecValidationError(
                    f"pipeline '{pipeline.pipeline_id}' node '{node.id}' uses unsupported "
                    f"Run 5 calibration method '{model.calibration.method}'"
                )
        if model.calibration is not None or model.conformal is not None:
            if node.training_policy.mode != "oof_kfold":
                raise SpecValidationError(
                    f"pipeline '{pipeline.pipeline_id}' node '{node.id}' must use oof_kfold "
                    "when calibration or conformal wrapping is enabled"
                )
            resolved_tasks = [
                loaded_specs.tasks[head.task_id] for head in node.output_heads
            ]
            unsupported_heads = [
                task.task_id
                for task in resolved_tasks
                if task.default_output_kind != "binary_score"
                or task.supervision_mode == "unsupervised"
            ]
            if unsupported_heads:
                raise SpecValidationError(
                    f"pipeline '{pipeline.pipeline_id}' node '{node.id}' uses wrappers on "
                    "heads that are unsupported in Run 5: "
                    + ", ".join(sorted(unsupported_heads))
                )
        resolved_feature_frame = runtime_inputs.feature_frames.get(
            node.feature_frame_id
        )
        if resolved_feature_frame is None:
            raise SpecValidationError(
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' is missing resolved feature frame '{node.feature_frame_id}'"
            )
        _validate_stage_preprocessing_compatibility(
            pipeline=pipeline,
            node=node,
            model=model,
            resolved_feature_frame=resolved_feature_frame,
            ml_lab_root=ml_lab_root,
        )
        _validate_relational_runtime_execution_preflight(
            pipeline=pipeline,
            node=node,
            resolved_feature_frame=resolved_feature_frame,
            ml_lab_root=ml_lab_root,
        )


def _validate_model_local_preprocessing_contract(
    *,
    pipeline: PipelineSpec,
    node: PredictionStageSpec,
    model: ModelSpec,
) -> None:
    """Reject model specs that try to smuggle preprocessing outside the feature contract."""

    reserved_keys = sorted(
        key for key in model.params if key in _RESERVED_MODEL_PREPROCESSING_KEYS
    )
    if reserved_keys:
        raise SpecValidationError(
            f"pipeline '{pipeline.pipeline_id}' node '{node.id}' declares hidden model-local preprocessing keys: {reserved_keys}"
        )


def _non_numeric_feature_columns(
    resolved_feature_frame: "ResolvedFeatureFrame",
    *,
    ml_lab_root: Path,
) -> list[str]:
    """Return any feature columns whose emitted payload is non-numeric."""

    from dev.ml_lab.lib.runtime_inputs import load_feature_frame

    feature_frame = load_feature_frame(
        dataset_id=resolved_feature_frame.manifest.dataset_id,
        feature_frame_id=resolved_feature_frame.manifest.feature_frame_id,
        ml_lab_root=ml_lab_root,
    )
    return sorted(
        column_name
        for column_name in resolved_feature_frame.manifest.feature_columns
        if not pd.api.types.is_numeric_dtype(feature_frame[column_name])
    )


def _validate_stage_preprocessing_compatibility(
    *,
    pipeline: PipelineSpec,
    node: PredictionStageSpec,
    model: ModelSpec,
    resolved_feature_frame: "ResolvedFeatureFrame",
    ml_lab_root: Path,
) -> None:
    """Reject incompatible preprocessing/model-family combinations using artifact truth."""

    preprocessing = resolved_feature_frame.spec.preprocessing
    missing_columns = sorted(resolved_feature_frame.columns_with_missing)
    if model.family == "logistic_regression" and not preprocessing.normalize:
        raise SpecValidationError(
            f"pipeline '{pipeline.pipeline_id}' node '{node.id}' must use normalize=true "
            "with model family 'logistic_regression' in v1"
        )
    if (
        preprocessing.imputation == "none"
        and missing_columns
        and model.family not in _NATIVE_MISSING_SAFE_MODEL_FAMILIES
    ):
        raise SpecValidationError(
            f"pipeline '{pipeline.pipeline_id}' node '{node.id}' cannot use imputation 'none' "
            f"with model family '{model.family}' because the feature artifact still has missing values "
            f"in columns {missing_columns}"
        )

    if preprocessing.normalize:
        if model.family not in _NORMALIZATION_COMPATIBLE_MODEL_FAMILIES:
            raise SpecValidationError(
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' uses unsupported "
                f"normalize=true with model family '{model.family}'"
            )
        non_numeric_columns = _non_numeric_feature_columns(
            resolved_feature_frame,
            ml_lab_root=ml_lab_root,
        )
        if non_numeric_columns:
            raise SpecValidationError(
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' cannot use normalize=true "
                f"with non-numeric feature columns {non_numeric_columns}"
            )
        if preprocessing.imputation == "none" and missing_columns:
            raise SpecValidationError(
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' cannot use normalize=true "
                f"while missing values remain in columns {missing_columns}"
            )

    resolved_preprocessing_contract(preprocessing)


def _validate_relational_runtime_execution_preflight(
    *,
    pipeline: PipelineSpec,
    node: PredictionStageSpec,
    resolved_feature_frame: "ResolvedFeatureFrame",
    ml_lab_root: Path,
) -> None:
    """Reject relational inputs that stay non-numeric or unresolved at runtime."""

    if not node.relational_runtime_features:
        return

    from dev.ml_lab.lib.runtime_inputs import load_feature_frame

    feature_frame = load_feature_frame(
        dataset_id=resolved_feature_frame.manifest.dataset_id,
        feature_frame_id=resolved_feature_frame.manifest.feature_frame_id,
        ml_lab_root=ml_lab_root,
    )
    preprocessing = resolved_feature_frame.spec.preprocessing
    for transform_spec in node.relational_runtime_features:
        missing_columns = sorted(
            set(transform_spec.input_columns) - set(feature_frame.columns)
        )
        _require(
            not missing_columns,
            f"pipeline '{pipeline.pipeline_id}' node '{node.id}' relational transform "
            f"'{transform_spec.transform_id}' is missing runtime input columns {missing_columns}",
        )
        non_numeric_columns = sorted(
            column_name
            for column_name in transform_spec.input_columns
            if not pd.api.types.is_numeric_dtype(feature_frame[column_name])
        )
        _require(
            not non_numeric_columns,
            f"pipeline '{pipeline.pipeline_id}' node '{node.id}' relational transform "
            f"'{transform_spec.transform_id}' cannot use non-numeric columns {non_numeric_columns}",
        )
        unresolved_missing_columns = sorted(
            column_name
            for column_name in transform_spec.input_columns
            if bool(feature_frame[column_name].isna().any())
        )
        if (
            unresolved_missing_columns
            and preprocessing.imputation == "none"
            and transform_spec.method != "faiss_neighbor_features"
        ):
            raise SpecValidationError(
                f"pipeline '{pipeline.pipeline_id}' node '{node.id}' relational transform "
                f"'{transform_spec.transform_id}' leaves missing values unresolved after preprocessing "
                f"in columns {unresolved_missing_columns}"
            )


def _validate_pipelines(loaded_specs: LoadedSpecSet) -> None:
    """Validate all pipeline-level references and DAG rules."""

    for pipeline in loaded_specs.pipelines.values():
        validate_pipeline_spec(pipeline, loaded_specs)


def _validate_policy_validation_contracts(loaded_specs: LoadedSpecSet) -> None:
    """Validate frozen policy-validation contract references."""

    for contract_id, contract in loaded_specs.policy_validation_contracts.items():
        dataset = loaded_specs.datasets.get(contract.dataset.dataset_id)
        _require(
            dataset is not None,
            f"policy-validation contract '{contract_id}' references missing dataset "
            f"'{contract.dataset.dataset_id}'",
        )
        assert dataset is not None
        for export_id in contract.dataset.export_ids:
            _require(
                export_id in dataset.export_ids,
                f"policy-validation contract '{contract_id}' references unknown "
                f"export_id '{export_id}' for dataset '{contract.dataset.dataset_id}'",
            )

        required_columns = set(contract.score_surface.required_columns)
        for join_key in contract.score_surface.join_keys:
            _require(
                join_key in required_columns,
                f"policy-validation contract '{contract_id}' join key '{join_key}' "
                "must be present in score_surface.required_columns",
            )

        outcome_roles = {outcome.role for outcome in contract.outcomes}
        _require(
            "primary" in outcome_roles,
            f"policy-validation contract '{contract_id}' must declare a primary outcome",
        )

        for stage in contract.prerequisite_stages:
            if stage.stage_kind == "hard_gate_rule_set":
                assert stage.ref_id is not None
                _require(
                    stage.ref_id in loaded_specs.hard_gate_rule_sets,
                    f"policy-validation contract '{contract_id}' references missing "
                    f"hard-gate rule set '{stage.ref_id}'",
                )
            if stage.stage_kind == "decision_stack":
                assert stage.ref_id is not None
                _require(
                    stage.ref_id in loaded_specs.decision_stacks,
                    f"policy-validation contract '{contract_id}' references missing "
                    f"decision stack '{stage.ref_id}'",
                )

        if contract.policy is not None:
            selection_columns = set(
                selection_rule_columns(contract.policy.selection_rule)
            )
            required_policy_columns = set(contract.policy.required_score_columns)
            missing_selection_columns = sorted(selection_columns - required_columns)
            _require(
                not missing_selection_columns,
                f"policy-validation contract '{contract_id}' selection rule references "
                f"missing score-surface columns: {missing_selection_columns}",
            )
            missing_required_columns = sorted(
                required_policy_columns - required_columns
            )
            _require(
                not missing_required_columns,
                f"policy-validation contract '{contract_id}' policy requires missing "
                f"score-surface columns: {missing_required_columns}",
            )
            _require(
                selection_columns.issubset(required_policy_columns),
                f"policy-validation contract '{contract_id}' policy required_score_columns "
                "must include every selection-rule column",
            )
            if contract.policy.production_eligibility == "fresh_validation_candidate":
                _require(
                    contract.policy.no_pull_f_tuning,
                    f"policy-validation contract '{contract_id}' fresh-validation "
                    "candidates must forbid Pull F tuning",
                )

        if contract.suite is not None:
            for policy_contract_id in contract.suite.policy_contract_ids:
                policy_contract = loaded_specs.policy_validation_contracts.get(
                    policy_contract_id
                )
                _require(
                    policy_contract is not None,
                    f"policy-validation suite '{contract_id}' references missing "
                    f"policy contract '{policy_contract_id}'",
                )
                assert policy_contract is not None
                _require(
                    policy_contract.contract_kind == "buy_policy",
                    f"policy-validation suite '{contract_id}' references non-policy "
                    f"contract '{policy_contract_id}'",
                )
                _require(
                    policy_contract.dataset.dataset_id == contract.dataset.dataset_id,
                    f"policy-validation suite '{contract_id}' and policy "
                    f"'{policy_contract_id}' must use the same dataset",
                )
                _require(
                    policy_contract.dataset.export_ids == contract.dataset.export_ids,
                    f"policy-validation suite '{contract_id}' and policy "
                    f"'{policy_contract_id}' must use the same export_ids",
                )
            _require(
                contract.suite.no_tuning_on_pull_f,
                f"policy-validation suite '{contract_id}' must forbid Pull F tuning",
            )


def _validate_sweeps(loaded_specs: LoadedSpecSet) -> None:
    """Validate sweep references."""

    for sweep in loaded_specs.sweeps.values():
        _require(
            sweep.base_pipeline in loaded_specs.pipelines,
            f"sweep '{sweep.sweep_id}' references missing pipeline '{sweep.base_pipeline}'",
        )
        if sweep.comparison_baseline is not None:
            _require(
                sweep.comparison_baseline in loaded_specs.pipelines,
                f"sweep '{sweep.sweep_id}' references missing comparison baseline '{sweep.comparison_baseline}'",
            )
        variant_ids = [variant.id for variant in sweep.variants]
        _require(
            len(variant_ids) == len(set(variant_ids)),
            f"sweep '{sweep.sweep_id}' declares duplicate variant IDs",
        )


def _has_condition(
    conditions: Sequence[ReplayConditionSpec],
    *,
    field_name: str,
    comparator: str,
    value: float,
) -> bool:
    """Return whether a condition list contains one numeric comparison."""

    for condition in conditions:
        if (
            condition.field == field_name
            and condition.comparator == comparator
            and abs(condition.value - value) <= 1e-12
        ):
            return True
    return False


def _evaluate_filtered_universe_condition(
    values: pd.Series,
    *,
    condition: FilteredUniverseFilterSpec,
) -> pd.Series:
    """Return the boolean mask for one filtered-universe condition."""

    numeric_values = pd.to_numeric(values, errors="coerce")
    if condition.comparator == ">=":
        mask = numeric_values >= condition.value
    elif condition.comparator == ">":
        mask = numeric_values > condition.value
    elif condition.comparator == "<=":
        mask = numeric_values <= condition.value
    elif condition.comparator == "<":
        mask = numeric_values < condition.value
    elif condition.comparator == "==":
        mask = numeric_values == condition.value
    else:
        mask = numeric_values != condition.value
    if condition.null_policy == "exclude":
        mask = mask & numeric_values.notna()
    return mask


def _repo_relative_path(path_value: str) -> Path:
    """Return a repo-root anchored path for a spec-declared artifact path."""

    path = Path(path_value)
    if path.is_absolute():
        return path
    return REPO_ROOT / path


def _load_json_object(path: Path, *, context: str) -> dict[str, object]:
    """Load a JSON object from a required local artifact path."""

    if not path.exists():
        raise SpecValidationError(f"{context} does not exist: {path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise SpecValidationError(f"{context} must be a JSON object: {path}")
    return cast(dict[str, object], payload)


def _require_manifest_field(
    manifest: dict[str, object],
    *,
    field_name: str,
    expected_value: object,
    context: str,
) -> None:
    """Require one manifest field to match an expected replay contract value."""

    actual_value = manifest.get(field_name)
    _require(
        actual_value == expected_value,
        f"{context} field '{field_name}' expected {expected_value!r}, got {actual_value!r}",
    )


def _sha256_file(path: Path) -> str:
    """Return the sha256 digest for one local artifact file."""

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _require_columns(
    frame: pd.DataFrame,
    *,
    columns: set[str],
    context: str,
) -> None:
    """Require a dataframe to expose all columns needed for replay validation."""

    missing_columns = sorted(columns - set(frame.columns))
    _require(
        not missing_columns,
        f"{context} missing required columns: {missing_columns}",
    )


def _round_float(value: object, *, digits: int = 6) -> float | None:
    """Round one numeric value using the replay-report convention."""

    if pd.isna(value):
        return None
    if hasattr(value, "item"):
        value = value.item()
    return round(float(cast(float | int | str, value)), digits)


def _quality_metric_values(frame: pd.DataFrame) -> dict[str, float | int | None]:
    """Return the expected-result quality fields for one selected replay panel."""

    r_values = pd.to_numeric(frame["r_realizable"], errors="coerce")
    non_null = r_values.dropna()
    selected_rows = int(len(frame))
    non_null_rows = int(len(non_null))
    ge_2x_count = int((non_null >= 2.0).sum())
    capped = non_null.clip(upper=80)
    return {
        "ge_2x_count": ge_2x_count,
        "ge_2x_rate_of_all_rows": (
            _round_float(ge_2x_count / selected_rows) if selected_rows else None
        ),
        "ge_2x_rate_of_non_null": (
            _round_float(ge_2x_count / non_null_rows) if non_null_rows else None
        ),
        "median_r_realizable": (
            _round_float(non_null.median()) if non_null_rows else None
        ),
        "capped_mean_r_realizable_cap_80": (
            _round_float(capped.mean()) if non_null_rows else None
        ),
        "raw_mean_r_realizable_tail_sensitive": (
            _round_float(non_null.mean()) if non_null_rows else None
        ),
        "r_realizable_non_null_rows": non_null_rows,
        "r_realizable_null_rows": int(selected_rows - non_null_rows),
    }


def _require_expected_value(
    *,
    contract_id: str,
    result_id: str,
    field_name: str,
    actual_value: float | int | None,
    expected_value: float | int | None,
) -> None:
    """Require one recomputed replay field to match the checked-in contract."""

    if isinstance(expected_value, float) or isinstance(actual_value, float):
        _require(
            expected_value is not None
            and actual_value is not None
            and abs(float(actual_value) - float(expected_value)) <= 1e-6,
            f"replay contract '{contract_id}' expected result '{result_id}' field "
            f"'{field_name}' expected {expected_value!r}, got {actual_value!r}",
        )
        return
    _require(
        actual_value == expected_value,
        f"replay contract '{contract_id}' expected result '{result_id}' field "
        f"'{field_name}' expected {expected_value!r}, got {actual_value!r}",
    )


def _validate_expected_panel(
    *,
    contract_id: str,
    result_id: str,
    expected_panel: ExpectedReplayPanelSpec,
    denominator: pd.DataFrame,
    selected: pd.DataFrame,
) -> None:
    """Validate one expected replay panel against recomputed local parquet data."""

    denominator_rows = int(len(denominator))
    selected_rows = int(len(selected))
    panel_values: dict[str, float | int | None] = {
        "denominator_rows": denominator_rows,
        "selected_rows": selected_rows,
        "selected_rate": (
            _round_float(selected_rows / denominator_rows) if denominator_rows else None
        ),
        **_quality_metric_values(selected),
    }
    for field_name, actual_value in panel_values.items():
        expected_value = getattr(expected_panel, field_name)
        _require_expected_value(
            contract_id=contract_id,
            result_id=result_id,
            field_name=field_name,
            actual_value=actual_value,
            expected_value=expected_value,
        )


def _load_replay_joined_frame(
    contract: ReplayContractSpec,
) -> tuple[pd.DataFrame, dict[str, int]]:
    """Load and join local replay parquet artifacts for contract validation."""

    context = f"replay contract '{contract.replay_contract_id}'"
    decision_input = contract.inputs.decision_artifact
    join_contract = contract.join_contract
    if decision_input is None or join_contract is None:
        raise SpecValidationError(
            f"{context} legacy replay metrics require decision_artifact and join_contract"
        )
    predictions = pd.read_parquet(_repo_relative_path(contract.inputs.predictions.path))
    labels = pd.read_parquet(_repo_relative_path(contract.inputs.labels.path))
    features = pd.read_parquet(_repo_relative_path(contract.inputs.features.path))
    decisions = pd.read_parquet(_repo_relative_path(decision_input.path))

    join_key = contract.inputs.predictions.join_key
    _require(
        contract.inputs.labels.join_key == join_key
        and contract.inputs.features.join_key == join_key,
        f"{context} input join keys must all match",
    )
    score_column = contract.inputs.predictions.score_column
    replay_alias = contract.inputs.features.replay_alias
    entry_liquidity_column = contract.inputs.features.entry_liquidity_source_column

    _require_columns(
        predictions,
        columns={join_key, score_column, "split", "prediction_role"},
        context=f"{context} predictions parquet",
    )
    label_columns = {
        join_key,
        "label_spec_id",
        contract.inputs.labels.primary_outcome,
        *contract.inputs.labels.weak_label_sidecars,
        *contract.inputs.labels.realizability_fields,
    }
    _require_columns(
        labels,
        columns=label_columns,
        context=f"{context} labels parquet",
    )
    _require_columns(
        features,
        columns={join_key, "split", entry_liquidity_column},
        context=f"{context} features parquet",
    )
    _require_columns(
        decisions,
        columns={join_key, "selected"},
        context=f"{context} decisions parquet",
    )

    duplicate_counts = {
        "predictions": int(predictions[join_key].duplicated().sum()),
        "labels": int(labels[join_key].duplicated().sum()),
        "features": int(features[join_key].duplicated().sum()),
        "decisions": int(decisions[join_key].duplicated().sum()),
    }
    label_subset = labels.loc[:, sorted(label_columns)]
    feature_subset = features.loc[
        :, [join_key, "split", entry_liquidity_column]
    ].rename(columns={"split": "feature_split", entry_liquidity_column: replay_alias})
    try:
        joined = predictions.merge(
            label_subset,
            on=join_key,
            how="left",
            validate="one_to_one",
        )
        joined = joined.merge(
            feature_subset,
            on=join_key,
            how="left",
            validate="one_to_one",
        )
    except ValueError as exc:
        raise SpecValidationError(
            f"{context} one-to-one replay join failed: {exc}"
        ) from exc

    decision_check = decisions.loc[:, [join_key, "selected"]].merge(
        joined.loc[:, [join_key, score_column]],
        on=join_key,
        how="left",
    )
    research_threshold = contract.thresholds["research_anchor"]
    selected_by_score = (
        pd.to_numeric(decision_check[score_column], errors="coerce")
        >= research_threshold.value
    )
    decision_mismatches = int(
        (decision_check["selected"].astype(bool) != selected_by_score).sum()
    )

    min_liq_values = pd.to_numeric(
        joined["min_liq_threshold_used"], errors="coerce"
    ).dropna()
    min_liq_mismatch_count = int(
        (min_liq_values != join_contract.expected_min_liq_threshold_used).sum()
    )
    join_checks = {
        "joined_rows": int(len(joined)),
        "missing_label_rows": int(joined["label_spec_id"].isna().sum()),
        "missing_entry_liquidity_rows": int(joined[replay_alias].isna().sum()),
        "decision_mismatches": decision_mismatches,
        "min_liq_mismatch_count": min_liq_mismatch_count,
        "min_liq_non_null_rows": int(len(min_liq_values)),
        **{f"{name}_duplicate_rows": count for name, count in duplicate_counts.items()},
    }

    _require(
        int(len(predictions)) == contract.inputs.predictions.expected_rows,
        f"{context} predictions row count drifted from expected_rows",
    )
    _require(
        int(len(features)) == contract.inputs.features.expected_rows,
        f"{context} features row count drifted from expected_rows",
    )
    return joined, join_checks


def _validate_replay_metrics(contract: ReplayContractSpec) -> None:
    """Recompute source-artifact replay metrics and compare with the contract."""

    context = f"replay contract '{contract.replay_contract_id}'"
    join_contract = contract.join_contract
    if join_contract is None:
        raise SpecValidationError(f"{context} is missing join_contract")
    joined, join_checks = _load_replay_joined_frame(contract)
    expected_duplicate_pool_rows = join_contract.expected_duplicate_pool_rows
    for input_name in ("predictions", "labels", "features", "decisions"):
        actual_duplicate_rows = join_checks[f"{input_name}_duplicate_rows"]
        _require(
            actual_duplicate_rows == expected_duplicate_pool_rows,
            f"{context} {input_name} duplicate rows expected "
            f"{expected_duplicate_pool_rows}, got {actual_duplicate_rows}",
        )
    for field_name, expected_value in {
        "joined_rows": join_contract.expected_joined_rows,
        "missing_label_rows": join_contract.expected_missing_label_rows,
        "missing_entry_liquidity_rows": (
            join_contract.expected_missing_entry_liquidity_rows
        ),
        "decision_mismatches": (
            join_contract.expected_decision_selected_mismatches_at_research_threshold
        ),
        "min_liq_mismatch_count": 0,
        "min_liq_non_null_rows": join_contract.expected_joined_rows,
    }.items():
        _require(
            join_checks[field_name] == expected_value,
            f"{context} join contract field '{field_name}' expected "
            f"{expected_value}, got {join_checks[field_name]}",
        )

    score_column = contract.inputs.predictions.score_column
    entry_liquidity_alias = contract.inputs.features.replay_alias
    research_threshold = contract.thresholds["research_anchor"].value
    runtime_threshold = contract.thresholds["runtime_singleton"].value
    _validate_expected_panel(
        contract_id=contract.replay_contract_id,
        result_id="research_anchor",
        expected_panel=contract.expected_results["research_anchor"],
        denominator=joined,
        selected=joined.loc[joined[score_column] >= research_threshold].copy(),
    )
    _validate_expected_panel(
        contract_id=contract.replay_contract_id,
        result_id="runtime_singleton",
        expected_panel=contract.expected_results["runtime_singleton"],
        denominator=joined,
        selected=joined.loc[joined[score_column] >= runtime_threshold].copy(),
    )
    _validate_expected_panel(
        contract_id=contract.replay_contract_id,
        result_id="live_buy_eligibility",
        expected_panel=contract.expected_results["live_buy_eligibility"],
        denominator=joined,
        selected=joined.loc[
            (joined[score_column] >= runtime_threshold)
            & (joined[entry_liquidity_alias] >= 5000)
        ].copy(),
    )


def _validate_threshold_replay_panel(
    *,
    contract_id: str,
    result_id: str,
    split_name: str,
    expected_panel: ThresholdReplayPanelSpec,
    denominator: pd.DataFrame,
    selected: pd.DataFrame,
) -> None:
    """Validate one threshold-gate replay panel against recomputed local data."""

    denominator_rows = int(len(denominator))
    r_values = pd.to_numeric(denominator["r_realizable"], errors="coerce")
    non_null_denominator_rows = int(r_values.notna().sum())
    selected_r_values = pd.to_numeric(selected["r_realizable"], errors="coerce")
    selected_non_null = selected_r_values.dropna()
    selected_rows = int(len(selected))
    selected_rows_non_null = int(len(selected_non_null))
    primary_positive_rows_selected = int((selected_non_null >= 4.0).sum())
    ge_2x_count = int((selected_non_null >= 2.0).sum())
    capped = selected_non_null.clip(upper=80)
    panel_values: dict[str, float | int | None] = {
        "denominator_rows": denominator_rows,
        "non_null_denominator_rows": non_null_denominator_rows,
        "null_rows_excluded": int(denominator_rows - non_null_denominator_rows),
        "selected_rows": selected_rows,
        "selected_rows_non_null": selected_rows_non_null,
        "selected_rate": (
            _round_float(selected_rows / denominator_rows) if denominator_rows else None
        ),
        "selected_rate_of_non_null_rows": (
            _round_float(selected_rows_non_null / non_null_denominator_rows)
            if non_null_denominator_rows
            else None
        ),
        "primary_positive_rows_selected": primary_positive_rows_selected,
        "primary_positive_rate_of_selected_rows": (
            _round_float(primary_positive_rows_selected / selected_rows_non_null)
            if selected_rows_non_null
            else None
        ),
        "ge_2x_count": ge_2x_count,
        "ge_2x_rate_of_selected_rows": (
            _round_float(ge_2x_count / selected_rows) if selected_rows else None
        ),
        "median_r_realizable": (
            _round_float(selected_non_null.median()) if selected_rows_non_null else None
        ),
        "cap80_mean_r_realizable": (
            _round_float(capped.mean()) if selected_rows_non_null else None
        ),
        "raw_mean_r_realizable": (
            _round_float(selected_non_null.mean()) if selected_rows_non_null else None
        ),
    }
    result_key = f"{result_id}.{split_name}"
    for field_name, actual_value in panel_values.items():
        expected_value = getattr(expected_panel, field_name)
        _require_expected_value(
            contract_id=contract_id,
            result_id=result_key,
            field_name=field_name,
            actual_value=actual_value,
            expected_value=expected_value,
        )


def _load_threshold_gate_replay_joined_frame(
    contract: ReplayContractSpec,
) -> pd.DataFrame:
    """Load and join local threshold-gate replay inputs."""

    context = f"replay contract '{contract.replay_contract_id}'"
    predictions = pd.read_parquet(_repo_relative_path(contract.inputs.predictions.path))
    labels = pd.read_parquet(_repo_relative_path(contract.inputs.labels.path))
    features = pd.read_parquet(_repo_relative_path(contract.inputs.features.path))

    join_key = contract.inputs.predictions.join_key
    _require(
        contract.inputs.labels.join_key == join_key
        and contract.inputs.features.join_key == join_key,
        f"{context} input join keys must all match",
    )
    score_column = contract.inputs.predictions.score_column
    entry_liquidity_column = contract.inputs.features.entry_liquidity_source_column
    primary_outcome = contract.inputs.labels.primary_outcome
    label_columns = {join_key, "label_spec_id", primary_outcome}

    _require_columns(
        predictions,
        columns={join_key, score_column, "split", "prediction_role"},
        context=f"{context} predictions parquet",
    )
    _require_columns(
        labels,
        columns=label_columns,
        context=f"{context} labels parquet",
    )
    _require_columns(
        features,
        columns={join_key, "split", entry_liquidity_column},
        context=f"{context} features parquet",
    )

    duplicate_counts = {
        "predictions": int(predictions[join_key].duplicated().sum()),
        "labels": int(labels[join_key].duplicated().sum()),
        "features": int(features[join_key].duplicated().sum()),
    }
    for input_name, duplicate_rows in duplicate_counts.items():
        _require(
            duplicate_rows == 0,
            f"{context} {input_name} parquet has duplicate join keys",
        )

    label_subset = labels.loc[:, sorted(label_columns)]
    feature_subset = features.loc[
        :, [join_key, "split", entry_liquidity_column]
    ].rename(columns={"split": "feature_split"})
    try:
        joined = predictions.merge(
            label_subset,
            on=join_key,
            how="left",
            validate="one_to_one",
        )
        joined = joined.merge(
            feature_subset,
            on=join_key,
            how="left",
            validate="one_to_one",
        )
    except ValueError as exc:
        raise SpecValidationError(
            f"{context} one-to-one threshold replay join failed: {exc}"
        ) from exc

    _require(
        int(len(predictions)) == contract.inputs.predictions.expected_rows,
        f"{context} predictions row count drifted from expected_rows",
    )
    _require(
        int(len(features)) == contract.inputs.features.expected_rows,
        f"{context} features row count drifted from expected_rows",
    )
    _require(
        int(joined["label_spec_id"].isna().sum()) == 0,
        f"{context} threshold replay is missing label rows after the join",
    )
    return joined


def _validate_threshold_gate_replay_metrics(
    contract: ReplayContractSpec,
    universe: FilteredUniverseSpec,
) -> None:
    """Recompute threshold-gate replay metrics and compare with the contract."""

    context = f"replay contract '{contract.replay_contract_id}'"
    joined = _load_threshold_gate_replay_joined_frame(contract)
    filtered_mask = _evaluate_filtered_universe_condition(
        joined[universe.filter.field],
        condition=universe.filter,
    )
    filtered = joined.loc[filtered_mask].copy()

    filtered_input = contract.inputs.filtered_universe_spec
    if filtered_input is None:
        raise SpecValidationError(f"{context} is missing filtered_universe_spec input")
    _require(
        int(len(filtered)) == filtered_input.expected_rows,
        f"{context} filtered-universe input expected_rows drifted from recomputed rows",
    )

    partition_frames = {
        "validation": filtered.loc[filtered["split"] == "validation"].copy(),
        "test": filtered.loc[filtered["split"] == "test"].copy(),
        "all_filtered": filtered,
    }
    score_column = contract.inputs.predictions.score_column
    for result_id, result in contract.expected_results.items():
        if not isinstance(result, ThresholdReplayResultSetSpec):
            raise SpecValidationError(
                f"{context} expected result '{result_id}' is not a threshold-gate result set"
            )
        threshold = contract.thresholds[result_id].value
        panel_map = {
            "validation": result.validation,
            "test": result.test,
            "all_filtered": result.all_filtered,
        }
        for split_name, denominator in partition_frames.items():
            selected = denominator.loc[denominator[score_column] >= threshold].copy()
            _validate_threshold_replay_panel(
                contract_id=contract.replay_contract_id,
                result_id=result_id,
                split_name=split_name,
                expected_panel=panel_map[split_name],
                denominator=denominator,
                selected=selected,
            )


def _validate_source_artifact_lineage(contract: ReplayContractSpec) -> None:
    """Validate source artifact manifests and input paths named by a replay contract."""

    recipe = contract.deployed_recipe
    context = f"replay contract '{contract.replay_contract_id}'"
    expected_input_paths = {
        contract.inputs.predictions.path: REPO_ROOT
        / "dev"
        / "ml_lab"
        / "artifacts"
        / "predictions"
        / recipe.source_prediction_artifact_id
        / "data"
        / "predictions.parquet",
        contract.inputs.labels.path: REPO_ROOT
        / "dev"
        / "ml_lab"
        / "datasets"
        / recipe.dataset_id
        / "labels"
        / recipe.label_view_id
        / "data"
        / "labels.parquet",
        contract.inputs.features.path: REPO_ROOT
        / "dev"
        / "ml_lab"
        / "datasets"
        / recipe.dataset_id
        / "features"
        / recipe.feature_frame_id
        / "data"
        / "features.parquet",
    }
    if contract.is_legacy_frontier_replay:
        decision_input = contract.inputs.decision_artifact
        if decision_input is None or recipe.decision_artifact_id is None:
            raise SpecValidationError(
                f"{context} legacy replay is missing decision artifact lineage"
            )
        expected_input_paths[decision_input.path] = (
            REPO_ROOT
            / "dev"
            / "ml_lab"
            / "artifacts"
            / "decisions"
            / recipe.decision_artifact_id
            / "data"
            / "decisions.parquet"
        )
        _require(
            decision_input.decision_artifact_id == recipe.decision_artifact_id,
            f"{context} decision input artifact ID does not match deployed recipe",
        )
    else:
        filtered_universe_input = contract.inputs.filtered_universe_spec
        if filtered_universe_input is None:
            raise SpecValidationError(
                f"{context} threshold-gate replay is missing filtered_universe_spec input"
            )
        expected_input_paths[filtered_universe_input.path] = (
            REPO_ROOT
            / "dev"
            / "ml_lab"
            / "specs"
            / "filtered_universes"
            / f"{recipe.filtered_universe_id}.yaml"
        )

    for input_path, expected_path in expected_input_paths.items():
        resolved_input_path = _repo_relative_path(input_path)
        _require(
            resolved_input_path == expected_path,
            f"{context} input artifact path '{input_path}' must match expected path "
            f"'{expected_path.relative_to(REPO_ROOT).as_posix()}'",
        )
        _require(
            resolved_input_path.exists(),
            f"{context} input artifact path does not exist: {input_path}",
        )

    source_model_manifest = _load_json_object(
        REPO_ROOT
        / "dev"
        / "ml_lab"
        / "artifacts"
        / "models"
        / recipe.source_model_artifact_id
        / "manifest.json",
        context=f"{context} source model manifest",
    )
    _require_manifest_field(
        source_model_manifest,
        field_name="model_artifact_id",
        expected_value=recipe.source_model_artifact_id,
        context=f"{context} source model manifest",
    )
    for field_name, expected_value in {
        "dataset_id": recipe.dataset_id,
        "export_id": recipe.export_id,
        "feature_frame_id": recipe.feature_frame_id,
        "label_view_id": recipe.label_view_id,
        "model_id": recipe.model_id,
        "split_id": recipe.split_id,
        "source_run_id": recipe.source_run_id,
    }.items():
        _require_manifest_field(
            source_model_manifest,
            field_name=field_name,
            expected_value=expected_value,
            context=f"{context} source model manifest",
        )

    source_prediction_manifest = _load_json_object(
        REPO_ROOT
        / "dev"
        / "ml_lab"
        / "artifacts"
        / "predictions"
        / recipe.source_prediction_artifact_id
        / "manifest.json",
        context=f"{context} source prediction manifest",
    )
    for field_name, expected_value in {
        "prediction_artifact_id": recipe.source_prediction_artifact_id,
        "dataset_id": recipe.dataset_id,
        "export_id": recipe.export_id,
        "source_feature_frame_id": recipe.feature_frame_id,
        "source_model_artifact_id": recipe.source_model_artifact_id,
        "source_run_id": recipe.source_run_id,
        "row_count": contract.inputs.predictions.expected_rows,
    }.items():
        _require_manifest_field(
            source_prediction_manifest,
            field_name=field_name,
            expected_value=expected_value,
            context=f"{context} source prediction manifest",
        )

    if contract.is_legacy_frontier_replay:
        if recipe.decision_artifact_id is None:
            raise SpecValidationError(
                f"{context} legacy replay is missing decision_artifact_id"
            )
        decision_manifest = _load_json_object(
            REPO_ROOT
            / "dev"
            / "ml_lab"
            / "artifacts"
            / "decisions"
            / recipe.decision_artifact_id
            / "manifest.json",
            context=f"{context} decision manifest",
        )
        research_threshold = contract.thresholds["research_anchor"]
        research_contract = (
            f"{research_threshold.field} {research_threshold.comparator} "
            f"{research_threshold.value:g}"
        )
        for field_name, expected_value in {
            "decision_artifact_id": recipe.decision_artifact_id,
            "dataset_id": recipe.dataset_id,
            "export_id": recipe.export_id,
            "source_prediction_artifact_id": recipe.source_prediction_artifact_id,
            "source_run_id": recipe.source_run_id,
            "row_count": contract.inputs.predictions.expected_rows,
            "selected_population_contract": research_contract,
        }.items():
            _require_manifest_field(
                decision_manifest,
                field_name=field_name,
                expected_value=expected_value,
                context=f"{context} decision manifest",
            )


def _validate_runtime_artifact_lineage(contract: ReplayContractSpec) -> None:
    """Validate runtime artifact files and payload lineage for one replay contract."""

    recipe = contract.deployed_recipe
    context = f"replay contract '{contract.replay_contract_id}'"
    artifact_specs = [
        contract.runtime_artifacts.model,
        contract.runtime_artifacts.feature_order,
    ]
    if contract.is_legacy_frontier_replay:
        conformal_artifact = contract.runtime_artifacts.conformal
        if conformal_artifact is None:
            raise SpecValidationError(
                f"{context} legacy replay is missing conformal artifact"
            )
        artifact_specs.append(conformal_artifact)
    else:
        companion_artifact = contract.runtime_artifacts.companion
        if companion_artifact is None:
            raise SpecValidationError(
                f"{context} threshold-gate replay is missing companion artifact"
            )
        artifact_specs.append(companion_artifact)

    for artifact_spec in artifact_specs:
        artifact_context = f"{context} runtime artifact '{artifact_spec.name}'"

        if artifact_spec.name == recipe.runtime_model_artifact_name:
            _require(
                artifact_spec.source_artifact_id == recipe.source_model_artifact_id,
                f"{artifact_context} source_artifact_id does not match deployed recipe source model",
            )
        if (
            recipe.runtime_conformal_artifact_name is not None
            and artifact_spec.name == recipe.runtime_conformal_artifact_name
        ):
            _require(
                artifact_spec.source_artifact_id
                == recipe.source_prediction_artifact_id,
                f"{artifact_context} source_artifact_id does not match deployed recipe source prediction",
            )
        if (
            recipe.runtime_companion_artifact_name is not None
            and artifact_spec.name == recipe.runtime_companion_artifact_name
        ):
            _require(
                artifact_spec.source_artifact_id
                == recipe.source_prediction_artifact_id,
                f"{artifact_context} source_artifact_id does not match deployed recipe source prediction",
            )

        artifact_path = REPO_ROOT / "models" / artifact_spec.path
        _require(
            artifact_path.exists(),
            f"{artifact_context} file does not exist: {artifact_path}",
        )
        if artifact_spec.sha256 is not None:
            _require(
                _sha256_file(artifact_path) == artifact_spec.sha256,
                f"{artifact_context} sha256 does not match checked-in file",
            )
        if artifact_path.suffix == ".json":
            artifact_payload = _load_json_object(
                artifact_path,
                context=f"{artifact_context} payload",
            )
            for field_name, expected_value in {
                "companion_kind": artifact_spec.companion_kind,
                "policy_name": artifact_spec.policy_name,
                "threshold": artifact_spec.threshold,
                "positive_class_threshold": artifact_spec.positive_class_threshold,
                "negative_class_threshold": artifact_spec.negative_class_threshold,
            }.items():
                if expected_value is not None:
                    _require_manifest_field(
                        artifact_payload,
                        field_name=field_name,
                        expected_value=expected_value,
                        context=f"{artifact_context} payload",
                    )
            if (
                recipe.runtime_conformal_artifact_name is not None
                and artifact_spec.name == recipe.runtime_conformal_artifact_name
            ) or (
                recipe.runtime_companion_artifact_name is not None
                and artifact_spec.name == recipe.runtime_companion_artifact_name
            ):
                _require_manifest_field(
                    artifact_payload,
                    field_name="source_model_artifact_id",
                    expected_value=recipe.source_model_artifact_id,
                    context=f"{artifact_context} payload",
                )
                _require_manifest_field(
                    artifact_payload,
                    field_name="source_prediction_artifact_id",
                    expected_value=artifact_spec.source_artifact_id,
                    context=f"{artifact_context} payload",
                )

    staged_only_artifact = contract.runtime_artifacts.staged_only_alternate
    if staged_only_artifact is not None:
        staged_context = (
            f"{context} staged-only runtime artifact '{staged_only_artifact.name}'"
        )
        if recipe.staged_only_companion_artifact_name is not None:
            _require(
                staged_only_artifact.name == recipe.staged_only_companion_artifact_name,
                f"{staged_context} name does not match deployed recipe staged-only artifact",
            )
        _require(
            staged_only_artifact.source_artifact_id
            == recipe.source_prediction_artifact_id,
            f"{staged_context} source_artifact_id does not match deployed recipe source prediction",
        )
        artifact_path = REPO_ROOT / "models" / staged_only_artifact.path
        _require(
            artifact_path.exists(),
            f"{staged_context} file does not exist: {artifact_path}",
        )
        if staged_only_artifact.sha256 is not None:
            _require(
                _sha256_file(artifact_path) == staged_only_artifact.sha256,
                f"{staged_context} sha256 does not match checked-in file",
            )
        staged_payload = _load_json_object(
            artifact_path,
            context=f"{staged_context} payload",
        )
        for field_name, expected_value in {
            "companion_kind": staged_only_artifact.companion_kind,
            "policy_name": staged_only_artifact.policy_name,
            "threshold": staged_only_artifact.threshold,
            "source_model_artifact_id": recipe.source_model_artifact_id,
            "source_prediction_artifact_id": staged_only_artifact.source_artifact_id,
        }.items():
            if expected_value is not None:
                _require_manifest_field(
                    staged_payload,
                    field_name=field_name,
                    expected_value=expected_value,
                    context=f"{staged_context} payload",
                )


def _validate_replay_contracts(loaded_specs: LoadedSpecSet) -> None:
    """Validate replay contracts against the loaded ML lab spec tree."""

    if loaded_specs.replay_contracts:
        active_contract_ids = [
            contract_id
            for contract_id, contract in loaded_specs.replay_contracts.items()
            if contract.status == "active"
        ]
        _require(
            bool(active_contract_ids),
            "replay contracts must declare at least one active contract",
        )

    for contract in loaded_specs.replay_contracts.values():
        recipe = contract.deployed_recipe
        if contract.status == "superseded":
            superseded_by = contract.superseded_by
            _require(
                superseded_by is not None
                and superseded_by in loaded_specs.replay_contracts,
                f"replay contract '{contract.replay_contract_id}' references missing superseded_by contract '{superseded_by}'",
            )
            _require(
                superseded_by != contract.replay_contract_id,
                f"replay contract '{contract.replay_contract_id}' must not supersede itself",
            )
        dataset = loaded_specs.datasets.get(recipe.dataset_id)
        _require(
            dataset is not None,
            f"replay contract '{contract.replay_contract_id}' references missing dataset '{recipe.dataset_id}'",
        )
        _require(
            dataset is not None and recipe.export_id in dataset.export_ids,
            f"replay contract '{contract.replay_contract_id}' references unknown export_id '{recipe.export_id}'",
        )

        label = loaded_specs.labels.get(recipe.label_view_id)
        _require(
            label is not None,
            f"replay contract '{contract.replay_contract_id}' references missing label view '{recipe.label_view_id}'",
        )
        label = cast(LabelSpec, label)
        _require(
            label.dataset_id == recipe.dataset_id
            and label.export_id == recipe.export_id,
            f"replay contract '{contract.replay_contract_id}' label view lineage does not match deployed recipe",
        )

        feature = loaded_specs.features.get(recipe.feature_frame_id)
        _require(
            feature is not None,
            f"replay contract '{contract.replay_contract_id}' references missing feature frame '{recipe.feature_frame_id}'",
        )
        feature = cast(FeatureSpec, feature)
        _require(
            feature.dataset_id == recipe.dataset_id
            and feature.export_id == recipe.export_id,
            f"replay contract '{contract.replay_contract_id}' feature-frame lineage does not match deployed recipe",
        )

        split = loaded_specs.splits.get(recipe.split_id)
        _require(
            split is not None,
            f"replay contract '{contract.replay_contract_id}' references missing split '{recipe.split_id}'",
        )
        split = cast(SplitSpec, split)
        _require(
            split.dataset_id == recipe.dataset_id
            and split.export_id == recipe.export_id,
            f"replay contract '{contract.replay_contract_id}' split lineage does not match deployed recipe",
        )
        _require(
            recipe.model_id in loaded_specs.models,
            f"replay contract '{contract.replay_contract_id}' references missing model '{recipe.model_id}'",
        )

        feature_input = contract.inputs.features
        _require(
            feature_input.feature_frame_id == recipe.feature_frame_id,
            f"replay contract '{contract.replay_contract_id}' feature input does not match deployed recipe feature frame",
        )
        feature_columns = {column.name for column in feature.feature_columns}
        _require(
            feature_input.entry_liquidity_source_column in feature_columns,
            f"replay contract '{contract.replay_contract_id}' entry-liquidity source column "
            f"'{feature_input.entry_liquidity_source_column}' is missing from feature frame '{feature.feature_frame_id}'",
        )

        label_columns = {column.name for column in label.output_columns}
        label_input = contract.inputs.labels
        missing_label_fields = sorted(
            {
                label_input.primary_outcome,
                *label_input.weak_label_sidecars,
                *label_input.realizability_fields,
            }
            - label_columns
        )
        _require(
            not missing_label_fields,
            f"replay contract '{contract.replay_contract_id}' references missing label fields: {missing_label_fields}",
        )

        _require(
            contract.runtime_artifacts.model.name == recipe.runtime_model_artifact_name,
            f"replay contract '{contract.replay_contract_id}' runtime model artifact name does not match deployed recipe",
        )
        if contract.is_legacy_frontier_replay:
            conformal_artifact = contract.runtime_artifacts.conformal
            live_buy_eligibility = contract.live_buy_eligibility
            if (
                conformal_artifact is None
                or recipe.runtime_conformal_artifact_name is None
                or live_buy_eligibility is None
            ):
                raise SpecValidationError(
                    "legacy replay contract is missing conformal runtime or live-buy eligibility surface"
                )
            _require(
                conformal_artifact.name == recipe.runtime_conformal_artifact_name,
                f"replay contract '{contract.replay_contract_id}' runtime conformal artifact name does not match deployed recipe",
            )

            runtime_threshold = contract.thresholds["runtime_singleton"]
            conformal_threshold = conformal_artifact.positive_class_threshold
            _require(
                conformal_threshold is not None
                and abs(runtime_threshold.value - conformal_threshold) <= 1e-12,
                f"replay contract '{contract.replay_contract_id}' runtime threshold does not match conformal artifact threshold",
            )
            _require(
                _has_condition(
                    live_buy_eligibility.conditions,
                    field_name=runtime_threshold.field,
                    comparator=runtime_threshold.comparator,
                    value=runtime_threshold.value,
                ),
                f"replay contract '{contract.replay_contract_id}' live buy eligibility is missing the runtime singleton threshold",
            )
            _require(
                _has_condition(
                    live_buy_eligibility.conditions,
                    field_name=feature_input.replay_alias,
                    comparator=">=",
                    value=5000.0,
                ),
                f"replay contract '{contract.replay_contract_id}' live buy eligibility is missing entry_liquidity_usd >= 5000",
            )
        else:
            companion_artifact = contract.runtime_artifacts.companion
            filtered_universe_input = contract.inputs.filtered_universe_spec
            if (
                companion_artifact is None
                or recipe.runtime_companion_artifact_name is None
                or filtered_universe_input is None
                or recipe.filtered_universe_id is None
            ):
                raise SpecValidationError(
                    "threshold-gate replay contract is missing companion or filtered-universe lineage"
                )
            _require(
                companion_artifact.name == recipe.runtime_companion_artifact_name,
                f"replay contract '{contract.replay_contract_id}' runtime companion artifact name does not match deployed recipe",
            )
            _require(
                companion_artifact.policy_name == recipe.promoted_policy_name,
                f"replay contract '{contract.replay_contract_id}' companion policy_name does not match deployed recipe",
            )
            canonical_threshold = contract.thresholds["canonical_policy"]
            _require(
                companion_artifact.threshold is not None
                and abs(canonical_threshold.value - companion_artifact.threshold)
                <= 1e-12,
                f"replay contract '{contract.replay_contract_id}' canonical policy threshold does not match the companion artifact",
            )
            staged_artifact = contract.runtime_artifacts.staged_only_alternate
            staged_name = recipe.staged_only_companion_artifact_name
            if staged_name is not None:
                _require(
                    staged_artifact is not None and staged_artifact.name == staged_name,
                    f"replay contract '{contract.replay_contract_id}' staged-only companion artifact name does not match deployed recipe",
                )
                staged_threshold = contract.thresholds.get("staged_sharper_alternate")
                _require(
                    staged_threshold is not None,
                    f"replay contract '{contract.replay_contract_id}' is missing staged_sharper_alternate threshold",
                )
                _require(
                    staged_artifact is not None
                    and staged_artifact.threshold is not None
                    and abs(staged_threshold.value - staged_artifact.threshold)
                    <= 1e-12,
                    f"replay contract '{contract.replay_contract_id}' staged-only companion threshold does not match the staged threshold",
                )
            universe = loaded_specs.filtered_universes.get(recipe.filtered_universe_id)
            _require(
                universe is not None,
                f"replay contract '{contract.replay_contract_id}' references missing filtered universe '{recipe.filtered_universe_id}'",
            )
            universe = cast(FilteredUniverseSpec, universe)
            _require(
                universe.source_lineage.dataset_id == recipe.dataset_id
                and universe.source_lineage.export_id == recipe.export_id
                and universe.source_lineage.feature_frame_id == recipe.feature_frame_id
                and universe.source_lineage.split_id == recipe.split_id,
                f"replay contract '{contract.replay_contract_id}' filtered-universe lineage does not match deployed recipe",
            )
            _require(
                universe.denominator_disclosure.total_filtered_rows
                == filtered_universe_input.expected_rows,
                f"replay contract '{contract.replay_contract_id}' filtered-universe input expected_rows drifted from the checked-in universe disclosure",
            )

        _require(
            not contract.certification_scope.render_or_production_runtime_certified,
            f"replay contract '{contract.replay_contract_id}' must not claim Render or production-runtime certification",
        )
        forbidden_boundary_flags = [
            contract.hard_boundaries.train_new_model,
            contract.hard_boundaries.deploy_or_promote_artifacts,
            contract.hard_boundaries.mutate_production_db,
            contract.hard_boundaries.mutate_render_services,
            contract.hard_boundaries.write_runtime_artifacts_or_registry_config,
            contract.hard_boundaries.change_live_runtime_gates,
        ]
        _require(
            not any(forbidden_boundary_flags),
            f"replay contract '{contract.replay_contract_id}' must keep all hard-boundary mutation flags false",
        )
        _validate_source_artifact_lineage(contract)
        _validate_runtime_artifact_lineage(contract)
        if contract.is_legacy_frontier_replay:
            _validate_replay_metrics(contract)
        else:
            _validate_threshold_gate_replay_metrics(contract, universe)


def _validate_filtered_universes(loaded_specs: LoadedSpecSet) -> None:
    """Validate filtered-universe contracts against checked-in lineage artifacts."""

    for universe in loaded_specs.filtered_universes.values():
        context = f"filtered universe '{universe.filtered_universe_id}'"
        lineage = universe.source_lineage

        dataset = loaded_specs.datasets.get(lineage.dataset_id)
        _require(
            dataset is not None,
            f"{context} references missing dataset '{lineage.dataset_id}'",
        )
        _require(
            dataset is not None and lineage.export_id in dataset.export_ids,
            f"{context} references unknown export_id '{lineage.export_id}'",
        )

        feature = loaded_specs.features.get(lineage.feature_frame_id)
        _require(
            feature is not None,
            f"{context} references missing feature frame '{lineage.feature_frame_id}'",
        )
        feature = cast(FeatureSpec, feature)
        _require(
            feature.dataset_id == lineage.dataset_id
            and feature.export_id == lineage.export_id,
            f"{context} feature-frame lineage does not match source lineage",
        )

        split = loaded_specs.splits.get(lineage.split_id)
        _require(
            split is not None,
            f"{context} references missing split '{lineage.split_id}'",
        )
        split = cast(SplitSpec, split)
        _require(
            split.dataset_id == lineage.dataset_id
            and split.export_id == lineage.export_id,
            f"{context} split lineage does not match source lineage",
        )

        feature_columns = {column.name for column in feature.feature_columns}
        _require(
            universe.filter.field in feature_columns,
            f"{context} filter field '{universe.filter.field}' is missing from "
            f"feature frame '{lineage.feature_frame_id}'",
        )

        feature_manifest = _load_json_object(
            feature_frame_manifest_path(
                lineage.dataset_id,
                lineage.feature_frame_id,
            ),
            context=f"{context} feature manifest",
        )
        _require_manifest_field(
            feature_manifest,
            field_name="artifact_fingerprint",
            expected_value=lineage.feature_frame_artifact_fingerprint,
            context=f"{context} feature manifest",
        )
        _require_manifest_field(
            feature_manifest,
            field_name="feature_frame_id",
            expected_value=lineage.feature_frame_id,
            context=f"{context} feature manifest",
        )

        split_manifest = _load_json_object(
            split_manifest_path(
                lineage.dataset_id,
                lineage.split_id,
            ),
            context=f"{context} split manifest",
        )
        _require_manifest_field(
            split_manifest,
            field_name="artifact_fingerprint",
            expected_value=lineage.split_artifact_fingerprint,
            context=f"{context} split manifest",
        )
        _require_manifest_field(
            split_manifest,
            field_name="split_id",
            expected_value=lineage.split_id,
            context=f"{context} split manifest",
        )
        _require_manifest_field(
            split_manifest,
            field_name="group_key",
            expected_value=lineage.cohort_key,
            context=f"{context} split manifest",
        )

        features = pd.read_parquet(
            feature_frame_data_path(
                lineage.dataset_id,
                lineage.feature_frame_id,
            )
        )
        split_assignments = pd.read_parquet(
            split_data_path(
                lineage.dataset_id,
                lineage.split_id,
            )
        )
        _require_columns(
            features,
            columns={lineage.cohort_key, universe.filter.field},
            context=f"{context} feature parquet",
        )
        _require_columns(
            split_assignments,
            columns={lineage.cohort_key, "split"},
            context=f"{context} split parquet",
        )

        feature_duplicates = int(features[lineage.cohort_key].duplicated().sum())
        split_duplicates = int(split_assignments[lineage.cohort_key].duplicated().sum())
        _require(
            feature_duplicates == 0,
            f"{context} feature parquet has duplicate cohort keys",
        )
        _require(
            split_duplicates == 0,
            f"{context} split parquet has duplicate cohort keys",
        )

        feature_subset = features.loc[
            :, [lineage.cohort_key, universe.filter.field]
        ].copy()
        split_subset = split_assignments.loc[:, [lineage.cohort_key, "split"]].copy()
        try:
            joined = feature_subset.merge(
                split_subset,
                on=lineage.cohort_key,
                how="inner",
                validate="one_to_one",
            )
        except ValueError as exc:
            raise SpecValidationError(
                f"{context} one-to-one feature/split join failed: {exc}"
            ) from exc

        _require(
            len(joined) == len(feature_subset) == len(split_subset),
            f"{context} feature and split artifacts do not share the same cohort membership",
        )

        source_split_counts = {
            split_name: int(count)
            for split_name, count in joined["split"].value_counts().sort_index().items()
        }
        _require(
            source_split_counts == universe.denominator_disclosure.source_split_counts,
            f"{context} source_split_counts drifted from the checked-in disclosure",
        )
        _require(
            int(len(joined)) == universe.denominator_disclosure.total_source_rows,
            f"{context} total_source_rows drifted from the checked-in disclosure",
        )

        filtered_mask = _evaluate_filtered_universe_condition(
            joined[universe.filter.field],
            condition=universe.filter,
        )
        filtered = joined.loc[filtered_mask].copy()
        filtered_split_counts = {
            split_name: int(filtered["split"].eq(split_name).sum())
            for split_name in sorted(source_split_counts)
        }
        null_filtered_rows = int(joined[universe.filter.field].isna().sum())
        _require(
            filtered_split_counts
            == universe.denominator_disclosure.filtered_split_counts,
            f"{context} filtered_split_counts drifted from the checked-in disclosure",
        )
        _require(
            int(len(filtered)) == universe.denominator_disclosure.total_filtered_rows,
            f"{context} total_filtered_rows drifted from the checked-in disclosure",
        )
        _require(
            null_filtered_rows == universe.denominator_disclosure.null_filtered_rows,
            f"{context} null_filtered_rows drifted from the checked-in disclosure",
        )

        cohort_key_values = [
            str(value) for value in filtered[lineage.cohort_key].tolist()
        ]
        expected_cohort_fingerprint = filtered_universe_cohort_fingerprint(
            cohort_key_values
        )
        _require(
            expected_cohort_fingerprint == universe.cohort_fingerprint,
            f"{context} cohort_fingerprint drifted from the checked-in disclosure",
        )

        expected_filtered_universe_fingerprint = filtered_universe_fingerprint(
            spec=universe,
            cohort_fingerprint=expected_cohort_fingerprint,
        )
        _require(
            expected_filtered_universe_fingerprint
            == universe.filtered_universe_fingerprint,
            f"{context} filtered_universe_fingerprint drifted from the checked-in disclosure",
        )


def _validate_sidecar_recipes(loaded_specs: LoadedSpecSet) -> None:
    """Validate cross-recipe invariants for loaded sidecar recipes."""

    for recipe_id, recipe in loaded_specs.sidecar_recipes.items():
        context = f"sidecar recipe '{recipe_id}'"
        _require(
            recipe.spec_id == recipe_id,
            f"{context} registry key must match sidecar_recipe_id",
        )
        output_column_names = tuple(column.name for column in recipe.output_columns)
        _require(
            len(output_column_names) == len(set(output_column_names)),
            f"{context} output_columns must be unique",
        )
        _require(
            set(output_column_names).isdisjoint(set(recipe.join_keys)),
            f"{context} output_columns must not collide with join_keys",
        )
        if recipe.target_dependency == "none":
            _require(
                recipe.fit_label_view_id is None and not recipe.fit_label_fields,
                f"{context} target_dependency='none' forbids fit label fields",
            )


def _semantic_component_contract_ids(loaded_specs: LoadedSpecSet) -> set[str]:
    """Return semantic component IDs across the loaded semantic contract family."""

    return {
        str(component.component_id)
        for contract in loaded_specs.semantic_contracts.values()
        for component in contract.components
    }


def _validate_semantic_contracts(loaded_specs: LoadedSpecSet) -> None:
    """Validate semantic component and feature contracts across spec files."""

    component_owner_by_id: dict[str, str] = {}
    duplicate_component_ids: set[str] = set()
    for contract_id, contract in loaded_specs.semantic_contracts.items():
        context = f"semantic contract '{contract_id}'"
        _require(
            contract.spec_id == contract_id,
            f"{context} registry key must match semantic_contract_id",
        )
        for component in contract.components:
            component_id = str(component.component_id)
            if component_id in component_owner_by_id:
                duplicate_component_ids.add(component_id)
            component_owner_by_id[component_id] = contract_id
            if component.sidecar_recipe_id is not None:
                recipe_id = str(component.sidecar_recipe_id)
                _require(
                    recipe_id in loaded_specs.sidecar_recipes,
                    f"{context} component '{component_id}' references missing "
                    f"sidecar recipe '{recipe_id}'",
                )

    _require(
        not duplicate_component_ids,
        "semantic component IDs must be unique across loaded contracts: "
        f"{sorted(duplicate_component_ids)}",
    )

    all_component_ids = set(component_owner_by_id)
    for contract_id, contract in loaded_specs.semantic_contracts.items():
        context = f"semantic contract '{contract_id}'"
        local_component_ids = {
            str(component.component_id) for component in contract.components
        }
        for feature in contract.features:
            source_component_id = str(feature.source_component_id)
            _require(
                source_component_id in local_component_ids
                or source_component_id in all_component_ids,
                f"{context} feature '{feature.feature_name}' references missing "
                f"source component '{source_component_id}'",
            )
            if feature.sidecar_recipe_id is not None:
                recipe_id = str(feature.sidecar_recipe_id)
                _require(
                    recipe_id in loaded_specs.sidecar_recipes,
                    f"{context} feature '{feature.feature_name}' references missing "
                    f"sidecar recipe '{recipe_id}'",
                )


def _validate_decision_stacks(loaded_specs: LoadedSpecSet) -> None:
    """Validate stack routing, terminal outcomes, and denominator accounting."""

    component_ids = _semantic_component_contract_ids(loaded_specs)
    for stack_id, stack in loaded_specs.decision_stacks.items():
        context = f"decision stack '{stack_id}'"
        _require(
            stack.spec_id == stack_id,
            f"{context} registry key must match decision_stack_id",
        )
        stage_indices = {
            str(stage.stage_id): index for index, stage in enumerate(stack.stages)
        }
        available_columns = set(stack.root_input_columns)
        known_route_targets: set[str] = set()
        declared_terminal_routes = set(stack.final_outputs.terminal_routes)

        for index, stage in enumerate(stack.stages):
            stage_id = str(stage.stage_id)
            stage_context = f"{context} stage '{stage_id}'"
            _require(
                str(stage.component_id) in component_ids,
                f"{stage_context} references missing semantic component "
                f"'{stage.component_id}'",
            )
            _validate_stage_population_source(
                stack=stack,
                stage=stage,
                stage_index=index,
                known_route_targets=known_route_targets,
                previous_stage=stack.stages[index - 1] if index else None,
                context=stage_context,
            )

            missing_inputs = sorted(
                set(stage.required_input_columns) - available_columns
            )
            _require(
                not missing_inputs,
                f"{stage_context} required input columns are not root inputs or "
                f"earlier stage outputs: {missing_inputs}",
            )

            _validate_stage_route_target(
                stack=stack,
                stage_index=index,
                stage_id=stage_id,
                pass_route=stage.route_policy.pass_route,
                pass_route_outcome=stage.route_policy.pass_route_outcome,
                stage_indices=stage_indices,
                context=stage_context,
            )
            known_route_targets.add(stage.route_policy.pass_route)

            _require(
                stage.route_policy.fail_route in declared_terminal_routes,
                f"{stage_context} fail_route '{stage.route_policy.fail_route}' is "
                "not declared in final_outputs.terminal_routes",
            )
            if stage.stage_kind == "hard_gate":
                _require(
                    stage.route_policy.default_route == "forbidden",
                    f"{stage_context} hard gates require fail-closed default_route",
                )
            _validate_stage_hard_gate_rule_sets(
                loaded_specs=loaded_specs,
                stage=stage,
                available_columns=available_columns,
                context=stage_context,
            )
            _require(
                stage.terminal_reason_column is not None,
                f"{stage_context} terminal fail routes require terminal_reason_column",
            )

            if stack.root_row_count_contract == "preserve_full_denominator":
                _require(
                    stage.denominator_accounting.mode == "preserve_full_denominator",
                    f"{stage_context} cannot use survivor-only denominator evidence "
                    "when the stack preserves the full denominator",
                )
            _validate_stage_denominator(
                stage.denominator_accounting, context=stage_context
            )
            available_columns.update(stage.emitted_columns)

        _require(
            stack.final_outputs.selected_route in known_route_targets
            or stack.final_outputs.selected_route in available_columns,
            f"{context} final_outputs.selected_route references an unknown route or "
            "stage output",
        )
        unknown_output_columns = sorted(
            set(stack.final_outputs.output_columns) - available_columns
        )
        _require(
            not unknown_output_columns,
            f"{context} final output columns reference unknown stage outputs: "
            f"{unknown_output_columns}",
        )


def _validate_hard_gate_rule_sets(loaded_specs: LoadedSpecSet) -> None:
    """Validate hard-gate rule-set registry keys and local output contracts."""

    for rule_set_id, rule_set in loaded_specs.hard_gate_rule_sets.items():
        context = f"hard-gate rule set '{rule_set_id}'"
        _require(
            rule_set.spec_id == rule_set_id,
            f"{context} registry key must match rule_set_id",
        )
        duplicate_outputs = _duplicates(rule_set.output_columns())
        _require(
            not duplicate_outputs,
            f"{context} emits duplicate output columns: {duplicate_outputs}",
        )


def _validate_stage_hard_gate_rule_sets(
    *,
    loaded_specs: LoadedSpecSet,
    stage: StackStageContract,
    available_columns: set[str],
    context: str,
) -> None:
    """Validate hard-gate rule-set references for one decision-stack stage."""

    if not stage.hard_gate_rule_set_refs:
        return
    _require(
        stage.stage_kind == "hard_gate",
        f"{context} hard_gate_rule_set_refs are valid only on hard_gate stages",
    )
    declared_inputs = set(stage.required_input_columns)
    declared_outputs = set(stage.emitted_columns)
    for rule_set_ref in stage.hard_gate_rule_set_refs:
        rule_set = loaded_specs.hard_gate_rule_sets.get(rule_set_ref)
        _require(
            rule_set is not None,
            f"{context} references missing hard-gate rule set '{rule_set_ref}'",
        )
        assert rule_set is not None
        missing_available_inputs = sorted(
            set(rule_set.input_contract.required_columns) - available_columns
        )
        _require(
            not missing_available_inputs,
            f"{context} hard-gate rule set '{rule_set_ref}' requires columns that "
            f"are not root inputs or earlier stage outputs: {missing_available_inputs}",
        )
        missing_stage_inputs = sorted(
            set(rule_set.input_contract.required_columns) - declared_inputs
        )
        _require(
            not missing_stage_inputs,
            f"{context} hard-gate rule set '{rule_set_ref}' input columns are not "
            f"declared by the stage: {missing_stage_inputs}",
        )
        missing_outputs = sorted(set(rule_set.output_columns()) - declared_outputs)
        _require(
            not missing_outputs,
            f"{context} hard-gate rule set '{rule_set_ref}' output columns are not "
            f"declared by the stage: {missing_outputs}",
        )


def _validate_stage_route_target(
    *,
    stack: DecisionStackContract,
    stage_index: int,
    stage_id: str,
    pass_route: str,
    pass_route_outcome: str,
    stage_indices: dict[str, int],
    context: str,
) -> None:
    """Validate a pass route without interpreting the stack as an executor."""

    if pass_route_outcome == "next_stage":
        _require(
            pass_route in stage_indices,
            f"{context} pass_route references unknown stage '{pass_route}'",
        )
        _require(
            stage_indices[pass_route] > stage_index,
            f"{context} pass_route must reference a later stage in V1",
        )
        return
    if pass_route_outcome == "final_candidate_set":
        _require(
            pass_route == stack.final_outputs.selected_route,
            f"{context} final candidate route '{pass_route}' must match "
            "final_outputs.selected_route",
        )
        return
    raise SpecValidationError(
        f"decision stack '{stack.decision_stack_id}' stage '{stage_id}' has "
        f"unsupported pass_route_outcome '{pass_route_outcome}'"
    )


def _validate_stage_population_source(
    *,
    stack: DecisionStackContract,
    stage: StackStageContract,
    stage_index: int,
    known_route_targets: set[str],
    previous_stage: StackStageContract | None,
    context: str,
) -> None:
    """Validate that one stage consumes an actually reachable V1 population."""

    if stage.consumes_population in {"root", "full_denominator_with_status"}:
        _require(
            stage_index == 0,
            f"{context} can consume '{stage.consumes_population}' only as the first stage",
        )
        return
    if stage.consumes_population == "named_route":
        assert stage.consumes_route is not None
        _require(
            stage.consumes_route in known_route_targets,
            f"{context} consumes unknown prior route '{stage.consumes_route}'",
        )
        return
    if stage.consumes_population == "prior_stage_pass":
        _require(stage_index > 0, f"{context} cannot consume prior_stage_pass first")
        if previous_stage is None:
            return
        _require(
            previous_stage.route_policy.pass_route_outcome == "next_stage"
            and previous_stage.route_policy.pass_route == str(stage.stage_id),
            f"{context} prior_stage_pass must be fed by the previous stage pass route",
        )
        return
    raise SpecValidationError(
        f"decision stack '{stack.decision_stack_id}' stage '{stage.stage_id}' has "
        f"unsupported consumes_population '{stage.consumes_population}'"
    )


def _validate_stage_denominator(
    denominator: DenominatorAccountingContract,
    *,
    context: str,
) -> None:
    """Require complete denominator evidence when fixture counts are supplied."""
    count_values = (
        denominator.root_row_count,
        denominator.input_count,
        denominator.pass_count,
        denominator.fail_count,
        denominator.abstain_count,
        denominator.no_score_count,
    )
    if any(count is not None for count in count_values):
        _require(
            all(count is not None for count in count_values),
            f"{context} preserve_full_denominator count reports must include "
            "root/input/pass/fail/abstain/no-score counts",
        )


def export_json_schemas(spec_root: Path) -> list[Path]:
    """Export JSON Schema files next to the spec tree."""

    schema_dir = schema_output_path(specs_root=spec_root)
    schema_dir.mkdir(parents=True, exist_ok=True)
    schema_models: dict[str, type[BaseModel]] = {
        "dataset": DatasetSpec,
        "target_recipe": TargetRecipeSpec,
        "label_source": LabelSourceSpec,
        "research_family": ResearchFamilySpec,
        "label": LabelSpec,
        "review_queue": ReviewQueueSpec,
        "split": SplitSpec,
        "feature": FeatureSpec,
        "filtered_universe": FilteredUniverseSpec,
        "task": TaskSpec,
        "task_bundle": TaskBundleSpec,
        "model": ModelSpec,
        "pipeline": PipelineSpec,
        "replay_contract": ReplayContractSpec,
        "sweep": SweepSpec,
        "sidecar_recipe": SidecarRecipeSpec,
        "semantic_contract": SemanticContractSpec,
        "decision_stack_contract": DecisionStackContract,
        "hard_gate_rule_set": HardGateRuleSetSpec,
        "policy_validation_contract": PolicyValidationContractSpec,
    }
    written_paths: list[Path] = []
    for schema_name, model_type in schema_models.items():
        output_path = schema_dir / f"{schema_name}.schema.json"
        output_path.write_text(
            json.dumps(model_type.model_json_schema(), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        written_paths.append(output_path)
    return written_paths


def validate_loaded_specs(loaded_specs: LoadedSpecSet) -> LoadedSpecSet:
    """Validate one loaded spec registry in-place and return it on success."""

    _validate_dataset_alignment(loaded_specs)
    _validate_sidecar_recipes(loaded_specs)
    _validate_semantic_contracts(loaded_specs)
    _validate_hard_gate_rule_sets(loaded_specs)
    _validate_decision_stacks(loaded_specs)
    _validate_pipelines(loaded_specs)
    _validate_policy_validation_contracts(loaded_specs)
    _validate_filtered_universes(loaded_specs)
    _validate_replay_contracts(loaded_specs)
    _validate_sweeps(loaded_specs)
    return loaded_specs


def validate_spec_tree(spec_root: Path) -> LoadedSpecSet:
    """Load, cross-check, and export the ML lab spec tree."""

    loaded_specs = load_all_specs(spec_root)
    _validate_research_family_ownership_manifests(spec_root)
    validate_loaded_specs(loaded_specs)
    export_json_schemas(spec_root)
    return loaded_specs


__all__ = [
    "SpecLoaderError",
    "SpecValidationError",
    "export_json_schemas",
    "task_requires_labels",
    "topological_node_ids",
    "validate_pipeline_execution_preflight",
    "validate_loaded_specs",
    "validate_pipeline_spec",
    "validate_spec_tree",
]
