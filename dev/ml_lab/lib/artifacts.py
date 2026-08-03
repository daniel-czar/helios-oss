"""Helpers for working with typed ML lab manifest files."""

from __future__ import annotations

import json
from pathlib import Path

from dev.ml_lab.lib import manifests
from dev.ml_lab.lib.manifests import (
    ArtifactManifest,
    DecisionArtifactManifest,
    DerivedRepresentationManifest,
    EnsembleArtifactManifest,
    FeatureFrameManifest,
    LabelSourceManifest,
    LabelViewManifest,
    Manifest,
    ModelArtifactManifest,
    PredictionArtifactManifest,
    ReviewQueueManifest,
    RunManifest,
    SidecarFrameManifest,
    SidecarPackageManifest,
    SidecarStateManifest,
    SplitManifest,
    SweepSummaryManifest,
    TargetMatrixManifest,
    TrainEligibilityManifest,
)
from dev.ml_lab.lib.paths import (
    MANIFEST_FILE_NAME,
    ML_LAB_ROOT,
    SWEEP_SUMMARY_MANIFEST_FILE_NAME,
    decision_artifact_manifest_path,
    dataset_export_manifest_path,
    ensemble_artifact_manifest_path,
    feature_frame_manifest_path,
    label_source_manifest_path,
    label_view_manifest_path,
    model_artifact_manifest_path,
    prediction_artifact_manifest_path,
    repo_relative_path,
    repo_root_for_ml_lab_root,
    representation_manifest_path,
    review_queue_manifest_path,
    run_manifest_path,
    run_sweep_summary_manifest_path,
    sidecar_frame_manifest_path,
    sidecar_package_manifest_path,
    sidecar_state_manifest_path,
    split_manifest_path,
    target_matrix_manifest_path,
    train_eligibility_manifest_path,
)


def read_manifest(path: Path) -> Manifest:
    """Read and validate one manifest file from disk."""

    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path}: expected a JSON object manifest")
    return manifests.validate_manifest(payload)


def write_manifest(manifest: Manifest, path: Path) -> None:
    """Write one manifest file deterministically."""

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            manifest.model_dump(mode="json", exclude_none=True),
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )


def manifest_artifact_id(manifest: Manifest) -> str:
    """Return the canonical identifier for one manifest."""

    return manifest.artifact_id


