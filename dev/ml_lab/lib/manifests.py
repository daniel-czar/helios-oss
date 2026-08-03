"""Typed manifest contracts for ML lab artifacts and runs."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from dev.ml_lab.lib.types import (
    ArtifactKind,
    ArtifactReuseStatus,
    CachePolicy,
    DecisionPolicyType,
    EnsemblePolicyType,
    OutputKind,
    PackageValidationStatus,
    RequiredPackageKind,
    SchemaVersion,
    SidecarFrameId,
    SidecarMaterializationMode,
    SidecarPackageId,
    SidecarRecipeId,
    SidecarStateId,
    SidecarStateRole,
    SplitAssignmentPolicy,
    TargetDependency,
    ValidationEvidenceKind,
)
from dev.ml_lab.lib.specs.common import (
    DenominatorAccountingContract,
    OutputColumnDescriptor,
    SidecarCorpusRef,
    SidecarStateRef,
    SidecarStateSetRef,
    TargetAccessAudit,
    TrainEligibilityRef,
)


class ManifestBaseModel(BaseModel):
    """Base model with strict frozen validation for manifest contracts."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class ProducerCodeManifest(ManifestBaseModel):
    """Record the producer-code contract used for semantic identity."""

    entrypoint_path: str
    resolved_file_paths: tuple[str, ...] = Field(min_length=1)
    producer_code_fingerprint: str

    @model_validator(mode="after")
    def validate_entrypoint_membership(self) -> "ProducerCodeManifest":
        """Require the entrypoint to appear in the resolved file list."""

        if self.entrypoint_path not in self.resolved_file_paths:
            raise ValueError("entrypoint_path must appear in resolved_file_paths")
        return self


class UpstreamArtifactRef(ManifestBaseModel):
    """Reference one upstream artifact by identity and fingerprint."""

    artifact_kind: ArtifactKind
    artifact_id: str
    artifact_fingerprint: str


def _duplicate_strings(values: tuple[str, ...]) -> list[str]:
    """Return duplicate strings in stable sorted order."""

    return sorted({value for value in values if values.count(value) > 1})


def _output_column_names(
    output_columns: tuple[OutputColumnDescriptor, ...],
) -> tuple[str, ...]:
    """Return output column names from a descriptor tuple."""

    return tuple(column.name for column in output_columns)


_HELDOUT_SAFE_SIDECAR_STATE_ROLES: set[SidecarStateRole] = {
    "heldout_safe_final_fit",
    "frozen_reference",
    "successor_refit",
}
_OOF_LOCAL_PARTITION_SAFETY_VALUES = {"fold_local_oof", "oof_safe"}
_HELDOUT_PARTITION_SAFETY_VALUES = {"heldout_safe"}


def _require_upstream_artifacts(
    manifest_name: str,
    upstream_artifacts: tuple[UpstreamArtifactRef, ...],
) -> None:
    """Require explicit upstream lineage for derived sidecar artifacts."""

    if not upstream_artifacts:
        raise ValueError(f"{manifest_name} must declare upstream_artifacts")


def _missing_state_ref_lifecycle_fields(state_ref: SidecarStateRef) -> list[str]:
    """Return missing lifecycle fields required for concrete state use."""

    missing_fields: list[str] = []
    if state_ref.fit_corpus_ref is None:
        missing_fields.append("fit_corpus_ref")
    if state_ref.score_corpus_ref is None:
        missing_fields.append("score_corpus_ref")
    if state_ref.materialization_mode is None:
        missing_fields.append("materialization_mode")
    if state_ref.artifact_fingerprint is None:
        missing_fields.append("artifact_fingerprint")
    return missing_fields


def _require_state_ref_lifecycle_evidence(
    state_refs: tuple[SidecarStateRef, ...],
    *,
    manifest_name: str,
) -> None:
    """Require state refs to carry lifecycle evidence consumers can audit."""

    for state_ref in state_refs:
        missing_fields = _missing_state_ref_lifecycle_fields(state_ref)
        if missing_fields:
            raise ValueError(
                f"{manifest_name} require lifecycle-complete sidecar state refs; "
                f"{state_ref.sidecar_state_id} missing {missing_fields}"
            )


def _require_upstream_ref(
    upstream_artifacts: tuple[UpstreamArtifactRef, ...],
    *,
    artifact_kind: ArtifactKind,
    artifact_id: str,
    artifact_fingerprint: str | None,
    context: str,
) -> None:
    """Require upstream lineage to cover one declared package member."""

    matching_refs = tuple(
        upstream_artifact
        for upstream_artifact in upstream_artifacts
        if upstream_artifact.artifact_kind == artifact_kind
        and upstream_artifact.artifact_id == artifact_id
    )
    if not matching_refs:
        raise ValueError(
            f"{context} upstream_artifacts must cover {artifact_kind} '{artifact_id}'"
        )
    if artifact_fingerprint is None:
        return
    if not any(
        ref.artifact_fingerprint == artifact_fingerprint for ref in matching_refs
    ):
        raise ValueError(
            f"{context} upstream_artifacts fingerprint mismatch for "
            f"{artifact_kind} '{artifact_id}'"
        )


def sidecar_frame_artifact_id(dataset_id: str, sidecar_frame_id: SidecarFrameId) -> str:
    """Return the dataset-scoped sidecar-frame artifact identity."""

    return f"{dataset_id}:{sidecar_frame_id}"


def _sidecar_frame_ref_key(frame_ref: "SidecarFrameRef") -> str:
    """Return the dataset-scoped sidecar-frame identity key."""

    return sidecar_frame_artifact_id(frame_ref.dataset_id, frame_ref.sidecar_frame_id)


def _train_eligibility_artifact_id(dataset_id: str, export_id: str) -> str:
    """Return the export-scoped train-eligibility artifact identity."""

    return f"{dataset_id}:{export_id}:train_eligibility"


def _train_eligibility_manifest_path(ref: TrainEligibilityRef) -> str:
    """Return the repo-relative canonical manifest path for one approval ref."""

    return (
        f"dev/ml_lab/datasets/{ref.dataset_id}/exports/{ref.export_id}/"
        "train_eligibility/manifest.json"
    )


def _sidecar_frame_ref_manifest_path(frame_ref: "SidecarFrameRef") -> str:
    """Return the repo-relative canonical manifest path for one frame ref."""

    return (
        f"dev/ml_lab/datasets/{frame_ref.dataset_id}/sidecars/"
        f"{frame_ref.sidecar_frame_id}/manifest.json"
    )


class PredictionHeadManifest(ManifestBaseModel):
    """Describe one emitted prediction head."""

    head_id: str
    task_id: str
    output_kind: OutputKind


class PredictionInputRef(ManifestBaseModel):
    """Reference one input prediction head for an ensemble contract."""

    prediction_artifact_id: str
    stage_id: str
    head_id: str
    artifact_fingerprint: str


class RunArtifactRef(ManifestBaseModel):
    """Reference one artifact consumed or produced by a run."""

    artifact_kind: ArtifactKind
    artifact_id: str
    artifact_fingerprint: str
    canonical_path: str
    materialization_status: ArtifactReuseStatus


class ArtifactManifestBase(ManifestBaseModel):
    """Common fields shared by artifact manifests and run records."""

    schema_version: SchemaVersion = Field(default="v1")
    artifact_fingerprint: str
    producer: ProducerCodeManifest
    producer_git_sha: str | None = None

    @property
    def artifact_id(self) -> str:
        """Return the canonical artifact identifier."""

        raise NotImplementedError


class ExportScopedArtifactManifest(ArtifactManifestBase):
    """Common lineage fields for manifests anchored to one dataset export."""

    dataset_id: str
    export_id: str
    upstream_artifacts: tuple[UpstreamArtifactRef, ...] = Field(default_factory=tuple)


