"""Shared helpers for Phase 3 bootstrap materialization flows."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

import pandas as pd

from dev.ml_lab.lib.artifacts import read_manifest
from dev.ml_lab.lib.fingerprints import producer_code_fingerprint
from dev.ml_lab.lib.manifests import (
    DatasetExportManifest,
    DerivedRepresentationManifest,
    LabelSourceManifest,
    LabelViewManifest,
    ProducerCodeManifest,
    SplitManifest,
    TargetMatrixManifest,
)
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    REPO_ROOT,
    dataset_export_manifest_path,
    spec_family_path,
)
from dev.ml_lab.lib.paths import (
    representation_manifest_path as canonical_representation_manifest_path,
)
from dev.ml_lab.lib.paths import (
    label_view_manifest_path as canonical_label_view_manifest_path,
)
from dev.ml_lab.lib.paths import split_manifest_path as canonical_split_manifest_path
from dev.ml_lab.lib.specs.datasets import DatasetSpec
from dev.ml_lab.lib.specs.features import FeatureSpec
from dev.ml_lab.lib.specs.labels import LabelSpec
from dev.ml_lab.lib.specs.label_sources import LabelSourceSpec
from dev.ml_lab.lib.specs.research_families import ResearchFamilySpec
from dev.ml_lab.lib.specs.targets import TargetRecipeSpec
from dev.ml_lab.lib.specs.review_queues import ReviewQueueSpec
from dev.ml_lab.lib.specs.splits import SplitSpec
from dev.ml_lab.lib.specs.tasks import TaskSpec
from dev.ml_lab.lib.specs.loaders import iter_yaml_files, load_yaml_file
from dev.ml_lab.lib.specs.timing_profiles import FreshPumpSwapTimingProfileSourceSpec

RAW_POOL_MEMBERSHIP_TABLE = "pool_membership"
RAW_POOL_METADATA_TABLE = "pool_metadata"
RAW_WINDOWS_GRID_TABLE = "windows_15s_grid_source"
RAW_POOL_TIMESERIES_TABLE = "pool_timeseries"
RAW_AUTO_LABELS_TABLE = "auto_labels_reference"
CURATED_R_REALIZABLE_TABLE = "r_realizable_reference"
CURATED_SCAM_FLAGS_TABLE = "scam_flags_reference"
CURATED_TRAINING_LABELS_TABLE = "training_labels_reference"


def utc_now_iso() -> str:
    """Return the current UTC timestamp in RFC3339 form."""

    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace(
            "+00:00",
            "Z",
        )
    )


def current_git_sha(*, repo_root: Path = REPO_ROOT) -> str | None:
    """Return the current repository git SHA when available."""

    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            capture_output=True,
            check=True,
            text=True,
        )
    except (FileNotFoundError, subprocess.CalledProcessError):
        return None
    return result.stdout.strip() or None


def build_producer_manifest(
    *,
    entrypoint_path: Path,
    producer_module_paths: Sequence[Path],
    repo_root: Path = REPO_ROOT,
) -> tuple[ProducerCodeManifest, str | None]:
    """Build the standard producer manifest and current git SHA."""

    fingerprint_result = producer_code_fingerprint(
        entrypoint_path=entrypoint_path,
        producer_module_paths=list(producer_module_paths),
        repo_root=repo_root,
    )
    producer = ProducerCodeManifest.model_validate(
        fingerprint_result.model_dump(mode="json")
    )
    return producer, current_git_sha(repo_root=repo_root)


def load_dataset_spec_file(path: Path) -> DatasetSpec:
    """Load one dataset spec from disk."""

    return DatasetSpec.model_validate(load_yaml_file(path))


def load_dataset_spec_by_id(
    dataset_id: str,
    *,
    specs_root: Path,
) -> DatasetSpec:
    """Load one dataset spec by identifier from the canonical spec tree."""

    dataset_dir = spec_family_path("datasets", specs_root=specs_root)
    for path in iter_yaml_files(dataset_dir):
        spec = DatasetSpec.model_validate(load_yaml_file(path))
        if spec.dataset_id == dataset_id:
            return spec
    raise FileNotFoundError(f"dataset spec not found for dataset_id '{dataset_id}'")


def load_label_spec_file(path: Path) -> LabelSpec:
    """Load one label spec from disk."""

    return LabelSpec.model_validate(load_yaml_file(path))


def load_label_source_spec_file(path: Path) -> LabelSourceSpec:
    """Load one external label-source import spec from disk."""

    return LabelSourceSpec.model_validate(load_yaml_file(path))


def load_target_recipe_file(path: Path) -> TargetRecipeSpec:
    """Load one target recipe source from disk."""

    return TargetRecipeSpec.model_validate(load_yaml_file(path))


def load_research_family_source_file(path: Path) -> ResearchFamilySpec:
    """Load one research-family authoring source from disk."""

    return ResearchFamilySpec.model_validate(load_yaml_file(path))


def load_timing_profile_source_file(path: Path) -> FreshPumpSwapTimingProfileSourceSpec:
    """Load one Fresh PumpSwap timing-profile source from disk."""

    return FreshPumpSwapTimingProfileSourceSpec.model_validate(load_yaml_file(path))


def load_review_queue_spec_file(path: Path) -> ReviewQueueSpec:
    """Load one review-queue spec from disk."""

    return ReviewQueueSpec.model_validate(load_yaml_file(path))


def load_split_spec_file(path: Path) -> SplitSpec:
    """Load one split spec from disk."""

    return SplitSpec.model_validate(load_yaml_file(path))


def load_feature_spec_file(path: Path) -> FeatureSpec:
    """Load one feature spec from disk."""

    return FeatureSpec.model_validate(load_yaml_file(path))


def load_task_spec_file(path: Path) -> TaskSpec:
    """Load one task spec from disk."""

    return TaskSpec.model_validate(load_yaml_file(path))


def read_dataset_export_manifest(
    dataset_id: str,
    export_id: str,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> DatasetExportManifest:
    """Read one dataset export manifest from its canonical path."""

    manifest = read_manifest(
        dataset_export_manifest_path(dataset_id, export_id, ml_lab_root=ml_lab_root)
    )
    if not isinstance(manifest, DatasetExportManifest):
        raise TypeError("expected a dataset export manifest")
    return manifest


def read_representation_manifest(
    dataset_id: str,
    export_id: str,
    representation_id: str,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> DerivedRepresentationManifest:
    """Read one representation manifest from its canonical path."""

    manifest = read_manifest(
        canonical_representation_manifest_path(
            dataset_id,
            export_id,
            representation_id,
            ml_lab_root=ml_lab_root,
        )
    )
    if not isinstance(manifest, DerivedRepresentationManifest):
        raise TypeError("expected a derived representation manifest")
    return manifest


def read_label_view_manifest(
    dataset_id: str,
    label_view_id: str,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> LabelViewManifest:
    """Read one label-view manifest from its canonical path."""

    manifest = read_manifest(
        canonical_label_view_manifest_path(
            dataset_id,
            label_view_id,
            ml_lab_root=ml_lab_root,
        )
    )
    if not isinstance(manifest, LabelViewManifest):
        raise TypeError("expected a label-view manifest")
    return manifest


def read_target_matrix_manifest(
    dataset_id: str,
    export_id: str,
    target_matrix_id: str,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> TargetMatrixManifest:
    """Read one target-matrix manifest from its canonical path."""

    from dev.ml_lab.lib.paths import target_matrix_manifest_path

    manifest = read_manifest(
        target_matrix_manifest_path(
            dataset_id,
            export_id,
            target_matrix_id,
            ml_lab_root=ml_lab_root,
        )
    )
    if not isinstance(manifest, TargetMatrixManifest):
        raise TypeError("expected a target-matrix manifest")
    return manifest


def read_label_source_manifest(
    dataset_id: str,
    export_id: str,
    label_source_id: str,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> LabelSourceManifest:
    """Read one imported label-source manifest from its canonical path."""

    from dev.ml_lab.lib.paths import label_source_manifest_path

    manifest = read_manifest(
        label_source_manifest_path(
            dataset_id,
            export_id,
            label_source_id,
            ml_lab_root=ml_lab_root,
        )
    )
    if not isinstance(manifest, LabelSourceManifest):
        raise TypeError("expected a label-source manifest")
    return manifest


def read_split_manifest(
    dataset_id: str,
    split_id: str,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> SplitManifest:
    """Read one split manifest from its canonical path."""

    manifest = read_manifest(
        canonical_split_manifest_path(
            dataset_id,
            split_id,
            ml_lab_root=ml_lab_root,
        )
    )
    if not isinstance(manifest, SplitManifest):
        raise TypeError("expected a split manifest")
    return manifest


def ensure_path_absent(path: Path) -> None:
    """Reject materialization into an already-populated canonical target."""

    if path.exists():
        raise FileExistsError(f"refusing to overwrite existing path: {path}")


def write_json_file(path: Path, payload: dict[str, object]) -> None:
    """Write one JSON sidecar deterministically."""

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def read_parquet(path: Path) -> pd.DataFrame:
    """Read one parquet file into a dataframe."""

    return pd.read_parquet(path)


def write_parquet_dataframe(frame: pd.DataFrame, path: Path) -> None:
    """Write one dataframe to parquet deterministically enough for v1."""

    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(path, index=False)