def canonical_manifest_path(
    manifest: Manifest,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical manifest path for one manifest instance."""

    resolved_root = ml_lab_root or ML_LAB_ROOT

    if isinstance(manifest, manifests.DatasetExportManifest):
        return dataset_export_manifest_path(
            manifest.dataset_id,
            manifest.export_id,
            ml_lab_root=resolved_root,
        )
    if isinstance(manifest, DerivedRepresentationManifest):
        return representation_manifest_path(
            manifest.dataset_id,
            manifest.export_id,
            manifest.representation_id,
            ml_lab_root=resolved_root,
        )
    if isinstance(manifest, TargetMatrixManifest):
        return target_matrix_manifest_path(
            manifest.dataset_id,
            manifest.export_id,
            manifest.target_matrix_id,
            ml_lab_root=resolved_root,
        )
    if isinstance(manifest, LabelSourceManifest):
        return label_source_manifest_path(
            manifest.dataset_id,
            manifest.export_id,
            manifest.label_source_id,
            ml_lab_root=resolved_root,
        )
    if isinstance(manifest, LabelViewManifest):
        return label_view_manifest_path(
            manifest.dataset_id,
            manifest.label_view_id,
            ml_lab_root=resolved_root,
        )
    if isinstance(manifest, ReviewQueueManifest):
        return review_queue_manifest_path(
            manifest.dataset_id,
            manifest.review_queue_id,
            ml_lab_root=resolved_root,
        )
    if isinstance(manifest, SplitManifest):
        return split_manifest_path(
            manifest.dataset_id,
            manifest.split_id,
            ml_lab_root=resolved_root,
        )
    if isinstance(manifest, FeatureFrameManifest):
        return feature_frame_manifest_path(
            manifest.dataset_id,
            manifest.feature_frame_id,
            ml_lab_root=resolved_root,
        )
    if isinstance(manifest, SidecarStateManifest):
        return sidecar_state_manifest_path(
            str(manifest.sidecar_state_id),
            ml_lab_root=resolved_root,
        )
    if isinstance(manifest, SidecarFrameManifest):
        return sidecar_frame_manifest_path(
            manifest.dataset_id,
            str(manifest.sidecar_frame_id),
            ml_lab_root=resolved_root,
        )
    if isinstance(manifest, SidecarPackageManifest):
        return sidecar_package_manifest_path(
            str(manifest.sidecar_package_id),
            ml_lab_root=resolved_root,
        )
    if isinstance(manifest, TrainEligibilityManifest):
        return train_eligibility_manifest_path(
            manifest.dataset_id,
            manifest.export_id,
            ml_lab_root=resolved_root,
        )
    if isinstance(manifest, ModelArtifactManifest):
        return model_artifact_manifest_path(
            manifest.model_artifact_id,
            ml_lab_root=resolved_root,
        )
    if isinstance(manifest, PredictionArtifactManifest):
        return prediction_artifact_manifest_path(
            manifest.prediction_artifact_id,
            ml_lab_root=resolved_root,
        )
    if isinstance(manifest, DecisionArtifactManifest):
        return decision_artifact_manifest_path(
            manifest.decision_artifact_id,
            ml_lab_root=resolved_root,
        )
    if isinstance(manifest, EnsembleArtifactManifest):
        return ensemble_artifact_manifest_path(
            manifest.ensemble_artifact_id,
            ml_lab_root=resolved_root,
        )
    if isinstance(manifest, RunManifest):
        return run_manifest_path(manifest.run_id, ml_lab_root=resolved_root)
    if isinstance(manifest, SweepSummaryManifest):
        return run_sweep_summary_manifest_path(
            manifest.run_id, ml_lab_root=resolved_root
        )
    raise TypeError(f"Unsupported manifest type: {type(manifest)!r}")


def canonical_manifest_relpath(
    manifest: Manifest,
    *,
    ml_lab_root: Path | None = None,
) -> str:
    """Return the repo-relative canonical manifest path."""

    resolved_root = ml_lab_root or ML_LAB_ROOT
    path = canonical_manifest_path(manifest, ml_lab_root=resolved_root)
    return repo_relative_path(path, repo_root=repo_root_for_ml_lab_root(resolved_root))


def is_manifest_file(path: Path) -> bool:
    """Return whether a path looks like a canonical manifest filename."""

    return path.name in {MANIFEST_FILE_NAME, SWEEP_SUMMARY_MANIFEST_FILE_NAME}


def is_artifact_manifest(manifest: Manifest) -> bool:
    """Return whether a manifest belongs in the artifact registry."""

    return isinstance(
        manifest,
        (
            manifests.DatasetExportManifest,
            DerivedRepresentationManifest,
            TargetMatrixManifest,
            LabelSourceManifest,
            LabelViewManifest,
            ReviewQueueManifest,
            SplitManifest,
            FeatureFrameManifest,
            SidecarStateManifest,
            SidecarFrameManifest,
            SidecarPackageManifest,
            TrainEligibilityManifest,
            ModelArtifactManifest,
            PredictionArtifactManifest,
            DecisionArtifactManifest,
            EnsembleArtifactManifest,
            SweepSummaryManifest,
        ),
    )


def artifact_manifest_from_manifest(manifest: Manifest) -> ArtifactManifest:
    """Narrow a manifest to the artifact-manifest union."""

    if not is_artifact_manifest(manifest):
        raise TypeError("run manifests are not artifact manifests")
    return manifest