class DatasetExportManifest(ExportScopedArtifactManifest):
    """Manifest for one immutable dataset export."""

    artifact_kind: Literal["dataset_export"] = "dataset_export"
    membership_oracle_path: str
    row_counts: dict[str, int] = Field(min_length=1)
    source_table_names: tuple[str, ...] = Field(default_factory=tuple)
    source_provenance: dict[str, object] = Field(default_factory=dict)
    extracted_at_utc: str | None = None

    @property
    def artifact_id(self) -> str:
        """Return the dataset-export identifier."""

        return self.export_id

    @model_validator(mode="after")
    def validate_no_upstream_artifacts(self) -> "DatasetExportManifest":
        """Dataset exports should not claim artifact-native upstream lineage."""

        if self.upstream_artifacts:
            raise ValueError("dataset exports must not declare upstream_artifacts")
        return self


class DerivedRepresentationManifest(ExportScopedArtifactManifest):
    """Manifest for one derived representation rooted on one export."""

    artifact_kind: Literal["derived_representation"] = "derived_representation"
    representation_id: str
    source_export_id: str
    representation_kind: str
    build_parameters: dict[str, object] = Field(default_factory=dict)
    produced_at_utc: str | None = None

    @property
    def artifact_id(self) -> str:
        """Return the representation identifier."""

        return self.representation_id

    @model_validator(mode="after")
    def validate_source_export_lineage(self) -> "DerivedRepresentationManifest":
        """Keep owning-export and source-export lineage explicit and aligned."""

        if self.source_export_id != self.export_id:
            raise ValueError(
                "source_export_id must match export_id for v1 representations"
            )
        return self


class TargetMatrixManifest(ExportScopedArtifactManifest):
    """Manifest for one materialized target-matrix artifact."""

    artifact_kind: Literal["target_matrix"] = "target_matrix"
    target_matrix_id: str
    target_recipe_id: str
    recipe_kind: str
    target_input_source_kind: str
    output_columns: tuple[str, ...] = Field(min_length=1)
    recipe_parameters: dict[str, object] = Field(default_factory=dict)
    required_source_tables: tuple[str, ...] = Field(min_length=1)
    target_input_alignment_policy: dict[str, Any] = Field(default_factory=dict)
    membership_pool_count: int = Field(ge=0)
    row_count: int | None = Field(default=None, ge=0)
    all_null_row_count: int | None = Field(default=None, ge=0)
    all_null_reason_counts: dict[str, int] = Field(default_factory=dict)
    produced_at_utc: str | None = None

    @property
    def artifact_id(self) -> str:
        """Return the target-matrix identifier."""

        return self.target_matrix_id

    @model_validator(mode="after")
    def validate_output_fields(self) -> "TargetMatrixManifest":
        """Ensure the target-matrix contract stays internally consistent."""

        if len(self.output_columns) != len(set(self.output_columns)):
            raise ValueError("output_columns must be unique")
        if not self.upstream_artifacts:
            raise ValueError("target matrices must declare upstream_artifacts")
        if len(self.required_source_tables) != len(set(self.required_source_tables)):
            raise ValueError("required_source_tables must be unique")
        if any(value < 0 for value in self.all_null_reason_counts.values()):
            raise ValueError("all_null_reason_counts must be non-negative")
        if self.membership_pool_count is not None and self.row_count is not None:
            if self.membership_pool_count != self.row_count:
                raise ValueError("membership_pool_count must match row_count")
        if self.row_count is not None and self.all_null_row_count is not None:
            if self.all_null_row_count > self.row_count:
                raise ValueError("all_null_row_count must not exceed row_count")
        if self.all_null_row_count is not None and (
            sum(self.all_null_reason_counts.values()) != self.all_null_row_count
        ):
            raise ValueError("all_null_reason_counts must sum to all_null_row_count")
        return self


class LabelSourceManifest(ExportScopedArtifactManifest):
    """Manifest for one imported external label-source artifact."""

    artifact_kind: Literal["label_source"] = "label_source"
    label_source_id: str
    source_kind: str
    original_path: str
    content_hash: str
    data_fingerprint: str
    join_key: str
    output_columns: tuple[str, ...] = Field(min_length=1)
    column_mapping: dict[str, str] = Field(default_factory=dict)
    dedupe_policy: str
    parser_version: str
    row_count: int = Field(ge=0)
    unmatched_row_count: int = Field(default=0, ge=0)
    produced_at_utc: str | None = None

    @property
    def artifact_id(self) -> str:
        """Return the label-source identifier."""

        return self.label_source_id

    @model_validator(mode="after")
    def validate_import_contract(self) -> "LabelSourceManifest":
        """Ensure the imported label-source manifest is internally consistent."""

        if len(self.output_columns) != len(set(self.output_columns)):
            raise ValueError("output_columns must be unique")
        if self.join_key in set(self.output_columns):
            raise ValueError("output_columns cannot include join_key")
        if self.unmatched_row_count > self.row_count:
            raise ValueError("unmatched_row_count must not exceed row_count")
        if not self.upstream_artifacts:
            raise ValueError("label sources must declare upstream_artifacts")
        missing_mappings = sorted(set(self.output_columns) - set(self.column_mapping))
        if missing_mappings:
            raise ValueError(
                f"column_mapping must cover output_columns: {missing_mappings}"
            )
        return self


class LabelViewManifest(ExportScopedArtifactManifest):
    """Manifest for one materialized label view."""

    artifact_kind: Literal["label_view"] = "label_view"
    label_view_id: str
    output_columns: tuple[str, ...] = Field(min_length=1)
    primary_outcome_field: str | None = None
    weak_label_fields: tuple[str, ...] = Field(default_factory=tuple)
    target_column_semantics: dict[str, dict[str, object]] = Field(default_factory=dict)
    label_source_merge_semantics: tuple[dict[str, object], ...] = Field(
        default_factory=tuple
    )
    row_count: int | None = Field(default=None, ge=0)
    produced_at_utc: str | None = None

    @property
    def artifact_id(self) -> str:
        """Return the label-view identifier."""

        return self.label_view_id

    @model_validator(mode="after")
    def validate_output_fields(self) -> "LabelViewManifest":
        """Ensure declared label fields resolve to the output columns."""

        output_columns = set(self.output_columns)
        if self.primary_outcome_field is not None and (
            self.primary_outcome_field not in output_columns
        ):
            raise ValueError("primary_outcome_field must appear in output_columns")
        missing_fields = sorted(set(self.weak_label_fields) - output_columns)
        if missing_fields:
            raise ValueError(
                f"weak_label_fields must appear in output_columns: {missing_fields}"
            )
        missing_semantic_fields = sorted(
            set(self.target_column_semantics) - output_columns
        )
        if missing_semantic_fields:
            raise ValueError(
                "target_column_semantics must reference output_columns: "
                f"{missing_semantic_fields}"
            )
        return self


class ReviewQueueManifest(ExportScopedArtifactManifest):
    """Manifest for one deterministic review queue."""

    artifact_kind: Literal["review_queue"] = "review_queue"
    review_queue_id: str
    label_view_id: str
    selection_predicates: tuple[str, ...] = Field(default_factory=tuple)
    priority_fields: tuple[str, ...] = Field(default_factory=tuple)
    summary_fields: tuple[str, ...] = Field(default_factory=tuple)
    evidence_policy: str | None = None
    evidence_missing_count: int | None = Field(default=None, ge=0)
    row_count: int | None = Field(default=None, ge=0)
    produced_at_utc: str | None = None

    @property
    def artifact_id(self) -> str:
        """Return the review-queue identifier."""

        return self.review_queue_id


class SplitTimestampSourceManifest(ManifestBaseModel):
    """Record the per-pool timestamp source used for chronological assignment."""

    source_kind: Literal["raw_table"]
    table_name: Literal["pool_metadata"]
    column: Literal["created_time"]
    join_key: Literal["pool_address"]

    @property
    def source_ref(self) -> str:
        """Return the durable timestamp source reference."""

        return f"raw.{self.table_name}.{self.column}"


