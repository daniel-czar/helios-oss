"""Canonical filesystem paths for the Helios ML lab workspace."""

from __future__ import annotations

from pathlib import Path
from typing import Final, Literal

from dev.ml_lab.lib.constants import SPEC_FAMILY_DIRS
from dev.ml_lab.lib.types import SharedArtifactKind

REPO_ROOT = Path(__file__).resolve().parents[3]
ML_LAB_ROOT = REPO_ROOT / "dev" / "ml_lab"
CONTEXT_ROOT = ML_LAB_ROOT / "context"
SPECS_ROOT = ML_LAB_ROOT / "specs"
SCHEMA_OUTPUT_ROOT = SPECS_ROOT / "schemas"
LIB_ROOT = ML_LAB_ROOT / "lib"
SCRIPTS_ROOT = ML_LAB_ROOT / "scripts"
REGISTRY_ROOT = ML_LAB_ROOT / "registry"
DATASETS_ROOT = ML_LAB_ROOT / "datasets"
ARTIFACTS_ROOT = ML_LAB_ROOT / "artifacts"
RUNS_ROOT = ML_LAB_ROOT / "runs"
MANIFEST_FILE_NAME: Final[str] = "manifest.json"
SWEEP_SUMMARY_MANIFEST_FILE_NAME: Final[str] = "sweep_summary_manifest.json"

_SHARED_ARTIFACT_DIRS: Final[dict[SharedArtifactKind, str]] = {
    "model": "models",
    "prediction": "predictions",
    "decision": "decisions",
    "ensemble": "ensembles",
}
_EXPORT_DATA_LAYERS: Final[frozenset[str]] = frozenset({"raw", "curated"})


def spec_family_path(family: str, *, specs_root: Path | None = None) -> Path:
    """Return the canonical directory for a spec family.

    Args:
        family: The logical spec family name.
        specs_root: Optional override for the spec tree root.

    Returns:
        Path: The directory that stores the requested spec family.

    Raises:
        KeyError: If the family name is not known.
    """

    root = specs_root or SPECS_ROOT
    return root / SPEC_FAMILY_DIRS[family]


def schema_output_path(*, specs_root: Path | None = None) -> Path:
    """Return the JSON Schema output directory.

    Args:
        specs_root: Optional override for the spec tree root.

    Returns:
        Path: The directory that stores JSON Schema exports.
    """

    root = specs_root or SPECS_ROOT
    return root / "schemas"


def sidecar_recipe_spec_path(
    sidecar_recipe_id: str,
    *,
    specs_root: Path | None = None,
) -> Path:
    """Return the canonical sidecar-recipe spec path."""

    return spec_family_path("sidecar_recipes", specs_root=specs_root) / (
        f"{sidecar_recipe_id}.yaml"
    )


def _ml_lab_root(ml_lab_root: Path | None = None) -> Path:
    """Return the canonical ML lab root."""

    return ml_lab_root or ML_LAB_ROOT


def repo_root_for_ml_lab_root(ml_lab_root: Path) -> Path:
    """Infer the repository root for a concrete ML lab root."""

    if ml_lab_root.name == "ml_lab" and ml_lab_root.parent.name == "dev":
        return ml_lab_root.parent.parent
    return ml_lab_root.parent


def repo_relative_path(path: Path, *, repo_root: Path | None = None) -> str:
    """Return a normalized repo-relative POSIX path."""

    resolved_repo_root = repo_root or REPO_ROOT
    try:
        return path.relative_to(resolved_repo_root).as_posix()
    except ValueError:
        return path.as_posix()


def dataset_path(dataset_id: str, *, ml_lab_root: Path | None = None) -> Path:
    """Return the canonical dataset root."""

    return _ml_lab_root(ml_lab_root) / "datasets" / dataset_id


def dataset_exports_root(dataset_id: str, *, ml_lab_root: Path | None = None) -> Path:
    """Return the canonical dataset export root."""

    return dataset_path(dataset_id, ml_lab_root=ml_lab_root) / "exports"


