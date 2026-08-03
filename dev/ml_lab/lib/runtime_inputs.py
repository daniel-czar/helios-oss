"""Runtime input resolution for Phase 4 pipeline execution."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from dev.ml_lab.lib.bootstrap_common import (
    read_dataset_export_manifest,
    read_label_view_manifest,
    read_parquet,
    read_split_manifest,
)
from dev.ml_lab.lib.features import build_feature_frame
from dev.ml_lab.lib.features import feature_frame_manifest_matches_contract
from dev.ml_lab.lib.features import feature_frame_manifest_requires_refresh
from dev.ml_lab.lib.features import refresh_feature_frame_manifest
from dev.ml_lab.lib.features import resolved_columns_with_missing
from dev.ml_lab.lib.manifests import (
    DatasetExportManifest,
    FeatureFrameManifest,
    LabelViewManifest,
    SplitManifest,
)
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    REPO_ROOT,
    feature_frame_data_path,
    feature_frame_manifest_path,
    feature_frame_path,
    label_view_data_path,
)
from dev.ml_lab.lib.specs.features import FeatureSpec
from dev.ml_lab.lib.specs.loaders import LoadedSpecSet
from dev.ml_lab.lib.specs.pipelines import PipelineSpec
from dev.ml_lab.lib.specs.stages import PredictionStageSpec, StageEvaluatorSpec
from dev.ml_lab.lib.tasks import required_label_view_ids, resolve_stage_tasks
from dev.ml_lab.lib.artifacts import read_manifest
from dev.ml_lab.lib.types import ArtifactReuseStatus


class RuntimeInputResolutionError(ValueError):
    """Raised when pipeline runtime inputs cannot be resolved cleanly."""


@dataclass(frozen=True)
class ResolvedFeatureFrame:
    """One resolved or materialized feature frame for pipeline execution."""

    spec: FeatureSpec
    manifest: FeatureFrameManifest
    columns_with_missing: dict[str, int]
    materialization_status: ArtifactReuseStatus


@dataclass(frozen=True)
class PipelineRuntimeInputs:
    """Resolved immutable inputs required before node execution starts."""

    export_manifest: DatasetExportManifest
    split_manifest: SplitManifest
    label_manifests: dict[str, LabelViewManifest]
    feature_frames: dict[str, ResolvedFeatureFrame]


def _required_label_view_ids(
    pipeline: PipelineSpec,
    loaded_specs: LoadedSpecSet,
) -> set[str]:
    """Return the label views that must exist before execution begins."""

    required_ids: set[str] = set()
    if pipeline.default_label_view_id is not None:
        required_ids.add(pipeline.default_label_view_id)
    for node in pipeline.nodes:
        if isinstance(node, PredictionStageSpec):
            tasks_by_head = resolve_stage_tasks(
                node.output_heads, loaded_specs=loaded_specs
            )
            required_ids.update(
                required_label_view_ids(
                    tasks_by_head,
                    pipeline_default_label_view_id=pipeline.default_label_view_id,
                )
            )
        elif isinstance(node, StageEvaluatorSpec) and node.label_view_id is not None:
            required_ids.add(node.label_view_id)
    return required_ids


def _read_feature_manifest(
    *,
    dataset_id: str,
    feature_frame_id: str,
    ml_lab_root: Path,
) -> FeatureFrameManifest | None:
    """Read a feature-frame manifest when it already exists."""

    manifest_path = feature_frame_manifest_path(
        dataset_id,
        feature_frame_id,
        ml_lab_root=ml_lab_root,
    )
    if not manifest_path.exists():
        return None
    manifest = read_manifest(manifest_path)
    if not isinstance(manifest, FeatureFrameManifest):
        raise RuntimeInputResolutionError(
            f"{manifest_path}: expected a feature-frame manifest"
        )
    return manifest


def resolve_runtime_inputs(
    pipeline: PipelineSpec,
    *,
    loaded_specs: LoadedSpecSet,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> PipelineRuntimeInputs:
    """Resolve the frozen artifacts a pipeline needs before executing its DAG."""

    feature_repo_root = REPO_ROOT
    export_manifest = read_dataset_export_manifest(
        pipeline.dataset_id,
        pipeline.export_id,
        ml_lab_root=ml_lab_root,
    )
    split_manifest = read_split_manifest(
        pipeline.dataset_id,
        pipeline.split_id,
        ml_lab_root=ml_lab_root,
    )
    if split_manifest.export_id != pipeline.export_id:
        raise RuntimeInputResolutionError(
            f"split '{pipeline.split_id}' is rooted on export '{split_manifest.export_id}', not '{pipeline.export_id}'"
        )

    label_manifests: dict[str, LabelViewManifest] = {}
    for label_view_id in sorted(_required_label_view_ids(pipeline, loaded_specs)):
        manifest = read_label_view_manifest(
            pipeline.dataset_id,
            label_view_id,
            ml_lab_root=ml_lab_root,
        )
        if manifest.export_id != pipeline.export_id:
            raise RuntimeInputResolutionError(
                f"label view '{label_view_id}' is rooted on export '{manifest.export_id}', not '{pipeline.export_id}'"
            )
        label_manifests[label_view_id] = manifest

    feature_frames: dict[str, ResolvedFeatureFrame] = {}
    required_feature_ids = sorted(
        {
            node.feature_frame_id
            for node in pipeline.nodes
            if isinstance(node, PredictionStageSpec)
        }
    )
    for feature_frame_id in required_feature_ids:
        feature_spec = loaded_specs.features.get(feature_frame_id)
        if feature_spec is None:
            raise RuntimeInputResolutionError(
                f"missing feature spec '{feature_frame_id}'"
            )
        existing_manifest = _read_feature_manifest(
            dataset_id=pipeline.dataset_id,
            feature_frame_id=feature_frame_id,
            ml_lab_root=ml_lab_root,
        )
        should_rebuild = existing_manifest is None
        if existing_manifest is not None:
            should_rebuild = not feature_frame_manifest_matches_contract(
                existing_manifest,
                feature_spec=feature_spec,
                export_manifest=export_manifest,
                split_manifest=split_manifest,
                ml_lab_root=ml_lab_root,
                repo_root=feature_repo_root,
            )

        if should_rebuild:
            feature_root = feature_frame_path(
                pipeline.dataset_id,
                feature_frame_id,
                ml_lab_root=ml_lab_root,
            )
            if feature_root.exists():
                shutil.rmtree(feature_root)
            existing_manifest = build_feature_frame(
                feature_spec,
                dataset_id=pipeline.dataset_id,
                export_id=pipeline.export_id,
                split_id=pipeline.split_id,
                task_spec=None,
                ml_lab_root=ml_lab_root,
                repo_root=feature_repo_root,
            )
            materialization_status: ArtifactReuseStatus = "built"
        else:
            if feature_frame_manifest_requires_refresh(
                existing_manifest,
                feature_spec=feature_spec,
                export_manifest=export_manifest,
                split_manifest=split_manifest,
                ml_lab_root=ml_lab_root,
                repo_root=feature_repo_root,
            ):
                existing_manifest = refresh_feature_frame_manifest(
                    existing_manifest,
                    feature_spec=feature_spec,
                    export_manifest=export_manifest,
                    split_manifest=split_manifest,
                    ml_lab_root=ml_lab_root,
                    repo_root=feature_repo_root,
                )
            materialization_status = "reused"
        if existing_manifest is None:
            raise RuntimeInputResolutionError(
                f"feature frame '{feature_frame_id}' did not materialize successfully"
            )
        columns_with_missing = resolved_columns_with_missing(
            existing_manifest,
            dataset_id=pipeline.dataset_id,
            ml_lab_root=ml_lab_root,
        )
        feature_frames[feature_frame_id] = ResolvedFeatureFrame(
            spec=feature_spec,
            manifest=existing_manifest,
            columns_with_missing=columns_with_missing,
            materialization_status=materialization_status,
        )

    return PipelineRuntimeInputs(
        export_manifest=export_manifest,
        split_manifest=split_manifest,
        label_manifests=label_manifests,
        feature_frames=feature_frames,
    )


def load_feature_frame(
    *,
    dataset_id: str,
    feature_frame_id: str,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> pd.DataFrame:
    """Load one resolved feature frame payload."""

    return read_parquet(
        feature_frame_data_path(
            dataset_id,
            feature_frame_id,
            ml_lab_root=ml_lab_root,
        )
    )


def load_label_frame(
    *,
    dataset_id: str,
    label_view_id: str,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> pd.DataFrame:
    """Load one resolved label-view payload."""

    return read_parquet(
        label_view_data_path(
            dataset_id,
            label_view_id,
            ml_lab_root=ml_lab_root,
        )
    )