class SplitBoundaryManifest(ManifestBaseModel):
    """Record one fixed split boundary in UTC."""

    partition: str
    end_exclusive_utc: datetime | None = None

    @model_validator(mode="after")
    def validate_boundary_timestamp(self) -> "SplitBoundaryManifest":
        """Require explicit timezone evidence on finite UTC boundaries."""

        if self.end_exclusive_utc is None:
            return self
        if (
            self.end_exclusive_utc.tzinfo is None
            or self.end_exclusive_utc.utcoffset() is None
        ):
            raise ValueError(
                "temporal split manifest boundaries must be timezone-aware"
            )
        return self


class SplitBoundaryPolicyManifest(ManifestBaseModel):
    """Record the chronological boundary policy used by split assignment."""

    mode: Literal["fixed_utc"]
    boundaries: tuple[SplitBoundaryManifest, ...] = Field(min_length=2)
    minimum_partition_counts: dict[str, Annotated[int, Field(gt=0)]] = Field(
        default_factory=dict
    )

    @model_validator(mode="after")
    def validate_boundary_order(self) -> "SplitBoundaryPolicyManifest":
        """Require final-open-only and strictly increasing finite boundaries."""

        partition_names = [boundary.partition for boundary in self.boundaries]
        if len(partition_names) != len(set(partition_names)):
            raise ValueError(
                "temporal split manifest boundary partitions must be unique"
            )
        unknown_minimum_count_partitions = sorted(
            set(self.minimum_partition_counts) - set(partition_names)
        )
        if unknown_minimum_count_partitions:
            raise ValueError(
                "temporal split manifest minimum_partition_counts references "
                f"undeclared partitions: {unknown_minimum_count_partitions}"
            )
        previous_boundary: datetime | None = None
        for index, boundary in enumerate(self.boundaries):
            boundary_timestamp = boundary.end_exclusive_utc
            if boundary_timestamp is None:
                if index != len(self.boundaries) - 1:
                    raise ValueError(
                        "only the final temporal split manifest boundary may be open-ended"
                    )
                continue
            if (
                boundary_timestamp.tzinfo is None
                or boundary_timestamp.utcoffset() is None
            ):
                raise ValueError(
                    "temporal split manifest boundaries must be timezone-aware"
                )
            if (
                previous_boundary is not None
                and boundary_timestamp <= previous_boundary
            ):
                raise ValueError(
                    "temporal split manifest boundaries must be strictly increasing"
                )
            previous_boundary = boundary_timestamp
        return self


class SplitPartitionTimeRange(ManifestBaseModel):
    """Record the observed timestamp range for one materialized partition."""

    min_timestamp_utc: str | None = None
    max_timestamp_utc: str | None = None
    row_count: int = Field(ge=0)


class TargetFreeAssignmentAudit(ManifestBaseModel):
    """Record runner-level evidence that split assignment did not load targets."""

    passed: bool = True
    loaded_timestamp_sources: tuple[str, ...] = Field(default_factory=tuple)
    loaded_raw_sources: tuple[str, ...] = Field(default_factory=tuple)
    loaded_representation_sources: tuple[str, ...] = Field(default_factory=tuple)
    loaded_feature_sources: tuple[str, ...] = Field(default_factory=tuple)
    loaded_label_sources: tuple[str, ...] = Field(default_factory=tuple)
    loaded_target_sources: tuple[str, ...] = Field(default_factory=tuple)
    loaded_research_view_sources: tuple[str, ...] = Field(default_factory=tuple)
    assignment_completed_before_feature_build: bool = True
    assignment_completed_before_evaluation: bool = True

    @model_validator(mode="after")
    def validate_target_free_audit(self) -> "TargetFreeAssignmentAudit":
        """Reject passing audits that loaded target-bearing sources."""

        if not self.passed:
            return self
        if self.loaded_timestamp_sources != ("raw.pool_metadata.created_time",):
            raise ValueError(
                "passing temporal assignment audit must use raw.pool_metadata.created_time"
            )
        required_raw_sources = {"raw.pool_membership", "raw.pool_metadata"}
        if set(self.loaded_raw_sources) != required_raw_sources or len(
            self.loaded_raw_sources
        ) != len(required_raw_sources):
            raise ValueError(
                "passing temporal assignment audit must load only raw membership and metadata"
            )
        if self.loaded_representation_sources:
            raise ValueError(
                "passing temporal assignment audit must not load representations"
            )
        if self.loaded_feature_sources:
            raise ValueError("passing temporal assignment audit must not load features")
        if self.loaded_label_sources:
            raise ValueError("passing temporal assignment audit must not load labels")
        if self.loaded_target_sources:
            raise ValueError("passing temporal assignment audit must not load targets")
        if self.loaded_research_view_sources:
            raise ValueError(
                "passing temporal assignment audit must not load research views"
            )
        if not self.assignment_completed_before_feature_build:
            raise ValueError(
                "passing temporal assignment audit must complete before feature build"
            )
        if not self.assignment_completed_before_evaluation:
            raise ValueError(
                "passing temporal assignment audit must complete before evaluation"
            )
        return self


