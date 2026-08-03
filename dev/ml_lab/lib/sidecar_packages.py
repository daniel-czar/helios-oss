"""Package-gate validation for ML lab sidecar packages."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypeVar, cast

import pandas as pd
import yaml  # type: ignore[import-untyped]
from pydantic import BaseModel, Field, model_validator

from dev.ml_lab.lib.artifacts import read_manifest, write_manifest
from dev.ml_lab.lib.bootstrap_common import (
    RAW_POOL_METADATA_TABLE,
    RAW_POOL_MEMBERSHIP_TABLE,
    current_git_sha,
    read_parquet,
)
from dev.ml_lab.lib.fingerprints import (
    SemanticFingerprintInput,
    normalize_semantic_payload,
    semantic_fingerprint,
    sha256_hex,
    stable_json_dumps,
)
from dev.ml_lab.lib.manifests import (
    FeatureFrameManifest,
    ProducerCodeManifest,
    SidecarFrameManifest,
    SidecarFrameRef,
    SidecarPackageManifest,
    SidecarStateManifest,
    SplitManifest,
    TrainEligibilityManifest,
    UpstreamArtifactRef,
    sidecar_frame_artifact_id,
)
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    REPO_ROOT,
    SCRIPTS_ROOT,
    feature_frame_data_path,
    feature_frame_manifest_path,
    repo_root_for_ml_lab_root,
    dataset_export_table_file_path,
    sidecar_frame_data_path,
    sidecar_frame_manifest_path,
    sidecar_package_manifest_path,
    sidecar_state_manifest_path,
    sidecar_state_payload_path,
    split_data_path,
    split_manifest_path,
    train_eligibility_manifest_path,
)
from dev.ml_lab.lib.split_proofs import (
    TEMPORAL_ASSIGNMENT_PAYLOAD_COLUMNS,
    TEMPORAL_ASSIGNMENT_PROOF_COLUMNS,
    temporal_assignment_payload_fingerprint,
    temporal_split_artifact_fingerprint,
)
from dev.ml_lab.lib.specs.common import (
    DenominatorAccountingContract,
    OutputColumnDescriptor,
    RouteConditionSpec,
    SidecarCorpusRef,
    SidecarStateRef,
)
from dev.ml_lab.lib.specs.base import IdentifiedSpec, SpecBaseModel
from dev.ml_lab.lib.specs.decision_stacks import (
    DecisionStackContract,
    StackStageContract,
)
from dev.ml_lab.lib.specs.loaders import (
    LoadedSpecSet,
    SpecLoaderError,
    load_all_specs,
)
from dev.ml_lab.lib.specs.semantic_contracts import (
    SemanticComponentContract,
    SemanticContractSpec,
    SemanticFeatureContract,
)
from dev.ml_lab.lib.specs.validation import (
    SpecValidationError,
    validate_loaded_specs,
)
from dev.ml_lab.lib.types import (
    PackageValidationStatus,
    RequiredPackageKind,
    SidecarMaterializationMode,
    SidecarPackageId,
    SidecarRecipeId,
    ValidationEvidenceKind,
)

_BLOCKING_PACKAGEABILITIES = frozenset({"unknown", "forbidden", "diagnostic_only"})
_CONDITIONAL_PACKAGEABILITY = "packageable_if_scorer_exists"
_HELDOUT_FRESH_MODES = frozenset({"heldout_safe_transform", "fresh_transform"})
_FRESH_SAFE_STATE_ROLES = frozenset(
    {"heldout_safe_final_fit", "frozen_reference", "successor_refit"}
)
_MATERIALIZE_SIDECAR_ENTRYPOINT = "dev/ml_lab/scripts/materialize_sidecar.py"
_ROUTE_CONDITION_PATTERN = re.compile(
    r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(==|!=|>=|<=|>|<|=)\s*"
    r"(true|false|-?\d+(?:\.\d+)?|[A-Za-z_][A-Za-z0-9_-]*)\s*$",
    re.IGNORECASE,
)
_IDENTIFIER_PATTERN = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*$",
    re.IGNORECASE,
)


class SidecarPackageValidationError(ValueError):
    """Raised when the package validator cannot build a durable result."""


class SidecarPackageBlocker(SpecBaseModel):
    """One fail-closed package validation blocker."""

    code: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class DenominatorAccountingReport(SpecBaseModel):
    """Fixture-scale full-denominator package accounting report."""

    schema_version: str = "v1"
    report_id: str = Field(min_length=1)
    root_row_count: int = Field(ge=0)
    input_count: int = Field(ge=0)
    pass_count: int = Field(ge=0)
    fail_count: int = Field(ge=0)
    abstain_count: int = Field(default=0, ge=0)
    no_score_count: int = Field(default=0, ge=0)
    final_output_count: int = Field(ge=0)
    terminal_reason_counts: dict[str, int] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_counts(self) -> "DenominatorAccountingReport":
        """Require all reported counts to reconcile to the full root."""

        if self.input_count != self.root_row_count:
            raise ValueError("input_count must equal root_row_count")
        accounted_count = (
            self.pass_count + self.fail_count + self.abstain_count + self.no_score_count
        )
        if accounted_count != self.root_row_count:
            raise ValueError("pass/fail/abstain/no-score counts must reconcile")
        if self.final_output_count != self.pass_count:
            raise ValueError("final_output_count must equal pass_count")
        if any(count < 0 for count in self.terminal_reason_counts.values()):
            raise ValueError("terminal_reason_counts must be non-negative")
        terminal_count = sum(self.terminal_reason_counts.values())
        if terminal_count != self.fail_count + self.abstain_count:
            raise ValueError(
                "terminal_reason_counts must reconcile to fail plus abstain counts"
            )
        return self


class SidecarPackageValidationRequest(SpecBaseModel):
    """Candidate package contract consumed by the P4 package gate."""

    sidecar_package_id: SidecarPackageId
    required_sidecar_recipe_ids: tuple[SidecarRecipeId, ...] = Field(min_length=1)
    required_sidecar_state_refs: tuple[SidecarStateRef, ...] = Field(min_length=1)
    required_sidecar_frame_refs: tuple[SidecarFrameRef, ...] = Field(min_length=1)
    expected_output_schemas: dict[str, tuple[OutputColumnDescriptor, ...]] = Field(
        min_length=1
    )
    required_package_kind: RequiredPackageKind
    semantic_contract_refs: tuple[str, ...] = Field(default_factory=tuple)
    semantic_validation_required: bool = True
    decision_stack_contract_ref: str | None = None
    denominator_accounting_report_ref: str | None = None
    denominator_accounting_contract: DenominatorAccountingContract | None = None
    expected_materialization_modes: dict[str, SidecarMaterializationMode] = Field(
        default_factory=dict
    )
    validation_evidence_kind: ValidationEvidenceKind = "seeded_holdout"
    upstream_artifacts: tuple[UpstreamArtifactRef, ...] = Field(default_factory=tuple)

    @classmethod
    def from_manifest(
        cls,
        manifest: SidecarPackageManifest,
    ) -> "SidecarPackageValidationRequest":
        """Create a validation request from an existing package manifest."""

        return cls(
            sidecar_package_id=manifest.sidecar_package_id,
            required_sidecar_recipe_ids=manifest.required_sidecar_recipe_ids,
            required_sidecar_state_refs=manifest.required_sidecar_state_refs,
            required_sidecar_frame_refs=manifest.required_sidecar_frame_refs,
            expected_output_schemas=manifest.expected_output_schemas,
            required_package_kind=manifest.required_package_kind,
            semantic_contract_refs=manifest.semantic_contract_refs,
            semantic_validation_required=manifest.semantic_validation_required,
            decision_stack_contract_ref=manifest.decision_stack_contract_ref,
            denominator_accounting_report_ref=(
                manifest.denominator_accounting_report_ref
            ),
            denominator_accounting_contract=manifest.denominator_accounting_contract,
            expected_materialization_modes=manifest.expected_materialization_modes,
            validation_evidence_kind=manifest.validation_evidence_kind,
            upstream_artifacts=manifest.upstream_artifacts,
        )

    @model_validator(mode="after")
    def validate_request_shape(self) -> "SidecarPackageValidationRequest":
        """Reject contradictory package request declarations."""

        duplicate_recipes = _duplicates(
            tuple(str(recipe_id) for recipe_id in self.required_sidecar_recipe_ids)
        )
        if duplicate_recipes:
            raise ValueError(
                f"required_sidecar_recipe_ids must be unique: {duplicate_recipes}"
            )
        expected_frame_keys = {
            _sidecar_frame_ref_key(frame_ref)
            for frame_ref in self.required_sidecar_frame_refs
        }
        missing_schema_keys = sorted(
            expected_frame_keys - set(self.expected_output_schemas)
        )
        if missing_schema_keys:
            raise ValueError(
                "expected_output_schemas must cover required_sidecar_frame_refs: "
                f"{missing_schema_keys}"
            )
        extra_schema_keys = sorted(
            set(self.expected_output_schemas) - expected_frame_keys
        )
        if extra_schema_keys:
            raise ValueError(
                "expected_output_schemas must not include undeclared frames: "
                f"{extra_schema_keys}"
            )
        missing_mode_keys = sorted(
            expected_frame_keys - set(self.expected_materialization_modes)
        )
        if missing_mode_keys:
            raise ValueError(
                "expected_materialization_modes must cover "
                f"required_sidecar_frame_refs: {missing_mode_keys}"
            )
        extra_mode_keys = sorted(
            set(self.expected_materialization_modes) - expected_frame_keys
        )
        if extra_mode_keys:
            raise ValueError(
                "expected_materialization_modes must not include undeclared frames: "
                f"{extra_mode_keys}"
            )
        return self


class SidecarPackageValidationResult(SpecBaseModel):
    """Structured result returned by package validation."""

    package_validation_status: PackageValidationStatus
    blockers: tuple[SidecarPackageBlocker, ...]
    package_manifest: SidecarPackageManifest
    manifest_path: str

    @property
    def passed(self) -> bool:
        """Return whether the package gate passed."""

        return self.package_validation_status == "passed"


@dataclass
class _ValidationContext:
    request: SidecarPackageValidationRequest
    ml_lab_root: Path
    repo_root: Path
    loaded_specs: LoadedSpecSet | None
    blockers: list[SidecarPackageBlocker] = field(default_factory=list)
    state_manifests: dict[str, SidecarStateManifest] = field(default_factory=dict)
    frame_manifests: dict[str, SidecarFrameManifest] = field(default_factory=dict)
    frame_payloads: dict[str, pd.DataFrame] = field(default_factory=dict)
    score_feature_payloads: dict[str, pd.DataFrame] = field(default_factory=dict)
    score_split_manifests: dict[str, SplitManifest] = field(default_factory=dict)
    denominator_report: DenominatorAccountingReport | None = None

    def block(self, code: str, reason: str) -> None:
        """Record one blocker unless an equivalent blocker already exists."""

        blocker = SidecarPackageBlocker(code=code, reason=reason)
        if blocker not in self.blockers:
            self.blockers.append(blocker)


def read_sidecar_package_input(path: Path) -> SidecarPackageValidationRequest:
    """Read a package manifest or package validation request from disk."""

    payload = _load_json_or_yaml_object(path)
    if payload.get("artifact_kind") == "sidecar_package":
        manifest = SidecarPackageManifest.model_validate(payload)
        return SidecarPackageValidationRequest.from_manifest(manifest)
    return SidecarPackageValidationRequest.model_validate(payload)


def validate_sidecar_package_input(
    package_path: Path,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> SidecarPackageValidationResult:
    """Validate a package input file and write the durable package manifest."""

    return validate_sidecar_package(
        read_sidecar_package_input(package_path),
        ml_lab_root=ml_lab_root,
    )


def build_sidecar_package_validation_request(
    *,
    sidecar_package_id: str,
    frame_refs: tuple[tuple[str, str], ...],
    required_package_kind: RequiredPackageKind,
    semantic_contract_refs: tuple[str, ...],
    decision_stack_contract_ref: str | None = None,
    denominator_accounting_report_ref: str | None = None,
    validation_evidence_kind: ValidationEvidenceKind = "seeded_holdout",
    ml_lab_root: Path = ML_LAB_ROOT,
) -> SidecarPackageValidationRequest:
    """Build a package request from canonical sidecar frame manifests."""

    if not frame_refs:
        raise SidecarPackageValidationError(
            "package request builder requires at least one sidecar frame"
        )
    state_refs_by_id: dict[str, SidecarStateRef] = {}
    required_recipe_ids: list[SidecarRecipeId] = []
    required_frame_refs: list[SidecarFrameRef] = []
    expected_output_schemas: dict[str, tuple[OutputColumnDescriptor, ...]] = {}
    expected_materialization_modes: dict[str, SidecarMaterializationMode] = {}

    for dataset_id, sidecar_frame_id in frame_refs:
        frame_manifest_path = sidecar_frame_manifest_path(
            dataset_id,
            sidecar_frame_id,
            ml_lab_root=ml_lab_root,
        )
        manifest = read_manifest(frame_manifest_path)
        if not isinstance(manifest, SidecarFrameManifest):
            raise SidecarPackageValidationError(
                f"sidecar frame '{dataset_id}:{sidecar_frame_id}' is not a sidecar-frame manifest"
            )
        recipe_id = manifest.sidecar_recipe_id
        if recipe_id not in required_recipe_ids:
            required_recipe_ids.append(recipe_id)
        frame_ref = SidecarFrameRef(
            dataset_id=manifest.dataset_id,
            sidecar_frame_id=manifest.sidecar_frame_id,
            artifact_fingerprint=manifest.artifact_fingerprint,
            manifest_path=(
                f"dev/ml_lab/datasets/{manifest.dataset_id}/sidecars/"
                f"{manifest.sidecar_frame_id}/manifest.json"
            ),
        )
        frame_key = _sidecar_frame_ref_key(frame_ref)
        required_frame_refs.append(frame_ref)
        expected_output_schemas[frame_key] = manifest.output_columns
        expected_materialization_modes[frame_key] = manifest.materialization_mode
        for state_ref in _frame_state_refs(manifest):
            state_refs_by_id.setdefault(str(state_ref.sidecar_state_id), state_ref)

    return SidecarPackageValidationRequest(
        sidecar_package_id=SidecarPackageId(sidecar_package_id),
        required_sidecar_recipe_ids=tuple(required_recipe_ids),
        required_sidecar_state_refs=tuple(state_refs_by_id.values()),
        required_sidecar_frame_refs=tuple(required_frame_refs),
        expected_output_schemas=expected_output_schemas,
        required_package_kind=required_package_kind,
        semantic_contract_refs=semantic_contract_refs,
        decision_stack_contract_ref=decision_stack_contract_ref,
        denominator_accounting_report_ref=denominator_accounting_report_ref,
        expected_materialization_modes=expected_materialization_modes,
        validation_evidence_kind=validation_evidence_kind,
    )


def validate_sidecar_package(
    package: SidecarPackageValidationRequest | SidecarPackageManifest,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> SidecarPackageValidationResult:
    """Validate one package candidate and write a passed or blocked manifest."""

    request = (
        SidecarPackageValidationRequest.from_manifest(package)
        if isinstance(package, SidecarPackageManifest)
        else package
    )
    repo_root = repo_root_for_ml_lab_root(ml_lab_root)
    loaded_specs: LoadedSpecSet | None = None
    spec_blocker: SidecarPackageBlocker | None = None
    try:
        loaded_specs = validate_loaded_specs(load_all_specs(ml_lab_root / "specs"))
    except (SpecLoaderError, SpecValidationError, ValueError) as exc:
        spec_blocker = SidecarPackageBlocker(
            code="SPEC_VALIDATION_FAILED",
            reason=str(exc),
        )

    context = _ValidationContext(
        request=request,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
        loaded_specs=loaded_specs,
    )
    if spec_blocker is not None:
        context.block(spec_blocker.code, spec_blocker.reason)

    _validate_required_package_kind(context)
    _validate_mechanical_package(context)
    _validate_package_frame_row_sets(context)
    _validate_package_evidence_kind(context)
    _validate_frame_state_bindings(context)
    _validate_lifecycle_package(context)
    _validate_decision_stack_package(context)
    _validate_semantic_package(context)

    status: PackageValidationStatus = "blocked" if context.blockers else "passed"
    manifest = _build_result_manifest(context, status=status)
    manifest_path = sidecar_package_manifest_path(
        str(request.sidecar_package_id),
        ml_lab_root=ml_lab_root,
    )
    write_manifest(manifest, manifest_path)
    return SidecarPackageValidationResult(
        package_validation_status=status,
        blockers=tuple(context.blockers),
        package_manifest=manifest,
        manifest_path=str(manifest_path),
    )


def _validate_package_evidence_kind(context: _ValidationContext) -> None:
    """Require temporal package evidence to be proven by score split manifests."""

    if context.request.validation_evidence_kind != "temporal_holdout":
        temporal_frame_keys = sorted(
            frame_key
            for frame_key, split_manifest in context.score_split_manifests.items()
            if split_manifest.validation_evidence_kind == "temporal_holdout"
        )
        if temporal_frame_keys:
            context.block(
                "TEMPORAL_SPLIT_PACKAGE_EVIDENCE_KIND_MISMATCH",
                "seeded_holdout package evidence cannot reference temporal score "
                f"split manifests: {temporal_frame_keys}",
            )
        return
    if not context.score_split_manifests:
        context.block(
            "TEMPORAL_SPLIT_PROOF_MISSING",
            "temporal_holdout package evidence requires score split manifest proof",
        )
        return
    expected_frame_keys = {
        _sidecar_frame_ref_key(frame_ref)
        for frame_ref in context.request.required_sidecar_frame_refs
    }
    missing_frame_proofs = sorted(
        expected_frame_keys - set(context.score_split_manifests)
    )
    for frame_key in missing_frame_proofs:
        context.block(
            "TEMPORAL_SPLIT_PROOF_MISSING",
            f"sidecar frame '{frame_key}' has no temporal split proof",
        )
    for frame_key, split_manifest in context.score_split_manifests.items():
        _validate_temporal_split_manifest_proof(context, frame_key, split_manifest)


def _validate_temporal_split_manifest_proof(
    context: _ValidationContext,
    frame_key: str,
    split_manifest: SplitManifest,
) -> None:
    """Validate one score split manifest as complete temporal evidence."""

    if split_manifest.assignment_policy != "chronological_cut":
        context.block(
            "TEMPORAL_SPLIT_SEEDED_PROOF",
            f"score split for '{frame_key}' is not chronological_cut",
        )
        return
    expected_artifact_fingerprint = temporal_split_artifact_fingerprint(split_manifest)
    if split_manifest.artifact_fingerprint != expected_artifact_fingerprint:
        context.block(
            "TEMPORAL_SPLIT_ARTIFACT_FINGERPRINT_MISMATCH",
            f"score split for '{frame_key}' temporal fingerprint does not match its manifest proof",
        )
    if split_manifest.validation_evidence_kind != "temporal_holdout":
        context.block(
            "TEMPORAL_SPLIT_PROOF_INCOMPLETE",
            f"score split for '{frame_key}' does not claim temporal_holdout evidence",
        )
    if split_manifest.timestamp_source is None:
        context.block(
            "TEMPORAL_SPLIT_TIMESTAMP_SOURCE_MISMATCH",
            f"score split for '{frame_key}' is missing timestamp source evidence",
        )
    elif split_manifest.timestamp_source.source_ref != "raw.pool_metadata.created_time":
        context.block(
            "TEMPORAL_SPLIT_TIMESTAMP_SOURCE_MISMATCH",
            f"score split for '{frame_key}' uses timestamp source "
            f"'{split_manifest.timestamp_source.source_ref}'",
        )
    if split_manifest.boundary_policy is None:
        context.block(
            "TEMPORAL_SPLIT_PROOF_INCOMPLETE",
            f"score split for '{frame_key}' is missing boundary evidence",
        )
    if split_manifest.target_free_assignment_audit is None:
        context.block(
            "TEMPORAL_SPLIT_AUDIT_MISSING",
            f"score split for '{frame_key}' is missing target-free assignment audit",
        )
        return
    audit = split_manifest.target_free_assignment_audit
    if not audit.passed:
        context.block(
            "TEMPORAL_SPLIT_AUDIT_FAILED",
            f"score split for '{frame_key}' has a failed target-free assignment audit",
        )
    if (
        audit.loaded_label_sources
        or audit.loaded_target_sources
        or audit.loaded_research_view_sources
    ):
        context.block(
            "TEMPORAL_SPLIT_AUDIT_LOADED_FORBIDDEN_SOURCES",
            f"score split for '{frame_key}' loaded label, target, or research-view sources",
        )
    if audit.loaded_timestamp_sources != ("raw.pool_metadata.created_time",):
        context.block(
            "TEMPORAL_SPLIT_TIMESTAMP_SOURCE_MISMATCH",
            f"score split for '{frame_key}' did not audit raw.pool_metadata.created_time",
        )


def _validate_temporal_split_payload_proof(
    context: _ValidationContext,
    frame_key: str,
    split_manifest: SplitManifest,
    split_assignments: pd.DataFrame,
) -> None:
    """Require temporal package evidence to bind to chronological split rows."""

    if split_manifest.assignment_policy != "chronological_cut":
        return
    if split_manifest.boundary_policy is None:
        return
    required_columns = {
        split_manifest.group_key,
        *TEMPORAL_ASSIGNMENT_PROOF_COLUMNS,
    }
    missing_columns = sorted(required_columns - set(split_assignments.columns))
    if missing_columns:
        context.block(
            "TEMPORAL_SPLIT_PAYLOAD_PROOF_MISSING",
            f"score split assignments for '{frame_key}' missing temporal proof columns: {missing_columns}",
        )
        return
    if split_manifest.group_key != "pool_address":
        context.block(
            "TEMPORAL_SPLIT_TIMESTAMP_SOURCE_MISMATCH",
            f"score split assignments for '{frame_key}' must use pool_address group key",
        )
        return
    extra_columns = sorted(
        set(split_assignments.columns) - set(TEMPORAL_ASSIGNMENT_PAYLOAD_COLUMNS)
    )
    if extra_columns:
        context.block(
            "TEMPORAL_SPLIT_PAYLOAD_PROOF_MALFORMED",
            f"score split assignments for '{frame_key}' contain undeclared temporal payload columns: {extra_columns}",
        )
        return
    if split_assignments.loc[:, list(required_columns)].isna().any().any():
        context.block(
            "TEMPORAL_SPLIT_PAYLOAD_PROOF_MALFORMED",
            f"score split assignments for '{frame_key}' contain null temporal proof values",
        )
        return

    if split_manifest.assignment_payload_fingerprint is None:
        context.block(
            "TEMPORAL_SPLIT_PAYLOAD_FINGERPRINT_MISSING",
            f"score split assignments for '{frame_key}' are missing payload fingerprint evidence",
        )
        return

    if not _temporal_assignment_identity_matches_manifest(
        context,
        frame_key,
        split_manifest,
        split_assignments,
    ):
        return

    policy_values = {
        str(value) for value in split_assignments["assignment_policy"].dropna().unique()
    }
    if policy_values != {"chronological_cut"}:
        context.block(
            "TEMPORAL_SPLIT_PAYLOAD_PROOF_MISMATCH",
            f"score split assignments for '{frame_key}' do not all use chronological_cut assignment",
        )
        return

    metadata_timestamps = _temporal_metadata_timestamps(
        context,
        frame_key,
        split_manifest,
    )
    if metadata_timestamps is None:
        return
    membership_addresses = _temporal_membership_addresses(
        context,
        frame_key,
        split_manifest,
    )
    if membership_addresses is None:
        return
    assignment_addresses = {
        str(value) for value in split_assignments[split_manifest.group_key].tolist()
    }
    if assignment_addresses != membership_addresses:
        context.block(
            "TEMPORAL_SPLIT_PAYLOAD_ASSIGNMENT_MISMATCH",
            f"score split assignments for '{frame_key}' do not cover frozen raw.pool_membership",
        )
        return

    boundaries = tuple(
        (
            boundary.partition,
            (
                None
                if boundary.end_exclusive_utc is None
                else pd.Timestamp(boundary.end_exclusive_utc).tz_convert("UTC")
            ),
        )
        for boundary in split_manifest.boundary_policy.boundaries
    )
    for row in split_assignments.itertuples(index=False):
        row_payload = row._asdict()
        group_value = str(row_payload[split_manifest.group_key])
        raw_timestamp = row_payload["assignment_timestamp_utc"]
        try:
            timestamp = pd.Timestamp(raw_timestamp)
        except (TypeError, ValueError, OverflowError):
            context.block(
                "TEMPORAL_SPLIT_PAYLOAD_PROOF_MALFORMED",
                f"score split assignments for '{frame_key}' contain malformed assignment timestamps",
            )
            return
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            context.block(
                "TEMPORAL_SPLIT_PAYLOAD_PROOF_MALFORMED",
                f"score split assignments for '{frame_key}' contain timezone-naive assignment timestamps",
            )
            return
        metadata_timestamp = metadata_timestamps.get(group_value)
        if metadata_timestamp is None:
            context.block(
                "TEMPORAL_SPLIT_TIMESTAMP_SOURCE_MISMATCH",
                f"score split assignments for '{frame_key}' have no raw metadata timestamp for '{group_value}'",
            )
            return
        if _utc_iso(timestamp) != _utc_iso(metadata_timestamp):
            context.block(
                "TEMPORAL_SPLIT_TIMESTAMP_SOURCE_MISMATCH",
                f"score split assignments for '{frame_key}' do not match raw.pool_metadata.created_time",
            )
            return
        expected_split = _temporal_partition_for_timestamp(
            timestamp.tz_convert("UTC"),
            boundaries=boundaries,
        )
        if expected_split is None or str(row_payload["split"]) != expected_split:
            context.block(
                "TEMPORAL_SPLIT_PAYLOAD_ASSIGNMENT_MISMATCH",
                f"score split assignments for '{frame_key}' do not match temporal boundaries",
            )
            return
    if not _temporal_payload_ranges_match_manifest(
        context,
        frame_key,
        split_manifest,
        split_assignments,
    ):
        return
    try:
        payload_fingerprint = temporal_assignment_payload_fingerprint(
            split_assignments,
            group_key=split_manifest.group_key,
        )
    except ValueError as exc:
        context.block(
            "TEMPORAL_SPLIT_PAYLOAD_PROOF_MISSING",
            f"score split assignments for '{frame_key}' cannot be fingerprinted: {exc}",
        )
        return
    if payload_fingerprint != split_manifest.assignment_payload_fingerprint:
        context.block(
            "TEMPORAL_SPLIT_PAYLOAD_FINGERPRINT_MISMATCH",
            f"score split assignments for '{frame_key}' do not match temporal payload fingerprint",
        )


def _temporal_assignment_identity_matches_manifest(
    context: _ValidationContext,
    frame_key: str,
    split_manifest: SplitManifest,
    split_assignments: pd.DataFrame,
) -> bool:
    """Return whether temporal assignment identity columns match the manifest."""

    expected_values = {
        "split_id": split_manifest.split_id,
        "dataset_id": split_manifest.dataset_id,
        "export_id": split_manifest.export_id,
        "group_key": split_manifest.group_key,
    }
    for column, expected_value in expected_values.items():
        values = {str(value) for value in split_assignments[column].dropna().unique()}
        if values != {expected_value}:
            context.block(
                "TEMPORAL_SPLIT_PAYLOAD_PROOF_MISMATCH",
                f"score split assignments for '{frame_key}' have {column} values {sorted(values)}, expected '{expected_value}'",
            )
            return False
    mismatched_group_values = split_assignments.loc[
        split_assignments["group_value"].astype(str)
        != split_assignments[split_manifest.group_key].astype(str)
    ]
    if not mismatched_group_values.empty:
        context.block(
            "TEMPORAL_SPLIT_PAYLOAD_PROOF_MISMATCH",
            f"score split assignments for '{frame_key}' have group_value values that do not match {split_manifest.group_key}",
        )
        return False
    return True


def _temporal_metadata_timestamps(
    context: _ValidationContext,
    frame_key: str,
    split_manifest: SplitManifest,
) -> dict[str, pd.Timestamp] | None:
    """Load and validate frozen raw metadata timestamps for temporal proof."""

    path = dataset_export_table_file_path(
        split_manifest.dataset_id,
        split_manifest.export_id,
        "raw",
        RAW_POOL_METADATA_TABLE,
        ml_lab_root=context.ml_lab_root,
    )
    if not path.exists():
        context.block(
            "TEMPORAL_SPLIT_TIMESTAMP_SOURCE_MISMATCH",
            f"score split for '{frame_key}' is missing frozen raw.pool_metadata timestamp payload",
        )
        return None
    metadata = read_parquet(path)
    required_columns = {split_manifest.group_key, "created_time"}
    missing_columns = sorted(required_columns - set(metadata.columns))
    if missing_columns:
        context.block(
            "TEMPORAL_SPLIT_TIMESTAMP_SOURCE_MISMATCH",
            f"score split for '{frame_key}' raw.pool_metadata missing columns: {missing_columns}",
        )
        return None
    duplicate_rows = metadata.loc[
        metadata[split_manifest.group_key].duplicated(keep=False),
        split_manifest.group_key,
    ]
    if not duplicate_rows.empty:
        context.block(
            "TEMPORAL_SPLIT_TIMESTAMP_SOURCE_MISMATCH",
            f"score split for '{frame_key}' raw.pool_metadata has duplicate pool timestamps",
        )
        return None
    timestamps: dict[str, pd.Timestamp] = {}
    for row in metadata.itertuples(index=False):
        row_payload = row._asdict()
        group_value = str(row_payload[split_manifest.group_key])
        raw_timestamp = row_payload["created_time"]
        if raw_timestamp is None or bool(pd.isna(raw_timestamp)):
            context.block(
                "TEMPORAL_SPLIT_TIMESTAMP_SOURCE_MISMATCH",
                f"score split for '{frame_key}' raw.pool_metadata has null created_time",
            )
            return None
        try:
            timestamp = pd.Timestamp(raw_timestamp)
        except (TypeError, ValueError, OverflowError):
            context.block(
                "TEMPORAL_SPLIT_TIMESTAMP_SOURCE_MISMATCH",
                f"score split for '{frame_key}' raw.pool_metadata has malformed created_time",
            )
            return None
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            context.block(
                "TEMPORAL_SPLIT_TIMESTAMP_SOURCE_MISMATCH",
                f"score split for '{frame_key}' raw.pool_metadata has timezone-naive created_time",
            )
            return None
        timestamps[group_value] = timestamp.tz_convert("UTC")
    return timestamps


def _temporal_membership_addresses(
    context: _ValidationContext,
    frame_key: str,
    split_manifest: SplitManifest,
) -> set[str] | None:
    """Load frozen raw membership pool addresses for temporal proof."""

    if split_manifest.group_key != "pool_address":
        context.block(
            "TEMPORAL_SPLIT_TIMESTAMP_SOURCE_MISMATCH",
            f"score split for '{frame_key}' does not use pool_address as the temporal group key",
        )
        return None
    path = dataset_export_table_file_path(
        split_manifest.dataset_id,
        split_manifest.export_id,
        "raw",
        RAW_POOL_MEMBERSHIP_TABLE,
        ml_lab_root=context.ml_lab_root,
    )
    if not path.exists():
        context.block(
            "TEMPORAL_SPLIT_PAYLOAD_ASSIGNMENT_MISMATCH",
            f"score split for '{frame_key}' is missing frozen raw.pool_membership payload",
        )
        return None
    membership = read_parquet(path)
    if "pool_address" not in membership.columns:
        context.block(
            "TEMPORAL_SPLIT_PAYLOAD_ASSIGNMENT_MISMATCH",
            f"score split for '{frame_key}' raw.pool_membership is missing pool_address",
        )
        return None
    if membership["pool_address"].isna().any():
        context.block(
            "TEMPORAL_SPLIT_PAYLOAD_ASSIGNMENT_MISMATCH",
            f"score split for '{frame_key}' raw.pool_membership contains null pool_address values",
        )
        return None
    duplicate_rows = membership.loc[
        membership["pool_address"].duplicated(keep=False),
        "pool_address",
    ]
    if not duplicate_rows.empty:
        context.block(
            "TEMPORAL_SPLIT_PAYLOAD_ASSIGNMENT_MISMATCH",
            f"score split for '{frame_key}' raw.pool_membership has duplicate pool_address rows",
        )
        return None
    return {str(pool_address) for pool_address in membership["pool_address"].tolist()}


def _temporal_payload_ranges_match_manifest(
    context: _ValidationContext,
    frame_key: str,
    split_manifest: SplitManifest,
    split_assignments: pd.DataFrame,
) -> bool:
    """Return whether payload timestamp ranges match manifest evidence."""

    for partition, expected_count in split_manifest.partition_counts.items():
        partition_frame = split_assignments.loc[split_assignments["split"] == partition]
        expected_range = split_manifest.partition_time_ranges.get(partition)
        if expected_range is None:
            context.block(
                "TEMPORAL_SPLIT_PROOF_INCOMPLETE",
                f"score split for '{frame_key}' is missing partition range for '{partition}'",
            )
            return False
        if len(partition_frame) != expected_count:
            context.block(
                "TEMPORAL_SPLIT_PAYLOAD_ASSIGNMENT_MISMATCH",
                f"score split assignments for '{frame_key}' partition counts do not match manifest",
            )
            return False
        if partition_frame.empty:
            if (
                expected_range.row_count != 0
                or expected_range.min_timestamp_utc is not None
                or expected_range.max_timestamp_utc is not None
            ):
                context.block(
                    "TEMPORAL_SPLIT_PROOF_INCOMPLETE",
                    f"score split for '{frame_key}' has non-empty range evidence for empty partition '{partition}'",
                )
                return False
            continue
        timestamps = [
            pd.Timestamp(value).tz_convert("UTC")
            for value in partition_frame["assignment_timestamp_utc"].tolist()
        ]
        min_timestamp = _utc_iso(min(timestamps))
        max_timestamp = _utc_iso(max(timestamps))
        if (
            expected_range.row_count != len(partition_frame)
            or expected_range.min_timestamp_utc != min_timestamp
            or expected_range.max_timestamp_utc != max_timestamp
        ):
            context.block(
                "TEMPORAL_SPLIT_PROOF_INCOMPLETE",
                f"score split for '{frame_key}' partition range evidence does not match assignment payload",
            )
            return False
    return True


def _utc_iso(timestamp: pd.Timestamp) -> str:
    """Return a stable RFC3339 UTC string for one timestamp."""

    return timestamp.tz_convert("UTC").isoformat().replace("+00:00", "Z")


def _temporal_partition_for_timestamp(
    timestamp: pd.Timestamp,
    *,
    boundaries: tuple[tuple[str, pd.Timestamp | None], ...],
) -> str | None:
    """Return the manifest boundary partition for one UTC timestamp."""

    for partition_name, end_exclusive in boundaries:
        if end_exclusive is None or timestamp < end_exclusive:
            return partition_name
    return None


def _validate_required_package_kind(context: _ValidationContext) -> None:
    """Require passed-capable packages to declare their concrete package kind."""

    if context.request.required_package_kind == "none":
        context.block(
            "REQUIRED_PACKAGE_KIND_MISSING",
            "package validation requires a concrete required_package_kind",
        )


def _validate_mechanical_package(context: _ValidationContext) -> None:
    """Validate recipe, state, frame, schema, payload, and audit contracts."""

    loaded_specs = context.loaded_specs
    for recipe_id in context.request.required_sidecar_recipe_ids:
        recipe_key = str(recipe_id)
        if loaded_specs is None or recipe_key not in loaded_specs.sidecar_recipes:
            context.block(
                "SIDECAR_RECIPE_MISSING",
                f"required sidecar recipe '{recipe_key}' is not loaded",
            )

    for state_ref in context.request.required_sidecar_state_refs:
        _validate_required_state_ref(context, state_ref)

    for frame_ref in context.request.required_sidecar_frame_refs:
        _validate_required_frame_ref(context, frame_ref)


def _validate_required_state_ref(
    context: _ValidationContext,
    state_ref: SidecarStateRef,
) -> None:
    """Validate one required sidecar state reference."""

    state_id = str(state_ref.sidecar_state_id)
    manifest_path = sidecar_state_manifest_path(
        state_id, ml_lab_root=context.ml_lab_root
    )
    manifest = _read_typed_manifest(
        manifest_path,
        SidecarStateManifest,
        context=context,
        code="SIDECAR_STATE_MISSING",
        description=f"sidecar state '{state_id}'",
    )
    if manifest is None:
        return
    context.state_manifests[state_id] = manifest
    if _producer_entrypoint_path(manifest.producer) != _MATERIALIZE_SIDECAR_ENTRYPOINT:
        context.block(
            "SIDECAR_STATE_PRODUCER_UNSUPPORTED",
            f"state '{state_id}' was not produced by the official sidecar materializer",
        )
    if manifest.sidecar_state_id != state_ref.sidecar_state_id:
        context.block(
            "SIDECAR_STATE_REF_ID_MISMATCH",
            f"state ref '{state_id}' manifest ID does not match requested ref",
        )
    if state_ref.sidecar_recipe_id != manifest.sidecar_recipe_id:
        context.block(
            "SIDECAR_STATE_RECIPE_MISMATCH",
            f"state ref '{state_id}' recipe does not match its manifest",
        )
    if state_ref.artifact_fingerprint != manifest.artifact_fingerprint:
        context.block(
            "SIDECAR_STATE_FINGERPRINT_MISMATCH",
            f"state ref '{state_id}' fingerprint does not match its manifest",
        )
    if state_ref.state_role != manifest.state_role:
        context.block(
            "SIDECAR_STATE_ROLE_MISMATCH",
            f"state ref '{state_id}' role does not match its manifest",
        )
    lineage_mismatches = _state_ref_manifest_mismatches(state_ref, manifest)
    if lineage_mismatches:
        context.block(
            "SIDECAR_STATE_LINEAGE_MISMATCH",
            f"state ref '{state_id}' lineage does not match its manifest fields: {lineage_mismatches}",
        )
    missing_lifecycle = _missing_state_ref_lifecycle_fields(state_ref)
    if missing_lifecycle:
        context.block(
            "SIDECAR_STATE_LIFECYCLE_INCOMPLETE",
            f"state ref '{state_id}' is missing lifecycle fields: {missing_lifecycle}",
        )
    payload_path = sidecar_state_payload_path(state_id, ml_lab_root=context.ml_lab_root)
    if not payload_path.exists():
        context.block(
            "SIDECAR_STATE_PAYLOAD_MISSING",
            f"state payload for '{state_id}' is missing",
        )
        return
    try:
        payload = json.loads(payload_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        context.block(
            "SIDECAR_STATE_PAYLOAD_INVALID",
            f"state payload for '{state_id}' failed to load: {exc}",
        )
        return
    if not isinstance(payload, dict):
        context.block(
            "SIDECAR_STATE_PAYLOAD_INVALID",
            f"state payload for '{state_id}' must be a JSON object",
        )
        return
    payload_fingerprint = sha256_hex(
        stable_json_dumps(cast(dict[str, object], payload))
    )
    if payload_fingerprint != manifest.state_payload_fingerprint:
        context.block(
            "SIDECAR_STATE_PAYLOAD_FINGERPRINT_MISMATCH",
            f"state payload for '{state_id}' fingerprint does not match its manifest",
        )
    _validate_state_artifact_fingerprint(
        context,
        state_id,
        manifest,
        state_payload_fingerprint=payload_fingerprint,
    )


def _validate_required_frame_ref(
    context: _ValidationContext,
    frame_ref: SidecarFrameRef,
) -> None:
    """Validate one required sidecar frame reference and payload."""

    frame_key = _sidecar_frame_ref_key(frame_ref)
    if frame_ref.manifest_path is not None:
        expected_relpath = (
            f"dev/ml_lab/datasets/{frame_ref.dataset_id}/sidecars/"
            f"{frame_ref.sidecar_frame_id}/manifest.json"
        )
        if frame_ref.manifest_path != expected_relpath:
            context.block(
                "SIDECAR_FRAME_NON_CANONICAL_PATH",
                f"sidecar frame '{frame_key}' declares non-canonical manifest_path",
            )
    manifest_path = sidecar_frame_manifest_path(
        frame_ref.dataset_id,
        str(frame_ref.sidecar_frame_id),
        ml_lab_root=context.ml_lab_root,
    )
    manifest = _read_typed_manifest(
        manifest_path,
        SidecarFrameManifest,
        context=context,
        code="SIDECAR_FRAME_MISSING",
        description=f"sidecar frame '{frame_key}'",
    )
    if manifest is None:
        return
    context.frame_manifests[frame_key] = manifest
    if _producer_entrypoint_path(manifest.producer) != _MATERIALIZE_SIDECAR_ENTRYPOINT:
        context.block(
            "SIDECAR_FRAME_PRODUCER_UNSUPPORTED",
            f"sidecar frame '{frame_key}' was not produced by the official sidecar materializer",
        )
    if manifest.dataset_id != frame_ref.dataset_id:
        context.block(
            "SIDECAR_FRAME_REF_DATASET_MISMATCH",
            f"sidecar frame '{frame_key}' manifest dataset does not match requested ref",
        )
    if manifest.sidecar_frame_id != frame_ref.sidecar_frame_id:
        context.block(
            "SIDECAR_FRAME_REF_ID_MISMATCH",
            f"sidecar frame '{frame_key}' manifest ID does not match requested ref",
        )
    if frame_ref.artifact_fingerprint != manifest.artifact_fingerprint:
        context.block(
            "SIDECAR_FRAME_FINGERPRINT_MISMATCH",
            f"sidecar frame '{frame_key}' fingerprint does not match its manifest",
        )
    if manifest.sidecar_recipe_id not in context.request.required_sidecar_recipe_ids:
        context.block(
            "SIDECAR_FRAME_RECIPE_NOT_REQUIRED",
            f"sidecar frame '{frame_key}' recipe is not in required_sidecar_recipe_ids",
        )
    _validate_frame_recipe_contract(context, frame_key, manifest)
    expected_mode = context.request.expected_materialization_modes.get(frame_key)
    if expected_mode is not None and manifest.materialization_mode != expected_mode:
        context.block(
            "SIDECAR_FRAME_MODE_MISMATCH",
            f"sidecar frame '{frame_key}' materialization mode does not match expected mode",
        )
    expected_schema = context.request.expected_output_schemas[frame_key]
    if tuple(expected_schema) != manifest.output_columns:
        context.block(
            "SIDECAR_FRAME_SCHEMA_MISMATCH",
            f"sidecar frame '{frame_key}' output schema does not match package expectation",
        )
    if manifest.target_access_audit.passed is not True:
        context.block(
            "TARGET_ACCESS_AUDIT_FAILED",
            f"sidecar frame '{frame_key}' target-access audit did not pass",
        )
    if manifest.target_access_audit.loaded_label_sources:
        context.block(
            "TARGET_ACCESS_AUDIT_LABEL_READ",
            f"sidecar frame '{frame_key}' transform loaded labels",
        )
    if manifest.target_access_audit.loaded_target_sources:
        context.block(
            "TARGET_ACCESS_AUDIT_TARGET_READ",
            f"sidecar frame '{frame_key}' transform loaded targets",
        )

    frame_path = sidecar_frame_data_path(
        frame_ref.dataset_id,
        str(frame_ref.sidecar_frame_id),
        ml_lab_root=context.ml_lab_root,
    )
    if not frame_path.exists():
        context.block(
            "SIDECAR_FRAME_PAYLOAD_MISSING",
            f"sidecar frame '{frame_key}' payload is missing",
        )
        return
    try:
        frame = read_parquet(frame_path)
    except (OSError, ValueError) as exc:
        context.block(
            "SIDECAR_FRAME_PAYLOAD_INVALID",
            f"sidecar frame '{frame_key}' payload failed to load: {exc}",
        )
        return
    context.frame_payloads[frame_key] = frame
    _validate_frame_payload_contract(context, frame_key, manifest, frame)
    _validate_frame_artifact_fingerprint(context, frame_key, manifest, frame)


def _validate_frame_payload_contract(
    context: _ValidationContext,
    frame_key: str,
    manifest: SidecarFrameManifest,
    frame: pd.DataFrame,
) -> None:
    """Validate sidecar payload shape against manifest and scoring frame."""

    split_required = bool(manifest.split_counts)
    required_columns = set(manifest.join_keys) | {
        column.name for column in manifest.output_columns
    }
    if split_required:
        required_columns.add("split")
    missing_columns = sorted(required_columns - set(frame.columns))
    if missing_columns:
        context.block(
            "SIDECAR_FRAME_PAYLOAD_COLUMNS_MISSING",
            f"sidecar frame '{frame_key}' payload missing columns: {missing_columns}",
        )
    allowed_extra_columns = {"split"}
    extra_outputs = sorted(
        set(frame.columns)
        - set(manifest.join_keys)
        - {column.name for column in manifest.output_columns}
        - allowed_extra_columns
    )
    if extra_outputs:
        context.block(
            "SIDECAR_FRAME_PAYLOAD_COLUMNS_EXTRA",
            f"sidecar frame '{frame_key}' payload has undeclared columns: {extra_outputs}",
        )
    duplicate_key_count = _duplicate_key_count(frame, manifest.join_keys)
    if duplicate_key_count:
        context.block(
            "SIDECAR_FRAME_DUPLICATE_KEYS",
            f"sidecar frame '{frame_key}' has duplicate join keys",
        )
    if int(len(frame)) != manifest.row_count:
        context.block(
            "SIDECAR_FRAME_ROW_COUNT_MISMATCH",
            f"sidecar frame '{frame_key}' row count does not match manifest",
        )
    if split_required and "split" in frame.columns:
        payload_split_counts = _split_counts(frame)
        if payload_split_counts != manifest.split_counts:
            context.block(
                "SIDECAR_FRAME_SPLIT_COUNTS_MISMATCH",
                f"sidecar frame '{frame_key}' split counts do not match manifest",
            )
    _validate_frame_row_set_matches_score_corpus(context, frame_key, manifest, frame)


def _validate_package_frame_row_sets(context: _ValidationContext) -> None:
    """Require multi-frame packages to prove one coherent packaged population."""

    if len(context.frame_payloads) <= 1:
        return
    ordered_frames = sorted(context.frame_payloads)
    baseline_key = ordered_frames[0]
    baseline_manifest = context.frame_manifests.get(baseline_key)
    baseline_frame = context.frame_payloads[baseline_key]
    if baseline_manifest is None:
        return
    baseline_join_keys = baseline_manifest.join_keys
    baseline_row_set = _join_key_tuples(baseline_frame, baseline_join_keys)
    for frame_key in ordered_frames[1:]:
        manifest = context.frame_manifests.get(frame_key)
        if manifest is None:
            continue
        frame = context.frame_payloads[frame_key]
        if manifest.join_keys != baseline_join_keys:
            context.block(
                "SIDECAR_PACKAGE_FRAME_ROW_SET_MISMATCH",
                f"sidecar frame '{frame_key}' join keys differ from '{baseline_key}'",
            )
            continue
        if _join_key_tuples(frame, baseline_join_keys) != baseline_row_set:
            context.block(
                "SIDECAR_PACKAGE_FRAME_ROW_SET_MISMATCH",
                f"sidecar frame '{frame_key}' row set differs from '{baseline_key}'",
            )
    for frame_key, score_frame in context.score_feature_payloads.items():
        manifest = context.frame_manifests.get(frame_key)
        if manifest is None or manifest.join_keys != baseline_join_keys:
            continue
        if _join_key_tuples(score_frame, baseline_join_keys) != baseline_row_set:
            context.block(
                "SIDECAR_PACKAGE_FRAME_ROW_SET_MISMATCH",
                f"score feature frame for '{frame_key}' row set differs from package baseline '{baseline_key}'",
            )


def _validate_frame_recipe_contract(
    context: _ValidationContext,
    frame_key: str,
    manifest: SidecarFrameManifest,
) -> None:
    """Require frame manifest schema fields to match the loaded recipe spec."""

    loaded_specs = context.loaded_specs
    if loaded_specs is None:
        return
    recipe_spec = loaded_specs.sidecar_recipes.get(str(manifest.sidecar_recipe_id))
    if recipe_spec is None:
        return
    if manifest.row_grain != recipe_spec.row_grain:
        context.block(
            "SIDECAR_FRAME_RECIPE_SCHEMA_MISMATCH",
            f"sidecar frame '{frame_key}' row_grain does not match recipe '{manifest.sidecar_recipe_id}'",
        )
    if manifest.join_keys != recipe_spec.join_keys:
        context.block(
            "SIDECAR_FRAME_RECIPE_SCHEMA_MISMATCH",
            f"sidecar frame '{frame_key}' join_keys do not match recipe '{manifest.sidecar_recipe_id}'",
        )
    if manifest.output_columns != recipe_spec.output_columns:
        context.block(
            "SIDECAR_FRAME_RECIPE_SCHEMA_MISMATCH",
            f"sidecar frame '{frame_key}' output_columns do not match recipe '{manifest.sidecar_recipe_id}'",
        )


def _validate_frame_row_set_matches_score_corpus(
    context: _ValidationContext,
    frame_key: str,
    manifest: SidecarFrameManifest,
    frame: pd.DataFrame,
) -> None:
    """Reject sidecar row-set drift against the declared scoring feature frame."""

    _validate_score_corpus_export_membership(context, frame_key, manifest)
    feature_manifest = _read_score_feature_frame_manifest(context, frame_key, manifest)
    feature_path = feature_frame_data_path(
        manifest.score_corpus_ref.dataset_id,
        manifest.score_corpus_ref.source_feature_frame_id,
        ml_lab_root=context.ml_lab_root,
    )
    if not feature_path.exists():
        context.block(
            "SCORE_FEATURE_FRAME_MISSING",
            f"score feature frame for sidecar frame '{frame_key}' is missing",
        )
        return
    score_frame = read_parquet(feature_path)
    context.score_feature_payloads[frame_key] = score_frame
    if feature_manifest is not None:
        _validate_score_feature_frame_payload_contract(
            context,
            frame_key,
            manifest,
            feature_manifest,
            score_frame,
        )
    missing_score_keys = sorted(set(manifest.join_keys) - set(score_frame.columns))
    if missing_score_keys:
        context.block(
            "SCORE_FEATURE_FRAME_JOIN_KEYS_MISSING",
            f"score feature frame for '{frame_key}' missing join keys: {missing_score_keys}",
        )
        return
    if _duplicate_key_count(score_frame, manifest.join_keys):
        context.block(
            "SCORE_FEATURE_FRAME_DUPLICATE_KEYS",
            f"score feature frame for '{frame_key}' has duplicate join keys",
        )
        return
    if _join_key_tuples(frame, manifest.join_keys) != _join_key_tuples(
        score_frame,
        manifest.join_keys,
    ):
        context.block(
            "SIDECAR_FRAME_ROW_SET_DRIFT",
            f"sidecar frame '{frame_key}' row set differs from its score feature frame",
        )
    if "split" not in score_frame.columns:
        context.block(
            "SCORE_FEATURE_FRAME_SPLIT_MISSING",
            f"score feature frame for '{frame_key}' is missing split column",
        )
        return
    score_split_counts = _split_counts(score_frame)
    if manifest.split_counts and manifest.split_counts != score_split_counts:
        context.block(
            "SIDECAR_FRAME_SCORE_SPLIT_COUNTS_MISMATCH",
            f"sidecar frame '{frame_key}' manifest split_counts do not match its score feature frame",
        )
    if "split" not in frame.columns:
        context.block(
            "SIDECAR_FRAME_PAYLOAD_COLUMNS_MISSING",
            f"sidecar frame '{frame_key}' payload missing columns: ['split']",
        )
        return
    split_join_keys = tuple(dict.fromkeys((*manifest.join_keys, "split")))
    if _join_key_tuples(frame, split_join_keys) != _join_key_tuples(
        score_frame,
        split_join_keys,
    ):
        context.block(
            "SIDECAR_FRAME_SPLIT_ROW_SET_DRIFT",
            f"sidecar frame '{frame_key}' split assignments differ from its score feature frame",
        )


def _validate_score_corpus_export_membership(
    context: _ValidationContext,
    frame_key: str,
    manifest: SidecarFrameManifest,
) -> None:
    """Require package score-corpus membership to be unambiguous at P4."""

    score_ref = manifest.score_corpus_ref
    if score_ref.export_id in set(score_ref.excluded_exports):
        context.block(
            "SIDECAR_SCORE_CORPUS_EXPORT_MEMBERSHIP_UNVERIFIED",
            f"sidecar frame '{frame_key}' score corpus excludes its owning export",
        )
    if not score_ref.included_exports:
        context.block(
            "SIDECAR_SCORE_CORPUS_EXPORT_MEMBERSHIP_UNVERIFIED",
            f"sidecar frame '{frame_key}' score corpus must declare included_exports for P4 package proof",
        )
        return
    if tuple(score_ref.included_exports) != (score_ref.export_id,):
        context.block(
            "SIDECAR_SCORE_CORPUS_EXPORT_MEMBERSHIP_UNVERIFIED",
            f"sidecar frame '{frame_key}' score corpus must declare exactly its owning export for P4 package proof",
        )


def _read_score_feature_frame_manifest(
    context: _ValidationContext,
    frame_key: str,
    manifest: SidecarFrameManifest,
) -> FeatureFrameManifest | None:
    """Read and bind the feature-frame manifest named by a sidecar score corpus."""

    score_ref = manifest.score_corpus_ref
    score_manifest_path = feature_frame_manifest_path(
        score_ref.dataset_id,
        score_ref.source_feature_frame_id,
        ml_lab_root=context.ml_lab_root,
    )
    score_manifest = _read_typed_manifest(
        score_manifest_path,
        FeatureFrameManifest,
        context=context,
        code="SCORE_FEATURE_FRAME_MANIFEST_MISSING",
        description=f"score feature frame manifest for '{frame_key}'",
    )
    if score_manifest is None:
        return None
    if score_manifest.dataset_id != score_ref.dataset_id:
        context.block(
            "SCORE_FEATURE_FRAME_MANIFEST_MISMATCH",
            f"score feature frame for '{frame_key}' dataset does not match score_corpus_ref",
        )
    if score_manifest.export_id != score_ref.export_id:
        context.block(
            "SCORE_FEATURE_FRAME_MANIFEST_MISMATCH",
            f"score feature frame for '{frame_key}' export does not match score_corpus_ref",
        )
    if score_manifest.feature_frame_id != score_ref.source_feature_frame_id:
        context.block(
            "SCORE_FEATURE_FRAME_MANIFEST_MISMATCH",
            f"score feature frame for '{frame_key}' ID does not match score_corpus_ref",
        )
    if score_ref.split_id is not None and score_manifest.split_id != score_ref.split_id:
        context.block(
            "SCORE_FEATURE_FRAME_MANIFEST_MISMATCH",
            f"score feature frame for '{frame_key}' split does not match score_corpus_ref",
        )
    return score_manifest


def _validate_score_feature_frame_payload_contract(
    context: _ValidationContext,
    frame_key: str,
    manifest: SidecarFrameManifest,
    feature_manifest: FeatureFrameManifest,
    score_frame: pd.DataFrame,
) -> None:
    """Bind score feature-frame rows and split assignments to their manifests."""

    if feature_manifest.row_count is not None and feature_manifest.row_count != int(
        len(score_frame)
    ):
        context.block(
            "SCORE_FEATURE_FRAME_ROW_COUNT_MISMATCH",
            f"score feature frame for '{frame_key}' row count does not match its manifest",
        )
    score_ref = manifest.score_corpus_ref
    if score_ref.split_id is None:
        context.block(
            "SCORE_FEATURE_FRAME_SPLIT_REF_MISSING",
            f"score feature frame for '{frame_key}' has no split ref for package proof",
        )
        return
    split_manifest = _read_score_split_manifest(
        context,
        frame_key,
        split_manifest_path(
            score_ref.dataset_id,
            score_ref.split_id,
            ml_lab_root=context.ml_lab_root,
        ),
    )
    if split_manifest is None:
        return
    context.score_split_manifests[frame_key] = split_manifest
    if split_manifest.dataset_id != score_ref.dataset_id:
        context.block(
            "SCORE_FEATURE_FRAME_SPLIT_MANIFEST_MISMATCH",
            f"score feature frame split for '{frame_key}' dataset does not match score_corpus_ref",
        )
    if split_manifest.export_id != score_ref.export_id:
        context.block(
            "SCORE_FEATURE_FRAME_SPLIT_MANIFEST_MISMATCH",
            f"score feature frame split for '{frame_key}' export does not match score_corpus_ref",
        )
    if split_manifest.split_id != score_ref.split_id:
        context.block(
            "SCORE_FEATURE_FRAME_SPLIT_MANIFEST_MISMATCH",
            f"score feature frame split for '{frame_key}' ID does not match score_corpus_ref",
        )
    if split_manifest.group_key == "split":
        context.block(
            "SCORE_FEATURE_FRAME_SPLIT_GROUP_KEY_INVALID",
            f"score feature frame split for '{frame_key}' cannot use split as its group key",
        )
    _validate_score_upstream_artifact_refs(
        context,
        frame_key,
        manifest,
        feature_manifest=feature_manifest,
        split_manifest=split_manifest,
    )
    if split_manifest.partition_counts != _split_counts(score_frame):
        context.block(
            "SCORE_FEATURE_FRAME_SPLIT_COUNTS_MISMATCH",
            f"score feature frame for '{frame_key}' split counts do not match split manifest",
        )
    split_assignments_path = split_data_path(
        score_ref.dataset_id,
        score_ref.split_id,
        ml_lab_root=context.ml_lab_root,
    )
    if not split_assignments_path.exists():
        context.block(
            "SCORE_FEATURE_FRAME_SPLIT_PAYLOAD_MISSING",
            f"score feature frame split assignments for '{frame_key}' are missing",
        )
        return
    split_assignments = read_parquet(split_assignments_path)
    missing_score_columns = sorted(
        {split_manifest.group_key, "split"} - set(score_frame.columns)
    )
    if missing_score_columns:
        context.block(
            "SCORE_FEATURE_FRAME_SPLIT_GROUP_KEY_MISSING",
            f"score feature frame for '{frame_key}' missing split proof columns: {missing_score_columns}",
        )
        return
    required_split_columns = {split_manifest.group_key, "split"}
    missing_split_columns = sorted(
        required_split_columns - set(split_assignments.columns)
    )
    if missing_split_columns:
        context.block(
            "SCORE_FEATURE_FRAME_SPLIT_PAYLOAD_INVALID",
            f"score feature frame split assignments for '{frame_key}' missing columns: {missing_split_columns}",
        )
        return
    split_key_columns = (split_manifest.group_key, "split")
    if _duplicate_key_count(split_assignments, (split_manifest.group_key,)):
        context.block(
            "SCORE_FEATURE_FRAME_SPLIT_PAYLOAD_INVALID",
            f"score feature frame split assignments for '{frame_key}' have duplicate group keys",
        )
        return
    if context.request.validation_evidence_kind == "temporal_holdout":
        _validate_temporal_split_payload_proof(
            context,
            frame_key,
            split_manifest,
            split_assignments,
        )
    if _join_key_tuples(score_frame, split_key_columns) != _join_key_tuples(
        split_assignments,
        split_key_columns,
    ):
        context.block(
            "SCORE_FEATURE_FRAME_SPLIT_ASSIGNMENT_MISMATCH",
            f"score feature frame for '{frame_key}' split assignments do not match the split artifact",
        )


def _validate_score_upstream_artifact_refs(
    context: _ValidationContext,
    frame_key: str,
    manifest: SidecarFrameManifest,
    *,
    feature_manifest: FeatureFrameManifest,
    split_manifest: SplitManifest,
) -> None:
    """Bind score feature/split manifests to sidecar recorded upstream refs."""

    expected_refs = (
        (
            feature_manifest.artifact_kind,
            feature_manifest.artifact_id,
            feature_manifest.artifact_fingerprint,
        ),
        (
            split_manifest.artifact_kind,
            split_manifest.artifact_id,
            split_manifest.artifact_fingerprint,
        ),
    )
    for artifact_kind, artifact_id, artifact_fingerprint in expected_refs:
        if not _has_upstream_ref(
            manifest.score_corpus_ref.upstream_artifacts,
            artifact_kind=artifact_kind,
            artifact_id=artifact_id,
            artifact_fingerprint=artifact_fingerprint,
        ):
            context.block(
                "SCORE_FEATURE_FRAME_UPSTREAM_FINGERPRINT_MISMATCH",
                f"sidecar frame '{frame_key}' score corpus does not bind current {artifact_kind} '{artifact_id}' fingerprint",
            )
        if not _has_upstream_ref(
            manifest.upstream_artifacts,
            artifact_kind=artifact_kind,
            artifact_id=artifact_id,
            artifact_fingerprint=artifact_fingerprint,
        ):
            context.block(
                "SIDECAR_FRAME_UPSTREAM_FINGERPRINT_MISMATCH",
                f"sidecar frame '{frame_key}' manifest does not bind current {artifact_kind} '{artifact_id}' fingerprint",
            )


def _validate_frame_state_bindings(context: _ValidationContext) -> None:
    """Require each packaged frame to be backed by the required state refs."""

    required_state_refs = {
        str(state_ref.sidecar_state_id): state_ref
        for state_ref in context.request.required_sidecar_state_refs
    }
    for frame_key, manifest in context.frame_manifests.items():
        for frame_state_ref in _frame_state_refs(manifest):
            state_id = str(frame_state_ref.sidecar_state_id)
            required_state_ref = required_state_refs.get(state_id)
            if required_state_ref is None:
                context.block(
                    "SIDECAR_FRAME_STATE_REF_MISSING",
                    f"sidecar frame '{frame_key}' source state '{state_id}' is not a required package state",
                )
                continue
            state_manifest = context.state_manifests.get(state_id)
            if state_manifest is not None:
                manifest_mismatches = _state_ref_manifest_mismatches(
                    frame_state_ref,
                    state_manifest,
                )
                if manifest_mismatches:
                    context.block(
                        "SIDECAR_FRAME_STATE_LINEAGE_MISMATCH",
                        f"sidecar frame '{frame_key}' source state '{state_id}' lineage differs from the state manifest fields: {manifest_mismatches}",
                    )
            if frame_state_ref.score_corpus_ref != manifest.score_corpus_ref:
                context.block(
                    "SIDECAR_FRAME_STATE_SCORE_CORPUS_MISMATCH",
                    f"sidecar frame '{frame_key}' source state '{state_id}' score_corpus_ref differs from the frame score_corpus_ref",
                )
            mismatches = _state_ref_binding_mismatches(
                required_state_ref,
                frame_state_ref,
            )
            if mismatches:
                context.block(
                    "SIDECAR_FRAME_STATE_REF_MISMATCH",
                    f"sidecar frame '{frame_key}' source state '{state_id}' differs from required package state fields: {mismatches}",
                )


def _state_ref_binding_mismatches(
    required_state_ref: SidecarStateRef,
    frame_state_ref: SidecarStateRef,
) -> list[str]:
    """Return state-ref fields that differ between package and frame lineage."""

    field_names = (
        "sidecar_recipe_id",
        "state_role",
        "fit_corpus_ref",
        "score_corpus_ref",
        "materialization_mode",
        "state_generation",
        "refit_from_state_id",
        "artifact_fingerprint",
    )
    return [
        field_name
        for field_name in field_names
        if getattr(required_state_ref, field_name)
        != getattr(frame_state_ref, field_name)
    ]


def _state_ref_manifest_mismatches(
    state_ref: SidecarStateRef,
    manifest: SidecarStateManifest,
) -> list[str]:
    """Return state-ref fields that must match the loaded state manifest."""

    expected_fields: dict[str, object] = {
        "sidecar_recipe_id": manifest.sidecar_recipe_id,
        "state_role": manifest.state_role,
        "fit_corpus_ref": manifest.fit_corpus_ref,
        "state_generation": manifest.state_generation,
        "refit_from_state_id": manifest.refit_from_state_id,
        "artifact_fingerprint": manifest.artifact_fingerprint,
    }
    return [
        field_name
        for field_name, expected in expected_fields.items()
        if getattr(state_ref, field_name) != expected
    ]


def _validate_frame_artifact_fingerprint(
    context: _ValidationContext,
    frame_key: str,
    manifest: SidecarFrameManifest,
    frame: pd.DataFrame,
) -> None:
    """Recompute frame artifact identity so stale payload bytes cannot pass."""

    loaded_specs = context.loaded_specs
    if loaded_specs is None:
        return
    recipe_spec = loaded_specs.sidecar_recipes.get(str(manifest.sidecar_recipe_id))
    if recipe_spec is None:
        return
    expected_fingerprint = semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=cast(
                dict[str, object],
                recipe_spec.normalized_payload(),
            ),
            upstream_artifact_fingerprints=_materializer_upstream_fingerprints(
                manifest.upstream_artifacts
            ),
            execution_parameters={
                "artifact_kind": "sidecar_frame",
                "sidecar_frame_id": str(manifest.sidecar_frame_id),
                "materialization_mode": manifest.materialization_mode,
                "score_corpus_ref": manifest.score_corpus_ref.model_dump(
                    mode="json",
                    exclude_none=True,
                ),
                "row_count": int(len(frame)),
                "split_counts": manifest.split_counts,
                "data_fingerprint": _frame_payload_fingerprint(frame),
                "target_access_audit": manifest.target_access_audit.model_dump(
                    mode="json",
                    exclude_none=True,
                ),
            },
            producer_code_fingerprint=manifest.producer.producer_code_fingerprint,
        )
    )
    if expected_fingerprint != manifest.artifact_fingerprint:
        context.block(
            "SIDECAR_FRAME_PAYLOAD_FINGERPRINT_MISMATCH",
            f"sidecar frame '{frame_key}' payload fingerprint does not match its manifest",
        )


def _validate_state_artifact_fingerprint(
    context: _ValidationContext,
    state_id: str,
    manifest: SidecarStateManifest,
    *,
    state_payload_fingerprint: str,
) -> None:
    """Recompute state artifact identity so manifest/payload drift cannot pass."""

    loaded_specs = context.loaded_specs
    if loaded_specs is None:
        return
    recipe_spec = loaded_specs.sidecar_recipes.get(str(manifest.sidecar_recipe_id))
    if recipe_spec is None:
        return
    expected_fingerprint = semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=cast(
                dict[str, object],
                recipe_spec.normalized_payload(),
            ),
            upstream_artifact_fingerprints=_materializer_upstream_fingerprints(
                manifest.upstream_artifacts
            ),
            execution_parameters={
                "artifact_kind": "sidecar_state",
                "sidecar_state_id": str(manifest.sidecar_state_id),
                "state_role": manifest.state_role,
                "state_generation": manifest.state_generation,
                "knowledge_cutoff": manifest.knowledge_cutoff,
                "fit_corpus_ref": manifest.fit_corpus_ref.model_dump(
                    mode="json",
                    exclude_none=True,
                ),
                "fit_row_count": manifest.fit_row_count,
                "state_payload_fingerprint": state_payload_fingerprint,
                "refit_from_state_id": manifest.refit_from_state_id,
            },
            producer_code_fingerprint=manifest.producer.producer_code_fingerprint,
        )
    )
    if expected_fingerprint != manifest.artifact_fingerprint:
        context.block(
            "SIDECAR_STATE_ARTIFACT_FINGERPRINT_MISMATCH",
            f"state artifact '{state_id}' fingerprint does not match its payload and lineage",
        )


def _materializer_upstream_fingerprints(
    upstream_artifacts: tuple[UpstreamArtifactRef, ...],
) -> dict[str, str]:
    """Return upstream fingerprint keys as the sidecar materializer hashed them."""

    fingerprints: dict[str, str] = {}
    for ref in upstream_artifacts:
        artifact_id = str(ref.artifact_id)
        key_artifact_id = (
            artifact_id.removesuffix(":train_eligibility")
            if ref.artifact_kind == "train_eligibility"
            else artifact_id
        )
        fingerprints[f"{ref.artifact_kind}:{key_artifact_id}"] = (
            ref.artifact_fingerprint
        )
    return fingerprints


def _validate_lifecycle_package(context: _ValidationContext) -> None:
    """Validate fresh/heldout lifecycle gates for all required package members."""

    for frame_key, frame_manifest in context.frame_manifests.items():
        _validate_frame_lifecycle(context, frame_key, frame_manifest)
    for state_id, state_manifest in context.state_manifests.items():
        _validate_state_lifecycle(context, state_id, state_manifest)


def _validate_frame_lifecycle(
    context: _ValidationContext,
    frame_key: str,
    frame_manifest: SidecarFrameManifest,
) -> None:
    """Reject OOF/diagnostic/stale frames as fresh package inputs."""

    if frame_manifest.materialization_mode == "train_oof":
        context.block(
            "TRAIN_OOF_FRAME_FRESH_FORBIDDEN",
            f"train OOF sidecar frame '{frame_key}' cannot be a fresh package input",
        )
    if frame_manifest.materialization_mode == "diagnostic_transform":
        context.block(
            "DIAGNOSTIC_FRAME_FRESH_FORBIDDEN",
            f"diagnostic sidecar frame '{frame_key}' cannot be a fresh package input",
        )
    if frame_manifest.materialization_mode == "refit_state":
        context.block(
            "REFIT_STATE_FRAME_FRESH_FORBIDDEN",
            f"refit_state sidecar frame '{frame_key}' cannot be a package score input",
        )
    if frame_manifest.materialization_mode in _HELDOUT_FRESH_MODES:
        state_refs = _frame_state_refs(frame_manifest)
        invalid_roles = sorted(
            {
                str(ref.state_role)
                for ref in state_refs
                if ref.state_role not in _FRESH_SAFE_STATE_ROLES
            }
        )
        if invalid_roles:
            context.block(
                "FRESH_FRAME_STATE_ROLE_FORBIDDEN",
                f"heldout/fresh sidecar frame '{frame_key}' uses non-fresh state roles: {invalid_roles}",
            )
        for state_ref in state_refs:
            _validate_fit_score_disjoint(
                context,
                state_ref,
                context_id=frame_key,
                score_corpus_ref=frame_manifest.score_corpus_ref,
            )


def _validate_state_lifecycle(
    context: _ValidationContext,
    state_id: str,
    state_manifest: SidecarStateManifest,
) -> None:
    """Validate successor refit lineage and train eligibility markers."""

    if state_manifest.state_role == "diagnostic_state":
        context.block(
            "DIAGNOSTIC_STATE_FRESH_FORBIDDEN",
            f"diagnostic sidecar state '{state_id}' cannot be a fresh package member",
        )
    if state_manifest.state_role == "fold_local_oof":
        context.block(
            "FOLD_LOCAL_OOF_STATE_FRESH_FORBIDDEN",
            f"fold-local OOF sidecar state '{state_id}' cannot be a fresh package member",
        )
    if state_manifest.state_role != "successor_refit":
        return
    if state_manifest.refit_from_state_id is None:
        context.block(
            "SUCCESSOR_REFIT_LINEAGE_MISSING",
            f"successor state '{state_id}' is missing refit_from_state_id",
        )
    if not state_manifest.fit_corpus_ref.required_train_eligibility_export_ids:
        context.block(
            "SUCCESSOR_REFIT_TRAIN_ELIGIBILITY_MISSING",
            f"successor state '{state_id}' is missing train eligibility requirements",
        )
        return
    for train_ref in state_manifest.fit_corpus_ref.train_eligibility_refs:
        marker_path = train_eligibility_manifest_path(
            train_ref.dataset_id,
            train_ref.export_id,
            ml_lab_root=context.ml_lab_root,
        )
        marker = _read_typed_manifest(
            marker_path,
            TrainEligibilityManifest,
            context=context,
            code="TRAIN_ELIGIBILITY_MANIFEST_MISSING",
            description=(
                f"train eligibility marker '{train_ref.dataset_id}:{train_ref.export_id}'"
            ),
        )
        if marker is None:
            continue
        if marker.status != "train_eligible" or marker.approved_by != "danielczar":
            context.block(
                "TRAIN_ELIGIBILITY_NOT_DANIEL_APPROVED",
                f"train eligibility marker '{marker.artifact_id}' is not approved by danielczar",
            )
        if train_ref.artifact_fingerprint != marker.artifact_fingerprint:
            context.block(
                "TRAIN_ELIGIBILITY_FINGERPRINT_MISMATCH",
                f"train eligibility marker '{marker.artifact_id}' fingerprint mismatch",
            )


def _validate_fit_score_disjoint(
    context: _ValidationContext,
    state_ref: SidecarStateRef,
    *,
    context_id: str,
    score_corpus_ref: SidecarCorpusRef | None = None,
) -> None:
    """Reject heldout/fresh scoring when fit and score export sets overlap."""

    if (
        state_ref.materialization_mode not in _HELDOUT_FRESH_MODES
        or state_ref.fit_corpus_ref is None
        or state_ref.score_corpus_ref is None
    ):
        return
    state_manifest = context.state_manifests.get(str(state_ref.sidecar_state_id))
    fit_corpus_ref = (
        state_manifest.fit_corpus_ref
        if state_manifest is not None
        else state_ref.fit_corpus_ref
    )
    if not fit_corpus_ref.included_exports:
        context.block(
            "FIT_CORPUS_EXPORT_MEMBERSHIP_UNVERIFIED",
            f"state '{state_ref.sidecar_state_id}' in '{context_id}' has no explicit fit included_exports",
        )
    fit_exports = _corpus_export_set(fit_corpus_ref)
    resolved_score_corpus_ref = score_corpus_ref or state_ref.score_corpus_ref
    if not resolved_score_corpus_ref.included_exports:
        context.block(
            "SCORE_CORPUS_EXPORT_MEMBERSHIP_UNVERIFIED",
            f"state '{state_ref.sidecar_state_id}' in '{context_id}' has no explicit score included_exports",
        )
    score_exports = _corpus_export_set(resolved_score_corpus_ref)
    overlap = sorted(fit_exports & score_exports)
    if overlap:
        context.block(
            "FIT_SCORE_CORPUS_OVERLAP",
            f"state '{state_ref.sidecar_state_id}' in '{context_id}' scores exports it learned from: {overlap}",
        )


def _validate_semantic_package(context: _ValidationContext) -> None:
    """Validate semantic contracts against required package artifacts."""

    if not context.request.semantic_validation_required:
        context.block(
            "SEMANTIC_VALIDATION_DISABLED",
            "P4 package validation requires semantic validation",
        )
        return
    if not context.request.semantic_contract_refs:
        context.block(
            "SEMANTIC_CONTRACT_REFS_MISSING",
            "semantic validation is required but semantic_contract_refs is empty",
        )
        return
    loaded_specs = context.loaded_specs
    if loaded_specs is None:
        return
    for contract_ref in context.request.semantic_contract_refs:
        contract = loaded_specs.semantic_contracts.get(contract_ref)
        if contract is None:
            context.block(
                "SEMANTIC_CONTRACT_MISSING",
                f"semantic contract '{contract_ref}' is not loaded",
            )
            continue
        _validate_semantic_contract_package(context, contract)
    _validate_packaged_output_semantic_binding(context)


def _validate_semantic_contract_package(
    context: _ValidationContext,
    contract: SemanticContractSpec,
) -> None:
    """Validate one loaded semantic contract for P4 packageability."""

    for component in contract.components:
        _validate_semantic_component(context, component)
    for feature in contract.features:
        _validate_semantic_feature(context, feature)


def _validate_packaged_output_semantic_binding(context: _ValidationContext) -> None:
    """Require package frame outputs to be represented by semantic evidence."""

    loaded_specs = context.loaded_specs
    if loaded_specs is None:
        return
    features_by_name: dict[str, list[SemanticFeatureContract]] = {}
    for contract_ref in context.request.semantic_contract_refs:
        contract = loaded_specs.semantic_contracts.get(contract_ref)
        if contract is None:
            continue
        for feature in contract.features:
            features_by_name.setdefault(feature.feature_name, []).append(feature)

    for frame_key, frame_manifest in context.frame_manifests.items():
        for output_column in frame_manifest.output_columns:
            matching_features = features_by_name.get(output_column.name, [])
            if not matching_features:
                context.block(
                    "PACKAGE_OUTPUT_SEMANTIC_MISSING",
                    f"sidecar frame '{frame_key}' output '{output_column.name}' is not covered by package semantic features",
                )
                continue
            if not _semantic_output_owner_components(
                context,
                frame_manifest=frame_manifest,
                output_column_name=output_column.name,
            ):
                context.block(
                    "PACKAGE_OUTPUT_RECIPE_UNBOUND",
                    f"sidecar frame '{frame_key}' output '{output_column.name}' is not bound to recipe '{frame_manifest.sidecar_recipe_id}'",
                )


def _semantic_output_owner_components(
    context: _ValidationContext,
    *,
    frame_manifest: SidecarFrameManifest,
    output_column_name: str,
) -> set[str]:
    """Return package-local semantic components that own one packaged output."""

    loaded_specs = context.loaded_specs
    if loaded_specs is None:
        return set()
    components_by_id: dict[str, SemanticComponentContract] = {}
    matching_features: list[SemanticFeatureContract] = []
    for contract_ref in context.request.semantic_contract_refs:
        contract = loaded_specs.semantic_contracts.get(contract_ref)
        if contract is None:
            continue
        for component in contract.components:
            components_by_id[str(component.component_id)] = component
        matching_features.extend(
            feature
            for feature in contract.features
            if feature.feature_name == output_column_name
        )

    owner_components: set[str] = set()
    for feature in matching_features:
        component_id = str(feature.source_component_id)
        component = components_by_id.get(component_id)
        if component is None:
            continue
        if component.sidecar_recipe_id != frame_manifest.sidecar_recipe_id:
            continue
        if (
            feature.sidecar_recipe_id is not None
            and feature.sidecar_recipe_id != frame_manifest.sidecar_recipe_id
        ):
            continue
        owner_components.add(component_id)
    return owner_components


def _validate_semantic_component(
    context: _ValidationContext,
    component: SemanticComponentContract,
) -> None:
    """Validate one semantic component packageability declaration."""

    packageability = component.packageability_check.packageability
    component_id = str(component.component_id)
    if _claims_temporal_holdout(component.score_universe):
        if context.request.validation_evidence_kind != "temporal_holdout":
            context.block(
                "SEMANTIC_TEMPORAL_HOLDOUT_REQUIRES_TEMPORAL_EVIDENCE",
                f"component '{component_id}' claims temporal_holdout scoring without temporal package evidence",
            )
    if packageability in _BLOCKING_PACKAGEABILITIES:
        context.block(
            "SEMANTIC_COMPONENT_BLOCKED",
            f"component '{component_id}' has packageability '{packageability}'",
        )
    if packageability == "packageable" or packageability == _CONDITIONAL_PACKAGEABILITY:
        _validate_component_fresh_package_safety(context, component)
    if packageability == _CONDITIONAL_PACKAGEABILITY:
        _validate_conditional_packageability(
            context,
            required_package_kind=component.packageability_check.required_package_kind,
            sidecar_recipe_id=(
                str(component.sidecar_recipe_id)
                if component.sidecar_recipe_id is not None
                else None
            ),
            context_id=f"component '{component_id}'",
        )
    if component.sidecar_recipe_id is not None:
        _validate_semantic_recipe_alignment(
            context,
            recipe_id=str(component.sidecar_recipe_id),
            context_id=f"component '{component_id}'",
        )


def _validate_component_fresh_package_safety(
    context: _ValidationContext,
    component: SemanticComponentContract,
) -> None:
    """Reject semantic components that are still OOF-only at package time."""

    component_id = str(component.component_id)
    if component.score_materialization_mode == "train_oof":
        context.block(
            "SEMANTIC_COMPONENT_OOF_BLOCKED",
            f"component '{component_id}' has train_oof materialization and cannot authorize a fresh P4 package",
        )
    if (
        component.score_materialization_mode != "none"
        and component.score_materialization_mode
        not in {*_HELDOUT_FRESH_MODES, "train_oof"}
    ):
        context.block(
            "SEMANTIC_COMPONENT_MODE_BLOCKED",
            f"component '{component_id}' has non-fresh materialization mode '{component.score_materialization_mode}'",
        )
    if component.learned_state_role == "fold_local_oof":
        context.block(
            "SEMANTIC_COMPONENT_OOF_BLOCKED",
            f"component '{component_id}' has fold_local_oof state and cannot authorize a fresh P4 package",
        )


def _validate_semantic_feature(
    context: _ValidationContext,
    feature: SemanticFeatureContract,
) -> None:
    """Validate one semantic feature packageability declaration."""

    for field_name, packageability in (
        ("pull_e_packageability", feature.pull_e_packageability),
        ("live_packageability", feature.live_packageability),
    ):
        if (
            packageability == "packageable"
            or packageability == _CONDITIONAL_PACKAGEABILITY
        ):
            _validate_feature_fresh_package_safety(context, feature)
        if packageability in _BLOCKING_PACKAGEABILITIES:
            context.block(
                "SEMANTIC_FEATURE_BLOCKED",
                f"feature '{feature.feature_name}' has {field_name}='{packageability}'",
            )
        if packageability == _CONDITIONAL_PACKAGEABILITY:
            _validate_conditional_packageability(
                context,
                required_package_kind=feature.required_package_kind,
                sidecar_recipe_id=(
                    str(feature.sidecar_recipe_id)
                    if feature.sidecar_recipe_id is not None
                    else None
                ),
                context_id=f"feature '{feature.feature_name}'",
            )
    if feature.sidecar_recipe_id is not None:
        _validate_semantic_recipe_alignment(
            context,
            recipe_id=str(feature.sidecar_recipe_id),
            context_id=f"feature '{feature.feature_name}'",
        )


def _validate_feature_fresh_package_safety(
    context: _ValidationContext,
    feature: SemanticFeatureContract,
) -> None:
    """Reject conditional semantic features that are still OOF-only at package time."""

    if feature.feature_time_class == "oof_prediction":
        context.block(
            "SEMANTIC_FEATURE_OOF_BLOCKED",
            f"feature '{feature.feature_name}' has oof_prediction time class and cannot authorize a fresh P4 package",
        )
    if feature.score_materialization_mode == "train_oof":
        context.block(
            "SEMANTIC_FEATURE_OOF_BLOCKED",
            f"feature '{feature.feature_name}' has train_oof materialization and cannot authorize a fresh P4 package",
        )
    if (
        feature.score_materialization_mode != "none"
        and feature.score_materialization_mode
        not in {*_HELDOUT_FRESH_MODES, "train_oof"}
    ):
        context.block(
            "SEMANTIC_FEATURE_MODE_BLOCKED",
            f"feature '{feature.feature_name}' has non-fresh materialization mode '{feature.score_materialization_mode}'",
        )
    if feature.learned_state_role == "fold_local_oof":
        context.block(
            "SEMANTIC_FEATURE_OOF_BLOCKED",
            f"feature '{feature.feature_name}' has fold_local_oof state and cannot authorize a fresh P4 package",
        )


def _validate_conditional_packageability(
    context: _ValidationContext,
    *,
    required_package_kind: RequiredPackageKind,
    sidecar_recipe_id: str | None,
    context_id: str,
) -> None:
    """Turn conditional packageability into pass only with concrete proof."""

    if required_package_kind == "none":
        context.block(
            "CONDITIONAL_PACKAGE_PROOF_MISSING",
            f"{context_id} is conditional but declares no required package kind",
        )
        return
    if required_package_kind in {"scorer", "reference_package", "sidecar_state"}:
        if sidecar_recipe_id is None:
            context.block(
                "CONDITIONAL_PACKAGE_PROOF_MISSING",
                f"{context_id} requires package proof but does not name a sidecar recipe",
            )
            return
        if sidecar_recipe_id not in {
            str(recipe_id) for recipe_id in context.request.required_sidecar_recipe_ids
        }:
            context.block(
                "CONDITIONAL_PACKAGE_PROOF_MISSING",
                f"{context_id} requires recipe '{sidecar_recipe_id}' that is not in the package",
            )
            return
        has_valid_state = any(
            manifest.sidecar_recipe_id == SidecarRecipeId(sidecar_recipe_id)
            for manifest in context.state_manifests.values()
        )
        has_valid_frame = any(
            manifest.sidecar_recipe_id == SidecarRecipeId(sidecar_recipe_id)
            for manifest in context.frame_manifests.values()
        )
        if not (has_valid_state and has_valid_frame):
            context.block(
                "CONDITIONAL_PACKAGE_PROOF_MISSING",
                f"{context_id} requires validated state and frame proof for recipe '{sidecar_recipe_id}'",
            )
        return
    if required_package_kind == "decision_stack":
        if context.request.decision_stack_contract_ref is None:
            context.block(
                "CONDITIONAL_PACKAGE_PROOF_MISSING",
                f"{context_id} requires a decision stack package proof",
            )
        return
    if (
        required_package_kind == "denominator_accounting_report"
        and context.denominator_report is None
    ):
        context.block(
            "CONDITIONAL_PACKAGE_PROOF_MISSING",
            f"{context_id} requires a denominator accounting report proof",
        )


def _validate_semantic_recipe_alignment(
    context: _ValidationContext,
    *,
    recipe_id: str,
    context_id: str,
) -> None:
    """Require semantic recipe refs to align with package recipe members."""

    if recipe_id not in {
        str(recipe_id) for recipe_id in context.request.required_sidecar_recipe_ids
    }:
        context.block(
            "SEMANTIC_RECIPE_NOT_IN_PACKAGE",
            f"{context_id} references sidecar recipe '{recipe_id}' outside the package",
        )


def _validate_decision_stack_package(context: _ValidationContext) -> None:
    """Validate declared stack topology and denominator accounting evidence."""

    loaded_specs = context.loaded_specs
    if loaded_specs is None:
        return
    decision_components = _decision_affecting_components(context)
    needs_stack = (
        context.request.decision_stack_contract_ref is not None
        or len(decision_components) > 1
        or any(
            _component_requires_stack(component) for component in decision_components
        )
        or context.request.required_package_kind == "decision_stack"
    )
    if not needs_stack:
        return
    if context.request.decision_stack_contract_ref is None:
        context.block(
            "DECISION_STACK_CONTRACT_MISSING",
            "multi-component package requires decision_stack_contract_ref",
        )
        return
    stack = loaded_specs.decision_stacks.get(
        context.request.decision_stack_contract_ref
    )
    if stack is None:
        context.block(
            "DECISION_STACK_CONTRACT_MISSING",
            f"decision stack '{context.request.decision_stack_contract_ref}' is not loaded",
        )
        return
    if _claims_temporal_holdout(stack.root_universe_ref):
        if context.request.validation_evidence_kind != "temporal_holdout":
            context.block(
                "DECISION_STACK_TEMPORAL_HOLDOUT_REQUIRES_TEMPORAL_EVIDENCE",
                f"decision stack '{stack.decision_stack_id}' root universe claims temporal_holdout without temporal package evidence",
            )
    _validate_decision_stack_component_binding(context, stack)
    _validate_decision_stack_route_condition_binding(context, stack)
    _validate_decision_stack_evidence_columns(context, stack)
    _validate_decision_stack_output_binding(context, stack)
    _validate_denominator_report(context, stack)


def _validate_decision_stack_component_binding(
    context: _ValidationContext,
    stack: DecisionStackContract,
) -> None:
    """Require stack stages to reference package-declared semantic components."""

    package_components = _package_semantic_component_ids(context)
    decision_components = {
        str(component.component_id)
        for component in _decision_affecting_components(context)
    }
    if not package_components:
        context.block(
            "DECISION_STACK_COMPONENTS_UNBOUND",
            f"decision stack '{stack.decision_stack_id}' has no package semantic component binding",
        )
        return
    stack_components = {str(stage.component_id) for stage in stack.stages}
    unbound_components = sorted(
        component_id
        for component_id in stack_components
        if component_id not in package_components
    )
    if unbound_components:
        context.block(
            "DECISION_STACK_COMPONENTS_UNBOUND",
            f"decision stack '{stack.decision_stack_id}' references components outside the package: {unbound_components}",
        )
    missing_stack_components = sorted(decision_components - stack_components)
    if missing_stack_components:
        context.block(
            "DECISION_STACK_COMPONENTS_INCOMPLETE",
            f"decision stack '{stack.decision_stack_id}' omits package decision components: {missing_stack_components}",
        )


def _validate_decision_stack_output_binding(
    context: _ValidationContext,
    stack: DecisionStackContract,
) -> None:
    """Require stack evidence to consume or emit packaged sidecar outputs."""

    missing_outputs: list[str] = []
    for frame_key, frame_manifest in context.frame_manifests.items():
        for output_column in frame_manifest.output_columns:
            owner_components = _semantic_output_owner_components(
                context,
                frame_manifest=frame_manifest,
                output_column_name=output_column.name,
            )
            if not any(
                str(stage.component_id) in owner_components
                and output_column.name in _stage_route_condition_columns(stage)
                for stage in stack.stages
            ):
                missing_outputs.append(f"{frame_key}:{output_column.name}")
    if missing_outputs:
        context.block(
            "DECISION_STACK_OUTPUTS_UNBOUND",
            f"decision stack '{stack.decision_stack_id}' does not bind packaged outputs: {sorted(missing_outputs)}",
        )


def _validate_decision_stack_route_condition_binding(
    context: _ValidationContext,
    stack: DecisionStackContract,
) -> None:
    """Require route predicates to use columns declared by their stage."""

    for stage in stack.stages:
        declared_columns = set(stage.required_input_columns) | set(
            stage.emitted_columns
        )
        undeclared_columns = sorted(
            _stage_route_condition_columns(stage) - declared_columns
        )
        if undeclared_columns:
            context.block(
                "DECISION_STACK_ROUTE_COLUMNS_UNDECLARED",
                f"decision stack '{stack.decision_stack_id}' stage '{stage.stage_id}' route conditions use undeclared columns: {undeclared_columns}",
            )


def _stage_route_condition_columns(stage: StackStageContract) -> set[str]:
    """Return structured route-condition columns used by one stack stage."""

    columns: set[str] = set()
    for condition in (
        stage.route_policy.pass_condition,
        stage.route_policy.fail_condition,
    ):
        if isinstance(condition, RouteConditionSpec):
            columns.add(condition.column)
            if condition.kind == "threshold" and _is_identifier_literal(
                condition.value
            ):
                columns.add(cast(str, condition.value))
        else:
            match = _ROUTE_CONDITION_PATTERN.match(condition)
            if match is not None:
                columns.add(match.group(1))
                if match.group(2) in {">=", "<=", ">", "<"} and _is_identifier_literal(
                    match.group(3)
                ):
                    columns.add(match.group(3))
    return columns


def _is_identifier_literal(value: object) -> bool:
    """Return whether a route value can only be resolved as another column."""

    if not isinstance(value, str):
        return False
    if value.lower() in {"true", "false"}:
        return False
    return _IDENTIFIER_PATTERN.fullmatch(value) is not None


def _package_semantic_component_ids(context: _ValidationContext) -> set[str]:
    """Return component IDs declared by the package semantic refs."""

    loaded_specs = context.loaded_specs
    if loaded_specs is None:
        return set()
    component_ids: set[str] = set()
    for contract_ref in context.request.semantic_contract_refs:
        contract = loaded_specs.semantic_contracts.get(contract_ref)
        if contract is None:
            continue
        component_ids.update(
            str(component.component_id) for component in contract.components
        )
    return component_ids


def _decision_affecting_components(
    context: _ValidationContext,
) -> tuple[SemanticComponentContract, ...]:
    """Return loaded semantic components that affect package decisions."""

    loaded_specs = context.loaded_specs
    if loaded_specs is None:
        return ()
    components: list[SemanticComponentContract] = []
    for contract_ref in context.request.semantic_contract_refs:
        contract = loaded_specs.semantic_contracts.get(contract_ref)
        if contract is None:
            continue
        components.extend(
            component
            for component in contract.components
            if component.decision_power != "diagnostic_only"
        )
    return tuple(components)


def _component_requires_stack(component: SemanticComponentContract) -> bool:
    """Return whether one component has routing power that requires stack proof."""

    return component.component_role in {"gate", "policy_rule", "action_head"} or (
        component.decision_power in {"neckbreaker", "strong_gate"}
    )


def _validate_decision_stack_evidence_columns(
    context: _ValidationContext,
    stack: DecisionStackContract,
) -> None:
    """Require stack route and terminal columns to exist in package evidence."""

    evidence_columns = _package_evidence_columns(context)
    missing_root_columns = sorted(set(stack.root_input_columns) - evidence_columns)
    if missing_root_columns:
        context.block(
            "DECISION_STACK_EVIDENCE_COLUMNS_MISSING",
            f"decision stack '{stack.decision_stack_id}' root inputs are missing from package evidence: {missing_root_columns}",
        )
    for stage in stack.stages:
        required_columns = (
            set(stage.required_input_columns)
            | set(stage.emitted_columns)
            | _stage_route_condition_columns(stage)
        )
        if stage.terminal_reason_column is not None:
            required_columns.add(stage.terminal_reason_column)
        missing_stage_columns = sorted(required_columns - evidence_columns)
        if missing_stage_columns:
            context.block(
                "DECISION_STACK_EVIDENCE_COLUMNS_MISSING",
                f"decision stack '{stack.decision_stack_id}' stage '{stage.stage_id}' columns are missing from package evidence: {missing_stage_columns}",
            )


def _package_evidence_columns(context: _ValidationContext) -> set[str]:
    """Return columns present in loaded sidecar and score-frame evidence."""

    columns: set[str] = set()
    for frame in context.frame_payloads.values():
        columns.update(str(column) for column in frame.columns)
    for frame in context.score_feature_payloads.values():
        columns.update(str(column) for column in frame.columns)
    return columns


def _validate_denominator_report(
    context: _ValidationContext,
    stack: DecisionStackContract,
) -> None:
    """Require a full denominator report when the stack contract asks for it."""

    if stack.root_row_count_contract != "preserve_full_denominator":
        context.block(
            "DENOMINATOR_ROOT_CONTRACT_UNSUPPORTED",
            f"decision stack '{stack.decision_stack_id}' must preserve the full denominator for P4 packages",
        )
        return
    report_ref = context.request.denominator_accounting_report_ref
    if report_ref is None:
        context.block(
            "DENOMINATOR_REPORT_MISSING",
            f"decision stack '{stack.decision_stack_id}' requires denominator accounting report",
        )
        return
    report_path = _resolve_report_path(report_ref, context=context)
    if report_path is None:
        return
    try:
        report_payload = json.loads(report_path.read_text(encoding="utf-8"))
        report = DenominatorAccountingReport.model_validate(report_payload)
    except (OSError, ValueError) as exc:
        context.block(
            "DENOMINATOR_REPORT_INVALID",
            f"denominator accounting report '{report_ref}' failed validation: {exc}",
        )
        return
    context.denominator_report = report
    _validate_denominator_report_row_set(context, report)
    for stage in stack.stages:
        denominator = stage.denominator_accounting
        _validate_stage_denominator_counts_complete(
            context,
            stage_id=str(stage.stage_id),
            denominator=denominator,
        )
        if denominator.denominator_accounting_report_ref is not None:
            stage_report_path = _resolve_report_path(
                denominator.denominator_accounting_report_ref,
                context=context,
            )
            if stage_report_path is None:
                continue
            if denominator.denominator_accounting_report_ref != report_ref:
                context.block(
                    "DENOMINATOR_REPORT_REF_MISMATCH",
                    f"stage '{stage.stage_id}' denominator report ref does not match package report ref",
                )
        else:
            context.block(
                "DENOMINATOR_STAGE_REPORT_REF_MISSING",
                f"stage '{stage.stage_id}' is missing denominator_accounting_report_ref",
            )
        if denominator.mode != "preserve_full_denominator":
            context.block(
                "DENOMINATOR_SURVIVOR_ONLY",
                f"stage '{stage.stage_id}' uses survivor-only denominator evidence",
            )
            continue
        _validate_denominator_count(
            context,
            stage_id=str(stage.stage_id),
            field_name="root_row_count",
            expected=denominator.root_row_count,
            actual=report.root_row_count,
        )
        _validate_denominator_count(
            context,
            stage_id=str(stage.stage_id),
            field_name="input_count",
            expected=denominator.input_count,
            actual=report.input_count,
        )
        _validate_denominator_count(
            context,
            stage_id=str(stage.stage_id),
            field_name="pass_count",
            expected=denominator.pass_count,
            actual=report.pass_count,
        )
        _validate_denominator_count(
            context,
            stage_id=str(stage.stage_id),
            field_name="fail_count",
            expected=denominator.fail_count,
            actual=report.fail_count,
        )
        _validate_denominator_count(
            context,
            stage_id=str(stage.stage_id),
            field_name="abstain_count",
            expected=denominator.abstain_count,
            actual=report.abstain_count,
        )
        _validate_denominator_count(
            context,
            stage_id=str(stage.stage_id),
            field_name="no_score_count",
            expected=denominator.no_score_count,
            actual=report.no_score_count,
        )
    if "terminal_reason_counts" in stack.final_outputs.required_reports:
        if not report.terminal_reason_counts:
            context.block(
                "TERMINAL_REASON_COUNTS_MISSING",
                "denominator report is missing terminal reason counts",
            )


def _validate_denominator_report_row_set(
    context: _ValidationContext,
    report: DenominatorAccountingReport,
) -> None:
    """Anchor denominator roots to the validated packaged sidecar row set."""

    frame_row_counts = {
        frame_key: int(len(frame))
        for frame_key, frame in context.frame_payloads.items()
    }
    if not frame_row_counts:
        return
    unique_row_counts = set(frame_row_counts.values())
    if len(unique_row_counts) != 1:
        context.block(
            "DENOMINATOR_PACKAGE_ROW_SET_MISMATCH",
            f"packaged sidecar frames disagree on denominator row count: {frame_row_counts}",
        )
        return
    expected_row_count = unique_row_counts.pop()
    if report.root_row_count != expected_row_count:
        context.block(
            "DENOMINATOR_REPORT_ROOT_MISMATCH",
            "report root_row_count does not match packaged sidecar row set",
        )
    if report.input_count != expected_row_count:
        context.block(
            "DENOMINATOR_REPORT_INPUT_COUNT_MISMATCH",
            "report input_count does not match packaged sidecar row set",
        )


def _validate_stage_denominator_counts_complete(
    context: _ValidationContext,
    *,
    stage_id: str,
    denominator: DenominatorAccountingContract,
) -> None:
    """Require every stage to bind complete full-denominator counts."""

    missing_fields = [
        field_name
        for field_name in (
            "root_row_count",
            "input_count",
            "pass_count",
            "fail_count",
            "abstain_count",
            "no_score_count",
        )
        if getattr(denominator, field_name) is None
    ]
    if missing_fields:
        context.block(
            "DENOMINATOR_STAGE_COUNTS_INCOMPLETE",
            f"stage '{stage_id}' is missing denominator counts: {missing_fields}",
        )


def _validate_denominator_count(
    context: _ValidationContext,
    *,
    stage_id: str,
    field_name: str,
    expected: int | None,
    actual: int,
) -> None:
    """Compare one optional stack denominator count against the report."""

    if expected is None or actual == expected:
        return
    code = _denominator_mismatch_code(field_name)
    context.block(
        code,
        f"report {field_name} does not match stage '{stage_id}' contract",
    )


def _denominator_mismatch_code(field_name: str) -> str:
    """Return stable blocker codes for denominator count mismatches."""

    code_fields = {
        "root_row_count": "ROOT",
        "input_count": "INPUT_COUNT",
        "pass_count": "PASS",
        "fail_count": "FAIL",
        "abstain_count": "ABSTAIN_COUNT",
        "no_score_count": "NO_SCORE_COUNT",
    }
    return f"DENOMINATOR_REPORT_{code_fields[field_name]}_MISMATCH"


def _build_result_manifest(
    context: _ValidationContext,
    *,
    status: PackageValidationStatus,
) -> SidecarPackageManifest:
    """Build the durable passed or blocked package manifest."""

    upstream_artifacts = _package_upstream_artifacts(context)
    validation_reason = (
        "Package validation passed."
        if status == "passed"
        else "; ".join(
            f"{blocker.code}: {blocker.reason}" for blocker in context.blockers
        )
    )
    producer = _package_producer_manifest(context.repo_root)
    manifest_without_fingerprint = SidecarPackageManifest(
        sidecar_package_id=context.request.sidecar_package_id,
        required_sidecar_recipe_ids=context.request.required_sidecar_recipe_ids,
        required_sidecar_state_refs=context.request.required_sidecar_state_refs,
        required_sidecar_frame_refs=context.request.required_sidecar_frame_refs,
        expected_output_schemas=context.request.expected_output_schemas,
        package_validation_status=status,
        required_package_kind=context.request.required_package_kind,
        validation_reason=validation_reason,
        validation_blockers=tuple(blocker.code for blocker in context.blockers),
        validation_evidence_kind=context.request.validation_evidence_kind,
        semantic_validation_required=context.request.semantic_validation_required,
        decision_stack_contract_ref=context.request.decision_stack_contract_ref,
        expected_materialization_modes=context.request.expected_materialization_modes,
        denominator_accounting_report_ref=(
            context.request.denominator_accounting_report_ref
        ),
        denominator_accounting_contract=context.request.denominator_accounting_contract,
        semantic_contract_refs=context.request.semantic_contract_refs,
        upstream_artifacts=upstream_artifacts,
        artifact_fingerprint="pending_package_fingerprint",
        producer=producer,
        producer_git_sha=current_git_sha(repo_root=context.repo_root),
    )
    return manifest_without_fingerprint.model_copy(
        update={
            "artifact_fingerprint": _package_artifact_fingerprint(
                manifest_without_fingerprint,
                producer=producer,
                upstream_artifacts=upstream_artifacts,
            )
        }
    )


def _package_upstream_artifacts(
    context: _ValidationContext,
) -> tuple[UpstreamArtifactRef, ...]:
    """Return package upstream refs for all evidence that authorized the package."""

    refs: list[UpstreamArtifactRef] = []
    for state_manifest in context.state_manifests.values():
        refs.append(
            UpstreamArtifactRef(
                artifact_kind=state_manifest.artifact_kind,
                artifact_id=str(state_manifest.sidecar_state_id),
                artifact_fingerprint=state_manifest.artifact_fingerprint,
            )
        )
    for frame_manifest in context.frame_manifests.values():
        refs.append(
            UpstreamArtifactRef(
                artifact_kind=frame_manifest.artifact_kind,
                artifact_id=frame_manifest.artifact_id,
                artifact_fingerprint=frame_manifest.artifact_fingerprint,
            )
        )
    for split_manifest in context.score_split_manifests.values():
        refs.append(
            UpstreamArtifactRef(
                artifact_kind=split_manifest.artifact_kind,
                artifact_id=split_manifest.artifact_id,
                artifact_fingerprint=split_manifest.artifact_fingerprint,
            )
        )
    loaded_specs = context.loaded_specs
    if loaded_specs is not None:
        for contract_ref in context.request.semantic_contract_refs:
            contract = loaded_specs.semantic_contracts.get(contract_ref)
            if contract is None:
                continue
            refs.append(
                UpstreamArtifactRef(
                    artifact_kind="semantic_contract",
                    artifact_id=contract_ref,
                    artifact_fingerprint=_identified_spec_fingerprint(contract),
                )
            )
        if context.request.decision_stack_contract_ref is not None:
            stack = loaded_specs.decision_stacks.get(
                context.request.decision_stack_contract_ref
            )
            if stack is not None:
                refs.append(
                    UpstreamArtifactRef(
                        artifact_kind="decision_stack",
                        artifact_id=context.request.decision_stack_contract_ref,
                        artifact_fingerprint=_identified_spec_fingerprint(stack),
                    )
                )
    if (
        context.request.denominator_accounting_report_ref is not None
        and context.denominator_report is not None
    ):
        refs.append(
            UpstreamArtifactRef(
                artifact_kind="denominator_report",
                artifact_id=context.request.denominator_accounting_report_ref,
                artifact_fingerprint=_model_fingerprint(context.denominator_report),
            )
        )
    return tuple(refs)


def _identified_spec_fingerprint(spec: IdentifiedSpec) -> str:
    """Return a stable fingerprint for package-authorizing spec evidence."""

    return sha256_hex(
        stable_json_dumps(cast(dict[str, object], spec.normalized_payload()))
    )


def _model_fingerprint(model: BaseModel) -> str:
    """Return a stable fingerprint for package-authorizing model evidence."""

    return sha256_hex(
        stable_json_dumps(
            cast(dict[str, object], model.model_dump(mode="json", exclude_none=True))
        )
    )


def _package_producer_manifest(repo_root: Path) -> ProducerCodeManifest:
    """Return a producer manifest for package validation."""

    from dev.ml_lab.lib.fingerprints import producer_code_fingerprint

    fingerprint = producer_code_fingerprint(
        entrypoint_path=SCRIPTS_ROOT / "validate_sidecar_package.py",
        producer_module_paths=(
            Path(__file__),
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "manifests.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "split_proofs.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "artifacts.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "paths.py",
        ),
        repo_root=repo_root,
    )
    return ProducerCodeManifest(
        entrypoint_path=fingerprint.entrypoint_path,
        resolved_file_paths=fingerprint.resolved_file_paths,
        producer_code_fingerprint=fingerprint.producer_code_fingerprint,
    )


def _package_artifact_fingerprint(
    manifest: SidecarPackageManifest,
    *,
    producer: ProducerCodeManifest,
    upstream_artifacts: tuple[UpstreamArtifactRef, ...],
) -> str:
    """Return the semantic fingerprint for one package validation result."""

    payload = manifest.model_dump(mode="json", exclude={"artifact_fingerprint"})
    return semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=normalize_semantic_payload(payload),
            upstream_artifact_fingerprints={
                f"{ref.artifact_kind}:{ref.artifact_id}": ref.artifact_fingerprint
                for ref in upstream_artifacts
            },
            execution_parameters={
                "package_validation_status": manifest.package_validation_status,
                "validation_evidence_kind": manifest.validation_evidence_kind,
            },
            producer_code_fingerprint=producer.producer_code_fingerprint,
        )
    )


def sidecar_package_manifest_fingerprint(manifest: SidecarPackageManifest) -> str:
    """Return the expected artifact fingerprint for a package manifest."""

    return _package_artifact_fingerprint(
        manifest,
        producer=manifest.producer,
        upstream_artifacts=manifest.upstream_artifacts,
    )


def _producer_entrypoint_path(producer: ProducerCodeManifest) -> str:
    """Return a normalized repo-relative producer entrypoint path."""

    return Path(producer.entrypoint_path).as_posix()


def _read_typed_manifest(
    path: Path,
    expected_type: type[ManifestT],
    *,
    context: _ValidationContext,
    code: str,
    description: str,
) -> ManifestT | None:
    """Read one manifest and turn missing/invalid cases into package blockers."""

    if not path.exists():
        context.block(code, f"{description} manifest is missing at {path}")
        return None
    try:
        manifest = read_manifest(path)
    except (OSError, ValueError) as exc:
        context.block(code, f"{description} manifest failed validation: {exc}")
        return None
    if not isinstance(manifest, expected_type):
        context.block(code, f"{description} manifest has wrong artifact kind")
        return None
    return manifest


def _read_score_split_manifest(
    context: _ValidationContext,
    frame_key: str,
    path: Path,
) -> SplitManifest | None:
    """Read a score split manifest with temporal-specific blocker codes."""

    description = f"score feature frame split manifest for '{frame_key}'"
    if not path.exists():
        context.block(
            "SCORE_FEATURE_FRAME_SPLIT_MANIFEST_MISSING",
            f"{description} manifest is missing at {path}",
        )
        return None
    try:
        manifest = read_manifest(path)
    except (OSError, ValueError) as exc:
        if context.request.validation_evidence_kind == "temporal_holdout":
            _block_temporal_split_manifest_validation_error(
                context,
                frame_key,
                str(exc),
            )
        else:
            context.block(
                "SCORE_FEATURE_FRAME_SPLIT_MANIFEST_MISSING",
                f"{description} manifest failed validation: {exc}",
            )
        return None
    if not isinstance(manifest, SplitManifest):
        context.block(
            "SCORE_FEATURE_FRAME_SPLIT_MANIFEST_MISSING",
            f"{description} manifest has wrong artifact kind",
        )
        return None
    return manifest


def _block_temporal_split_manifest_validation_error(
    context: _ValidationContext,
    frame_key: str,
    message: str,
) -> None:
    """Translate temporal split manifest validation failures into proof codes."""

    lowered = message.lower()
    if "must not load" in lowered and (
        "label" in lowered or "target" in lowered or "research" in lowered
    ):
        code = "TEMPORAL_SPLIT_AUDIT_LOADED_FORBIDDEN_SOURCES"
    elif "must load only raw" in lowered or "must record only raw" in lowered:
        code = "TEMPORAL_SPLIT_AUDIT_LOADED_FORBIDDEN_SOURCES"
    elif "target-free audit" in lowered or "target_free_assignment_audit" in lowered:
        code = "TEMPORAL_SPLIT_AUDIT_MISSING"
    elif "fixed_utc_chronological_cut policy" in lowered:
        code = "TEMPORAL_SPLIT_PROOF_INCOMPLETE"
    elif (
        "timestamp_source" in lowered
        or "raw.pool_metadata.created_time" in lowered
        or "pool_address group_key" in lowered
        or "join_key to match group_key" in lowered
    ):
        code = "TEMPORAL_SPLIT_TIMESTAMP_SOURCE_MISMATCH"
    elif "require temporal_holdout evidence" in lowered:
        code = "TEMPORAL_SPLIT_PROOF_INCOMPLETE"
    elif "chronological_cut" in lowered or "seeded_hash_ratio" in lowered:
        code = "TEMPORAL_SPLIT_SEEDED_PROOF"
    else:
        code = "TEMPORAL_SPLIT_PROOF_INCOMPLETE"
    context.block(
        code,
        f"score split for '{frame_key}' failed temporal proof validation: {message}",
    )


ManifestT = TypeVar("ManifestT", bound=BaseModel)


def _load_json_or_yaml_object(path: Path) -> dict[str, object]:
    """Load one package input object from JSON or YAML."""

    text = path.read_text(encoding="utf-8")
    if path.suffix in {".yaml", ".yml"}:
        payload = yaml.safe_load(text)
    else:
        payload = json.loads(text)
    if not isinstance(payload, dict):
        raise SidecarPackageValidationError(f"{path}: package input must be an object")
    return cast(dict[str, object], payload)


def _resolve_report_path(
    report_ref: str, *, context: _ValidationContext
) -> Path | None:
    """Resolve an absolute or repo-relative denominator report path."""

    path = Path(report_ref)
    if path.is_absolute():
        context.block(
            "DENOMINATOR_REPORT_PATH_NON_DURABLE",
            f"denominator report '{report_ref}' must be repo-relative",
        )
        return None
    if ".." in path.parts:
        context.block(
            "DENOMINATOR_REPORT_PATH_NON_DURABLE",
            f"denominator report '{report_ref}' must not traverse outside the repo",
        )
        return None
    normalized_ref = path.as_posix()
    if not (
        normalized_ref.startswith("dev/ml_lab/reports/")
        or normalized_ref.startswith("dev/ml_lab/artifacts/")
    ):
        context.block(
            "DENOMINATOR_REPORT_PATH_NON_CANONICAL",
            f"denominator report '{report_ref}' must live under dev/ml_lab/reports or dev/ml_lab/artifacts",
        )
        return None
    return context.repo_root / path


def _frame_payload_fingerprint(frame: pd.DataFrame) -> str:
    """Return the sidecar materializer's deterministic frame payload fingerprint."""

    json_records = frame.to_json(orient="records", double_precision=12)
    return hashlib.sha256(json_records.encode("utf-8")).hexdigest()


