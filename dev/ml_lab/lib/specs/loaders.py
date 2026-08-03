"""Typed loaders for the ML lab spec tree."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

import yaml  # type: ignore[import-untyped]
from pydantic import BaseModel, ValidationError

from dev.ml_lab.lib.paths import spec_family_path
from dev.ml_lab.lib.specs.datasets import DatasetSpec
from dev.ml_lab.lib.specs.decision_stacks import DecisionStackContract
from dev.ml_lab.lib.specs.features import FeatureSpec
from dev.ml_lab.lib.specs.filtered_universes import FilteredUniverseSpec
from dev.ml_lab.lib.specs.hard_gate_rule_sets import HardGateRuleSetSpec
from dev.ml_lab.lib.specs.labels import LabelSpec
from dev.ml_lab.lib.specs.models import ModelSpec
from dev.ml_lab.lib.specs.pipelines import PipelineSpec
from dev.ml_lab.lib.specs.policy_validations import PolicyValidationContractSpec
from dev.ml_lab.lib.specs.replay_contracts import ReplayContractSpec
from dev.ml_lab.lib.specs.review_queues import ReviewQueueSpec
from dev.ml_lab.lib.specs.semantic_contracts import SemanticContractSpec
from dev.ml_lab.lib.specs.sidecar_recipes import SidecarRecipeSpec
from dev.ml_lab.lib.specs.splits import SplitSpec
from dev.ml_lab.lib.specs.sweeps import SweepSpec
from dev.ml_lab.lib.specs.tasks import TaskBundleSpec, TaskSpec

ModelT = TypeVar("ModelT", bound=BaseModel)


class SpecLoaderError(ValueError):
    """Raised when the spec tree cannot be loaded cleanly."""


@dataclass(frozen=True)
class LoadedSpecSet:
    """Typed in-memory view of the ML lab spec tree."""

    datasets: dict[str, DatasetSpec]
    labels: dict[str, LabelSpec]
    review_queues: dict[str, ReviewQueueSpec]
    splits: dict[str, SplitSpec]
    features: dict[str, FeatureSpec]
    filtered_universes: dict[str, FilteredUniverseSpec]
    tasks: dict[str, TaskSpec]
    task_bundles: dict[str, TaskBundleSpec]
    models: dict[str, ModelSpec]
    pipelines: dict[str, PipelineSpec]
    replay_contracts: dict[str, ReplayContractSpec]
    sweeps: dict[str, SweepSpec]
    sidecar_recipes: dict[str, SidecarRecipeSpec]
    semantic_contracts: dict[str, SemanticContractSpec]
    decision_stacks: dict[str, DecisionStackContract]
    hard_gate_rule_sets: dict[str, HardGateRuleSetSpec]
    policy_validation_contracts: dict[str, PolicyValidationContractSpec]


def load_yaml_file(path: Path) -> dict[str, Any]:
    """Load one YAML mapping from disk.

    Args:
        path: The YAML file path.

    Returns:
        dict[str, Any]: The loaded YAML mapping.

    Raises:
        SpecLoaderError: If the file cannot be parsed into a mapping.
    """

    with path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    if not isinstance(data, dict):
        raise SpecLoaderError(f"{path}: expected a mapping at the YAML document root")
    return data


def iter_yaml_files(directory: Path) -> list[Path]:
    """Return YAML files in stable order for one spec family."""

    if not directory.exists():
        return []
    return sorted(
        path
        for path in directory.rglob("*")
        if path.is_file() and path.suffix in {".yaml", ".yml"}
    )


def _store_spec(
    specs_by_id: dict[str, ModelT],
    *,
    spec_id: str,
    spec: ModelT,
    path: Path,
) -> None:
    """Store one spec and guard against duplicate IDs."""

    if spec_id in specs_by_id:
        raise SpecLoaderError(f"{path}: duplicate spec ID '{spec_id}'")
    specs_by_id[spec_id] = spec


def _load_family(directory: Path, model_type: type[ModelT]) -> dict[str, ModelT]:
    """Load one homogeneous spec family."""

    loaded_specs: dict[str, ModelT] = {}
    for path in iter_yaml_files(directory):
        try:
            spec = model_type.model_validate(load_yaml_file(path))
        except ValidationError as exc:
            raise SpecLoaderError(f"{path}: {exc}") from exc
        spec_id = getattr(spec, "spec_id")
        _store_spec(loaded_specs, spec_id=spec_id, spec=spec, path=path)
    return loaded_specs


def _load_tasks(
    directory: Path,
) -> tuple[dict[str, TaskSpec], dict[str, TaskBundleSpec]]:
    """Load task and task-bundle specs from the shared task directory."""

    tasks: dict[str, TaskSpec] = {}
    task_bundles: dict[str, TaskBundleSpec] = {}
    for path in iter_yaml_files(directory):
        payload = load_yaml_file(path)
        try:
            if "task_bundle_id" in payload:
                spec = TaskBundleSpec.model_validate(payload)
                _store_spec(task_bundles, spec_id=spec.spec_id, spec=spec, path=path)
            else:
                spec = TaskSpec.model_validate(payload)
                _store_spec(tasks, spec_id=spec.spec_id, spec=spec, path=path)
        except ValidationError as exc:
            raise SpecLoaderError(f"{path}: {exc}") from exc
    return tasks, task_bundles


def load_all_specs(spec_root: Path) -> LoadedSpecSet:
    """Load the full ML lab spec tree.

    Args:
        spec_root: Root directory for the spec tree.

    Returns:
        LoadedSpecSet: The typed in-memory spec registry.
    """

    tasks, task_bundles = _load_tasks(spec_family_path("tasks", specs_root=spec_root))
    return LoadedSpecSet(
        datasets=_load_family(
            spec_family_path("datasets", specs_root=spec_root), DatasetSpec
        ),
        labels=_load_family(
            spec_family_path("labels", specs_root=spec_root), LabelSpec
        ),
        review_queues=_load_family(
            spec_family_path("review_queues", specs_root=spec_root), ReviewQueueSpec
        ),
        splits=_load_family(
            spec_family_path("splits", specs_root=spec_root), SplitSpec
        ),
        features=_load_family(
            spec_family_path("features", specs_root=spec_root), FeatureSpec
        ),
        filtered_universes=_load_family(
            spec_family_path("filtered_universes", specs_root=spec_root),
            FilteredUniverseSpec,
        ),
        tasks=tasks,
        task_bundles=task_bundles,
        models=_load_family(
            spec_family_path("models", specs_root=spec_root), ModelSpec
        ),
        pipelines=_load_family(
            spec_family_path("pipelines", specs_root=spec_root), PipelineSpec
        ),
        replay_contracts=_load_family(
            spec_family_path("replay_contracts", specs_root=spec_root),
            ReplayContractSpec,
        ),
        sweeps=_load_family(
            spec_family_path("sweeps", specs_root=spec_root), SweepSpec
        ),
        sidecar_recipes=_load_family(
            spec_family_path("sidecar_recipes", specs_root=spec_root),
            SidecarRecipeSpec,
        ),
        semantic_contracts=_load_family(
            spec_family_path("semantic_contracts", specs_root=spec_root),
            SemanticContractSpec,
        ),
        decision_stacks=_load_family(
            spec_family_path("decision_stacks", specs_root=spec_root),
            DecisionStackContract,
        ),
        hard_gate_rule_sets=_load_family(
            spec_family_path("hard_gate_rule_sets", specs_root=spec_root),
            HardGateRuleSetSpec,
        ),
        policy_validation_contracts=_load_family(
            spec_family_path("policy_validation_contracts", specs_root=spec_root),
            PolicyValidationContractSpec,
        ),
    )