class SplitManifest(ExportScopedArtifactManifest):
    """Manifest for one deterministic split assignment artifact."""

    artifact_kind: Literal["split"] = "split"
    split_id: str
    label_view_id: str | None = None
    group_key: str
    assignment_policy: SplitAssignmentPolicy = "seeded_hash_ratio"
    validation_evidence_kind: ValidationEvidenceKind = "seeded_holdout"
    seed: int | None = None
    deterministic_policy: str = "seeded_hash_bucket"
    stratify_fields: tuple[str, ...] = Field(default_factory=tuple)
    partition_ratios: dict[str, float] = Field(default_factory=dict)
    partition_counts: dict[str, int] = Field(default_factory=dict)
    assignment_row_count: int | None = Field(default=None, ge=0)
    assignment_payload_fingerprint: str | None = None
    timestamp_source: SplitTimestampSourceManifest | None = None
    boundary_policy: SplitBoundaryPolicyManifest | None = None
    timezone_normalization: str | None = None
    null_timestamp_policy: Literal["fail"] | None = None
    null_timestamp_count: int | None = Field(default=None, ge=0)
    malformed_timestamp_count: int | None = Field(default=None, ge=0)
    excluded_count: int | None = Field(default=None, ge=0)
    partition_time_ranges: dict[str, SplitPartitionTimeRange] = Field(
        default_factory=dict
    )
    target_free_assignment_audit: TargetFreeAssignmentAudit | None = None
    upstream_timestamp_artifacts: tuple[UpstreamArtifactRef, ...] = Field(
        default_factory=tuple
    )
    loaded_source_tables: tuple[str, ...] = Field(default_factory=tuple)
    produced_at_utc: str | None = None

    @property
    def artifact_id(self) -> str:
        """Return the split identifier."""

        return self.split_id

    @model_validator(mode="after")
    def validate_split_evidence(self) -> "SplitManifest":
        """Require temporal holdout claims to carry manifest proof."""

        if self.assignment_row_count is not None and (
            sum(self.partition_counts.values()) != self.assignment_row_count
        ):
            raise ValueError("split partition_counts must sum to assignment_row_count")
        if self.validation_evidence_kind == "temporal_holdout":
            if self.assignment_policy != "chronological_cut":
                raise ValueError(
                    "temporal_holdout evidence requires chronological_cut assignment"
                )
            self._validate_temporal_evidence()
        if (
            self.assignment_policy == "chronological_cut"
            and self.validation_evidence_kind != "temporal_holdout"
        ):
            raise ValueError(
                "chronological_cut split manifests require temporal_holdout evidence"
            )
        if (
            self.assignment_policy == "seeded_hash_ratio"
            and self.validation_evidence_kind == "temporal_holdout"
        ):
            raise ValueError(
                "seeded_hash_ratio manifests cannot claim temporal_holdout evidence"
            )
        return self

    def _validate_temporal_evidence(self) -> None:
        """Require complete P5 temporal split evidence."""

        if self.timestamp_source is None:
            raise ValueError("temporal split manifests require timestamp_source")
        if self.group_key != "pool_address":
            raise ValueError("temporal split manifests require pool_address group_key")
        if self.label_view_id is not None:
            raise ValueError("temporal split manifests must not declare label_view_id")
        if self.seed is not None:
            raise ValueError("temporal split manifests must not declare seed")
        if self.stratify_fields:
            raise ValueError(
                "temporal split manifests must not declare stratify_fields"
            )
        if self.partition_ratios:
            raise ValueError(
                "temporal split manifests must not declare partition_ratios"
            )
        if self.deterministic_policy != "fixed_utc_chronological_cut":
            raise ValueError(
                "temporal split manifests require fixed_utc_chronological_cut policy"
            )
        if self.timestamp_source.source_ref != "raw.pool_metadata.created_time":
            raise ValueError(
                "temporal split manifests require raw.pool_metadata.created_time"
            )
        if self.timestamp_source.join_key != self.group_key:
            raise ValueError(
                "temporal split manifests require timestamp_source join_key to match group_key"
            )
        if self.boundary_policy is None:
            raise ValueError("temporal split manifests require boundary_policy")
        if self.boundary_policy.mode != "fixed_utc":
            raise ValueError("temporal split manifests require fixed_utc boundaries")
        if self.timezone_normalization != "UTC":
            raise ValueError("temporal split manifests require UTC normalization")
        if self.null_timestamp_policy != "fail":
            raise ValueError("temporal split manifests require fail null policy")
        if self.null_timestamp_count is None:
            raise ValueError("temporal split manifests require null timestamp counts")
        if self.malformed_timestamp_count is None:
            raise ValueError(
                "temporal split manifests require malformed timestamp counts"
            )
        if self.excluded_count is None:
            raise ValueError("temporal split manifests require excluded counts")
        if not self.partition_time_ranges:
            raise ValueError("temporal split manifests require partition time ranges")
        if self.assignment_payload_fingerprint is None:
            raise ValueError(
                "temporal split manifests require assignment payload fingerprint"
            )
        if self.target_free_assignment_audit is None:
            raise ValueError("temporal split manifests require target-free audit")
        if not self.target_free_assignment_audit.passed:
            raise ValueError(
                "temporal split manifests require passing target-free audit"
            )
        boundary_partitions = tuple(
            boundary.partition for boundary in self.boundary_policy.boundaries
        )
        if set(boundary_partitions) != set(self.partition_counts):
            raise ValueError(
                "temporal boundary partitions must match manifest partition_counts"
            )
        if set(self.partition_time_ranges) != set(self.partition_counts):
            raise ValueError(
                "temporal partition_time_ranges must match partition_counts"
            )
        self._validate_temporal_minimum_partition_counts()
        self._validate_temporal_partition_time_ranges()
        if not self.upstream_timestamp_artifacts:
            raise ValueError(
                "temporal split manifests require upstream timestamp artifacts"
            )
        expected_upstream_ref = UpstreamArtifactRef(
            artifact_kind="dataset_export",
            artifact_id=self.export_id,
            artifact_fingerprint=(
                self.upstream_artifacts[0].artifact_fingerprint
                if self.upstream_artifacts
                else ""
            ),
        )
        if self.upstream_artifacts != (
            expected_upstream_ref,
        ) or self.upstream_timestamp_artifacts != (expected_upstream_ref,):
            raise ValueError(
                "temporal split manifests require dataset_export-only upstream timestamp artifacts"
            )
        required_source_tables = {"raw.pool_membership", "raw.pool_metadata"}
        if set(self.loaded_source_tables) != required_source_tables or len(
            self.loaded_source_tables
        ) != len(required_source_tables):
            raise ValueError(
                "temporal split manifests must record only raw.pool_membership and raw.pool_metadata"
            )

    def _validate_temporal_minimum_partition_counts(self) -> None:
        """Validate temporal minimum partition counts against observed counts."""

        if self.boundary_policy is None:
            raise ValueError("temporal split manifests require boundary_policy")
        for (
            partition,
            minimum_count,
        ) in self.boundary_policy.minimum_partition_counts.items():
            observed_count = self.partition_counts.get(partition)
            if observed_count is None:
                raise ValueError(
                    "temporal split manifest minimum_partition_counts references "
                    f"undeclared partition '{partition}'"
                )
            if observed_count < minimum_count:
                raise ValueError(
                    "temporal split manifest partition_counts do not satisfy "
                    f"minimum_partition_counts for '{partition}'"
                )

    def _validate_temporal_partition_time_ranges(self) -> None:
        """Validate observed partition timestamp ranges against fixed boundaries."""

        if self.boundary_policy is None:
            raise ValueError("temporal split manifests require boundary_policy")
        lower_bound: datetime | None = None
        for boundary in self.boundary_policy.boundaries:
            partition = boundary.partition
            partition_range = self.partition_time_ranges[partition]
            expected_count = self.partition_counts[partition]
            if partition_range.row_count != expected_count:
                raise ValueError(
                    "temporal partition_time_ranges row_count must match partition_counts"
                )
            if expected_count == 0:
                if (
                    partition_range.min_timestamp_utc is not None
                    or partition_range.max_timestamp_utc is not None
                ):
                    raise ValueError(
                        "empty temporal partition ranges must not record timestamps"
                    )
                lower_bound = boundary.end_exclusive_utc
                continue
            if (
                partition_range.min_timestamp_utc is None
                or partition_range.max_timestamp_utc is None
            ):
                raise ValueError(
                    "non-empty temporal partition ranges require min/max timestamps"
                )
            min_timestamp = _parse_manifest_utc_timestamp(
                partition_range.min_timestamp_utc,
                field_name="min_timestamp_utc",
            )
            max_timestamp = _parse_manifest_utc_timestamp(
                partition_range.max_timestamp_utc,
                field_name="max_timestamp_utc",
            )
            if min_timestamp > max_timestamp:
                raise ValueError(
                    "temporal partition_time_ranges min timestamp must be <= max timestamp"
                )
            if lower_bound is not None and min_timestamp < lower_bound.astimezone(
                timezone.utc
            ):
                raise ValueError(
                    "temporal partition_time_ranges fall before their partition lower boundary"
                )
            end_exclusive = boundary.end_exclusive_utc
            if end_exclusive is not None and max_timestamp >= end_exclusive.astimezone(
                timezone.utc
            ):
                raise ValueError(
                    "temporal partition_time_ranges must stay within half-open boundaries"
                )
            lower_bound = boundary.end_exclusive_utc


def _parse_manifest_utc_timestamp(value: str, *, field_name: str) -> datetime:
    """Parse one manifest timestamp and normalize it to UTC."""

    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"temporal {field_name} must be a valid timestamp") from exc
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError(f"temporal {field_name} must be timezone-aware")
    return timestamp.astimezone(timezone.utc)


class FeatureFrameManifest(ExportScopedArtifactManifest):
    """Manifest for one reusable feature frame."""

    artifact_kind: Literal["feature_frame"] = "feature_frame"
    feature_frame_id: str
    split_id: str
    source_representation_ids: tuple[str, ...] = Field(default_factory=tuple)
    feature_columns: tuple[str, ...] = Field(min_length=1)
    source_column_descriptors: tuple[str, ...] = Field(default_factory=tuple)
    cutoff_minutes: int | None = Field(default=None, ge=0)
    preprocessing_contract: dict[str, object] = Field(default_factory=dict)
    columns_with_missing: dict[str, int] | None = None
    fit_on_train_only: bool = True
    row_count: int | None = Field(default=None, ge=0)
    column_count: int | None = Field(default=None, ge=0)
    produced_at_utc: str | None = None

    @property
    def artifact_id(self) -> str:
        """Return the feature-frame identifier."""

        return self.feature_frame_id

    @model_validator(mode="after")
    def validate_representation_ids(self) -> "FeatureFrameManifest":
        """Reject duplicate source representation lineage."""

        if len(self.source_representation_ids) != len(
            set(self.source_representation_ids)
        ):
            raise ValueError("source_representation_ids must be unique")
        return self