def dataset_export_path(
    dataset_id: str,
    export_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical dataset export directory."""

    return dataset_exports_root(dataset_id, ml_lab_root=ml_lab_root) / export_id


def dataset_export_manifest_path(
    dataset_id: str,
    export_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical dataset export manifest path."""

    return (
        dataset_export_path(
            dataset_id,
            export_id,
            ml_lab_root=ml_lab_root,
        )
        / MANIFEST_FILE_NAME
    )


def dataset_export_membership_oracle_copy_path(
    dataset_id: str,
    export_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical copied membership-oracle path for one export."""

    return (
        dataset_export_path(
            dataset_id,
            export_id,
            ml_lab_root=ml_lab_root,
        )
        / "membership_oracle.csv"
    )


def dataset_export_source_provenance_path(
    dataset_id: str,
    export_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical source-provenance sidecar path for one export."""

    return (
        dataset_export_path(
            dataset_id,
            export_id,
            ml_lab_root=ml_lab_root,
        )
        / "source_provenance.json"
    )


def dataset_export_layer_root(
    dataset_id: str,
    export_id: str,
    layer: Literal["raw", "curated"],
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical root for one export data layer."""

    if layer not in _EXPORT_DATA_LAYERS:
        raise ValueError(f"unsupported export layer: {layer}")
    return (
        dataset_export_path(
            dataset_id,
            export_id,
            ml_lab_root=ml_lab_root,
        )
        / layer
    )


def dataset_export_table_root(
    dataset_id: str,
    export_id: str,
    layer: Literal["raw", "curated"],
    table_name: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical root for one exported table."""

    return (
        dataset_export_layer_root(
            dataset_id,
            export_id,
            layer,
            ml_lab_root=ml_lab_root,
        )
        / table_name
    )


def dataset_export_table_file_path(
    dataset_id: str,
    export_id: str,
    layer: Literal["raw", "curated"],
    table_name: str,
    *,
    ml_lab_root: Path | None = None,
    file_name: str = "data.parquet",
) -> Path:
    """Return the canonical file path for one exported table payload."""

    return (
        dataset_export_table_root(
            dataset_id,
            export_id,
            layer,
            table_name,
            ml_lab_root=ml_lab_root,
        )
        / file_name
    )


def dataset_export_table_partition_path(
    dataset_id: str,
    export_id: str,
    layer: Literal["raw", "curated"],
    table_name: str,
    partition_key: str,
    *,
    ml_lab_root: Path | None = None,
    suffix: str = ".parquet",
) -> Path:
    """Return the canonical per-partition file path for one exported table."""

    return (
        dataset_export_table_root(
            dataset_id,
            export_id,
            layer,
            table_name,
            ml_lab_root=ml_lab_root,
        )
        / "by_pool"
        / f"{partition_key}{suffix}"
    )


def dataset_representations_root(
    dataset_id: str,
    export_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical derived-representation root for one export."""

    return (
        dataset_export_path(
            dataset_id,
            export_id,
            ml_lab_root=ml_lab_root,
        )
        / "representations"
    )


def representation_path(
    dataset_id: str,
    export_id: str,
    representation_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical representation directory."""

    return (
        dataset_representations_root(
            dataset_id,
            export_id,
            ml_lab_root=ml_lab_root,
        )
        / representation_id
    )


def representation_manifest_path(
    dataset_id: str,
    export_id: str,
    representation_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical representation manifest path."""

    return (
        representation_path(
            dataset_id,
            export_id,
            representation_id,
            ml_lab_root=ml_lab_root,
        )
        / MANIFEST_FILE_NAME
    )


def representation_data_root(
    dataset_id: str,
    export_id: str,
    representation_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical data root for one representation artifact."""

    return (
        representation_path(
            dataset_id,
            export_id,
            representation_id,
            ml_lab_root=ml_lab_root,
        )
        / "data"
    )


def representation_data_file_path(
    dataset_id: str,
    export_id: str,
    representation_id: str,
    *,
    ml_lab_root: Path | None = None,
    file_name: str = "data.parquet",
) -> Path:
    """Return the canonical file path for one representation payload."""

    return (
        representation_data_root(
            dataset_id,
            export_id,
            representation_id,
            ml_lab_root=ml_lab_root,
        )
        / file_name
    )


def representation_pool_data_path(
    dataset_id: str,
    export_id: str,
    representation_id: str,
    pool_address: str,
    *,
    ml_lab_root: Path | None = None,
    suffix: str = ".parquet",
) -> Path:
    """Return the canonical per-pool payload path for one representation."""

    return (
        representation_data_root(
            dataset_id,
            export_id,
            representation_id,
            ml_lab_root=ml_lab_root,
        )
        / "by_pool"
        / f"{pool_address}{suffix}"
    )


def dataset_export_target_matrices_root(
    dataset_id: str,
    export_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical target-matrix root for one export."""

    return dataset_export_path(dataset_id, export_id, ml_lab_root=ml_lab_root) / (
        "target_matrices"
    )


def target_matrix_path(
    dataset_id: str,
    export_id: str,
    target_matrix_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical directory for one target-matrix artifact."""

    return (
        dataset_export_target_matrices_root(
            dataset_id,
            export_id,
            ml_lab_root=ml_lab_root,
        )
        / target_matrix_id
    )


def target_matrix_manifest_path(
    dataset_id: str,
    export_id: str,
    target_matrix_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical manifest path for one target matrix."""

    return (
        target_matrix_path(
            dataset_id,
            export_id,
            target_matrix_id,
            ml_lab_root=ml_lab_root,
        )
        / MANIFEST_FILE_NAME
    )


def target_matrix_data_root(
    dataset_id: str,
    export_id: str,
    target_matrix_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical data root for one target matrix."""

    return (
        target_matrix_path(
            dataset_id,
            export_id,
            target_matrix_id,
            ml_lab_root=ml_lab_root,
        )
        / "data"
    )


def target_matrix_data_path(
    dataset_id: str,
    export_id: str,
    target_matrix_id: str,
    *,
    ml_lab_root: Path | None = None,
    file_name: str = "targets.parquet",
) -> Path:
    """Return the canonical data payload path for one target matrix."""

    return (
        target_matrix_data_root(
            dataset_id,
            export_id,
            target_matrix_id,
            ml_lab_root=ml_lab_root,
        )
        / file_name
    )


def dataset_export_label_sources_root(
    dataset_id: str,
    export_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical label-source root for one export."""

    return dataset_export_path(dataset_id, export_id, ml_lab_root=ml_lab_root) / (
        "label_sources"
    )


def label_source_path(
    dataset_id: str,
    export_id: str,
    label_source_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical directory for one imported label-source artifact."""

    return (
        dataset_export_label_sources_root(
            dataset_id,
            export_id,
            ml_lab_root=ml_lab_root,
        )
        / label_source_id
    )


def label_source_manifest_path(
    dataset_id: str,
    export_id: str,
    label_source_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical manifest path for one imported label source."""

    return (
        label_source_path(
            dataset_id,
            export_id,
            label_source_id,
            ml_lab_root=ml_lab_root,
        )
        / MANIFEST_FILE_NAME
    )


def label_source_data_root(
    dataset_id: str,
    export_id: str,
    label_source_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical data root for one imported label-source artifact."""

    return (
        label_source_path(
            dataset_id,
            export_id,
            label_source_id,
            ml_lab_root=ml_lab_root,
        )
        / "data"
    )


def label_source_data_path(
    dataset_id: str,
    export_id: str,
    label_source_id: str,
    *,
    ml_lab_root: Path | None = None,
    file_name: str = "labels.parquet",
) -> Path:
    """Return the canonical data payload path for one imported label source."""

    return (
        label_source_data_root(
            dataset_id,
            export_id,
            label_source_id,
            ml_lab_root=ml_lab_root,
        )
        / file_name
    )


def dataset_labels_root(dataset_id: str, *, ml_lab_root: Path | None = None) -> Path:
    """Return the canonical dataset label-view root."""

    return dataset_path(dataset_id, ml_lab_root=ml_lab_root) / "labels"


def label_view_path(
    dataset_id: str,
    label_view_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical label-view directory."""

    return dataset_labels_root(dataset_id, ml_lab_root=ml_lab_root) / label_view_id


def label_view_manifest_path(
    dataset_id: str,
    label_view_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical label-view manifest path."""

    return (
        label_view_path(
            dataset_id,
            label_view_id,
            ml_lab_root=ml_lab_root,
        )
        / MANIFEST_FILE_NAME
    )


def label_view_data_root(
    dataset_id: str,
    label_view_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical data root for one label-view artifact."""

    return (
        label_view_path(
            dataset_id,
            label_view_id,
            ml_lab_root=ml_lab_root,
        )
        / "data"
    )


def label_view_data_path(
    dataset_id: str,
    label_view_id: str,
    *,
    ml_lab_root: Path | None = None,
    file_name: str = "labels.parquet",
) -> Path:
    """Return the canonical data payload path for one label view."""

    return (
        label_view_data_root(
            dataset_id,
            label_view_id,
            ml_lab_root=ml_lab_root,
        )
        / file_name
    )


def dataset_review_queues_root(
    dataset_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical review-queue root."""

    return dataset_path(dataset_id, ml_lab_root=ml_lab_root) / "review_queues"


def review_queue_path(
    dataset_id: str,
    review_queue_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical review-queue directory."""

    return (
        dataset_review_queues_root(
            dataset_id,
            ml_lab_root=ml_lab_root,
        )
        / review_queue_id
    )


def review_queue_manifest_path(
    dataset_id: str,
    review_queue_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical review-queue manifest path."""

    return (
        review_queue_path(
            dataset_id,
            review_queue_id,
            ml_lab_root=ml_lab_root,
        )
        / MANIFEST_FILE_NAME
    )


def review_queue_data_root(
    dataset_id: str,
    review_queue_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical data root for one review-queue artifact."""

    return (
        review_queue_path(
            dataset_id,
            review_queue_id,
            ml_lab_root=ml_lab_root,
        )
        / "data"
    )


def review_queue_data_path(
    dataset_id: str,
    review_queue_id: str,
    *,
    ml_lab_root: Path | None = None,
    file_name: str = "queue.parquet",
) -> Path:
    """Return the canonical data payload path for one review queue."""

    return (
        review_queue_data_root(
            dataset_id,
            review_queue_id,
            ml_lab_root=ml_lab_root,
        )
        / file_name
    )


def dataset_splits_root(dataset_id: str, *, ml_lab_root: Path | None = None) -> Path:
    """Return the canonical split root."""

    return dataset_path(dataset_id, ml_lab_root=ml_lab_root) / "splits"


def split_path(
    dataset_id: str,
    split_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical split directory."""

    return dataset_splits_root(dataset_id, ml_lab_root=ml_lab_root) / split_id


def split_manifest_path(
    dataset_id: str,
    split_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical split manifest path."""

    return (
        split_path(
            dataset_id,
            split_id,
            ml_lab_root=ml_lab_root,
        )
        / MANIFEST_FILE_NAME
    )


def split_data_root(
    dataset_id: str,
    split_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical data root for one split artifact."""

    return (
        split_path(
            dataset_id,
            split_id,
            ml_lab_root=ml_lab_root,
        )
        / "data"
    )


def split_data_path(
    dataset_id: str,
    split_id: str,
    *,
    ml_lab_root: Path | None = None,
    file_name: str = "assignments.parquet",
) -> Path:
    """Return the canonical data payload path for one split artifact."""

    return (
        split_data_root(
            dataset_id,
            split_id,
            ml_lab_root=ml_lab_root,
        )
        / file_name
    )


def dataset_features_root(dataset_id: str, *, ml_lab_root: Path | None = None) -> Path:
    """Return the canonical feature-frame root."""

    return dataset_path(dataset_id, ml_lab_root=ml_lab_root) / "features"


def feature_frame_path(
    dataset_id: str,
    feature_frame_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical feature-frame directory."""

    return (
        dataset_features_root(
            dataset_id,
            ml_lab_root=ml_lab_root,
        )
        / feature_frame_id
    )


def feature_frame_manifest_path(
    dataset_id: str,
    feature_frame_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical feature-frame manifest path."""

    return (
        feature_frame_path(
            dataset_id,
            feature_frame_id,
            ml_lab_root=ml_lab_root,
        )
        / MANIFEST_FILE_NAME
    )


def feature_frame_data_root(
    dataset_id: str,
    feature_frame_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical data root for one feature-frame artifact."""

    return (
        feature_frame_path(
            dataset_id,
            feature_frame_id,
            ml_lab_root=ml_lab_root,
        )
        / "data"
    )


def feature_frame_data_path(
    dataset_id: str,
    feature_frame_id: str,
    *,
    ml_lab_root: Path | None = None,
    file_name: str = "features.parquet",
) -> Path:
    """Return the canonical data payload path for one feature frame."""

    return (
        feature_frame_data_root(
            dataset_id,
            feature_frame_id,
            ml_lab_root=ml_lab_root,
        )
        / file_name
    )


def dataset_sidecars_root(dataset_id: str, *, ml_lab_root: Path | None = None) -> Path:
    """Return the canonical dataset-scoped sidecar-frame root."""

    return dataset_path(dataset_id, ml_lab_root=ml_lab_root) / "sidecars"


def sidecar_frame_path(
    dataset_id: str,
    sidecar_frame_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical sidecar-frame directory."""

    return dataset_sidecars_root(dataset_id, ml_lab_root=ml_lab_root) / sidecar_frame_id


def sidecar_frame_manifest_path(
    dataset_id: str,
    sidecar_frame_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical sidecar-frame manifest path."""

    return (
        sidecar_frame_path(
            dataset_id,
            sidecar_frame_id,
            ml_lab_root=ml_lab_root,
        )
        / MANIFEST_FILE_NAME
    )


def sidecar_frame_data_root(
    dataset_id: str,
    sidecar_frame_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical data root for one sidecar-frame artifact."""

    return (
        sidecar_frame_path(
            dataset_id,
            sidecar_frame_id,
            ml_lab_root=ml_lab_root,
        )
        / "data"
    )


def sidecar_frame_data_path(
    dataset_id: str,
    sidecar_frame_id: str,
    *,
    ml_lab_root: Path | None = None,
    file_name: str = "sidecar.parquet",
) -> Path:
    """Return the canonical data payload path for one sidecar frame."""

    return (
        sidecar_frame_data_root(
            dataset_id,
            sidecar_frame_id,
            ml_lab_root=ml_lab_root,
        )
        / file_name
    )


def shared_artifact_root(
    artifact_kind: SharedArtifactKind,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical shared-artifact root for one artifact kind."""

    return (
        _ml_lab_root(ml_lab_root) / "artifacts" / _SHARED_ARTIFACT_DIRS[artifact_kind]
    )


def sidecar_state_artifact_path(
    sidecar_state_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical sidecar-state artifact directory."""

    return _ml_lab_root(ml_lab_root) / "artifacts" / "sidecar_states" / sidecar_state_id


def sidecar_state_manifest_path(
    sidecar_state_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical sidecar-state manifest path."""

    return (
        sidecar_state_artifact_path(sidecar_state_id, ml_lab_root=ml_lab_root)
        / MANIFEST_FILE_NAME
    )


def sidecar_state_payload_root(
    sidecar_state_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical data root for one sidecar-state payload."""

    return (
        sidecar_state_artifact_path(sidecar_state_id, ml_lab_root=ml_lab_root) / "data"
    )


def sidecar_state_payload_path(
    sidecar_state_id: str,
    *,
    ml_lab_root: Path | None = None,
    file_name: str = "state.json",
) -> Path:
    """Return the canonical fitted-state payload path."""

    return (
        sidecar_state_payload_root(sidecar_state_id, ml_lab_root=ml_lab_root)
        / file_name
    )


def sidecar_package_artifact_path(
    sidecar_package_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical sidecar-package artifact directory."""

    return (
        _ml_lab_root(ml_lab_root)
        / "artifacts"
        / "sidecar_packages"
        / sidecar_package_id
    )


def sidecar_package_manifest_path(
    sidecar_package_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical sidecar-package manifest path."""

    return (
        sidecar_package_artifact_path(sidecar_package_id, ml_lab_root=ml_lab_root)
        / MANIFEST_FILE_NAME
    )


def train_eligibility_manifest_path(
    dataset_id: str,
    export_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical train-eligibility approval manifest path."""

    return (
        dataset_export_path(dataset_id, export_id, ml_lab_root=ml_lab_root)
        / "train_eligibility"
        / MANIFEST_FILE_NAME
    )


def model_artifact_path(
    model_artifact_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical model-artifact directory."""

    return shared_artifact_root("model", ml_lab_root=ml_lab_root) / model_artifact_id


def model_artifact_manifest_path(
    model_artifact_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical model-artifact manifest path."""

    return (
        model_artifact_path(
            model_artifact_id,
            ml_lab_root=ml_lab_root,
        )
        / MANIFEST_FILE_NAME
    )


def model_artifact_data_root(
    model_artifact_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical data root for one model artifact."""

    return model_artifact_path(model_artifact_id, ml_lab_root=ml_lab_root) / "data"


def model_artifact_data_path(
    model_artifact_id: str,
    *,
    ml_lab_root: Path | None = None,
    file_name: str = "model.joblib",
) -> Path:
    """Return the canonical serialized-model payload path."""

    return (
        model_artifact_data_root(model_artifact_id, ml_lab_root=ml_lab_root) / file_name
    )


def prediction_artifact_path(
    prediction_artifact_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical prediction-artifact directory."""

    return (
        shared_artifact_root("prediction", ml_lab_root=ml_lab_root)
        / prediction_artifact_id
    )


def prediction_artifact_manifest_path(
    prediction_artifact_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical prediction-artifact manifest path."""

    return (
        prediction_artifact_path(
            prediction_artifact_id,
            ml_lab_root=ml_lab_root,
        )
        / MANIFEST_FILE_NAME
    )


def prediction_artifact_data_root(
    prediction_artifact_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical data root for one prediction artifact."""

    return (
        prediction_artifact_path(
            prediction_artifact_id,
            ml_lab_root=ml_lab_root,
        )
        / "data"
    )


def prediction_artifact_data_path(
    prediction_artifact_id: str,
    *,
    ml_lab_root: Path | None = None,
    file_name: str = "predictions.parquet",
) -> Path:
    """Return the canonical data payload path for one prediction artifact."""

    return (
        prediction_artifact_data_root(
            prediction_artifact_id,
            ml_lab_root=ml_lab_root,
        )
        / file_name
    )


def decision_artifact_path(
    decision_artifact_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical decision-artifact directory."""

    return (
        shared_artifact_root("decision", ml_lab_root=ml_lab_root) / decision_artifact_id
    )


def decision_artifact_manifest_path(
    decision_artifact_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical decision-artifact manifest path."""

    return (
        decision_artifact_path(
            decision_artifact_id,
            ml_lab_root=ml_lab_root,
        )
        / MANIFEST_FILE_NAME
    )


def decision_artifact_data_root(
    decision_artifact_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical data root for one decision artifact."""

    return (
        decision_artifact_path(
            decision_artifact_id,
            ml_lab_root=ml_lab_root,
        )
        / "data"
    )


def decision_artifact_data_path(
    decision_artifact_id: str,
    *,
    ml_lab_root: Path | None = None,
    file_name: str = "decisions.parquet",
) -> Path:
    """Return the canonical data payload path for one decision artifact."""

    return (
        decision_artifact_data_root(
            decision_artifact_id,
            ml_lab_root=ml_lab_root,
        )
        / file_name
    )


def ensemble_artifact_path(
    ensemble_artifact_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical ensemble-artifact directory."""

    return (
        shared_artifact_root("ensemble", ml_lab_root=ml_lab_root) / ensemble_artifact_id
    )


def ensemble_artifact_manifest_path(
    ensemble_artifact_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical ensemble-artifact manifest path."""

    return (
        ensemble_artifact_path(
            ensemble_artifact_id,
            ml_lab_root=ml_lab_root,
        )
        / MANIFEST_FILE_NAME
    )


def run_path(run_id: str, *, ml_lab_root: Path | None = None) -> Path:
    """Return the canonical run directory."""

    return _ml_lab_root(ml_lab_root) / "runs" / run_id


def run_sidecars_root(run_id: str, *, ml_lab_root: Path | None = None) -> Path:
    """Return the canonical sidecar root for one run."""

    return run_path(run_id, ml_lab_root=ml_lab_root) / "sidecars"


def stage_sidecars_root(
    run_id: str,
    stage_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical sidecar root for one stage within one run."""

    return run_sidecars_root(run_id, ml_lab_root=ml_lab_root) / stage_id


def relational_transform_sidecar_root(
    run_id: str,
    stage_id: str,
    transform_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical run-local sidecar root for one relational transform."""

    return (
        stage_sidecars_root(
            run_id,
            stage_id,
            ml_lab_root=ml_lab_root,
        )
        / transform_id
    )


def relational_transform_sidecar_path(
    run_id: str,
    stage_id: str,
    transform_id: str,
    *,
    ml_lab_root: Path | None = None,
    file_name: str = "sidecar.json",
) -> Path:
    """Return the canonical payload path for one relational sidecar file."""

    return (
        relational_transform_sidecar_root(
            run_id,
            stage_id,
            transform_id,
            ml_lab_root=ml_lab_root,
        )
        / file_name
    )


def run_manifest_path(run_id: str, *, ml_lab_root: Path | None = None) -> Path:
    """Return the canonical run manifest path."""

    return run_path(run_id, ml_lab_root=ml_lab_root) / MANIFEST_FILE_NAME


def run_summary_path(run_id: str, *, ml_lab_root: Path | None = None) -> Path:
    """Return the canonical markdown summary path for one run."""

    return run_path(run_id, ml_lab_root=ml_lab_root) / "summary.md"


def run_pipeline_report_path(run_id: str, *, ml_lab_root: Path | None = None) -> Path:
    """Return the canonical markdown pipeline-report path for one run."""

    return run_path(run_id, ml_lab_root=ml_lab_root) / "pipeline_report.md"


def run_metrics_path(run_id: str, *, ml_lab_root: Path | None = None) -> Path:
    """Return the canonical machine-readable metrics path for one run."""

    return run_path(run_id, ml_lab_root=ml_lab_root) / "metrics.json"


def run_sweep_summary_manifest_path(
    run_id: str,
    *,
    ml_lab_root: Path | None = None,
) -> Path:
    """Return the canonical sweep-summary manifest path for one run folder."""

    return run_path(run_id, ml_lab_root=ml_lab_root) / SWEEP_SUMMARY_MANIFEST_FILE_NAME


def artifacts_registry_path(*, ml_lab_root: Path | None = None) -> Path:
    """Return the canonical artifact-registry path."""

    return _ml_lab_root(ml_lab_root) / "registry" / "artifacts.jsonl"


def runs_registry_path(*, ml_lab_root: Path | None = None) -> Path:
    """Return the canonical run-registry path."""

    return _ml_lab_root(ml_lab_root) / "registry" / "runs.jsonl"


def named_benchmarks_path(*, ml_lab_root: Path | None = None) -> Path:
    """Return the canonical named-benchmark pointer path."""

    return _ml_lab_root(ml_lab_root) / "registry" / "named_benchmarks.yaml"
