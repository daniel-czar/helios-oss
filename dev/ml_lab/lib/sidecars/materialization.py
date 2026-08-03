"""Official sidecar materialization core for the ML lab control plane."""

from __future__ import annotations

import hashlib
import importlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

import pandas as pd

from pydantic import Field, model_validator

from dev.ml_lab.lib.artifacts import read_manifest, write_manifest
from dev.ml_lab.lib.bootstrap_common import (
    current_git_sha,
    read_parquet,
    write_parquet_dataframe,
)
from dev.ml_lab.lib.fingerprints import (
    SemanticFingerprintInput,
    semantic_fingerprint,
    sha256_hex,
    stable_json_dumps,
    producer_code_fingerprint,
)
from dev.ml_lab.lib.manifests import (
    DatasetExportManifest,
    FeatureFrameManifest,
    LabelViewManifest,
    ProducerCodeManifest,
    SidecarFrameManifest,
    SidecarStateManifest,
    SplitManifest,
    TrainEligibilityManifest,
    UpstreamArtifactRef,
)
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    REPO_ROOT,
    dataset_export_manifest_path,
    feature_frame_data_path,
    feature_frame_manifest_path,
    label_view_data_path,
    label_view_manifest_path,
    repo_relative_path,
    repo_root_for_ml_lab_root,
    sidecar_frame_data_path,
    sidecar_frame_manifest_path,
    sidecar_state_manifest_path,
    sidecar_state_payload_path,
    split_data_path,
    split_manifest_path,
    train_eligibility_manifest_path,
)
from dev.ml_lab.lib.sidecars.audits import target_blind_transform_frame
from dev.ml_lab.lib.sidecars.protocol import (
    FittedSidecarState,
    SidecarFitContext,
    SidecarScoreContext,
    SidecarStatePayload,
)
from dev.ml_lab.lib.sidecars.recipes import (
    SidecarRecipeResolutionError,
    resolve_recipe_functions,
)
from dev.ml_lab.lib.specs.base import SpecBaseModel
from dev.ml_lab.lib.specs.common import (
    SidecarCorpusRef,
    SidecarStateRef,
    SidecarStateSetRef,
    TrainEligibilityRef,
    UpstreamArtifactRefSpec,
)
from dev.ml_lab.lib.specs.loaders import load_yaml_file
from dev.ml_lab.lib.specs.sidecar_recipes import SidecarRecipeSpec
from dev.ml_lab.lib.types import (
    ArtifactKind,
    LabelAvailabilityPolicy,
    SidecarCorpusId,
    SidecarFrameId,
    SidecarMaterializationMode,
    SidecarStateId,
    SidecarStateRole,
)

SidecarRunnerMode = Literal[
    "fit",
    "transform",
    "fit-transform",
    "oof-transform",
    "mark-train-eligible",
]
_SAFE_ARTIFACT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class SidecarMaterializationError(ValueError):
    """Raised when official sidecar materialization cannot proceed safely."""


class SidecarCorpusMaterializationRequest(SpecBaseModel):
    """Concrete corpus binding supplied to the materializer runner."""

    corpus_id: str = Field(min_length=1)
    dataset_id: str = Field(min_length=1)
    export_id: str = Field(min_length=1)
    source_feature_frame_id: str = Field(min_length=1)
    split_id: str | None = None
    included_exports: tuple[str, ...] = Field(default_factory=tuple)
    excluded_exports: tuple[str, ...] = Field(default_factory=tuple)
    partition_names: tuple[str, ...] = Field(default_factory=tuple)
    label_availability_policy: LabelAvailabilityPolicy


class TrainEligibilityMaterializationRef(SpecBaseModel):
    """Dataset-scoped train-eligibility input required for successor refits."""

    dataset_id: str = Field(min_length=1)
    export_id: str = Field(min_length=1)


class SidecarMaterializationRequest(SpecBaseModel):
    """Request object for official sidecar materialization modes."""

    mode: SidecarRunnerMode
    recipe_spec_path: Path | None = None
    fit_corpus: SidecarCorpusMaterializationRequest | None = None
    score_corpus: SidecarCorpusMaterializationRequest | None = None
    sidecar_state_id: str | None = None
    sidecar_frame_id: str | None = None
    materialization_mode: SidecarMaterializationMode = "heldout_safe_transform"
    knowledge_cutoff: str = Field(default="fixture_knowledge_cutoff", min_length=1)
    state_generation: str = Field(default="v1", min_length=1)
    source_state_manifest_path: Path | None = None
    refit_from_state_id: str | None = None
    train_eligibility_export_ids: tuple[str, ...] = Field(default_factory=tuple)
    train_eligibility_refs: tuple[TrainEligibilityMaterializationRef, ...] = Field(
        default_factory=tuple
    )
    oof_n_folds: int = Field(default=2, ge=2)
    approved_by: str | None = None
    approval_reason: str | None = None
    approval_evidence_artifact_kind: ArtifactKind | None = None
    approval_evidence_artifact_id: str | None = None
    approval_evidence_artifact_fingerprint: str | None = None
    allow_real_train_eligibility_write: bool = False

    @model_validator(mode="after")
    def validate_mode_shape(self) -> "SidecarMaterializationRequest":
        """Reject obviously incomplete runner requests."""

        _validate_artifact_path_component("sidecar_state_id", self.sidecar_state_id)
        _validate_artifact_path_component("sidecar_frame_id", self.sidecar_frame_id)
        _validate_artifact_path_component(
            "refit_from_state_id",
            self.refit_from_state_id,
        )
        _validate_train_eligibility_refs(self.train_eligibility_refs)
        if self.mode in {"fit", "fit-transform", "oof-transform"}:
            if self.recipe_spec_path is None:
                raise ValueError(f"{self.mode} requires recipe_spec_path")
            if self.fit_corpus is None:
                raise ValueError(f"{self.mode} requires fit_corpus")
            if self.sidecar_state_id is None:
                raise ValueError(f"{self.mode} requires sidecar_state_id")
        if self.mode in {"transform", "fit-transform", "oof-transform"}:
            if self.recipe_spec_path is None:
                raise ValueError(f"{self.mode} requires recipe_spec_path")
            if self.score_corpus is None:
                raise ValueError(f"{self.mode} requires score_corpus")
            if self.sidecar_frame_id is None:
                raise ValueError(f"{self.mode} requires sidecar_frame_id")
            if self.materialization_mode == "refit_state":
                raise ValueError(
                    "refit_state is a fitted-state lifecycle mode, not a "
                    "sidecar-frame materialization mode"
                )
        if self.mode == "transform" and self.source_state_manifest_path is None:
            raise ValueError("transform requires source_state_manifest_path")
        if self.refit_from_state_id is not None:
            if self.train_eligibility_export_ids:
                raise ValueError(
                    "successor refits require dataset-scoped train_eligibility_refs; "
                    "train_eligibility_export_ids are ambiguous"
                )
            if not self.train_eligibility_refs:
                raise ValueError(
                    "successor refits require dataset-scoped train_eligibility_refs"
                )
        if self.mode == "mark-train-eligible":
            missing_fields = [
                field_name
                for field_name, value in (
                    ("score_corpus", self.score_corpus),
                    ("approved_by", self.approved_by),
                    ("approval_reason", self.approval_reason),
                    (
                        "approval_evidence_artifact_kind",
                        self.approval_evidence_artifact_kind,
                    ),
                    (
                        "approval_evidence_artifact_id",
                        self.approval_evidence_artifact_id,
                    ),
                    (
                        "approval_evidence_artifact_fingerprint",
                        self.approval_evidence_artifact_fingerprint,
                    ),
                )
                if value is None
            ]
            if missing_fields:
                raise ValueError(
                    f"mark-train-eligible missing fields: {missing_fields}"
                )
        return self


class SidecarMaterializationResult(SpecBaseModel):
    """Result object returned by sidecar materialization APIs."""

    state_manifests: tuple[SidecarStateManifest, ...] = Field(default_factory=tuple)
    frame_manifest: SidecarFrameManifest | None = None
    train_eligibility_manifest: TrainEligibilityManifest | None = None
    state_manifest_paths: tuple[Path, ...] = Field(default_factory=tuple)
    frame_manifest_path: Path | None = None
    frame_data_path: Path | None = None
    train_eligibility_manifest_path: Path | None = None


@dataclass(frozen=True)
class _ResolvedCorpus:
    request: SidecarCorpusMaterializationRequest
    corpus_ref: SidecarCorpusRef
    export_manifest: DatasetExportManifest
    feature_manifest: FeatureFrameManifest
    feature_frame: pd.DataFrame
    split_manifest: SplitManifest | None
    split_frame: pd.DataFrame | None
    loaded_feature_sources: tuple[str, ...]
    upstream_artifacts: tuple[UpstreamArtifactRef, ...]
    upstream_fingerprints: dict[str, str]