class SidecarStateManifest(ArtifactManifestBase):
    """Manifest for one immutable fitted sidecar state."""

    artifact_kind: Literal["sidecar_state"] = "sidecar_state"
    sidecar_state_id: SidecarStateId
    sidecar_recipe_id: SidecarRecipeId
    fit_corpus_ref: SidecarCorpusRef
    target_dependency: TargetDependency
    state_role: SidecarStateRole
    knowledge_cutoff: str = Field(min_length=1)
    state_generation: str = Field(min_length=1)
    refit_from_state_id: SidecarStateId | None = None
    state_payload_path: str = Field(min_length=1)
    state_payload_fingerprint: str = Field(min_length=1)
    fit_label_view_id: str | None = None
    fit_label_fields: tuple[str, ...] = Field(default_factory=tuple)
    fit_partition_names: tuple[str, ...] = Field(default_factory=tuple)
    fit_row_count: int | None = Field(default=None, ge=0)
    upstream_artifacts: tuple[UpstreamArtifactRef, ...] = Field(default_factory=tuple)

    @property
    def artifact_id(self) -> str:
        """Return the sidecar-state identifier."""

        return str(self.sidecar_state_id)

    @model_validator(mode="after")
    def validate_state_manifest(self) -> "SidecarStateManifest":
        """Validate local fitted-state invariants."""

        _require_upstream_artifacts("sidecar state manifests", self.upstream_artifacts)

        duplicate_fit_labels = _duplicate_strings(self.fit_label_fields)
        if duplicate_fit_labels:
            raise ValueError(f"fit_label_fields must be unique: {duplicate_fit_labels}")
        if self.fit_label_fields and self.fit_label_view_id is None:
            raise ValueError("fit_label_fields require fit_label_view_id")
        if self.target_dependency == "none":
            if self.fit_label_view_id is not None or self.fit_label_fields:
                raise ValueError("target_dependency='none' forbids fit label fields")
        if self.state_role == "successor_refit":
            if self.refit_from_state_id is None:
                raise ValueError(
                    "successor_refit state manifests require refit_from_state_id"
                )
            if not self.fit_corpus_ref.required_train_eligibility_export_ids:
                raise ValueError(
                    "successor_refit state manifests require explicit train "
                    "eligibility exports"
                )
            refs_by_export = {
                ref.export_id: ref for ref in self.fit_corpus_ref.train_eligibility_refs
            }
            for export_id in self.fit_corpus_ref.required_train_eligibility_export_ids:
                train_eligibility_ref = refs_by_export[export_id]
                expected_path = _train_eligibility_manifest_path(train_eligibility_ref)
                if train_eligibility_ref.manifest_path != expected_path:
                    raise ValueError(
                        "successor_refit train eligibility manifest_path must match "
                        f"canonical path for export '{export_id}'"
                    )
                _require_upstream_ref(
                    self.upstream_artifacts,
                    artifact_kind="train_eligibility",
                    artifact_id=_train_eligibility_artifact_id(
                        train_eligibility_ref.dataset_id,
                        train_eligibility_ref.export_id,
                    ),
                    artifact_fingerprint=train_eligibility_ref.artifact_fingerprint,
                    context="successor_refit state manifests",
                )
        if (
            self.state_role != "successor_refit"
            and self.refit_from_state_id is not None
        ):
            raise ValueError(
                "refit_from_state_id is valid only for successor_refit states"
            )
        duplicate_partitions = _duplicate_strings(self.fit_partition_names)
        if duplicate_partitions:
            raise ValueError(
                f"fit_partition_names must be unique: {duplicate_partitions}"
            )
        return self


class SidecarFrameManifest(ExportScopedArtifactManifest):
    """Manifest for one materialized sidecar frame over a score corpus."""

    artifact_kind: Literal["sidecar_frame"] = "sidecar_frame"
    sidecar_frame_id: SidecarFrameId
    sidecar_recipe_id: SidecarRecipeId
    score_corpus_ref: SidecarCorpusRef
    source_sidecar_state_refs: tuple[SidecarStateRef, ...] = Field(
        default_factory=tuple
    )
    source_sidecar_state_set_ref: SidecarStateSetRef | None = None
    materialization_mode: SidecarMaterializationMode
    output_columns: tuple[OutputColumnDescriptor, ...] = Field(min_length=1)
    row_grain: str = Field(min_length=1)
    join_keys: tuple[str, ...] = Field(min_length=1)
    row_count: int = Field(ge=0)
    split_counts: dict[str, int] = Field(default_factory=dict)
    duplicate_key_count: int = Field(default=0, ge=0)
    partition_safety_by_split: dict[str, str] = Field(default_factory=dict)
    state_role_by_split: dict[str, SidecarStateRole] = Field(default_factory=dict)
    target_access_audit: TargetAccessAudit

    @property
    def artifact_id(self) -> str:
        """Return the sidecar-frame identifier."""

        return sidecar_frame_artifact_id(self.dataset_id, self.sidecar_frame_id)

    @model_validator(mode="after")
    def validate_frame_manifest(self) -> "SidecarFrameManifest":
        """Validate local sidecar-frame invariants."""

        _require_upstream_artifacts("sidecar frame manifests", self.upstream_artifacts)

        if self.score_corpus_ref.dataset_id != self.dataset_id:
            raise ValueError("score_corpus_ref.dataset_id must match dataset_id")
        if self.score_corpus_ref.export_id != self.export_id:
            raise ValueError("score_corpus_ref.export_id must match export_id")

        has_state_refs = bool(self.source_sidecar_state_refs)
        has_state_set_ref = self.source_sidecar_state_set_ref is not None
        if has_state_refs == has_state_set_ref:
            raise ValueError(
                "sidecar frames require exactly one of source_sidecar_state_refs "
                "or source_sidecar_state_set_ref"
            )

        state_refs = self.source_sidecar_state_refs
        if self.source_sidecar_state_set_ref is not None:
            state_refs = self.source_sidecar_state_set_ref.state_refs

        duplicate_state_ids = _duplicate_strings(
            tuple(str(ref.sidecar_state_id) for ref in state_refs)
        )
        if duplicate_state_ids:
            raise ValueError(
                f"source sidecar states must be unique: {duplicate_state_ids}"
            )
        mismatched_recipe_ids = sorted(
            {
                str(ref.sidecar_recipe_id)
                for ref in state_refs
                if ref.sidecar_recipe_id != self.sidecar_recipe_id
            }
        )
        if mismatched_recipe_ids:
            raise ValueError(
                f"source sidecar states reference other recipes: {mismatched_recipe_ids}"
            )
        for state_ref in state_refs:
            _require_upstream_ref(
                self.upstream_artifacts,
                artifact_kind="sidecar_state",
                artifact_id=str(state_ref.sidecar_state_id),
                artifact_fingerprint=state_ref.artifact_fingerprint,
                context="sidecar frame manifests",
            )

        duplicate_join_keys = _duplicate_strings(self.join_keys)
        if duplicate_join_keys:
            raise ValueError(f"join_keys must be unique: {duplicate_join_keys}")
        output_column_names = _output_column_names(self.output_columns)
        duplicate_output_columns = _duplicate_strings(output_column_names)
        if duplicate_output_columns:
            raise ValueError(
                f"output_columns must be unique: {duplicate_output_columns}"
            )
        join_key_collisions = sorted(set(output_column_names) & set(self.join_keys))
        if join_key_collisions:
            raise ValueError(
                f"output_columns must not collide with join_keys: {join_key_collisions}"
            )

        if any(count < 0 for count in self.split_counts.values()):
            raise ValueError("split_counts must be non-negative")
        if self.split_counts and sum(self.split_counts.values()) != self.row_count:
            raise ValueError("split_counts must sum to row_count")
        if self.duplicate_key_count > self.row_count:
            raise ValueError("duplicate_key_count must not exceed row_count")
        if self.materialization_mode == "refit_state":
            raise ValueError(
                "refit_state is a sidecar-state lifecycle marker, not a "
                "sidecar-frame materialization mode"
            )
        split_names = set(self.split_counts)
        if split_names and set(self.partition_safety_by_split) != split_names:
            raise ValueError("partition_safety_by_split must cover split_counts")

        if self.materialization_mode == "train_oof":
            if self.source_sidecar_state_set_ref is None:
                raise ValueError(
                    "train_oof frames require source_sidecar_state_set_ref"
                )
            _require_state_ref_lifecycle_evidence(
                state_refs,
                manifest_name="train_oof sidecar frames",
            )
            if not self.split_counts:
                raise ValueError("train_oof frames require split_counts")
            if not self.partition_safety_by_split:
                raise ValueError("train_oof frames require partition_safety_by_split")
            state_roles = {ref.state_role for ref in state_refs}
            if "fold_local_oof" not in state_roles:
                raise ValueError("train_oof frames require fold_local_oof state refs")
            if not (state_roles & _HELDOUT_SAFE_SIDECAR_STATE_ROLES):
                raise ValueError("train_oof frames require a heldout-safe state ref")
            if not self.state_role_by_split:
                raise ValueError("train_oof frames require state_role_by_split")
            if split_names and set(self.state_role_by_split) != split_names:
                raise ValueError("state_role_by_split must cover split_counts")
            split_roles = set(self.state_role_by_split.values())
            if split_roles - state_roles:
                raise ValueError(
                    "state_role_by_split must reference source sidecar state roles"
                )
            if "fold_local_oof" not in split_roles:
                raise ValueError(
                    "train_oof state_role_by_split requires fold_local_oof"
                )
            if not (split_roles & _HELDOUT_SAFE_SIDECAR_STATE_ROLES):
                raise ValueError(
                    "train_oof state_role_by_split requires a heldout-safe role"
                )
            unknown_safety_values = sorted(
                set(self.partition_safety_by_split.values())
                - _OOF_LOCAL_PARTITION_SAFETY_VALUES
                - _HELDOUT_PARTITION_SAFETY_VALUES
            )
            if unknown_safety_values:
                raise ValueError(
                    "train_oof partition_safety_by_split has unsupported values: "
                    f"{unknown_safety_values}"
                )
            invalid_split_roles = sorted(
                split_name
                for split_name, safety in self.partition_safety_by_split.items()
                if (
                    safety in _OOF_LOCAL_PARTITION_SAFETY_VALUES
                    and self.state_role_by_split.get(split_name) != "fold_local_oof"
                )
                or (
                    safety in _HELDOUT_PARTITION_SAFETY_VALUES
                    and self.state_role_by_split.get(split_name)
                    not in _HELDOUT_SAFE_SIDECAR_STATE_ROLES
                )
            )
            if invalid_split_roles:
                raise ValueError(
                    "train_oof state_role_by_split must match "
                    f"partition_safety_by_split: {invalid_split_roles}"
                )

        heldout_modes = {"heldout_safe_transform", "fresh_transform"}
        if self.materialization_mode in heldout_modes:
            _require_state_ref_lifecycle_evidence(
                state_refs,
                manifest_name="heldout/fresh sidecar frames",
            )
            mismatched_modes = sorted(
                str(ref.sidecar_state_id)
                for ref in state_refs
                if ref.materialization_mode != self.materialization_mode
            )
            if mismatched_modes:
                raise ValueError(
                    "heldout/fresh sidecar state refs must match frame "
                    f"materialization_mode: {mismatched_modes}"
                )
            mismatched_score_refs = sorted(
                str(ref.sidecar_state_id)
                for ref in state_refs
                if ref.score_corpus_ref is None
                or ref.score_corpus_ref.dataset_id != self.score_corpus_ref.dataset_id
                or ref.score_corpus_ref.export_id != self.score_corpus_ref.export_id
            )
            if mismatched_score_refs:
                raise ValueError(
                    "heldout/fresh sidecar state refs must match frame score corpus: "
                    f"{mismatched_score_refs}"
                )
            roles = {ref.state_role for ref in state_refs} | set(
                self.state_role_by_split.values()
            )
            invalid_roles = sorted(roles - _HELDOUT_SAFE_SIDECAR_STATE_ROLES)
            if invalid_roles:
                raise ValueError(
                    "heldout/fresh sidecar frames require heldout-safe state roles: "
                    f"{invalid_roles}"
                )
        return self