def _sidecar_frame_ref_key(frame_ref: SidecarFrameRef) -> str:
    """Return the dataset-scoped sidecar-frame identity key."""

    return sidecar_frame_artifact_id(frame_ref.dataset_id, frame_ref.sidecar_frame_id)


def _frame_state_refs(
    manifest: SidecarFrameManifest,
) -> tuple[SidecarStateRef, ...]:
    """Return all state refs declared by a sidecar frame manifest."""

    if manifest.source_sidecar_state_set_ref is not None:
        return manifest.source_sidecar_state_set_ref.state_refs
    return manifest.source_sidecar_state_refs


def _missing_state_ref_lifecycle_fields(state_ref: SidecarStateRef) -> list[str]:
    """Return lifecycle fields missing from a package state reference."""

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


def _corpus_export_set(corpus_ref: SidecarCorpusRef) -> set[str]:
    """Return explicit included exports or the owning export as a set."""

    return set(corpus_ref.included_exports) or {corpus_ref.export_id}


def _claims_temporal_holdout(value: str) -> bool:
    """Return whether a universe ref claims P5 temporal-holdout evidence."""

    return "temporal_holdout" in value.strip().lower()


def _has_upstream_ref(
    refs: tuple[object, ...],
    *,
    artifact_kind: str,
    artifact_id: str,
    artifact_fingerprint: str,
) -> bool:
    """Return whether an upstream ref tuple contains an exact artifact ref."""

    return any(
        getattr(ref, "artifact_kind", None) == artifact_kind
        and getattr(ref, "artifact_id", None) == artifact_id
        and getattr(ref, "artifact_fingerprint", None) == artifact_fingerprint
        for ref in refs
    )


