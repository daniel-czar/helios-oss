"""Production sidecar package validation and serving contracts.

This module intentionally mirrors only the production-safe package contract
needed by `decision_funnel_v1`. Runtime code must consume promoted manifests
and must not import ML-lab modules directly.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Protocol, cast

from helios.prediction.funnel.contracts import (
    DecisionFunnelExecutionError,
    FunnelContext,
    SidecarProvenance,
)
from helios.prediction.funnel.manifest import (
    ACTIVE_STATUS,
    DIAGNOSTIC_STATUS,
    DecisionFunnelManifest,
    ModelStageConfig,
    SidecarConfig,
)


SidecarArtifactLoader = Callable[[str, str], object]
SidecarOutputSupplier = Callable[
    [FunnelContext, SidecarConfig, "ServedSidecarPackage"],
    Mapping[str, object],
]

VALID_OUTPUT_KINDS: frozenset[str] = frozenset(
    {"numeric", "binary", "category", "score", "rank", "flag"}
)
OPTIONAL_SIDECAR_FAIL_BEHAVIORS: frozenset[str] = frozenset(
    {"optional_abstain", "diagnostic_only"}
)


class SidecarPackageValidationError(DecisionFunnelExecutionError):
    """Raised when a promoted sidecar package manifest is invalid."""


class SidecarOutputValidationError(DecisionFunnelExecutionError):
    """Raised when served sidecar outputs violate their declared schema."""


class SidecarUnavailableError(DecisionFunnelExecutionError):
    """Raised when a sidecar cannot produce outputs for a pool."""

    def __init__(
        self,
        *,
        sidecar_id: str,
        reason: str,
        failure_code: str,
        message: str,
        durable_terminal: bool = False,
        terminal_reason: str | None = None,
    ) -> None:
        """Create a typed sidecar unavailability error."""

        super().__init__(message)
        self.sidecar_id = sidecar_id
        self.reason = reason
        self.failure_code = failure_code
        self.message = message
        self.durable_terminal = durable_terminal
        self.terminal_reason = terminal_reason


class SidecarStageInputProvider(Protocol):
    """Provider interface consumed by the funnel runner before model stages."""

    def collect_for_stage(
        self,
        context: FunnelContext,
        model_stage: ModelStageConfig,
    ) -> "SidecarStageInputs":
        """Return validated sidecar-augmented inputs for one model stage."""


@dataclass(frozen=True)
class SidecarPackageOutputColumn:
    """One declared output column in a promoted sidecar package."""

    name: str
    kind: str
    nullable: bool = False


@dataclass(frozen=True)
class SidecarPackageStateRef:
    """Compact state reference carried by a promoted sidecar package."""

    state_id: str
    recipe_id: str
    artifact_fingerprint: str
    materialization_mode: str | None = None


@dataclass(frozen=True)
class SidecarPackageFrameRef:
    """Dataset-scoped sidecar frame reference carried by a package."""

    dataset_id: str
    frame_id: str
    artifact_fingerprint: str
    manifest_path: str | None = None

    @property
    def key(self) -> str:
        """Return the dataset-scoped sidecar frame identity."""

        return f"{self.dataset_id}:{self.frame_id}"


@dataclass(frozen=True)
class SidecarStageInputs:
    """Validated sidecar inputs and provenance for one model-stage call."""

    context: FunnelContext
    provenance: tuple[SidecarProvenance, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ServedSidecarPackage:
    """Validated promoted sidecar package ready for production serving."""

    sidecar_id: str
    package_id: str
    package_fingerprint: str
    recipe_ids: tuple[str, ...]
    state_refs: tuple[SidecarPackageStateRef, ...]
    frame_refs: tuple[SidecarPackageFrameRef, ...]
    output_schemas: Mapping[str, tuple[SidecarPackageOutputColumn, ...]]
    materialization_modes: Mapping[str, str]
    semantic_contract_refs: tuple[str, ...]
    decision_stack_contract_ref: str | None
    denominator_accounting_report_ref: str | None
    raw_manifest: Mapping[str, object]

    @property
    def output_column_names(self) -> frozenset[str]:
        """Return all package-declared output names."""

        names: set[str] = set()
        for columns in self.output_schemas.values():
            names.update(column.name for column in columns)
        return frozenset(names)

    def validate_output_values(
        self,
        sidecar: SidecarConfig,
        values: Mapping[str, object],
    ) -> Mapping[str, object]:
        """Validate one served sidecar payload before model preprocessing."""

        expected_names = tuple(sidecar.output_columns)
        if not expected_names:
            raise SidecarOutputValidationError(
                f"Sidecar {sidecar.sidecar_id!r} does not declare output_columns."
            )
        package_columns = self._columns_by_name()
        unexpected_names = sorted(set(values) - set(package_columns))
        if unexpected_names:
            raise SidecarOutputValidationError(
                f"Sidecar {sidecar.sidecar_id!r} emitted undeclared outputs: "
                f"{unexpected_names}."
            )
        missing_names = sorted(set(expected_names) - set(values))
        if missing_names:
            raise SidecarOutputValidationError(
                f"Sidecar {sidecar.sidecar_id!r} missing required outputs: "
                f"{missing_names}."
            )
        validated: dict[str, object] = {}
        for name in expected_names:
            column = package_columns.get(name)
            if column is None:
                raise SidecarOutputValidationError(
                    f"Sidecar {sidecar.sidecar_id!r} output {name!r} is not present "
                    "in the package output schema."
                )
            value = values[name]
            if value is None and not column.nullable:
                raise SidecarOutputValidationError(
                    f"Sidecar {sidecar.sidecar_id!r} output {name!r} is non-nullable."
                )
            _validate_compact_scalar(value, sidecar_id=sidecar.sidecar_id, column=name)
            validated[name] = value
        return validated

    def provenance_for(
        self,
        sidecar: SidecarConfig,
        values: Mapping[str, object],
    ) -> SidecarProvenance:
        """Build compact provenance without embedding raw sidecar payloads."""

        state_ref = self.state_refs[0] if self.state_refs else None
        frame_ref = self.frame_refs[0] if self.frame_refs else None
        materialization_mode = _first_materialization_mode(self, sidecar)
        payload_fingerprint = _fingerprint_output_values(values)
        return SidecarProvenance(
            sidecar_id=sidecar.sidecar_id,
            package_id=self.package_id,
            recipe_id=self.recipe_ids[0],
            state_id=None if state_ref is None else state_ref.state_id,
            frame_id=None if frame_ref is None else frame_ref.key,
            payload_fingerprint=payload_fingerprint,
            materialization_mode=materialization_mode,
            package_fingerprint=self.package_fingerprint,
            state_fingerprint=(
                None if state_ref is None else state_ref.artifact_fingerprint
            ),
            frame_fingerprint=(
                None if frame_ref is None else frame_ref.artifact_fingerprint
            ),
        )

    def _columns_by_name(self) -> dict[str, SidecarPackageOutputColumn]:
        """Return package output schema keyed by output column name."""

        columns: dict[str, SidecarPackageOutputColumn] = {}
        for schema_columns in self.output_schemas.values():
            for column in schema_columns:
                columns[column.name] = column
        return columns


@dataclass(frozen=True)
class ServedSidecarProvider:
    """Production-side provider shell for promoted sidecar packages."""

    manifest: DecisionFunnelManifest
    packages_by_sidecar_id: Mapping[str, ServedSidecarPackage]
    output_supplier: SidecarOutputSupplier | None = None

    @classmethod
    def from_manifest(
        cls,
        manifest: DecisionFunnelManifest,
        *,
        package_loader: SidecarArtifactLoader,
        output_supplier: SidecarOutputSupplier | None = None,
    ) -> "ServedSidecarProvider":
        """Load and validate every package required by active sidecar topology."""

        _validate_manifest_sidecar_contracts(manifest)
        packages: dict[str, ServedSidecarPackage] = {}
        for sidecar in manifest.sidecars:
            if sidecar.status not in {ACTIVE_STATUS, DIAGNOSTIC_STATUS}:
                continue
            if (
                not sidecar.package_artifact_name
                or not sidecar.package_artifact_version
            ):
                if _is_diagnostic_optional(sidecar):
                    continue
                raise SidecarPackageValidationError(
                    f"Sidecar {sidecar.sidecar_id!r} requires package artifact refs."
                )
            try:
                payload = package_loader(
                    sidecar.package_artifact_name,
                    sidecar.package_artifact_version,
                )
            except Exception as exc:
                if _is_diagnostic_optional(sidecar):
                    continue
                raise SidecarPackageValidationError(
                    "Failed to load sidecar package artifact "
                    f"{sidecar.package_artifact_name!r} "
                    f"v{sidecar.package_artifact_version!r} for "
                    f"{sidecar.sidecar_id!r}."
                ) from exc
            packages[sidecar.sidecar_id] = validate_sidecar_package_manifest(
                sidecar,
                payload,
            )
        return cls(
            manifest=manifest,
            packages_by_sidecar_id=packages,
            output_supplier=output_supplier,
        )

    def collect_for_stage(
        self,
        context: FunnelContext,
        model_stage: ModelStageConfig,
    ) -> SidecarStageInputs:
        """Collect validated sidecar outputs before model-stage evaluation."""

        consumed_sidecar_ids = _consumed_sidecar_ids(model_stage.consumes)
        if not consumed_sidecar_ids:
            return SidecarStageInputs(context=context)
        merged_features: dict[str, object] = dict(context.base_features)
        provenance: list[SidecarProvenance] = []
        sidecars_by_id = {
            sidecar.sidecar_id: sidecar for sidecar in self.manifest.sidecars
        }
        for sidecar_id in consumed_sidecar_ids:
            sidecar = sidecars_by_id.get(sidecar_id)
            if sidecar is None:
                raise SidecarUnavailableError(
                    sidecar_id=sidecar_id,
                    reason="sidecar_not_declared",
                    failure_code="SidecarNotDeclared",
                    message=(
                        f"Model stage {model_stage.model_id!r} consumes unknown "
                        f"sidecar {sidecar_id!r}."
                    ),
                )
            package = self.packages_by_sidecar_id.get(sidecar_id)
            if package is None:
                if _is_optional_sidecar(sidecar):
                    continue
                raise SidecarUnavailableError(
                    sidecar_id=sidecar_id,
                    reason="sidecar_package_unavailable",
                    failure_code="SidecarPackageUnavailable",
                    message=f"Sidecar package for {sidecar_id!r} is unavailable.",
                )
            if self.output_supplier is None:
                if _is_optional_sidecar(sidecar):
                    continue
                raise SidecarUnavailableError(
                    sidecar_id=sidecar_id,
                    reason="sidecar_scoring_not_implemented",
                    failure_code="SidecarScoringNotImplemented",
                    message=(
                        "No production scorer is registered for sidecar "
                        f"{sidecar_id!r}."
                    ),
                )
            raw_values = self.output_supplier(context, sidecar, package)
            values = package.validate_output_values(sidecar, raw_values)
            merged_features.update(values)
            provenance.append(package.provenance_for(sidecar, values))
        return SidecarStageInputs(
            context=replace(context, base_features=merged_features),
            provenance=tuple(provenance),
        )


def validate_sidecar_package_manifest(
    sidecar: SidecarConfig,
    payload: object,
) -> ServedSidecarPackage:
    """Validate a promoted sidecar package manifest for production use."""

    raw = _require_mapping(payload, field_name="sidecar_package")
    artifact_kind = raw.get("artifact_kind")
    if artifact_kind != "sidecar_package":
        raise SidecarPackageValidationError(
            f"Sidecar package for {sidecar.sidecar_id!r} must declare "
            "artifact_kind='sidecar_package'."
        )
    package_id = _required_str(raw, "sidecar_package_id", "sidecar_package")
    package_fingerprint = _required_str(raw, "artifact_fingerprint", "sidecar_package")
    validation_status = _required_str(
        raw,
        "package_validation_status",
        "sidecar_package",
    )
    if validation_status != "passed":
        raise SidecarPackageValidationError(
            f"Sidecar package {package_id!r} has validation status "
            f"{validation_status!r}; production-active sidecars require 'passed'."
        )
    required_package_kind = _required_str(
        raw,
        "required_package_kind",
        "sidecar_package",
    )
    if required_package_kind == "none":
        raise SidecarPackageValidationError(
            f"Sidecar package {package_id!r} must declare a production package kind."
        )

    recipe_ids = _required_string_tuple(
        raw.get("required_sidecar_recipe_ids"),
        "required_sidecar_recipe_ids",
    )
    _reject_duplicates(recipe_ids, field_name="required_sidecar_recipe_ids")
    state_refs = _parse_state_refs(raw.get("required_sidecar_state_refs"), recipe_ids)
    frame_refs = _parse_frame_refs(raw.get("required_sidecar_frame_refs"))
    output_schemas = _parse_output_schemas(raw.get("expected_output_schemas"))
    materialization_modes = _parse_materialization_modes(
        raw.get("expected_materialization_modes")
    )
    _validate_frame_schema_alignment(
        frame_refs=frame_refs,
        output_schemas=output_schemas,
        materialization_modes=materialization_modes,
    )
    _validate_manifest_output_columns(
        sidecar=sidecar,
        output_schemas=output_schemas,
    )
    _validate_expected_materialization_mode(
        sidecar=sidecar,
        materialization_modes=materialization_modes,
    )

    semantic_contract_refs = _optional_string_tuple(
        raw.get("semantic_contract_refs"),
        "semantic_contract_refs",
    )
    semantic_validation_required = _optional_bool(
        raw.get("semantic_validation_required"),
        default=True,
        field_name="semantic_validation_required",
    )
    if not semantic_validation_required:
        raise SidecarPackageValidationError(
            f"Passed sidecar package {package_id!r} must declare semantic validation."
        )
    if not semantic_contract_refs:
        raise SidecarPackageValidationError(
            f"Passed sidecar package {package_id!r} must declare semantic_contract_refs."
        )
    decision_stack_contract_ref = _optional_str(raw.get("decision_stack_contract_ref"))
    denominator_accounting_report_ref = _optional_str(
        raw.get("denominator_accounting_report_ref")
    )
    upstream_artifacts = _parse_upstream_artifacts(raw.get("upstream_artifacts"))
    _validate_upstream_coverage(
        state_refs=state_refs,
        frame_refs=frame_refs,
        semantic_contract_refs=semantic_contract_refs,
        decision_stack_contract_ref=decision_stack_contract_ref,
        denominator_accounting_report_ref=denominator_accounting_report_ref,
        upstream_artifacts=upstream_artifacts,
    )
    _validate_denominator_evidence(
        raw,
        package_id=package_id,
        denominator_accounting_report_ref=denominator_accounting_report_ref,
    )
    _validate_row_set_evidence(raw, package_id=package_id)
    _validate_target_access_audits(raw, package_id=package_id)

    return ServedSidecarPackage(
        sidecar_id=sidecar.sidecar_id,
        package_id=package_id,
        package_fingerprint=package_fingerprint,
        recipe_ids=recipe_ids,
        state_refs=state_refs,
        frame_refs=frame_refs,
        output_schemas=output_schemas,
        materialization_modes=materialization_modes,
        semantic_contract_refs=semantic_contract_refs,
        decision_stack_contract_ref=decision_stack_contract_ref,
        denominator_accounting_report_ref=denominator_accounting_report_ref,
        raw_manifest=raw,
    )


def _validate_manifest_sidecar_contracts(manifest: DecisionFunnelManifest) -> None:
    """Validate sidecar declarations against active model consumers."""

    sidecars_by_id = {sidecar.sidecar_id: sidecar for sidecar in manifest.sidecars}
    for model_stage in manifest.models:
        if model_stage.status != ACTIVE_STATUS:
            continue
        for sidecar_id in _consumed_sidecar_ids(model_stage.consumes):
            sidecar = sidecars_by_id[sidecar_id]
            if sidecar.status != ACTIVE_STATUS:
                raise SidecarPackageValidationError(
                    f"Active model {model_stage.model_id!r} consumes sidecar "
                    f"{sidecar_id!r} with status {sidecar.status!r}."
                )
            if not sidecar.output_columns:
                raise SidecarPackageValidationError(
                    f"Active consumed sidecar {sidecar_id!r} must declare "
                    "output_columns."
                )


def _parse_state_refs(
    payload: object,
    recipe_ids: tuple[str, ...],
) -> tuple[SidecarPackageStateRef, ...]:
    """Parse and validate package state references."""

    state_refs: list[SidecarPackageStateRef] = []
    for index, raw_ref in enumerate(
        _required_mapping_sequence(payload, "required_sidecar_state_refs")
    ):
        field_name = f"required_sidecar_state_refs[{index}]"
        state_ref = SidecarPackageStateRef(
            state_id=_required_str(raw_ref, "sidecar_state_id", field_name),
            recipe_id=_required_str(raw_ref, "sidecar_recipe_id", field_name),
            artifact_fingerprint=_required_str(
                raw_ref, "artifact_fingerprint", field_name
            ),
            materialization_mode=_optional_str(raw_ref.get("materialization_mode")),
        )
        if state_ref.recipe_id not in recipe_ids:
            raise SidecarPackageValidationError(
                f"{field_name}.sidecar_recipe_id {state_ref.recipe_id!r} is not "
                "declared in required_sidecar_recipe_ids."
            )
        state_refs.append(state_ref)
    _reject_duplicates(
        tuple(state_ref.state_id for state_ref in state_refs),
        field_name="required_sidecar_state_refs.sidecar_state_id",
    )
    return tuple(state_refs)


def _parse_frame_refs(payload: object) -> tuple[SidecarPackageFrameRef, ...]:
    """Parse and validate package frame references."""

    frame_refs: list[SidecarPackageFrameRef] = []
    for index, raw_ref in enumerate(
        _required_mapping_sequence(payload, "required_sidecar_frame_refs")
    ):
        field_name = f"required_sidecar_frame_refs[{index}]"
        frame_ref = SidecarPackageFrameRef(
            dataset_id=_required_str(raw_ref, "dataset_id", field_name),
            frame_id=_required_str(raw_ref, "sidecar_frame_id", field_name),
            artifact_fingerprint=_required_str(
                raw_ref, "artifact_fingerprint", field_name
            ),
            manifest_path=_optional_str(raw_ref.get("manifest_path")),
        )
        if frame_ref.manifest_path is not None:
            expected_path = (
                f"dev/ml_lab/datasets/{frame_ref.dataset_id}/sidecars/"
                f"{frame_ref.frame_id}/manifest.json"
            )
            if frame_ref.manifest_path != expected_path:
                raise SidecarPackageValidationError(
                    f"{field_name}.manifest_path must match canonical "
                    f"dataset-scoped path {expected_path!r}."
                )
        frame_refs.append(frame_ref)
    _reject_duplicates(
        tuple(frame_ref.key for frame_ref in frame_refs),
        field_name="required_sidecar_frame_refs",
    )
    return tuple(frame_refs)


def _parse_output_schemas(
    payload: object,
) -> dict[str, tuple[SidecarPackageOutputColumn, ...]]:
    """Parse package output schemas."""

    raw_schemas = _require_mapping(payload, field_name="expected_output_schemas")
    parsed: dict[str, tuple[SidecarPackageOutputColumn, ...]] = {}
    for frame_key, raw_columns in raw_schemas.items():
        if not isinstance(frame_key, str) or not frame_key:
            raise SidecarPackageValidationError(
                "expected_output_schemas keys must be non-empty strings."
            )
        columns: list[SidecarPackageOutputColumn] = []
        for index, raw_column in enumerate(
            _required_mapping_sequence(
                raw_columns,
                f"expected_output_schemas[{frame_key}]",
            )
        ):
            field_name = f"expected_output_schemas[{frame_key}][{index}]"
            kind = _required_str(raw_column, "kind", field_name)
            if kind not in VALID_OUTPUT_KINDS:
                raise SidecarPackageValidationError(
                    f"{field_name}.kind has invalid output kind {kind!r}."
                )
            columns.append(
                SidecarPackageOutputColumn(
                    name=_required_str(raw_column, "name", field_name),
                    kind=kind,
                    nullable=_optional_bool(
                        raw_column.get("nullable"),
                        default=False,
                        field_name=f"{field_name}.nullable",
                    ),
                )
            )
        if not columns:
            raise SidecarPackageValidationError(
                f"expected_output_schemas[{frame_key!r}] must be non-empty."
            )
        _reject_duplicates(
            tuple(column.name for column in columns),
            field_name=f"expected_output_schemas[{frame_key!r}]",
        )
        parsed[frame_key] = tuple(columns)
    return parsed


def _parse_materialization_modes(payload: object) -> dict[str, str]:
    """Parse expected materialization modes keyed by frame id."""

    raw_modes = _require_mapping(payload, field_name="expected_materialization_modes")
    parsed: dict[str, str] = {}
    for frame_key, raw_mode in raw_modes.items():
        if not isinstance(frame_key, str) or not frame_key:
            raise SidecarPackageValidationError(
                "expected_materialization_modes keys must be non-empty strings."
            )
        if not isinstance(raw_mode, str) or not raw_mode:
            raise SidecarPackageValidationError(
                f"expected_materialization_modes[{frame_key!r}] must be a "
                "non-empty string."
            )
        parsed[frame_key] = raw_mode
    return parsed


def _validate_frame_schema_alignment(
    *,
    frame_refs: tuple[SidecarPackageFrameRef, ...],
    output_schemas: Mapping[str, object],
    materialization_modes: Mapping[str, object],
) -> None:
    """Require schemas and materialization modes to cover exactly the frames."""

    frame_keys = {frame_ref.key for frame_ref in frame_refs}
    schema_keys = set(output_schemas)
    mode_keys = set(materialization_modes)
    if schema_keys != frame_keys:
        raise SidecarPackageValidationError(
            "expected_output_schemas must exactly cover required_sidecar_frame_refs: "
            f"frames={sorted(frame_keys)}, schemas={sorted(schema_keys)}."
        )
    if mode_keys != frame_keys:
        raise SidecarPackageValidationError(
            "expected_materialization_modes must exactly cover "
            f"required_sidecar_frame_refs: frames={sorted(frame_keys)}, "
            f"modes={sorted(mode_keys)}."
        )


def _validate_manifest_output_columns(
    *,
    sidecar: SidecarConfig,
    output_schemas: Mapping[str, tuple[SidecarPackageOutputColumn, ...]],
) -> None:
    """Require manifest-declared outputs to exist in the package schema."""

    package_columns: set[str] = set()
    for columns in output_schemas.values():
        package_columns.update(column.name for column in columns)
    missing = sorted(set(sidecar.output_columns) - package_columns)
    if missing:
        raise SidecarPackageValidationError(
            f"Sidecar {sidecar.sidecar_id!r} output_columns are missing from "
            f"package schema: {missing}."
        )


def _validate_expected_materialization_mode(
    *,
    sidecar: SidecarConfig,
    materialization_modes: Mapping[str, str],
) -> None:
    """Validate manifest-declared serving mode against package modes."""

    if sidecar.mode is None:
        return
    mismatches = {
        frame_key: mode
        for frame_key, mode in materialization_modes.items()
        if mode != sidecar.mode
    }
    if mismatches:
        raise SidecarPackageValidationError(
            f"Sidecar {sidecar.sidecar_id!r} expected materialization mode "
            f"{sidecar.mode!r}, got {mismatches}."
        )


def _parse_upstream_artifacts(
    payload: object,
) -> tuple[tuple[str, str, str | None], ...]:
    """Parse compact upstream artifact refs."""

    upstream: list[tuple[str, str, str | None]] = []
    for index, raw_ref in enumerate(
        _required_mapping_sequence(payload, "upstream_artifacts")
    ):
        field_name = f"upstream_artifacts[{index}]"
        upstream.append(
            (
                _required_str(raw_ref, "artifact_kind", field_name),
                _required_str(raw_ref, "artifact_id", field_name),
                _optional_str(raw_ref.get("artifact_fingerprint")),
            )
        )
    return tuple(upstream)


def _validate_upstream_coverage(
    *,
    state_refs: tuple[SidecarPackageStateRef, ...],
    frame_refs: tuple[SidecarPackageFrameRef, ...],
    semantic_contract_refs: tuple[str, ...],
    decision_stack_contract_ref: str | None,
    denominator_accounting_report_ref: str | None,
    upstream_artifacts: tuple[tuple[str, str, str | None], ...],
) -> None:
    """Validate package lineage covers package members and semantic refs."""

    for state_ref in state_refs:
        _require_upstream_ref(
            upstream_artifacts,
            artifact_kind="sidecar_state",
            artifact_id=state_ref.state_id,
            artifact_fingerprint=state_ref.artifact_fingerprint,
        )
    for frame_ref in frame_refs:
        _require_upstream_ref(
            upstream_artifacts,
            artifact_kind="sidecar_frame",
            artifact_id=frame_ref.key,
            artifact_fingerprint=frame_ref.artifact_fingerprint,
        )
    for semantic_ref in semantic_contract_refs:
        _require_upstream_ref(
            upstream_artifacts,
            artifact_kind="semantic_contract",
            artifact_id=semantic_ref,
            artifact_fingerprint=None,
        )
    if decision_stack_contract_ref is not None:
        _require_upstream_ref(
            upstream_artifacts,
            artifact_kind="decision_stack",
            artifact_id=decision_stack_contract_ref,
            artifact_fingerprint=None,
        )
    if denominator_accounting_report_ref is not None:
        _require_upstream_ref(
            upstream_artifacts,
            artifact_kind="denominator_report",
            artifact_id=denominator_accounting_report_ref,
            artifact_fingerprint=None,
        )


def _require_upstream_ref(
    upstream_artifacts: tuple[tuple[str, str, str | None], ...],
    *,
    artifact_kind: str,
    artifact_id: str,
    artifact_fingerprint: str | None,
) -> None:
    """Require an upstream artifact ref by kind, id, and optional fingerprint."""

    matches = tuple(
        ref
        for ref in upstream_artifacts
        if ref[0] == artifact_kind and ref[1] == artifact_id
    )
    if not matches:
        raise SidecarPackageValidationError(
            f"upstream_artifacts must cover {artifact_kind} {artifact_id!r}."
        )
    if artifact_fingerprint is None:
        return
    if not any(ref[2] == artifact_fingerprint for ref in matches):
        raise SidecarPackageValidationError(
            f"upstream_artifacts fingerprint mismatch for {artifact_kind} "
            f"{artifact_id!r}."
        )


def _validate_denominator_evidence(
    raw: Mapping[str, object],
    *,
    package_id: str,
    denominator_accounting_report_ref: str | None,
) -> None:
    """Validate denominator contract fields when a package declares them."""

    raw_contract = raw.get("denominator_accounting_contract")
    requires_denominator = _optional_bool(
        raw.get("requires_denominator_evidence"),
        default=False,
        field_name="requires_denominator_evidence",
    )
    if raw_contract is None and not requires_denominator:
        return
    if denominator_accounting_report_ref is None and requires_denominator:
        raise SidecarPackageValidationError(
            f"Sidecar package {package_id!r} requires denominator evidence but "
            "does not declare denominator_accounting_report_ref."
        )
    if raw_contract is None:
        return
    contract = _require_mapping(
        raw_contract,
        field_name="denominator_accounting_contract",
    )
    mode = _optional_str(contract.get("mode")) or "preserve_full_denominator"
    no_silent_drops = _optional_bool(
        contract.get("no_silent_drops"),
        default=True,
        field_name="denominator_accounting_contract.no_silent_drops",
    )
    if mode == "preserve_full_denominator" and not no_silent_drops:
        raise SidecarPackageValidationError(
            "preserve_full_denominator requires no_silent_drops=true."
        )
    count_names = (
        "root_row_count",
        "input_count",
        "pass_count",
        "fail_count",
        "abstain_count",
        "no_score_count",
    )
    counts = {
        name: _optional_non_negative_int(
            contract.get(name),
            field_name=f"denominator_accounting_contract.{name}",
        )
        for name in count_names
    }
    if any(value is None for value in counts.values()):
        return
    root_count = cast(int, counts["root_row_count"])
    if counts["input_count"] != root_count:
        raise SidecarPackageValidationError(
            "denominator input_count must equal root_row_count."
        )
    accounted_count = (
        cast(int, counts["pass_count"])
        + cast(int, counts["fail_count"])
        + cast(int, counts["abstain_count"])
        + cast(int, counts["no_score_count"])
    )
    if accounted_count != root_count:
        raise SidecarPackageValidationError(
            "denominator pass/fail/abstain/no-score counts must reconcile."
        )


def _validate_row_set_evidence(
    raw: Mapping[str, object],
    *,
    package_id: str,
) -> None:
    """Validate row-set evidence when a package declares it is required."""

    requires_row_set = _optional_bool(
        raw.get("requires_row_set_evidence"),
        default=False,
        field_name="requires_row_set_evidence",
    )
    raw_evidence = raw.get("row_set_evidence") or raw.get("row_set_proof")
    if raw_evidence is None:
        if requires_row_set:
            raise SidecarPackageValidationError(
                f"Sidecar package {package_id!r} requires row-set evidence."
            )
        return
    evidence = _require_mapping(raw_evidence, field_name="row_set_evidence")
    _required_str(evidence, "row_grain", "row_set_evidence")
    _required_string_tuple(evidence.get("join_keys"), "row_set_evidence.join_keys")
    _required_non_negative_int(evidence.get("row_count"), "row_set_evidence.row_count")
    duplicate_key_count = _required_non_negative_int(
        evidence.get("duplicate_key_count"),
        "row_set_evidence.duplicate_key_count",
    )
    if duplicate_key_count != 0:
        raise SidecarPackageValidationError(
            f"Sidecar package {package_id!r} row-set evidence has duplicate keys."
        )


def _validate_target_access_audits(
    raw: Mapping[str, object],
    *,
    package_id: str,
) -> None:
    """Validate target-access audits embedded in the production package manifest."""

    audits = _extract_target_access_audits(raw)
    if not audits:
        raise SidecarPackageValidationError(
            f"Sidecar package {package_id!r} must declare target_access_audit "
            "evidence."
        )
    for index, audit in enumerate(audits):
        field_name = f"target_access_audit[{index}]"
        passed = _optional_bool(
            audit.get("passed"),
            default=False,
            field_name=f"{field_name}.passed",
        )
        if not passed:
            raise SidecarPackageValidationError(
                f"Sidecar package {package_id!r} target-access audit did not pass."
            )
        if _optional_string_tuple(
            audit.get("loaded_label_sources"),
            f"{field_name}.loaded_label_sources",
        ):
            raise SidecarPackageValidationError(
                f"Sidecar package {package_id!r} target-access audit loaded labels."
            )
        if _optional_string_tuple(
            audit.get("loaded_target_sources"),
            f"{field_name}.loaded_target_sources",
        ):
            raise SidecarPackageValidationError(
                f"Sidecar package {package_id!r} target-access audit loaded targets."
            )
        evaluation_deferred = _optional_bool(
            audit.get("evaluation_deferred_until_after_freeze"),
            default=True,
            field_name=f"{field_name}.evaluation_deferred_until_after_freeze",
        )
        if not evaluation_deferred:
            raise SidecarPackageValidationError(
                f"Sidecar package {package_id!r} target-access audit did not defer "
                "evaluation."
            )


def _extract_target_access_audits(
    raw: Mapping[str, object],
) -> tuple[Mapping[str, object], ...]:
    """Return normalized target-access audit payloads."""

    audit = raw.get("target_access_audit")
    if audit is not None:
        return (_require_mapping(audit, field_name="target_access_audit"),)
    audits = raw.get("target_access_audits")
    if audits is None:
        return ()
    if isinstance(audits, Mapping):
        normalized: list[Mapping[str, object]] = []
        for key, raw_audit in audits.items():
            normalized.append(
                _require_mapping(raw_audit, field_name=f"target_access_audits[{key!r}]")
            )
        return tuple(normalized)
    return tuple(_required_mapping_sequence(audits, "target_access_audits"))


def _consumed_sidecar_ids(consumes: Sequence[str]) -> tuple[str, ...]:
    """Extract sidecar ids from model consumes entries."""

    return tuple(
        item.removeprefix("sidecar.")
        for item in consumes
        if item.startswith("sidecar.")
    )


def _is_optional_sidecar(sidecar: SidecarConfig) -> bool:
    """Return whether manifest policy allows sidecar unavailability to degrade."""

    return sidecar.fail_behavior in OPTIONAL_SIDECAR_FAIL_BEHAVIORS


def _is_diagnostic_optional(sidecar: SidecarConfig) -> bool:
    """Return whether a diagnostic sidecar can be missing at startup."""

    return sidecar.status == DIAGNOSTIC_STATUS and _is_optional_sidecar(sidecar)


def _first_materialization_mode(
    package: ServedSidecarPackage,
    sidecar: SidecarConfig,
) -> str:
    """Return the compact materialization mode for provenance."""

    if sidecar.mode is not None:
        return sidecar.mode
    for mode in package.materialization_modes.values():
        return mode
    return "unknown"


def _fingerprint_output_values(values: Mapping[str, object]) -> str:
    """Return a stable fingerprint for compact output provenance."""

    payload = {
        key: _json_scalar(value)
        for key, value in sorted(values.items(), key=lambda item: item[0])
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _json_scalar(value: object) -> object:
    """Return a JSON-stable scalar representation for sidecar outputs."""

    value_type = type(value)
    if value is None or value_type in (str, bool, int):
        return value
    if value_type is float:
        float_value = cast(float, value)
        if not math.isfinite(float_value):
            raise SidecarOutputValidationError(
                "Sidecar output float values must be finite."
            )
        return float_value
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise SidecarOutputValidationError(
                "Sidecar output Decimal values must be finite."
            )
        return str(value)
    raise SidecarOutputValidationError(
        f"Sidecar output values must be compact scalars, got {value_type.__name__}."
    )


def _validate_compact_scalar(
    value: object,
    *,
    sidecar_id: str,
    column: str,
) -> None:
    """Reject raw payloads that are too rich for model-side scalar inputs."""

    value_type = type(value)
    if value is None or value_type in (str, bool, int):
        return
    if value_type is float:
        float_value = cast(float, value)
        if not math.isfinite(float_value):
            raise SidecarOutputValidationError(
                f"Sidecar {sidecar_id!r} output {column!r} must be finite, "
                f"got {float_value!r}."
            )
        return
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise SidecarOutputValidationError(
                f"Sidecar {sidecar_id!r} output {column!r} must be finite, "
                f"got {value!r}."
            )
        return
    if isinstance(value, (Mapping, Sequence)) and not isinstance(value, (str, bytes)):
        raise SidecarOutputValidationError(
            f"Sidecar {sidecar_id!r} output {column!r} must be a compact scalar, "
            f"got {type(value).__name__}."
        )
    raise SidecarOutputValidationError(
        f"Sidecar {sidecar_id!r} output {column!r} must be a compact scalar, "
        f"got {value_type.__name__}."
    )


def _require_mapping(payload: object, *, field_name: str) -> Mapping[str, object]:
    """Return a typed mapping payload or raise a sidecar validation error."""

    if not isinstance(payload, Mapping):
        raise SidecarPackageValidationError(
            f"Expected object for {field_name}, got {type(payload).__name__}."
        )
    return cast(Mapping[str, object], payload)


def _required_mapping_sequence(
    payload: object,
    field_name: str,
) -> tuple[Mapping[str, object], ...]:
    """Return a required sequence of object payloads."""

    if not isinstance(payload, Sequence) or isinstance(payload, (str, bytes)):
        raise SidecarPackageValidationError(
            f"{field_name} must be a non-empty list of objects."
        )
    if not payload:
        raise SidecarPackageValidationError(f"{field_name} must be non-empty.")
    return tuple(
        _require_mapping(item, field_name=f"{field_name}[{index}]")
        for index, item in enumerate(payload)
    )


def _required_str(
    payload: Mapping[str, object],
    key: str,
    field_name: str,
) -> str:
    """Return a required non-empty string from a mapping."""

    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise SidecarPackageValidationError(f"{field_name}.{key} must be a string.")
    return value


def _optional_str(value: object) -> str | None:
    """Return an optional non-empty string."""

    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise SidecarPackageValidationError("Optional string value must be non-empty.")
    return value


def _required_string_tuple(payload: object, field_name: str) -> tuple[str, ...]:
    """Return a required non-empty tuple of strings."""

    values = _optional_string_tuple(payload, field_name)
    if not values:
        raise SidecarPackageValidationError(f"{field_name} must be non-empty.")
    return values


def _optional_string_tuple(payload: object, field_name: str) -> tuple[str, ...]:
    """Return an optional tuple of strings."""

    if payload is None:
        return ()
    if not isinstance(payload, Sequence) or isinstance(payload, (str, bytes)):
        raise SidecarPackageValidationError(f"{field_name} must be a list of strings.")
    parsed: list[str] = []
    for index, item in enumerate(payload):
        if not isinstance(item, str) or not item:
            raise SidecarPackageValidationError(
                f"{field_name}[{index}] must be a non-empty string."
            )
        parsed.append(item)
    return tuple(parsed)


def _optional_bool(
    value: object,
    *,
    default: bool,
    field_name: str,
) -> bool:
    """Return an optional bool, rejecting stringly values."""

    if value is None:
        return default
    if not isinstance(value, bool):
        raise SidecarPackageValidationError(f"{field_name} must be a boolean.")
    return value


def _required_non_negative_int(value: object, field_name: str) -> int:
    """Return a required non-negative integer."""

    parsed = _optional_non_negative_int(value, field_name=field_name)
    if parsed is None:
        raise SidecarPackageValidationError(f"{field_name} must be an integer.")
    return parsed


def _optional_non_negative_int(value: object, *, field_name: str) -> int | None:
    """Return an optional non-negative integer."""

    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise SidecarPackageValidationError(
            f"{field_name} must be a non-negative integer."
        )
    return value


def _reject_duplicates(values: tuple[str, ...], *, field_name: str) -> None:
    """Reject duplicate string values with deterministic diagnostics."""

    duplicates = sorted({value for value in values if values.count(value) > 1})
    if duplicates:
        raise SidecarPackageValidationError(
            f"{field_name} must be unique: {duplicates}."
        )