class SidecarFrameRef(ManifestBaseModel):
    """Dataset-scoped reference to one sidecar frame artifact."""

    dataset_id: str = Field(min_length=1)
    sidecar_frame_id: SidecarFrameId
    artifact_fingerprint: str = Field(min_length=1)
    manifest_path: str | None = None


class SidecarPackageManifest(ArtifactManifestBase):
    """Manifest for a sidecar package contract and validation result."""

    artifact_kind: Literal["sidecar_package"] = "sidecar_package"
    sidecar_package_id: SidecarPackageId
    required_sidecar_recipe_ids: tuple[SidecarRecipeId, ...] = Field(min_length=1)
    required_sidecar_state_refs: tuple[SidecarStateRef, ...] = Field(min_length=1)
    required_sidecar_frame_refs: tuple[SidecarFrameRef, ...] = Field(min_length=1)
    expected_output_schemas: dict[str, tuple[OutputColumnDescriptor, ...]] = Field(
        min_length=1
    )
    package_validation_status: PackageValidationStatus
    required_package_kind: RequiredPackageKind
    validation_reason: str | None = None
    validation_blockers: tuple[str, ...] = Field(default_factory=tuple)
    validation_evidence_kind: ValidationEvidenceKind = "seeded_holdout"
    semantic_validation_required: bool = True
    decision_stack_contract_ref: str | None = None
    expected_materialization_modes: dict[str, SidecarMaterializationMode] = Field(
        default_factory=dict
    )
    denominator_accounting_report_ref: str | None = None
    denominator_accounting_contract: DenominatorAccountingContract | None = None
    semantic_contract_refs: tuple[str, ...] = Field(default_factory=tuple)
    upstream_artifacts: tuple[UpstreamArtifactRef, ...] = Field(default_factory=tuple)

    @property
    def artifact_id(self) -> str:
        """Return the sidecar-package identifier."""

        return str(self.sidecar_package_id)

    @model_validator(mode="after")
    def validate_package_manifest(self) -> "SidecarPackageManifest":
        """Validate local sidecar-package invariants."""

        duplicate_recipe_ids = _duplicate_strings(
            tuple(str(recipe_id) for recipe_id in self.required_sidecar_recipe_ids)
        )
        if duplicate_recipe_ids:
            raise ValueError(
                f"required_sidecar_recipe_ids must be unique: {duplicate_recipe_ids}"
            )
        duplicate_state_ids = _duplicate_strings(
            tuple(
                str(state_ref.sidecar_state_id)
                for state_ref in self.required_sidecar_state_refs
            )
        )
        if duplicate_state_ids:
            raise ValueError(
                f"required_sidecar_state_refs must be unique: {duplicate_state_ids}"
            )
        recipe_ids = set(self.required_sidecar_recipe_ids)
        missing_recipe_refs = sorted(
            str(state_ref.sidecar_recipe_id)
            for state_ref in self.required_sidecar_state_refs
            if state_ref.sidecar_recipe_id not in recipe_ids
        )
        if missing_recipe_refs:
            raise ValueError(
                "required_sidecar_state_refs must reference required recipes: "
                f"{missing_recipe_refs}"
            )
        missing_state_fingerprints = sorted(
            str(state_ref.sidecar_state_id)
            for state_ref in self.required_sidecar_state_refs
            if state_ref.artifact_fingerprint is None
        )
        if missing_state_fingerprints:
            raise ValueError(
                "required_sidecar_state_refs require artifact_fingerprint: "
                f"{missing_state_fingerprints}"
            )
        duplicate_frame_ids = _duplicate_strings(
            tuple(
                _sidecar_frame_ref_key(frame_ref)
                for frame_ref in self.required_sidecar_frame_refs
            )
        )
        if duplicate_frame_ids:
            raise ValueError(
                f"required_sidecar_frame_refs must be unique: {duplicate_frame_ids}"
            )
        mismatched_frame_paths = sorted(
            _sidecar_frame_ref_key(frame_ref)
            for frame_ref in self.required_sidecar_frame_refs
            if frame_ref.manifest_path is not None
            and frame_ref.manifest_path != _sidecar_frame_ref_manifest_path(frame_ref)
        )
        if mismatched_frame_paths:
            raise ValueError(
                "required_sidecar_frame_refs manifest_path must match canonical "
                f"dataset-scoped paths: {mismatched_frame_paths}"
            )

        missing_schema_frame_ids = sorted(
            set(
                _sidecar_frame_ref_key(frame_ref)
                for frame_ref in self.required_sidecar_frame_refs
            )
            - set(self.expected_output_schemas)
        )
        if missing_schema_frame_ids:
            raise ValueError(
                "expected_output_schemas must cover required_sidecar_frame_refs: "
                f"{missing_schema_frame_ids}"
            )
        extra_schema_frame_ids = sorted(
            set(self.expected_output_schemas)
            - set(
                _sidecar_frame_ref_key(frame_ref)
                for frame_ref in self.required_sidecar_frame_refs
            )
        )
        if extra_schema_frame_ids:
            raise ValueError(
                "expected_output_schemas must not include undeclared sidecar frames: "
                f"{extra_schema_frame_ids}"
            )
        expected_frame_ids = {
            _sidecar_frame_ref_key(frame_ref)
            for frame_ref in self.required_sidecar_frame_refs
        }
        missing_mode_frame_ids = sorted(
            expected_frame_ids - set(self.expected_materialization_modes)
        )
        if missing_mode_frame_ids:
            raise ValueError(
                "expected_materialization_modes must cover "
                f"required_sidecar_frame_refs: {missing_mode_frame_ids}"
            )
        extra_mode_frame_ids = sorted(
            set(self.expected_materialization_modes) - expected_frame_ids
        )
        if extra_mode_frame_ids:
            raise ValueError(
                "expected_materialization_modes must not include undeclared "
                f"sidecar frames: {extra_mode_frame_ids}"
            )
        for schema_id, output_columns in self.expected_output_schemas.items():
            if not output_columns:
                raise ValueError(
                    f"{schema_id} expected output schema must be non-empty"
                )
            duplicate_outputs = _duplicate_strings(_output_column_names(output_columns))
            if duplicate_outputs:
                raise ValueError(
                    f"{schema_id} expected output schema has duplicate columns: "
                    f"{duplicate_outputs}"
                )

        if self.package_validation_status == "blocked" and not (
            self.validation_reason or self.validation_blockers
        ):
            raise ValueError("blocked sidecar packages require validation_reason")
        if (
            self.package_validation_status == "passed"
            and self.required_package_kind == "none"
        ):
            raise ValueError(
                "passed sidecar packages must declare required_package_kind"
            )
        if self.package_validation_status == "passed":
            _require_upstream_artifacts(
                "passed sidecar package manifests",
                self.upstream_artifacts,
            )
        if (
            self.package_validation_status == "passed"
            and not self.semantic_validation_required
        ):
            raise ValueError("passed sidecar packages require semantic validation")
        if (
            self.package_validation_status == "passed"
            and not self.semantic_contract_refs
        ):
            raise ValueError("passed semantic packages require semantic_contract_refs")
        if self.package_validation_status == "passed":
            for state_ref in self.required_sidecar_state_refs:
                _require_upstream_ref(
                    self.upstream_artifacts,
                    artifact_kind="sidecar_state",
                    artifact_id=str(state_ref.sidecar_state_id),
                    artifact_fingerprint=state_ref.artifact_fingerprint,
                    context="sidecar package manifests",
                )
            for frame_ref in self.required_sidecar_frame_refs:
                _require_upstream_ref(
                    self.upstream_artifacts,
                    artifact_kind="sidecar_frame",
                    artifact_id=_sidecar_frame_ref_key(frame_ref),
                    artifact_fingerprint=frame_ref.artifact_fingerprint,
                    context="sidecar package manifests",
                )
            for semantic_contract_ref in self.semantic_contract_refs:
                _require_upstream_ref(
                    self.upstream_artifacts,
                    artifact_kind="semantic_contract",
                    artifact_id=semantic_contract_ref,
                    artifact_fingerprint=None,
                    context="sidecar package manifests",
                )
            if self.decision_stack_contract_ref is not None:
                _require_upstream_ref(
                    self.upstream_artifacts,
                    artifact_kind="decision_stack",
                    artifact_id=self.decision_stack_contract_ref,
                    artifact_fingerprint=None,
                    context="sidecar package manifests",
                )
            if self.denominator_accounting_report_ref is not None:
                _require_upstream_ref(
                    self.upstream_artifacts,
                    artifact_kind="denominator_report",
                    artifact_id=self.denominator_accounting_report_ref,
                    artifact_fingerprint=None,
                    context="sidecar package manifests",
                )
        return self