def _duplicate_key_count(frame: pd.DataFrame, join_keys: tuple[str, ...]) -> int:
    """Return duplicate row count for one join-key set."""

    missing_columns = sorted(set(join_keys) - set(frame.columns))
    if missing_columns:
        return 0
    return int(frame.duplicated(list(join_keys), keep=False).sum())


def _join_key_tuples(
    frame: pd.DataFrame,
    join_keys: tuple[str, ...],
) -> set[tuple[object, ...]]:
    """Return join-key tuples for row-set comparisons."""

    missing_columns = sorted(set(join_keys) - set(frame.columns))
    if missing_columns:
        return set()
    return {
        tuple(row[column] for column in join_keys)
        for row in frame.loc[:, list(join_keys)].to_dict(orient="records")
    }


def _split_counts(frame: pd.DataFrame) -> dict[str, int]:
    """Return payload split counts for package proof checks."""

    if "split" not in frame.columns:
        return {"all": int(len(frame))}
    return {
        str(split_name): int(count)
        for split_name, count in frame["split"].value_counts().sort_index().items()
    }


def _duplicates(values: tuple[str, ...]) -> list[str]:
    """Return duplicate strings in stable sorted order."""

    return sorted({value for value in values if values.count(value) > 1})


__all__ = [
    "DenominatorAccountingReport",
    "SidecarPackageBlocker",
    "SidecarPackageValidationError",
    "SidecarPackageValidationRequest",
    "SidecarPackageValidationResult",
    "build_sidecar_package_validation_request",
    "read_sidecar_package_input",
    "sidecar_package_manifest_fingerprint",
    "validate_sidecar_package",
    "validate_sidecar_package_input",
]
