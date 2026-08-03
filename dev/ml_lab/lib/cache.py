"""Artifact-aware cache helpers for the ML lab pipeline executor."""

from __future__ import annotations

from pathlib import Path
from typing import TypeVar

from dev.ml_lab.lib.artifacts import read_manifest
from dev.ml_lab.lib.manifests import (
    FeatureFrameManifest,
    Manifest,
    ModelArtifactManifest,
    PredictionArtifactManifest,
)
from dev.ml_lab.lib.preprocessing import (
    preprocessing_contract_requires_train_only_fit,
)
from dev.ml_lab.lib.types import ArtifactReuseStatus, SharedArtifactKind

ManifestT = TypeVar("ManifestT", bound=Manifest)


class CacheLookupError(ValueError):
    """Raised when a cached artifact lookup finds an unexpected manifest."""


_REQUIRED_SINGLE_STATE_MODEL_PROVENANCE_KEYS = frozenset(
    {
        "fit_population_label",
        "fit_row_count",
        "feature_columns",
        "policy_summary",
        "columns_missing_before",
        "columns_missing_after",
        "zero_variance_columns",
    }
)
_REQUIRED_SINGLE_STATE_PREDICTION_PROVENANCE_KEYS = frozenset(
    {
        *_REQUIRED_SINGLE_STATE_MODEL_PROVENANCE_KEYS,
        "preprocessing_state_fingerprint",
        "produced_partition_kind",
        "produced_splits",
    }
)
_REQUIRED_OOF_FOLD_PROVENANCE_KEYS = frozenset(
    {
        "fold_index",
        "fit_population_label",
        "produced_split",
        "produced_partition_kind",
        "preprocessing_state_fingerprint",
        "fit_row_count",
        "columns_missing_before",
        "columns_missing_after",
        "zero_variance_columns",
    }
)
_REQUIRED_OOF_HELDOUT_PROVENANCE_KEYS = frozenset(
    {
        "fit_population_label",
        "produced_splits",
        "produced_partition_kind",
        "preprocessing_state_fingerprint",
        "fit_row_count",
        "columns_missing_before",
        "columns_missing_after",
        "zero_variance_columns",
    }
)
_REQUIRED_SINGLE_STATE_MODEL_RELATIONAL_KEYS = frozenset(
    {
        "fit_population_label",
        "fit_row_count",
        "kind",
        "transform_states",
    }
)
_REQUIRED_SINGLE_STATE_PREDICTION_RELATIONAL_KEYS = frozenset(
    {
        *_REQUIRED_SINGLE_STATE_MODEL_RELATIONAL_KEYS,
        "produced_partition_kind",
        "produced_splits",
        "relational_state_fingerprint",
    }
)
_REQUIRED_OOF_FOLD_RELATIONAL_KEYS = frozenset(
    {
        "fit_population_label",
        "fit_row_count",
        "fold_index",
        "produced_partition_kind",
        "produced_split",
        "relational_state_fingerprint",
        "transform_states",
    }
)
_REQUIRED_OOF_HELDOUT_RELATIONAL_KEYS = frozenset(
    {
        "fit_population_label",
        "fit_row_count",
        "produced_partition_kind",
        "produced_splits",
        "relational_state_fingerprint",
        "transform_states",
    }
)


def _has_required_provenance_keys(
    provenance: dict[str, object],
    *,
    required_keys: frozenset[str],
) -> bool:
    """Return whether a provenance payload exposes the required fields."""

    return required_keys.issubset(provenance.keys())


def _has_required_provenance_sequence_keys(
    provenance_items: tuple[dict[str, object], ...],
    *,
    required_keys: frozenset[str],
) -> bool:
    """Return whether each provenance entry exposes the required fields."""

    return all(
        _has_required_provenance_keys(item, required_keys=required_keys)
        for item in provenance_items
    )


def artifact_id_from_fingerprint(
    artifact_kind: SharedArtifactKind,
    *,
    stage_id: str,
    fingerprint: str,
) -> str:
    """Return a deterministic shared-artifact ID from one semantic fingerprint."""

    kind_prefix = {
        "model": "model",
        "prediction": "prediction",
        "decision": "decision",
        "ensemble": "ensemble",
    }[artifact_kind]
    normalized_stage_id = stage_id.replace("-", "_")
    return f"{normalized_stage_id}_{kind_prefix}_{fingerprint[:16]}"


def manifest_status_for_path(path: Path) -> ArtifactReuseStatus:
    """Return whether a canonical artifact path already exists."""

    return "reused" if path.exists() else "built"


def read_cached_manifest(
    path: Path,
    *,
    expected_type: type[ManifestT],
) -> ManifestT | None:
    """Read an existing cached manifest when it exists and matches the type."""

    if not path.exists():
        return None
    manifest = read_manifest(path)
    if not isinstance(manifest, expected_type):
        raise CacheLookupError(
            f"{path}: expected {expected_type.__name__}, found {type(manifest).__name__}"
        )
    return manifest


def cached_model_manifest(path: Path) -> ModelArtifactManifest | None:
    """Read a cached model manifest when present."""

    return read_cached_manifest(path, expected_type=ModelArtifactManifest)