@dataclass(frozen=True)
class _FitArtifact:
    manifest: SidecarStateManifest
    state: FittedSidecarState
    manifest_path: Path


def materialize_sidecar(
    request: SidecarMaterializationRequest,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> SidecarMaterializationResult:
    """Run one official sidecar materialization request."""

    if request.mode == "fit":
        return fit_sidecar(request, ml_lab_root=ml_lab_root)
    if request.mode == "transform":
        return transform_sidecar(request, ml_lab_root=ml_lab_root)
    if request.mode == "fit-transform":
        return fit_transform_sidecar(request, ml_lab_root=ml_lab_root)
    if request.mode == "oof-transform":
        return oof_transform_sidecar(request, ml_lab_root=ml_lab_root)
    if request.mode == "mark-train-eligible":
        return mark_train_eligible(request, ml_lab_root=ml_lab_root)
    raise SidecarMaterializationError(f"unsupported sidecar mode: {request.mode}")


def fit_sidecar(
    request: SidecarMaterializationRequest,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
    state_role: SidecarStateRole | None = None,
    state_id_override: str | None = None,
    fit_frame_override: pd.DataFrame | None = None,
    fit_corpus_ref_override: SidecarCorpusRef | None = None,
) -> SidecarMaterializationResult:
    """Fit one immutable sidecar state and write its manifest."""

    recipe_spec = _load_recipe_spec(request)
    fit_artifact = _fit_state(
        request=request,
        recipe_spec=recipe_spec,
        ml_lab_root=ml_lab_root,
        state_role=state_role or _fit_state_role(request),
        state_id_override=state_id_override,
        fit_frame_override=fit_frame_override,
        fit_corpus_ref_override=fit_corpus_ref_override,
    )
    return SidecarMaterializationResult(
        state_manifests=(fit_artifact.manifest,),
        state_manifest_paths=(fit_artifact.manifest_path,),
    )


def transform_sidecar(
    request: SidecarMaterializationRequest,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> SidecarMaterializationResult:
    """Transform a score corpus from one existing sidecar state."""

    recipe_spec = _load_recipe_spec(request)
    state_manifest = _load_source_state_manifest(request, ml_lab_root=ml_lab_root)
    state = _load_state_payload(state_manifest, ml_lab_root=ml_lab_root)
    frame_manifest, frame_path = _transform_with_state(
        request=request,
        recipe_spec=recipe_spec,
        state_manifest=state_manifest,
        state=state,
        ml_lab_root=ml_lab_root,
    )
    return SidecarMaterializationResult(
        state_manifests=(state_manifest,),
        frame_manifest=frame_manifest,
        frame_manifest_path=sidecar_frame_manifest_path(
            frame_manifest.dataset_id,
            str(frame_manifest.sidecar_frame_id),
            ml_lab_root=ml_lab_root,
        ),
        frame_data_path=frame_path,
    )


def fit_transform_sidecar(
    request: SidecarMaterializationRequest,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> SidecarMaterializationResult:
    """Fit one heldout-safe state and transform one score corpus with it."""

    recipe_spec = _load_recipe_spec(request)
    fit_artifact = _fit_state(
        request=request,
        recipe_spec=recipe_spec,
        ml_lab_root=ml_lab_root,
        state_role=_fit_state_role(request),
    )
    frame_manifest, frame_path = _transform_with_state(
        request=request,
        recipe_spec=recipe_spec,
        state_manifest=fit_artifact.manifest,
        state=fit_artifact.state,
        ml_lab_root=ml_lab_root,
    )
    return SidecarMaterializationResult(
        state_manifests=(fit_artifact.manifest,),
        frame_manifest=frame_manifest,
        state_manifest_paths=(fit_artifact.manifest_path,),
        frame_manifest_path=sidecar_frame_manifest_path(
            frame_manifest.dataset_id,
            str(frame_manifest.sidecar_frame_id),
            ml_lab_root=ml_lab_root,
        ),
        frame_data_path=frame_path,
    )


def oof_transform_sidecar(
    request: SidecarMaterializationRequest,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> SidecarMaterializationResult:
    """Materialize train OOF rows plus one heldout-safe non-train surface."""

    recipe_spec = _load_recipe_spec(request)
    fit_corpus = _required_fit_corpus(request)
    score_corpus = _required_score_corpus(request)
    base_state_id = _required_state_id(request)
    frame_id = _required_frame_id(request)

    full_fit_corpus = _resolve_corpus(
        fit_corpus,
        recipe_spec=recipe_spec,
        ml_lab_root=ml_lab_root,
        train_eligibility_refs=(),
    )
    full_score_corpus = _resolve_corpus(
        score_corpus,
        recipe_spec=recipe_spec,
        ml_lab_root=ml_lab_root,
        train_eligibility_refs=(),
    )
    if "split" not in full_score_corpus.feature_frame.columns:
        raise SidecarMaterializationError("oof-transform requires a split column")
    if "split" not in full_fit_corpus.feature_frame.columns:
        raise SidecarMaterializationError("oof-transform requires fit split column")

    score_frame = full_score_corpus.feature_frame.copy()
    fit_frame = full_fit_corpus.feature_frame.copy()
    score_train_rows = score_frame.loc[
        score_frame["split"].astype(str).eq("train")
    ].copy()
    fit_train_rows = fit_frame.loc[fit_frame["split"].astype(str).eq("train")].copy()
    heldout_rows = score_frame.loc[~score_frame["split"].astype(str).eq("train")].copy()
    if fit_train_rows.empty or score_train_rows.empty or heldout_rows.empty:
        raise SidecarMaterializationError(
            "oof-transform requires fit train, score train, and non-train score rows"
        )
    _validate_oof_fit_score_alignment(
        fit_train_rows=fit_train_rows,
        score_train_rows=score_train_rows,
        join_keys=recipe_spec.join_keys,
    )

    fit_fold_indexes = _stable_fold_indexes(
        fit_train_rows,
        join_keys=recipe_spec.join_keys,
        n_folds=request.oof_n_folds,
    )
    score_fold_indexes = _stable_fold_indexes(
        score_train_rows,
        join_keys=recipe_spec.join_keys,
        n_folds=request.oof_n_folds,
    )
    fit_train_rows = fit_train_rows.assign(__sidecar_oof_fold=fit_fold_indexes)
    score_train_rows = score_train_rows.assign(__sidecar_oof_fold=score_fold_indexes)

    state_artifacts: list[_FitArtifact] = []
    output_frames: list[pd.DataFrame] = []
    for fold_index in range(request.oof_n_folds):
        fit_rows = fit_train_rows.loc[
            fit_train_rows["__sidecar_oof_fold"] != fold_index
        ].drop(columns=["__sidecar_oof_fold"])
        score_rows = score_train_rows.loc[
            score_train_rows["__sidecar_oof_fold"] == fold_index
        ].drop(columns=["__sidecar_oof_fold"])
        if fit_rows.empty or score_rows.empty:
            raise SidecarMaterializationError(
                f"oof fold {fold_index} has empty fit or score rows"
            )
        fold_fit_ref = _partition_corpus_ref(
            full_fit_corpus.corpus_ref,
            corpus_id=f"{fit_corpus.corpus_id}_fold_{fold_index}_fit",
            included_exports=(f"train_excluding_fold_{fold_index}",),
            label_availability_policy="fit_only_labels_allowed",
        )
        fold_state = _fit_state(
            request=request,
            recipe_spec=recipe_spec,
            ml_lab_root=ml_lab_root,
            state_role="fold_local_oof",
            state_id_override=f"{base_state_id}_fold_{fold_index}",
            fit_frame_override=fit_rows,
            fit_corpus_ref_override=fold_fit_ref,
        )
        state_artifacts.append(fold_state)
        fold_score_ref = _partition_corpus_ref(
            full_score_corpus.corpus_ref,
            corpus_id=f"{score_corpus.corpus_id}_fold_{fold_index}_score",
            included_exports=(f"train_fold_{fold_index}",),
            label_availability_policy="transform_targets_forbidden",
        )
        output_frames.append(
            _run_transform(
                request=request,
                recipe_spec=recipe_spec,
                state_manifest=fold_state.manifest,
                state=fold_state.state,
                score_frame=score_rows,
                score_corpus_ref=fold_score_ref,
                loaded_feature_sources=full_score_corpus.loaded_feature_sources,
                materialization_mode="train_oof",
            )
        )

    heldout_fit_ref = _partition_corpus_ref(
        full_fit_corpus.corpus_ref,
        corpus_id=f"{fit_corpus.corpus_id}_heldout_safe_fit",
        included_exports=("train",),
        label_availability_policy="fit_only_labels_allowed",
    )
    heldout_state = _fit_state(
        request=request,
        recipe_spec=recipe_spec,
        ml_lab_root=ml_lab_root,
        state_role="heldout_safe_final_fit",
        state_id_override=f"{base_state_id}_heldout",
        fit_frame_override=fit_train_rows.drop(columns=["__sidecar_oof_fold"]),
        fit_corpus_ref_override=heldout_fit_ref,
    )
    state_artifacts.append(heldout_state)
    heldout_score_ref = _partition_corpus_ref(
        full_score_corpus.corpus_ref,
        corpus_id=f"{score_corpus.corpus_id}_heldout_score",
        included_exports=tuple(
            sorted(str(value) for value in heldout_rows["split"].dropna().unique())
        ),
        label_availability_policy="transform_targets_forbidden",
    )
    output_frames.append(
        _run_transform(
            request=request,
            recipe_spec=recipe_spec,
            state_manifest=heldout_state.manifest,
            state=heldout_state.state,
            score_frame=heldout_rows,
            score_corpus_ref=heldout_score_ref,
            loaded_feature_sources=full_score_corpus.loaded_feature_sources,
            materialization_mode="heldout_safe_transform",
        )
    )

    aggregate_frame = pd.concat(output_frames, ignore_index=True)
    _validate_sidecar_output_frame(
        output_frame=aggregate_frame,
        scoring_frame=full_score_corpus.feature_frame,
        recipe_spec=recipe_spec,
    )
    frame_path = sidecar_frame_data_path(
        full_score_corpus.request.dataset_id,
        frame_id,
        ml_lab_root=ml_lab_root,
    )
    frame_manifest_path = sidecar_frame_manifest_path(
        full_score_corpus.request.dataset_id,
        frame_id,
        ml_lab_root=ml_lab_root,
    )
    _ensure_output_absent(frame_path)
    _ensure_output_absent(frame_manifest_path)

    state_refs = tuple(
        _state_ref(
            state_manifest=artifact.manifest,
            score_corpus_ref=full_score_corpus.corpus_ref,
            materialization_mode=(
                "train_oof"
                if artifact.manifest.state_role == "fold_local_oof"
                else "heldout_safe_transform"
            ),
        )
        for artifact in state_artifacts
    )
    split_counts = _split_counts(full_score_corpus.feature_frame)
    partition_safety_by_split = {
        split_name: "fold_local_oof" if split_name == "train" else "heldout_safe"
        for split_name in split_counts
    }
    state_role_by_split: dict[str, SidecarStateRole] = {
        split_name: (
            "fold_local_oof" if split_name == "train" else "heldout_safe_final_fit"
        )
        for split_name in split_counts
    }
    upstream_artifacts = (
        *full_score_corpus.upstream_artifacts,
        *(_upstream_manifest_ref(artifact.manifest) for artifact in state_artifacts),
    )
    data_fingerprint = _frame_payload_fingerprint(aggregate_frame)
    target_access_audit = target_blind_transform_frame(
        source_frame=full_score_corpus.feature_frame,
        recipe_spec=recipe_spec,
        loaded_feature_sources=full_score_corpus.loaded_feature_sources,
    ).audit
    producer = _producer_manifest(recipe_spec)
    frame_manifest = SidecarFrameManifest(
        dataset_id=full_score_corpus.request.dataset_id,
        export_id=full_score_corpus.request.export_id,
        sidecar_frame_id=SidecarFrameId(frame_id),
        sidecar_recipe_id=recipe_spec.sidecar_recipe_id,
        score_corpus_ref=full_score_corpus.corpus_ref,
        source_sidecar_state_set_ref=SidecarStateSetRef(
            state_set_id=f"{frame_id}_state_set",
            sidecar_recipe_id=recipe_spec.sidecar_recipe_id,
            state_refs=state_refs,
        ),
        materialization_mode="train_oof",
        output_columns=recipe_spec.output_columns,
        row_grain=recipe_spec.row_grain,
        join_keys=recipe_spec.join_keys,
        row_count=int(len(aggregate_frame)),
        split_counts=split_counts,
        duplicate_key_count=0,
        partition_safety_by_split=partition_safety_by_split,
        state_role_by_split=state_role_by_split,
        target_access_audit=target_access_audit,
        upstream_artifacts=upstream_artifacts,
        artifact_fingerprint=_artifact_fingerprint(
            recipe_spec=recipe_spec,
            producer=producer,
            upstream_fingerprints={
                **full_score_corpus.upstream_fingerprints,
                **{
                    (
                        f"sidecar_state:{artifact.manifest.sidecar_state_id}"
                    ): artifact.manifest.artifact_fingerprint
                    for artifact in state_artifacts
                },
            },
            execution_parameters={
                "artifact_kind": "sidecar_frame",
                "sidecar_frame_id": frame_id,
                "materialization_mode": "train_oof",
                "score_corpus_ref": full_score_corpus.corpus_ref.model_dump(
                    mode="json",
                    exclude_none=True,
                ),
                "row_count": int(len(aggregate_frame)),
                "split_counts": split_counts,
                "data_fingerprint": data_fingerprint,
                "target_access_audit": target_access_audit.model_dump(
                    mode="json",
                    exclude_none=True,
                ),
            },
        ),
        producer=producer,
        producer_git_sha=current_git_sha(repo_root=REPO_ROOT),
    )
    write_parquet_dataframe(aggregate_frame, frame_path)
    write_manifest(frame_manifest, frame_manifest_path)
    return SidecarMaterializationResult(
        state_manifests=tuple(artifact.manifest for artifact in state_artifacts),
        frame_manifest=frame_manifest,
        state_manifest_paths=tuple(
            artifact.manifest_path for artifact in state_artifacts
        ),
        frame_manifest_path=frame_manifest_path,
        frame_data_path=frame_path,
    )


def mark_train_eligible(
    request: SidecarMaterializationRequest,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> SidecarMaterializationResult:
    """Write a fixture/local train-eligibility approval marker."""

    score_corpus = _required_score_corpus(request)
    if (
        _is_real_ml_lab_root(ml_lab_root)
        and not request.allow_real_train_eligibility_write
    ):
        raise SidecarMaterializationError(
            "refusing to write train-eligibility marker under the real ML lab root "
            "without allow_real_train_eligibility_write=True"
        )
    if request.approved_by != "danielczar":
        raise SidecarMaterializationError(
            "train eligibility markers require approved_by='danielczar'"
        )
    if (
        request.approval_reason is None
        or request.approval_evidence_artifact_kind is None
        or request.approval_evidence_artifact_id is None
        or request.approval_evidence_artifact_fingerprint is None
    ):
        raise SidecarMaterializationError(
            "train eligibility requires approval reason and source evidence"
        )
    producer = _producer_manifest(None)
    evidence_ref = UpstreamArtifactRef(
        artifact_kind=request.approval_evidence_artifact_kind,
        artifact_id=request.approval_evidence_artifact_id,
        artifact_fingerprint=request.approval_evidence_artifact_fingerprint,
    )
    manifest = TrainEligibilityManifest(
        dataset_id=score_corpus.dataset_id,
        export_id=score_corpus.export_id,
        approved_by="danielczar",
        approved_at_utc="2026-05-07T00:00:00Z",
        eligible_after_artifact_refs=(evidence_ref,),
        reason=request.approval_reason,
        upstream_artifacts=(evidence_ref,),
        artifact_fingerprint=_artifact_fingerprint(
            recipe_spec=None,
            producer=producer,
            upstream_fingerprints={
                (
                    f"{evidence_ref.artifact_kind}:{evidence_ref.artifact_id}"
                ): evidence_ref.artifact_fingerprint
            },
            execution_parameters={
                "artifact_kind": "train_eligibility",
                "dataset_id": score_corpus.dataset_id,
                "export_id": score_corpus.export_id,
                "reason": request.approval_reason,
                "approved_by": "danielczar",
            },
        ),
        producer=producer,
        producer_git_sha=current_git_sha(repo_root=REPO_ROOT),
    )
    path = train_eligibility_manifest_path(
        score_corpus.dataset_id,
        score_corpus.export_id,
        ml_lab_root=ml_lab_root,
    )
    _ensure_output_absent(path)
    write_manifest(manifest, path)
    return SidecarMaterializationResult(
        train_eligibility_manifest=manifest,
        train_eligibility_manifest_path=path,
    )


def _fit_state(
    *,
    request: SidecarMaterializationRequest,
    recipe_spec: SidecarRecipeSpec,
    ml_lab_root: Path,
    state_role: SidecarStateRole,
    state_id_override: str | None = None,
    fit_frame_override: pd.DataFrame | None = None,
    fit_corpus_ref_override: SidecarCorpusRef | None = None,
) -> _FitArtifact:
    """Fit one state and write payload plus manifest."""

    _ensure_recipe_can_materialize(recipe_spec)
    fit_request = _required_fit_corpus(request)
    state_id = state_id_override or _required_state_id(request)
    fit_corpus = _resolve_corpus(
        fit_request,
        recipe_spec=recipe_spec,
        ml_lab_root=ml_lab_root,
        train_eligibility_refs=(
            request.train_eligibility_refs
            if request.refit_from_state_id is not None
            else ()
        ),
    )
    fit_frame = (
        fit_frame_override
        if fit_frame_override is not None
        else fit_corpus.feature_frame
    )
    fit_corpus_ref = fit_corpus_ref_override or fit_corpus.corpus_ref
    labels, label_sources, label_upstreams, label_fingerprints = _fit_labels_if_allowed(
        recipe_spec,
        fit_request=fit_request,
        ml_lab_root=ml_lab_root,
    )
    labels = _filter_fit_labels_to_fit_frame(
        labels,
        fit_frame=fit_frame,
        join_keys=recipe_spec.join_keys,
    )
    resolved_recipe = _resolved_recipe(recipe_spec)
    context = SidecarFitContext(
        sidecar_state_id=SidecarStateId(state_id),
        materialization_mode=(
            "refit_state"
            if request.refit_from_state_id is not None
            else request.materialization_mode
        ),
        fit_corpus_ref=fit_corpus_ref,
        state_role=state_role,
        knowledge_cutoff=request.knowledge_cutoff,
        state_generation=request.state_generation,
        refit_from_state_id=(
            SidecarStateId(request.refit_from_state_id)
            if request.refit_from_state_id is not None
            else None
        ),
        loaded_feature_sources=fit_corpus.loaded_feature_sources,
        loaded_label_sources=label_sources,
    )
    fitted_state = resolved_recipe.fit(
        fit_frame,
        labels,
        recipe_spec,
        context,
    )
    payload_path = sidecar_state_payload_path(state_id, ml_lab_root=ml_lab_root)
    manifest_path = sidecar_state_manifest_path(state_id, ml_lab_root=ml_lab_root)
    _ensure_output_absent(payload_path)
    _ensure_output_absent(manifest_path)
    payload_fingerprint = _payload_fingerprint(fitted_state.payload)
    producer = _producer_manifest(recipe_spec)
    train_eligibility_upstreams, train_eligibility_fingerprints = (
        _train_eligibility_lineage(fit_corpus_ref)
    )
    upstream_artifacts = (
        *fit_corpus.upstream_artifacts,
        *label_upstreams,
        *train_eligibility_upstreams,
    )
    upstream_fingerprints = {
        **fit_corpus.upstream_fingerprints,
        **label_fingerprints,
        **train_eligibility_fingerprints,
    }
    manifest = SidecarStateManifest(
        sidecar_state_id=SidecarStateId(state_id),
        sidecar_recipe_id=recipe_spec.sidecar_recipe_id,
        fit_corpus_ref=fit_corpus_ref,
        target_dependency=recipe_spec.target_dependency,
        state_role=state_role,
        knowledge_cutoff=request.knowledge_cutoff,
        state_generation=request.state_generation,
        refit_from_state_id=(
            SidecarStateId(request.refit_from_state_id)
            if request.refit_from_state_id is not None
            else None
        ),
        state_payload_path=repo_relative_path(
            payload_path,
            repo_root=repo_root_for_ml_lab_root(ml_lab_root),
        ),
        state_payload_fingerprint=payload_fingerprint,
        fit_label_view_id=recipe_spec.fit_label_view_id,
        fit_label_fields=recipe_spec.fit_label_fields,
        fit_partition_names=fit_request.partition_names,
        fit_row_count=int(len(fit_frame)),
        upstream_artifacts=upstream_artifacts,
        artifact_fingerprint=_artifact_fingerprint(
            recipe_spec=recipe_spec,
            producer=producer,
            upstream_fingerprints=upstream_fingerprints,
            execution_parameters={
                "artifact_kind": "sidecar_state",
                "sidecar_state_id": state_id,
                "state_role": state_role,
                "state_generation": request.state_generation,
                "knowledge_cutoff": request.knowledge_cutoff,
                "fit_corpus_ref": fit_corpus_ref.model_dump(
                    mode="json",
                    exclude_none=True,
                ),
                "fit_row_count": int(len(fit_frame)),
                "state_payload_fingerprint": payload_fingerprint,
                "refit_from_state_id": request.refit_from_state_id,
            },
        ),
        producer=producer,
        producer_git_sha=current_git_sha(repo_root=REPO_ROOT),
    )
    payload_path.parent.mkdir(parents=True, exist_ok=True)
    payload_path.write_text(
        json.dumps(fitted_state.payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    write_manifest(manifest, manifest_path)
    return _FitArtifact(
        manifest=manifest,
        state=fitted_state,
        manifest_path=manifest_path,
    )


def _transform_with_state(
    *,
    request: SidecarMaterializationRequest,
    recipe_spec: SidecarRecipeSpec,
    state_manifest: SidecarStateManifest,
    state: FittedSidecarState,
    ml_lab_root: Path,
) -> tuple[SidecarFrameManifest, Path]:
    """Transform one score corpus from one state and write frame artifacts."""

    _ensure_recipe_can_materialize(recipe_spec)
    score_corpus = _resolve_corpus(
        _required_score_corpus(request),
        recipe_spec=recipe_spec,
        ml_lab_root=ml_lab_root,
        train_eligibility_refs=(),
    )
    _validate_state_matches_recipe(
        state_manifest=state_manifest,
        recipe_spec=recipe_spec,
    )
    materialization_mode = request.materialization_mode
    output_frame = _run_transform(
        request=request,
        recipe_spec=recipe_spec,
        state_manifest=state_manifest,
        state=state,
        score_frame=score_corpus.feature_frame,
        score_corpus_ref=score_corpus.corpus_ref,
        loaded_feature_sources=score_corpus.loaded_feature_sources,
        materialization_mode=materialization_mode,
    )
    frame_id = _required_frame_id(request)
    frame_path = sidecar_frame_data_path(
        score_corpus.request.dataset_id,
        frame_id,
        ml_lab_root=ml_lab_root,
    )
    manifest_path = sidecar_frame_manifest_path(
        score_corpus.request.dataset_id,
        frame_id,
        ml_lab_root=ml_lab_root,
    )
    _ensure_output_absent(frame_path)
    _ensure_output_absent(manifest_path)
    split_counts = _split_counts(score_corpus.feature_frame)
    state_ref = _state_ref(
        state_manifest=state_manifest,
        score_corpus_ref=score_corpus.corpus_ref,
        materialization_mode=materialization_mode,
    )
    upstream_artifacts = (
        *score_corpus.upstream_artifacts,
        _upstream_manifest_ref(state_manifest),
    )
    producer = _producer_manifest(recipe_spec)
    data_fingerprint = _frame_payload_fingerprint(output_frame)
    target_access_audit = target_blind_transform_frame(
        source_frame=score_corpus.feature_frame,
        recipe_spec=recipe_spec,
        loaded_feature_sources=score_corpus.loaded_feature_sources,
    ).audit
    frame_manifest = SidecarFrameManifest(
        dataset_id=score_corpus.request.dataset_id,
        export_id=score_corpus.request.export_id,
        sidecar_frame_id=SidecarFrameId(frame_id),
        sidecar_recipe_id=recipe_spec.sidecar_recipe_id,
        score_corpus_ref=score_corpus.corpus_ref,
        source_sidecar_state_refs=(state_ref,),
        materialization_mode=materialization_mode,
        output_columns=recipe_spec.output_columns,
        row_grain=recipe_spec.row_grain,
        join_keys=recipe_spec.join_keys,
        row_count=int(len(output_frame)),
        split_counts=split_counts,
        duplicate_key_count=0,
        partition_safety_by_split={
            split_name: "heldout_safe" for split_name in split_counts
        },
        state_role_by_split={
            split_name: state_manifest.state_role for split_name in split_counts
        },
        target_access_audit=target_access_audit,
        upstream_artifacts=upstream_artifacts,
        artifact_fingerprint=_artifact_fingerprint(
            recipe_spec=recipe_spec,
            producer=producer,
            upstream_fingerprints={
                **score_corpus.upstream_fingerprints,
                (
                    f"sidecar_state:{state_manifest.sidecar_state_id}"
                ): state_manifest.artifact_fingerprint,
            },
            execution_parameters={
                "artifact_kind": "sidecar_frame",
                "sidecar_frame_id": frame_id,
                "materialization_mode": materialization_mode,
                "score_corpus_ref": score_corpus.corpus_ref.model_dump(
                    mode="json",
                    exclude_none=True,
                ),
                "row_count": int(len(output_frame)),
                "split_counts": split_counts,
                "data_fingerprint": data_fingerprint,
                "target_access_audit": target_access_audit.model_dump(
                    mode="json",
                    exclude_none=True,
                ),
            },
        ),
        producer=producer,
        producer_git_sha=current_git_sha(repo_root=REPO_ROOT),
    )
    write_parquet_dataframe(output_frame, frame_path)
    write_manifest(frame_manifest, manifest_path)
    return frame_manifest, frame_path


def _run_transform(
    *,
    request: SidecarMaterializationRequest,
    recipe_spec: SidecarRecipeSpec,
    state_manifest: SidecarStateManifest,
    state: FittedSidecarState,
    score_frame: pd.DataFrame,
    score_corpus_ref: SidecarCorpusRef,
    loaded_feature_sources: tuple[str, ...],
    materialization_mode: SidecarMaterializationMode,
) -> pd.DataFrame:
    """Run recipe transform and validate output before any frame write."""

    _validate_join_keys_unique(
        score_frame,
        join_keys=recipe_spec.join_keys,
        context="score feature frame",
    )
    state_ref = _state_ref(
        state_manifest=state_manifest,
        score_corpus_ref=score_corpus_ref,
        materialization_mode=materialization_mode,
    )
    if materialization_mode in {"heldout_safe_transform", "fresh_transform"}:
        if state_ref.state_role not in {
            "heldout_safe_final_fit",
            "frozen_reference",
            "successor_refit",
        }:
            raise SidecarMaterializationError(
                "heldout/fresh transform requires a heldout-safe, frozen-reference, "
                "or successor-refit state"
            )
    transform_input = target_blind_transform_frame(
        source_frame=score_frame,
        recipe_spec=recipe_spec,
        loaded_feature_sources=loaded_feature_sources,
    )
    resolved_recipe = _resolved_recipe(recipe_spec)
    output_frame = resolved_recipe.transform(
        state,
        transform_input.frame,
        recipe_spec,
        SidecarScoreContext(
            sidecar_frame_id=SidecarFrameId(_required_frame_id(request)),
            materialization_mode=materialization_mode,
            score_corpus_ref=score_corpus_ref,
            state_role=state_manifest.state_role,
            loaded_feature_sources=loaded_feature_sources,
            forbidden_transform_columns=recipe_spec.forbidden_transform_columns,
        ),
    )
    _validate_sidecar_output_frame(
        output_frame=output_frame,
        scoring_frame=score_frame,
        recipe_spec=recipe_spec,
    )
    return output_frame


def _load_recipe_spec(request: SidecarMaterializationRequest) -> SidecarRecipeSpec:
    """Load and validate the requested sidecar recipe spec."""

    if request.recipe_spec_path is None:
        raise SidecarMaterializationError("recipe_spec_path is required")
    recipe_spec = SidecarRecipeSpec.model_validate(
        load_yaml_file(request.recipe_spec_path)
    )
    _ensure_recipe_can_materialize(recipe_spec)
    return recipe_spec


def _ensure_recipe_can_materialize(recipe_spec: SidecarRecipeSpec) -> None:
    """Reject recipe contracts that cannot produce promotion-candidate frames."""

    if recipe_spec.target_dependency == "diagnostic_only":
        raise SidecarMaterializationError(
            "diagnostic_only sidecar recipes cannot be materialized for promotion "
            "candidate outputs"
        )


def _resolved_recipe(recipe_spec: SidecarRecipeSpec):
    """Resolve recipe functions with materialization-flavored errors."""

    try:
        return resolve_recipe_functions(recipe_spec)
    except SidecarRecipeResolutionError as exc:
        raise SidecarMaterializationError(str(exc)) from exc


def _resolve_corpus(
    request: SidecarCorpusMaterializationRequest,
    *,
    recipe_spec: SidecarRecipeSpec,
    ml_lab_root: Path,
    train_eligibility_refs: tuple[TrainEligibilityMaterializationRef, ...],
) -> _ResolvedCorpus:
    """Resolve manifests, feature payload, split assignments, and corpus refs."""

    export_manifest = _read_dataset_export_manifest(request, ml_lab_root=ml_lab_root)
    feature_manifest = _read_feature_frame_manifest(request, ml_lab_root=ml_lab_root)
    split_manifest = _read_split_manifest(request, ml_lab_root=ml_lab_root)
    feature_frame = read_parquet(
        feature_frame_data_path(
            request.dataset_id,
            request.source_feature_frame_id,
            ml_lab_root=ml_lab_root,
        )
    )
    _validate_feature_frame_contract(
        request,
        recipe_spec=recipe_spec,
        feature_manifest=feature_manifest,
        feature_frame=feature_frame,
    )
    split_frame = _read_split_frame(request, ml_lab_root=ml_lab_root)
    feature_frame = _attach_split_column(
        feature_frame,
        split_manifest=split_manifest,
        split_frame=split_frame,
    )
    if request.partition_names:
        if "split" not in feature_frame.columns:
            raise SidecarMaterializationError(
                "partition selection requires a split column"
            )
        feature_frame = feature_frame.loc[
            feature_frame["split"].astype(str).isin(request.partition_names)
        ].copy()

    train_eligibility_refs = _load_train_eligibility_refs(
        train_eligibility_refs=train_eligibility_refs,
        ml_lab_root=ml_lab_root,
    )
    train_eligibility_export_ids = tuple(
        ref.export_id for ref in train_eligibility_refs
    )
    corpus_upstreams = [export_manifest, feature_manifest]
    if split_manifest is not None:
        corpus_upstreams.append(split_manifest)

    corpus_ref = SidecarCorpusRef(
        corpus_id=SidecarCorpusId(request.corpus_id),
        dataset_id=request.dataset_id,
        export_id=request.export_id,
        source_feature_frame_id=request.source_feature_frame_id,
        split_id=request.split_id,
        included_exports=request.included_exports,
        excluded_exports=request.excluded_exports,
        label_availability_policy=request.label_availability_policy,
        upstream_artifacts=tuple(
            _upstream_spec_ref(upstream) for upstream in corpus_upstreams
        ),
        required_train_eligibility_export_ids=train_eligibility_export_ids,
        required_train_eligibility_artifact_ids=tuple(
            f"{ref.dataset_id}:{ref.export_id}:train_eligibility"
            for ref in train_eligibility_refs
        ),
        train_eligibility_refs=train_eligibility_refs,
    )
    loaded_feature_sources = tuple(
        repo_relative_path(path, repo_root=repo_root_for_ml_lab_root(ml_lab_root))
        for path in (
            feature_frame_manifest_path(
                request.dataset_id,
                request.source_feature_frame_id,
                ml_lab_root=ml_lab_root,
            ),
            feature_frame_data_path(
                request.dataset_id,
                request.source_feature_frame_id,
                ml_lab_root=ml_lab_root,
            ),
            *(
                ()
                if request.split_id is None
                else (
                    split_manifest_path(
                        request.dataset_id,
                        request.split_id,
                        ml_lab_root=ml_lab_root,
                    ),
                    split_data_path(
                        request.dataset_id,
                        request.split_id,
                        ml_lab_root=ml_lab_root,
                    ),
                )
            ),
        )
    )
    return _ResolvedCorpus(
        request=request,
        corpus_ref=corpus_ref,
        export_manifest=export_manifest,
        feature_manifest=feature_manifest,
        feature_frame=feature_frame,
        split_manifest=split_manifest,
        split_frame=split_frame,
        loaded_feature_sources=loaded_feature_sources,
        upstream_artifacts=tuple(
            _upstream_manifest_ref(upstream) for upstream in corpus_upstreams
        ),
        upstream_fingerprints={
            f"{upstream.artifact_kind}:{upstream.artifact_id}": upstream.artifact_fingerprint
            for upstream in corpus_upstreams
        },
    )


def _read_dataset_export_manifest(
    request: SidecarCorpusMaterializationRequest,
    *,
    ml_lab_root: Path,
) -> DatasetExportManifest:
    """Read one dataset-export manifest and require the correct type."""

    manifest = read_manifest(
        dataset_export_manifest_path(
            request.dataset_id,
            request.export_id,
            ml_lab_root=ml_lab_root,
        )
    )
    if not isinstance(manifest, DatasetExportManifest):
        raise SidecarMaterializationError("expected a dataset-export manifest")
    if manifest.dataset_id != request.dataset_id:
        raise SidecarMaterializationError("dataset-export dataset mismatch")
    if manifest.export_id != request.export_id:
        raise SidecarMaterializationError("dataset-export ID mismatch")
    return manifest


def _read_feature_frame_manifest(
    request: SidecarCorpusMaterializationRequest,
    *,
    ml_lab_root: Path,
) -> FeatureFrameManifest:
    """Read one feature-frame manifest and require the correct type."""

    manifest = read_manifest(
        feature_frame_manifest_path(
            request.dataset_id,
            request.source_feature_frame_id,
            ml_lab_root=ml_lab_root,
        )
    )
    if not isinstance(manifest, FeatureFrameManifest):
        raise SidecarMaterializationError("expected a feature-frame manifest")
    if manifest.dataset_id != request.dataset_id:
        raise SidecarMaterializationError("feature-frame dataset mismatch")
    if manifest.export_id != request.export_id:
        raise SidecarMaterializationError("feature-frame export mismatch")
    if manifest.feature_frame_id != request.source_feature_frame_id:
        raise SidecarMaterializationError("feature-frame ID mismatch")
    if request.split_id is not None and manifest.split_id != request.split_id:
        raise SidecarMaterializationError("feature-frame split mismatch")
    return manifest


def _read_split_manifest(
    request: SidecarCorpusMaterializationRequest,
    *,
    ml_lab_root: Path,
) -> SplitManifest | None:
    """Read the requested split manifest when present."""

    if request.split_id is None:
        return None
    manifest = read_manifest(
        split_manifest_path(
            request.dataset_id,
            request.split_id,
            ml_lab_root=ml_lab_root,
        )
    )
    if not isinstance(manifest, SplitManifest):
        raise SidecarMaterializationError("expected a split manifest")
    if manifest.dataset_id != request.dataset_id:
        raise SidecarMaterializationError("split dataset mismatch")
    if manifest.export_id != request.export_id:
        raise SidecarMaterializationError("split export mismatch")
    return manifest


def _read_split_frame(
    request: SidecarCorpusMaterializationRequest,
    *,
    ml_lab_root: Path,
) -> pd.DataFrame | None:
    """Read split assignments when a split was requested."""

    if request.split_id is None:
        return None
    return read_parquet(
        split_data_path(
            request.dataset_id,
            request.split_id,
            ml_lab_root=ml_lab_root,
        )
    )


def _attach_split_column(
    feature_frame: pd.DataFrame,
    *,
    split_manifest: SplitManifest | None,
    split_frame: pd.DataFrame | None,
) -> pd.DataFrame:
    """Attach split assignments when feature data does not already include them."""

    if split_manifest is None or split_frame is None:
        return feature_frame.copy()
    group_key = split_manifest.group_key
    if group_key not in feature_frame.columns:
        raise SidecarMaterializationError(
            f"feature frame is missing split group key '{group_key}'"
        )
    if group_key not in split_frame.columns or "split" not in split_frame.columns:
        raise SidecarMaterializationError(
            "split assignments require group key and split"
        )
    split_assignments = split_frame.loc[:, [group_key, "split"]].copy()
    duplicate_split_keys = int(
        split_assignments.duplicated(subset=[group_key], keep=False).sum()
    )
    if duplicate_split_keys:
        raise SidecarMaterializationError(
            f"split assignments have duplicate group keys: {duplicate_split_keys}"
        )
    if "split" in feature_frame.columns:
        comparison = feature_frame.loc[:, [group_key, "split"]].merge(
            split_assignments.rename(columns={"split": "__manifest_split"}),
            on=group_key,
            how="left",
            validate="many_to_one",
        )
        if comparison["__manifest_split"].isna().any():
            raise SidecarMaterializationError(
                "feature frame has rows missing split assignments"
            )
        mismatches = (
            comparison["split"]
            .astype(str)
            .ne(comparison["__manifest_split"].astype(str))
        )
        if bool(mismatches.any()):
            raise SidecarMaterializationError(
                "embedded split column mismatches split manifest"
            )
        return feature_frame.copy()
    merged_frame = feature_frame.merge(
        split_assignments,
        on=group_key,
        how="left",
        validate="many_to_one",
    )
    if merged_frame["split"].isna().any():
        raise SidecarMaterializationError(
            "feature frame has rows missing split assignments"
        )
    return merged_frame


def _validate_feature_frame_contract(
    request: SidecarCorpusMaterializationRequest,
    *,
    recipe_spec: SidecarRecipeSpec,
    feature_manifest: FeatureFrameManifest,
    feature_frame: pd.DataFrame,
) -> None:
    """Validate corpus, feature-manifest, and recipe alignment."""

    if feature_manifest.row_count is not None and feature_manifest.row_count != len(
        feature_frame
    ):
        raise SidecarMaterializationError("feature-frame row_count mismatch")
    if (
        feature_manifest.cutoff_minutes is not None
        and feature_manifest.cutoff_minutes != recipe_spec.cutoff_minutes
    ):
        raise SidecarMaterializationError("feature-frame cutoff mismatch")
    missing_input_columns = [
        column
        for column in recipe_spec.input_columns
        if column not in feature_frame.columns
    ]
    if missing_input_columns:
        raise SidecarMaterializationError(
            f"feature frame is missing recipe input columns: {missing_input_columns}"
        )
    missing_join_keys = [
        column
        for column in recipe_spec.join_keys
        if column != "split" and column not in feature_frame.columns
    ]
    if missing_join_keys:
        raise SidecarMaterializationError(
            f"feature frame is missing recipe join keys: {missing_join_keys}"
        )
    if request.source_feature_frame_id != feature_manifest.feature_frame_id:
        raise SidecarMaterializationError("request source feature frame mismatch")


def _fit_labels_if_allowed(
    recipe_spec: SidecarRecipeSpec,
    *,
    fit_request: SidecarCorpusMaterializationRequest,
    ml_lab_root: Path,
) -> tuple[
    pd.DataFrame | None,
    tuple[str, ...],
    tuple[UpstreamArtifactRef, ...],
    dict[str, str],
]:
    """Load fit-only labels only when the recipe explicitly declares them."""

    if (
        recipe_spec.target_dependency != "fit_only"
        or recipe_spec.fit_label_view_id is None
    ):
        return None, (), (), {}
    if not recipe_spec.fit_label_fields:
        return None, (), (), {}
    if fit_request.label_availability_policy != "fit_only_labels_allowed":
        raise SidecarMaterializationError(
            "fit labels may load only when the fit corpus label policy is "
            "fit_only_labels_allowed"
        )
    manifest = read_manifest(
        label_view_manifest_path(
            fit_request.dataset_id,
            recipe_spec.fit_label_view_id,
            ml_lab_root=ml_lab_root,
        )
    )
    if not isinstance(manifest, LabelViewManifest):
        raise SidecarMaterializationError("expected a label-view manifest")
    if manifest.dataset_id != fit_request.dataset_id:
        raise SidecarMaterializationError("fit label-view dataset mismatch")
    if manifest.export_id != fit_request.export_id:
        raise SidecarMaterializationError("fit label-view export mismatch")
    label_frame = read_parquet(
        label_view_data_path(
            fit_request.dataset_id,
            recipe_spec.fit_label_view_id,
            ml_lab_root=ml_lab_root,
        )
    )
    missing_label_fields = [
        field
        for field in recipe_spec.fit_label_fields
        if field not in label_frame.columns
    ]
    if missing_label_fields:
        raise SidecarMaterializationError(
            f"fit label view missing fields: {missing_label_fields}"
        )
    missing_join_keys = [
        key for key in recipe_spec.join_keys if key not in label_frame.columns
    ]
    if missing_join_keys:
        raise SidecarMaterializationError(
            f"fit label view missing join keys: {missing_join_keys}"
        )
    selected_columns = [
        column
        for column in (*recipe_spec.join_keys, *recipe_spec.fit_label_fields)
        if column in label_frame.columns
    ]
    source_path = label_view_data_path(
        fit_request.dataset_id,
        recipe_spec.fit_label_view_id,
        ml_lab_root=ml_lab_root,
    )
    return (
        label_frame.loc[:, selected_columns].copy(),
        (
            repo_relative_path(
                source_path,
                repo_root=repo_root_for_ml_lab_root(ml_lab_root),
            ),
        ),
        (_upstream_manifest_ref(manifest),),
        {f"label_view:{manifest.artifact_id}": manifest.artifact_fingerprint},
    )


def _filter_fit_labels_to_fit_frame(
    labels: pd.DataFrame | None,
    *,
    fit_frame: pd.DataFrame,
    join_keys: tuple[str, ...],
) -> pd.DataFrame | None:
    """Filter allowed fit labels to the exact feature rows used by this fit."""

    if labels is None:
        return None
    _validate_join_keys_unique(
        fit_frame,
        join_keys=join_keys,
        context="fit feature frame",
    )
    _validate_join_keys_unique(
        labels,
        join_keys=join_keys,
        context="fit label view",
    )
    fit_keys = fit_frame.loc[:, list(join_keys)].drop_duplicates()
    filtered_labels = labels.merge(
        fit_keys,
        on=list(join_keys),
        how="inner",
        validate="one_to_one",
    )
    if _row_key_set(filtered_labels, join_keys) != _row_key_set(fit_frame, join_keys):
        raise SidecarMaterializationError(
            "fit label view does not cover the fitted feature row set"
        )
    return filtered_labels


def _load_train_eligibility_refs(
    *,
    train_eligibility_refs: tuple[TrainEligibilityMaterializationRef, ...],
    ml_lab_root: Path,
) -> tuple[TrainEligibilityRef, ...]:
    """Load Daniel-approved train-eligibility refs for successor fits."""

    refs: list[TrainEligibilityRef] = []
    for eligibility_ref in train_eligibility_refs:
        path = train_eligibility_manifest_path(
            eligibility_ref.dataset_id,
            eligibility_ref.export_id,
            ml_lab_root=ml_lab_root,
        )
        if not path.exists():
            raise SidecarMaterializationError(
                "successor fit requires a train-eligibility manifest approved by "
                "danielczar for "
                f"{eligibility_ref.dataset_id}/{eligibility_ref.export_id}"
            )
        manifest = read_manifest(path)
        if not isinstance(manifest, TrainEligibilityManifest):
            raise SidecarMaterializationError(
                f"expected train-eligibility manifest at {path}"
            )
        if manifest.dataset_id != eligibility_ref.dataset_id:
            raise SidecarMaterializationError(
                "train-eligibility dataset mismatch for "
                f"{eligibility_ref.dataset_id}/{eligibility_ref.export_id}"
            )
        if manifest.export_id != eligibility_ref.export_id:
            raise SidecarMaterializationError(
                "train-eligibility export mismatch for "
                f"{eligibility_ref.dataset_id}/{eligibility_ref.export_id}"
            )
        refs.append(
            TrainEligibilityRef(
                dataset_id=manifest.dataset_id,
                export_id=manifest.export_id,
                status=manifest.status,
                approved_by=manifest.approved_by,
                manifest_path=repo_relative_path(
                    path,
                    repo_root=repo_root_for_ml_lab_root(ml_lab_root),
                ),
                artifact_fingerprint=manifest.artifact_fingerprint,
                reason=manifest.reason,
            )
        )
    return tuple(refs)


def _train_eligibility_lineage(
    fit_corpus_ref: SidecarCorpusRef,
) -> tuple[tuple[UpstreamArtifactRef, ...], dict[str, str]]:
    """Return upstream manifest refs for successor-fit train eligibility."""

    upstream_refs = tuple(
        UpstreamArtifactRef(
            artifact_kind="train_eligibility",
            artifact_id=f"{ref.dataset_id}:{ref.export_id}:train_eligibility",
            artifact_fingerprint=cast(str, ref.artifact_fingerprint),
        )
        for ref in fit_corpus_ref.train_eligibility_refs
    )
    fingerprints = {
        f"train_eligibility:{ref.dataset_id}:{ref.export_id}": cast(
            str,
            ref.artifact_fingerprint,
        )
        for ref in fit_corpus_ref.train_eligibility_refs
    }
    return upstream_refs, fingerprints


def _load_source_state_manifest(
    request: SidecarMaterializationRequest,
    *,
    ml_lab_root: Path,
) -> SidecarStateManifest:
    """Read a transform-only source state manifest."""

    if request.source_state_manifest_path is None:
        raise SidecarMaterializationError("source_state_manifest_path is required")
    manifest = read_manifest(request.source_state_manifest_path)
    if not isinstance(manifest, SidecarStateManifest):
        raise SidecarMaterializationError("expected a sidecar-state manifest")
    return manifest


def _validate_state_matches_recipe(
    *,
    state_manifest: SidecarStateManifest,
    recipe_spec: SidecarRecipeSpec,
) -> None:
    """Reject transforms that pair a state with a different recipe spec."""

    if state_manifest.sidecar_recipe_id != recipe_spec.sidecar_recipe_id:
        raise SidecarMaterializationError(
            "source sidecar state recipe mismatch: "
            f"{state_manifest.sidecar_recipe_id} != {recipe_spec.sidecar_recipe_id}"
        )


def _load_state_payload(
    state_manifest: SidecarStateManifest,
    *,
    ml_lab_root: Path,
) -> FittedSidecarState:
    """Read and fingerprint-check one fitted state payload."""

    payload_path = _resolve_repo_path(
        state_manifest.state_payload_path,
        ml_lab_root=ml_lab_root,
    )
    payload = json.loads(payload_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise SidecarMaterializationError("sidecar state payload must be a JSON object")
    state_payload = cast(SidecarStatePayload, payload)
    payload_fingerprint = _payload_fingerprint(state_payload)
    if payload_fingerprint != state_manifest.state_payload_fingerprint:
        raise SidecarMaterializationError("sidecar state payload fingerprint mismatch")
    return FittedSidecarState(payload=state_payload)


def _validate_sidecar_output_frame(
    *,
    output_frame: pd.DataFrame,
    scoring_frame: pd.DataFrame,
    recipe_spec: SidecarRecipeSpec,
) -> None:
    """Validate row-grain and output schema before frame manifests are written."""

    expected_columns = [
        *recipe_spec.join_keys,
        *(column.name for column in recipe_spec.output_columns),
    ]
    missing_columns = [
        column for column in expected_columns if column not in output_frame.columns
    ]
    if missing_columns:
        raise SidecarMaterializationError(
            f"sidecar output is missing declared columns: {missing_columns}"
        )
    actual_columns = set(str(column) for column in output_frame.columns)
    expected_column_set = set(expected_columns)
    extra_columns = sorted(actual_columns - expected_column_set)
    if extra_columns:
        raise SidecarMaterializationError(
            f"sidecar output contains undeclared columns: {extra_columns}"
        )
    _validate_join_keys_unique(
        output_frame,
        join_keys=recipe_spec.join_keys,
        context="sidecar output frame",
    )
    score_keys = _row_key_set(scoring_frame, recipe_spec.join_keys)
    output_keys = _row_key_set(output_frame, recipe_spec.join_keys)
    if output_keys != score_keys:
        raise SidecarMaterializationError(
            "sidecar output row set does not match score feature frame"
        )


def _validate_join_keys_unique(
    frame: pd.DataFrame,
    *,
    join_keys: tuple[str, ...],
    context: str,
) -> None:
    """Reject duplicate row-grain keys."""

    missing_join_keys = [key for key in join_keys if key not in frame.columns]
    if missing_join_keys:
        raise SidecarMaterializationError(
            f"{context} is missing join keys: {missing_join_keys}"
        )
    duplicate_key_count = int(
        frame.duplicated(subset=list(join_keys), keep=False).sum()
    )
    if duplicate_key_count:
        raise SidecarMaterializationError(
            f"{context} has duplicate join keys: {duplicate_key_count}"
        )


def _row_key_set(
    frame: pd.DataFrame, join_keys: tuple[str, ...]
) -> set[tuple[object, ...]]:
    """Return the row-key set for one frame."""

    return set(frame.loc[:, list(join_keys)].itertuples(index=False, name=None))


def _validate_oof_fit_score_alignment(
    *,
    fit_train_rows: pd.DataFrame,
    score_train_rows: pd.DataFrame,
    join_keys: tuple[str, ...],
) -> None:
    """Require OOF fit and score train rows to cover the same row keys."""

    _validate_join_keys_unique(
        fit_train_rows,
        join_keys=join_keys,
        context="oof fit train frame",
    )
    _validate_join_keys_unique(
        score_train_rows,
        join_keys=join_keys,
        context="oof score train frame",
    )
    if _row_key_set(fit_train_rows, join_keys) != _row_key_set(
        score_train_rows,
        join_keys,
    ):
        raise SidecarMaterializationError(
            "oof-transform fit and score train row sets must match"
        )


def _state_ref(
    *,
    state_manifest: SidecarStateManifest,
    score_corpus_ref: SidecarCorpusRef,
    materialization_mode: SidecarMaterializationMode,
) -> SidecarStateRef:
    """Build a lifecycle-complete state ref for frame manifests."""

    try:
        return SidecarStateRef(
            sidecar_state_id=state_manifest.sidecar_state_id,
            sidecar_recipe_id=state_manifest.sidecar_recipe_id,
            state_role=state_manifest.state_role,
            fit_corpus_ref=state_manifest.fit_corpus_ref,
            score_corpus_ref=score_corpus_ref,
            materialization_mode=materialization_mode,
            state_generation=state_manifest.state_generation,
            refit_from_state_id=state_manifest.refit_from_state_id,
            artifact_fingerprint=state_manifest.artifact_fingerprint,
        )
    except ValueError as exc:
        raise SidecarMaterializationError(str(exc)) from exc


def _partition_corpus_ref(
    corpus_ref: SidecarCorpusRef,
    *,
    corpus_id: str,
    included_exports: tuple[str, ...],
    label_availability_policy: LabelAvailabilityPolicy,
) -> SidecarCorpusRef:
    """Return a copy of a corpus ref narrowed to a logical partition."""

    return corpus_ref.model_copy(
        update={
            "corpus_id": SidecarCorpusId(corpus_id),
            "included_exports": included_exports,
            "label_availability_policy": label_availability_policy,
        }
    )


def _fit_state_role(request: SidecarMaterializationRequest) -> SidecarStateRole:
    """Return the state role implied by a fit request."""

    if request.refit_from_state_id is not None:
        return "successor_refit"
    if request.materialization_mode == "diagnostic_transform":
        return "diagnostic_state"
    return "heldout_safe_final_fit"


def _required_fit_corpus(
    request: SidecarMaterializationRequest,
) -> SidecarCorpusMaterializationRequest:
    """Return the required fit corpus or raise a materialization error."""

    if request.fit_corpus is None:
        raise SidecarMaterializationError("fit_corpus is required")
    return request.fit_corpus


def _required_score_corpus(
    request: SidecarMaterializationRequest,
) -> SidecarCorpusMaterializationRequest:
    """Return the required score corpus or raise a materialization error."""

    if request.score_corpus is None:
        raise SidecarMaterializationError("score_corpus is required")
    return request.score_corpus


def _required_state_id(request: SidecarMaterializationRequest) -> str:
    """Return the requested state ID or raise."""

    if request.sidecar_state_id is None:
        raise SidecarMaterializationError("sidecar_state_id is required")
    return request.sidecar_state_id


def _required_frame_id(request: SidecarMaterializationRequest) -> str:
    """Return the requested frame ID or raise."""

    if request.sidecar_frame_id is None:
        raise SidecarMaterializationError("sidecar_frame_id is required")
    return request.sidecar_frame_id


def _validate_artifact_path_component(field_name: str, value: str | None) -> None:
    """Reject output IDs that would escape canonical artifact directories."""

    if value is None:
        return
    if not _SAFE_ARTIFACT_ID_RE.fullmatch(value):
        raise ValueError(
            f"{field_name} must be a safe artifact ID component, got {value!r}"
        )


def _validate_train_eligibility_refs(
    refs: tuple[TrainEligibilityMaterializationRef, ...],
) -> None:
    """Reject ambiguous duplicate train-eligibility refs."""

    artifact_ids = [f"{ref.dataset_id}:{ref.export_id}" for ref in refs]
    duplicate_artifact_ids = sorted(
        artifact_id
        for artifact_id in set(artifact_ids)
        if artifact_ids.count(artifact_id) > 1
    )
    if duplicate_artifact_ids:
        raise ValueError(f"duplicate train_eligibility_refs: {duplicate_artifact_ids}")
    export_ids = [ref.export_id for ref in refs]
    duplicate_export_ids = sorted(
        export_id for export_id in set(export_ids) if export_ids.count(export_id) > 1
    )
    if duplicate_export_ids:
        raise ValueError(
            "successor refit train_eligibility_refs must use unique export IDs "
            f"in V1: {duplicate_export_ids}"
        )


def _is_real_ml_lab_root(ml_lab_root: Path) -> bool:
    """Return whether a root points at this checkout's canonical ML lab tree."""

    return ml_lab_root.resolve() == ML_LAB_ROOT.resolve()


def _producer_manifest(recipe_spec: SidecarRecipeSpec | None) -> ProducerCodeManifest:
    """Build the standard producer-code manifest for sidecar materialization."""

    producer_paths = [
        REPO_ROOT / "dev" / "ml_lab" / "lib" / "sidecars" / "materialization.py",
        REPO_ROOT / "dev" / "ml_lab" / "lib" / "sidecars" / "protocol.py",
        REPO_ROOT / "dev" / "ml_lab" / "lib" / "sidecars" / "audits.py",
        REPO_ROOT / "dev" / "ml_lab" / "lib" / "sidecars" / "recipes.py",
    ]
    if recipe_spec is not None:
        module = importlib.import_module(recipe_spec.implementation.module)
        module_file = getattr(module, "__file__", None)
        if module_file is not None:
            producer_paths.append(Path(module_file))
    fingerprint = producer_code_fingerprint(
        entrypoint_path=REPO_ROOT
        / "dev"
        / "ml_lab"
        / "scripts"
        / "materialize_sidecar.py",
        producer_module_paths=producer_paths,
        repo_root=REPO_ROOT,
    )
    return ProducerCodeManifest.model_validate(fingerprint.model_dump(mode="json"))


def _artifact_fingerprint(
    *,
    recipe_spec: SidecarRecipeSpec | None,
    producer: ProducerCodeManifest,
    upstream_fingerprints: dict[str, str],
    execution_parameters: dict[str, object],
) -> str:
    """Return a semantic artifact fingerprint for one sidecar output."""

    normalized_spec_payload: dict[str, object] = (
        {}
        if recipe_spec is None
        else cast(dict[str, object], recipe_spec.normalized_payload())
    )
    return semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=normalized_spec_payload,
            upstream_artifact_fingerprints=upstream_fingerprints,
            execution_parameters=execution_parameters,
            producer_code_fingerprint=producer.producer_code_fingerprint,
        )
    )


def _payload_fingerprint(payload: SidecarStatePayload) -> str:
    """Return a stable fingerprint for a JSON state payload."""

    return sha256_hex(stable_json_dumps(cast(dict[str, object], payload)))


def _frame_payload_fingerprint(frame: pd.DataFrame) -> str:
    """Return a deterministic fingerprint for one sidecar frame payload."""

    json_records = frame.to_json(orient="records", double_precision=12)
    return hashlib.sha256(json_records.encode("utf-8")).hexdigest()


def _upstream_manifest_ref(manifest: object) -> UpstreamArtifactRef:
    """Return a manifest-level upstream artifact ref."""

    artifact_kind = getattr(manifest, "artifact_kind")
    artifact_id = getattr(manifest, "artifact_id")
    artifact_fingerprint = getattr(manifest, "artifact_fingerprint")
    return UpstreamArtifactRef(
        artifact_kind=artifact_kind,
        artifact_id=str(artifact_id),
        artifact_fingerprint=str(artifact_fingerprint),
    )


def _upstream_spec_ref(manifest: object) -> UpstreamArtifactRefSpec:
    """Return a corpus-ref upstream artifact ref."""

    upstream = _upstream_manifest_ref(manifest)
    return UpstreamArtifactRefSpec(
        artifact_kind=upstream.artifact_kind,
        artifact_id=upstream.artifact_id,
        artifact_fingerprint=upstream.artifact_fingerprint,
    )


def _split_counts(frame: pd.DataFrame) -> dict[str, int]:
    """Return split counts for one sidecar output frame."""

    if "split" not in frame.columns:
        return {"all": int(len(frame))}
    return {
        str(split_name): int(count)
        for split_name, count in frame["split"].value_counts().sort_index().items()
    }


def _stable_fold_indexes(
    frame: pd.DataFrame,
    *,
    join_keys: tuple[str, ...],
    n_folds: int,
) -> list[int]:
    """Assign deterministic OOF fold indexes from declared join keys."""

    indexes: list[int] = []
    for values in frame.loc[:, list(join_keys)].itertuples(index=False, name=None):
        key = "|".join(str(value) for value in values)
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        indexes.append(int(digest[:8], 16) % n_folds)
    return indexes


def _ensure_output_absent(path: Path) -> None:
    """Reject writes that would overwrite an existing sidecar artifact path."""

    if path.exists():
        raise FileExistsError(
            f"refusing to overwrite existing sidecar artifact: {path}"
        )


def _resolve_repo_path(path_text: str, *, ml_lab_root: Path) -> Path:
    """Resolve a manifest-stored path against the inferred repo root."""

    path = Path(path_text)
    if path.is_absolute():
        return path
    return repo_root_for_ml_lab_root(ml_lab_root) / path