class TrainEligibilityManifest(ExportScopedArtifactManifest):
    """Manifest for an explicit export-scoped successor-fit approval."""

    artifact_kind: Literal["train_eligibility"] = "train_eligibility"
    status: Literal["train_eligible"] = "train_eligible"
    approved_by: Literal["danielczar"]
    approved_at_utc: str = Field(min_length=1)
    eligible_after_artifact_refs: tuple[UpstreamArtifactRef, ...] = Field(min_length=1)
    reason: str = Field(min_length=1)

    @property
    def artifact_id(self) -> str:
        """Return the train-eligibility marker identifier."""

        return _train_eligibility_artifact_id(self.dataset_id, self.export_id)

    @model_validator(mode="after")
    def validate_train_eligibility_manifest(self) -> "TrainEligibilityManifest":
        """Validate export-scoped approval lineage."""

        _require_upstream_artifacts(
            "train eligibility manifests",
            self.upstream_artifacts,
        )
        if self.upstream_artifacts != self.eligible_after_artifact_refs:
            raise ValueError(
                "train eligibility upstream_artifacts must match "
                "eligible_after_artifact_refs"
            )
        return self


class ModelArtifactManifest(ExportScopedArtifactManifest):
    """Manifest for one trained model artifact."""

    artifact_kind: Literal["model"] = "model"
    model_artifact_id: str
    source_run_id: str
    stage_id: str
    model_id: str
    feature_frame_id: str
    split_id: str
    label_view_id: str | None = None
    training_policy: dict[str, object] = Field(default_factory=dict)
    preprocessing_contract: dict[str, object] = Field(default_factory=dict)
    preprocessing_state_fingerprint: str | None = None
    preprocessing_provenance: dict[str, object] = Field(default_factory=dict)
    relational_contract: tuple[dict[str, object], ...] = Field(default_factory=tuple)
    relational_state_fingerprint: str | None = None
    relational_provenance: dict[str, object] = Field(default_factory=dict)
    training_provenance: dict[str, object] = Field(default_factory=dict)
    produced_at_utc: str | None = None

    @property
    def artifact_id(self) -> str:
        """Return the model-artifact identifier."""

        return self.model_artifact_id