def feature_manifest_requires_deferred_preprocessing(
    feature_manifest: FeatureFrameManifest,
) -> bool:
    """Return whether this feature artifact still depends on train-fit-only work."""

    return preprocessing_contract_requires_train_only_fit(
        feature_manifest.preprocessing_contract
    )


def cached_model_manifest_is_reusable(
    model_manifest: ModelArtifactManifest,
    *,
    feature_manifest: FeatureFrameManifest,
    relational_features_declared: bool = False,
) -> bool:
    """Return whether a cached model manifest is reusable under Run A rules."""

    preprocessing_ok = True
    if feature_manifest_requires_deferred_preprocessing(feature_manifest):
        preprocessing_ok = (
            model_manifest.preprocessing_state_fingerprint is not None
            and _has_required_provenance_keys(
                model_manifest.preprocessing_provenance,
                required_keys=_REQUIRED_SINGLE_STATE_MODEL_PROVENANCE_KEYS,
            )
        )

    relational_ok = True
    if relational_features_declared:
        relational_ok = (
            bool(model_manifest.relational_contract)
            and model_manifest.relational_state_fingerprint is not None
            and _has_required_provenance_keys(
                model_manifest.relational_provenance,
                required_keys=_REQUIRED_SINGLE_STATE_MODEL_RELATIONAL_KEYS,
            )
        )
    return preprocessing_ok and relational_ok


def cached_prediction_manifest_is_reusable(
    prediction_manifest: PredictionArtifactManifest,
    *,
    feature_manifest: FeatureFrameManifest,
    relational_features_declared: bool = False,
) -> bool:
    """Return whether a cached prediction manifest is reusable under Run A rules."""

    preprocessing_ok = True
    if feature_manifest_requires_deferred_preprocessing(feature_manifest):
        has_required_scaffold = (
            prediction_manifest.preprocessing_state_fingerprint is not None
            and prediction_manifest.preprocessing_provenance_kind is not None
            and bool(prediction_manifest.partition_safety_by_split)
        )
        if not has_required_scaffold:
            preprocessing_ok = False
        else:
            requires_unified_oof_provenance = any(
                prediction_role == "train_oof"
                for prediction_role in prediction_manifest.split_prediction_roles.values()
            )
            if not requires_unified_oof_provenance:
                preprocessing_ok = (
                    prediction_manifest.preprocessing_provenance_kind
                    == "single_state_v1"
                    and all(
                        safety == "heldout_safe"
                        for safety in prediction_manifest.partition_safety_by_split.values()
                    )
                    and _has_required_provenance_keys(
                        prediction_manifest.preprocessing_provenance,
                        required_keys=_REQUIRED_SINGLE_STATE_PREDICTION_PROVENANCE_KEYS,
                    )
                    and prediction_manifest.preprocessing_provenance.get(
                        "produced_partition_kind"
                    )
                    == "heldout_safe"
                )
            else:
                preprocessing_ok = (
                    prediction_manifest.preprocessing_provenance_kind
                    == "oof_unified_v1"
                    and prediction_manifest.partition_safety_by_split.get("train")
                    == "oof_safe"
                    and all(
                        safety == "heldout_safe"
                        for split_name, safety in prediction_manifest.partition_safety_by_split.items()
                        if split_name != "train"
                    )
                    and bool(prediction_manifest.oof_fold_preprocessing_states)
                    and _has_required_provenance_sequence_keys(
                        prediction_manifest.oof_fold_preprocessing_states,
                        required_keys=_REQUIRED_OOF_FOLD_PROVENANCE_KEYS,
                    )
                    and prediction_manifest.heldout_safe_preprocessing_state is not None
                    and _has_required_provenance_keys(
                        prediction_manifest.heldout_safe_preprocessing_state,
                        required_keys=_REQUIRED_OOF_HELDOUT_PROVENANCE_KEYS,
                    )
                )

    relational_ok = True
    if relational_features_declared:
        has_required_scaffold = (
            bool(prediction_manifest.relational_contract)
            and prediction_manifest.relational_state_fingerprint is not None
            and prediction_manifest.relational_provenance_kind is not None
        )
        if not has_required_scaffold:
            relational_ok = False
        else:
            requires_unified_oof_provenance = any(
                prediction_role == "train_oof"
                for prediction_role in prediction_manifest.split_prediction_roles.values()
            )
            if not requires_unified_oof_provenance:
                relational_ok = (
                    prediction_manifest.relational_provenance_kind == "single_state_v1"
                    and _has_required_provenance_keys(
                        prediction_manifest.relational_provenance,
                        required_keys=_REQUIRED_SINGLE_STATE_PREDICTION_RELATIONAL_KEYS,
                    )
                )
            else:
                relational_ok = (
                    prediction_manifest.relational_provenance_kind == "oof_unified_v1"
                    and bool(prediction_manifest.oof_fold_relational_states)
                    and _has_required_provenance_sequence_keys(
                        prediction_manifest.oof_fold_relational_states,
                        required_keys=_REQUIRED_OOF_FOLD_RELATIONAL_KEYS,
                    )
                    and prediction_manifest.heldout_safe_relational_state is not None
                    and _has_required_provenance_keys(
                        prediction_manifest.heldout_safe_relational_state,
                        required_keys=_REQUIRED_OOF_HELDOUT_RELATIONAL_KEYS,
                    )
                )
    return preprocessing_ok and relational_ok