class PredictionArtifactManifest(ExportScopedArtifactManifest):
    """Manifest for one prediction artifact."""

    artifact_kind: Literal["prediction"] = "prediction"
    prediction_artifact_id: str
    source_run_id: str
    stage_id: str
    source_model_artifact_id: str | None = None
    source_feature_frame_id: str | None = None
    heads: tuple[PredictionHeadManifest, ...] = Field(min_length=1)
    partition_row_counts: dict[str, int] = Field(default_factory=dict)
    partition_file_names: dict[str, str] = Field(default_factory=dict)
    split_prediction_roles: dict[str, str] = Field(default_factory=dict)
    preprocessing_contract: dict[str, object] = Field(default_factory=dict)
    preprocessing_state_fingerprint: str | None = None
    preprocessing_provenance_kind: str | None = None
    preprocessing_provenance: dict[str, object] = Field(default_factory=dict)
    relational_contract: tuple[dict[str, object], ...] = Field(default_factory=tuple)
    relational_state_fingerprint: str | None = None
    relational_provenance_kind: str | None = None
    relational_provenance: dict[str, object] = Field(default_factory=dict)
    partition_safety_by_split: dict[str, str] = Field(default_factory=dict)
    oof_fold_preprocessing_states: tuple[dict[str, object], ...] = Field(
        default_factory=tuple
    )
    heldout_safe_preprocessing_state: dict[str, object] | None = None
    oof_fold_relational_states: tuple[dict[str, object], ...] = Field(
        default_factory=tuple
    )
    heldout_safe_relational_state: dict[str, object] | None = None
    training_provenance: dict[str, object] = Field(default_factory=dict)
    calibration_provenance: dict[str, object] | None = None
    conformal_provenance: dict[str, object] | None = None
    row_count: int | None = Field(default=None, ge=0)
    produced_at_utc: str | None = None

    @property
    def artifact_id(self) -> str:
        """Return the prediction-artifact identifier."""

        return self.prediction_artifact_id

    @model_validator(mode="after")
    def validate_unique_heads(self) -> "PredictionArtifactManifest":
        """Require head identifiers to stay unique within one artifact."""

        head_ids = [head.head_id for head in self.heads]
        if len(head_ids) != len(set(head_ids)):
            raise ValueError(
                "prediction artifact heads must have unique head_id values"
            )
        return self

    @model_validator(mode="after")
    def validate_oof_preprocessing_provenance(self) -> "PredictionArtifactManifest":
        """Require the unified OOF provenance shape when that kind is declared."""

        if self.preprocessing_provenance_kind == "oof_unified_v1":
            if not self.oof_fold_preprocessing_states:
                raise ValueError(
                    "oof_unified_v1 prediction artifacts must record oof_fold_preprocessing_states"
                )
            if self.heldout_safe_preprocessing_state is None:
                raise ValueError(
                    "oof_unified_v1 prediction artifacts must record heldout_safe_preprocessing_state"
                )
            if self.partition_safety_by_split.get("train") != "oof_safe":
                raise ValueError(
                    "oof_unified_v1 prediction artifacts must mark train as oof_safe"
                )
            if any(
                safety != "heldout_safe"
                for split_name, safety in self.partition_safety_by_split.items()
                if split_name != "train"
            ):
                raise ValueError(
                    "oof_unified_v1 prediction artifacts must mark non-train splits as heldout_safe"
                )
            return self

        if self.oof_fold_preprocessing_states:
            raise ValueError(
                "oof_fold_preprocessing_states requires preprocessing_provenance_kind='oof_unified_v1'"
            )
        if self.heldout_safe_preprocessing_state is not None:
            raise ValueError(
                "heldout_safe_preprocessing_state requires preprocessing_provenance_kind='oof_unified_v1'"
            )
        return self

    @model_validator(mode="after")
    def validate_oof_relational_provenance(self) -> "PredictionArtifactManifest":
        """Require the unified OOF relational provenance shape when declared."""

        if self.relational_provenance_kind == "oof_unified_v1":
            if not self.oof_fold_relational_states:
                raise ValueError(
                    "oof_unified_v1 prediction artifacts must record oof_fold_relational_states"
                )
            if self.heldout_safe_relational_state is None:
                raise ValueError(
                    "oof_unified_v1 prediction artifacts must record heldout_safe_relational_state"
                )
            return self

        if self.oof_fold_relational_states:
            raise ValueError(
                "oof_fold_relational_states requires relational_provenance_kind='oof_unified_v1'"
            )
        if self.heldout_safe_relational_state is not None:
            raise ValueError(
                "heldout_safe_relational_state requires relational_provenance_kind='oof_unified_v1'"
            )
        return self


class DecisionArtifactManifest(ExportScopedArtifactManifest):
    """Manifest for one decision artifact."""

    artifact_kind: Literal["decision"] = "decision"
    decision_artifact_id: str
    source_run_id: str
    stage_id: str
    source_prediction_artifact_id: str
    source_head_id: str
    decision_policy_type: DecisionPolicyType
    selected_population_contract: str | None = None
    row_count: int | None = Field(default=None, ge=0)
    produced_at_utc: str | None = None

    @property
    def artifact_id(self) -> str:
        """Return the decision-artifact identifier."""

        return self.decision_artifact_id


class EnsembleArtifactManifest(ExportScopedArtifactManifest):
    """Manifest for one compatible-head ensemble artifact."""

    artifact_kind: Literal["ensemble"] = "ensemble"
    ensemble_artifact_id: str
    source_run_id: str
    stage_id: str
    inputs: tuple[PredictionInputRef, ...] = Field(min_length=1)
    policy_type: EnsemblePolicyType
    output_prediction_artifact_id: str
    output_head: PredictionHeadManifest
    produced_at_utc: str | None = None

    @property
    def artifact_id(self) -> str:
        """Return the ensemble-artifact identifier."""

        return self.ensemble_artifact_id


class RunManifest(ArtifactManifestBase):
    """Manifest for one pipeline execution run."""

    artifact_kind: Literal["run"] = "run"
    run_id: str
    dataset_id: str
    export_id: str
    pipeline_id: str | None = None
    sweep_id: str | None = None
    split_id: str | None = None
    default_label_view_id: str | None = None
    cache_policy: CachePolicy = "reuse_if_fingerprint_match"
    benchmark_names: tuple[str, ...] = Field(default_factory=tuple)
    source_spec_paths: tuple[str, ...] = Field(default_factory=tuple)
    consumed_artifacts: tuple[RunArtifactRef, ...] = Field(default_factory=tuple)
    produced_artifacts: tuple[RunArtifactRef, ...] = Field(default_factory=tuple)
    started_at_utc: str | None = None
    completed_at_utc: str | None = None

    @property
    def artifact_id(self) -> str:
        """Return the run identifier."""

        return self.run_id

    @model_validator(mode="after")
    def validate_scope(self) -> "RunManifest":
        """Require exactly one execution scope identifier."""

        if (self.pipeline_id is None) == (self.sweep_id is None):
            raise ValueError(
                "run manifests must declare exactly one of pipeline_id or sweep_id"
            )
        if len(self.benchmark_names) != len(set(self.benchmark_names)):
            raise ValueError("benchmark_names must be unique")
        return self


class SweepSummaryManifest(ArtifactManifestBase):
    """Manifest for one sweep-family comparison summary."""

    artifact_kind: Literal["sweep_summary"] = "sweep_summary"
    sweep_summary_id: str
    run_id: str
    sweep_id: str
    source_run_ids: tuple[str, ...] = Field(min_length=1)
    benchmark_name: str | None = None
    compared_run_ids: tuple[str, ...] = Field(default_factory=tuple)
    produced_at_utc: str | None = None

    @property
    def artifact_id(self) -> str:
        """Return the sweep-summary identifier."""

        return self.sweep_summary_id


ArtifactManifest = Annotated[
    DatasetExportManifest
    | DerivedRepresentationManifest
    | TargetMatrixManifest
    | LabelSourceManifest
    | LabelViewManifest
    | ReviewQueueManifest
    | SplitManifest
    | FeatureFrameManifest
    | SidecarStateManifest
    | SidecarFrameManifest
    | SidecarPackageManifest
    | TrainEligibilityManifest
    | ModelArtifactManifest
    | PredictionArtifactManifest
    | DecisionArtifactManifest
    | EnsembleArtifactManifest
    | SweepSummaryManifest,
    Field(discriminator="artifact_kind"),
]

Manifest = Annotated[
    ArtifactManifest | RunManifest,
    Field(discriminator="artifact_kind"),
]

_MANIFEST_ADAPTER = TypeAdapter(Manifest)


def validate_manifest(payload: dict[str, Any]) -> Manifest:
    """Validate one raw manifest payload."""

    return _MANIFEST_ADAPTER.validate_python(payload)
