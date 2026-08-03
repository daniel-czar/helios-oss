"""Shared reusable spec models for the ML lab workspace."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import Field, StrictStr, model_validator

from dev.ml_lab.lib.specs.base import SpecBaseModel
from dev.ml_lab.lib.types import (
    ArtifactKind,
    DenominatorAccountingMode,
    LabelAvailabilityPolicy,
    PackageValidationStatus,
    RequiredPackageKind,
    RouteConditionOperator,
    SemanticPackageability,
    SidecarCorpusId,
    SidecarMaterializationMode,
    SidecarRecipeId,
    SidecarStateId,
    SidecarStateRole,
    StackRouteOutcome,
    TerminalRoute,
    TrainEligibilityStatus,
)

_ROUTE_CONDITION_PATTERN = re.compile(
    r"^\s*[A-Za-z_][A-Za-z0-9_]*\s*(==|!=|>=|<=|>|<|=)\s*"
    r"(true|false|-?\d+(?:\.\d+)?|[A-Za-z_][A-Za-z0-9_-]*)\s*$",
    re.IGNORECASE,
)
_UNSAFE_ROUTE_CONDITION_TOKENS = (
    "(",
    ")",
    "[",
    "]",
    "{",
    "}",
    ";",
    "&&",
    "||",
    "__",
)


class HeadRef(SpecBaseModel):
    """Reference a specific prediction head from a specific stage."""

    stage_id: str
    head_id: str


class PredictionHeadSpec(SpecBaseModel):
    """Describe a stage output head."""

    head_id: str
    task_id: str
    output_kind: Literal[
        "binary_score",
        "multiclass_distribution",
        "regression_value",
        "rank_score",
        "anomaly_score",
        "prediction_set",
    ]
    primary_field: str = "primary_value"


class ColumnValueSampleWeightSpec(SpecBaseModel):
    """Describe row weights derived from one stage-frame column."""

    column: str
    weights: dict[str, float] = Field(min_length=1)
    default_weight: float = Field(default=1.0, gt=0.0)
    missing_weight: float | None = Field(default=None, gt=0.0)

    @model_validator(mode="after")
    def validate_weights(self) -> "ColumnValueSampleWeightSpec":
        """Require all configured row weights to be positive."""

        non_positive_keys = sorted(
            key for key, weight in self.weights.items() if weight <= 0.0
        )
        if non_positive_keys:
            raise ValueError(
                f"sample-weight values must be positive: {non_positive_keys}"
            )
        return self


class SampleWeightingSpec(SpecBaseModel):
    """Describe optional stage-local sample weighting for model fits."""

    mode: Literal[
        "none",
        "balanced_binary",
        "column_value",
        "balanced_binary_x_column_value",
    ] = "none"
    column_value: ColumnValueSampleWeightSpec | None = None

    @model_validator(mode="after")
    def validate_mode_payload(self) -> "SampleWeightingSpec":
        """Require column weighting payloads only when the mode needs them."""

        needs_column_value = self.mode in {
            "column_value",
            "balanced_binary_x_column_value",
        }
        if needs_column_value and self.column_value is None:
            raise ValueError(
                f"sample weighting mode '{self.mode}' requires column_value"
            )
        if not needs_column_value and self.column_value is not None:
            raise ValueError(
                f"sample weighting mode '{self.mode}' must not declare column_value"
            )
        return self


class TrainingPolicySpec(SpecBaseModel):
    """Describe how a stage should train with respect to leakage."""

    mode: Literal["full_fit", "oof_kfold"]
    group_key: str = "pool_address"
    n_splits: int | None = Field(default=None, ge=2)
    stratify_field: str | None = None
    final_refit: bool = True
    sample_weighting: SampleWeightingSpec = Field(default_factory=SampleWeightingSpec)

    @model_validator(mode="after")
    def validate_splits(self) -> "TrainingPolicySpec":
        """Require split count when OOF mode is selected."""

        if self.mode == "oof_kfold" and self.n_splits is None:
            raise ValueError("oof_kfold training requires n_splits")
        return self


class ReportPolicySpec(SpecBaseModel):
    """Declare the reporting slices required for evaluator nodes."""

    include_stage_metrics: bool = True
    include_economic_metrics: bool = True
    include_filtered_denominator_disclosure: bool = True


class OutputColumnDescriptor(SpecBaseModel):
    """Describe one reusable sidecar output column."""

    name: str = Field(min_length=1)
    kind: Literal["numeric", "binary", "category", "score", "rank", "flag"]
    nullable: bool = False
    description: str | None = None


class TargetAccessAudit(SpecBaseModel):
    """Record the target-blind data sources used during transform."""

    forbidden_transform_columns: tuple[str, ...] = Field(default_factory=tuple)
    loaded_feature_sources: tuple[str, ...] = Field(default_factory=tuple)
    loaded_label_sources: tuple[str, ...] = Field(default_factory=tuple)
    loaded_target_sources: tuple[str, ...] = Field(default_factory=tuple)
    evaluation_deferred_until_after_freeze: bool = True
    passed: bool = True

    @model_validator(mode="after")
    def validate_target_blind_transform(self) -> "TargetAccessAudit":
        """Reject a passing transform audit that loaded labels or targets."""

        if not self.passed:
            return self
        if self.loaded_label_sources:
            raise ValueError("passing transform audit must not load label sources")
        if self.loaded_target_sources:
            raise ValueError("passing transform audit must not load target sources")
        if not self.evaluation_deferred_until_after_freeze:
            raise ValueError("passing transform audit must defer evaluation")
        return self


class UpstreamArtifactRefSpec(SpecBaseModel):
    """Reference one upstream artifact from a spec helper model."""

    artifact_kind: ArtifactKind
    artifact_id: str = Field(min_length=1)
    artifact_fingerprint: str | None = None
    canonical_path: str | None = None


class TrainEligibilityRef(SpecBaseModel):
    """Reference an export-scoped train-eligibility approval marker."""

    dataset_id: str = Field(min_length=1)
    export_id: str = Field(min_length=1)
    status: TrainEligibilityStatus
    approved_by: StrictStr | None = None
    manifest_path: str | None = None
    artifact_fingerprint: str | None = None
    reason: str | None = None

    @model_validator(mode="after")
    def validate_approval_contract(self) -> "TrainEligibilityRef":
        """Require V1 train eligibility to be explicitly approved by Daniel."""

        if self.status == "train_eligible":
            if self.approved_by != "danielczar":
                raise ValueError(
                    "train_eligible exports require approved_by='danielczar'"
                )
            if self.manifest_path is None:
                raise ValueError("train_eligible exports require manifest_path")
            if self.artifact_fingerprint is None:
                raise ValueError("train_eligible exports require artifact_fingerprint")
            return self
        if self.approved_by is not None:
            raise ValueError("approved_by is valid only for train_eligible exports")
        if self.artifact_fingerprint is not None:
            raise ValueError(
                "artifact_fingerprint is valid only for train_eligible exports"
            )
        return self


class SidecarCorpusRef(SpecBaseModel):
    """Reference a fit or score corpus used by sidecar state lifecycle models."""

    corpus_id: SidecarCorpusId
    dataset_id: str = Field(min_length=1)
    export_id: str = Field(min_length=1)
    source_feature_frame_id: str = Field(min_length=1)
    split_id: str | None = None
    included_exports: tuple[str, ...] = Field(default_factory=tuple)
    excluded_exports: tuple[str, ...] = Field(default_factory=tuple)
    label_availability_policy: LabelAvailabilityPolicy
    upstream_artifacts: tuple[UpstreamArtifactRefSpec, ...] = Field(
        default_factory=tuple
    )
    required_train_eligibility_export_ids: tuple[str, ...] = Field(
        default_factory=tuple
    )
    required_train_eligibility_artifact_ids: tuple[str, ...] = Field(
        default_factory=tuple
    )
    train_eligibility_refs: tuple[TrainEligibilityRef, ...] = Field(
        default_factory=tuple
    )

    @model_validator(mode="after")
    def validate_corpus_exports(self) -> "SidecarCorpusRef":
        """Reject contradictory export membership and missing eligibility gates."""

        included = set(self.included_exports)
        excluded = set(self.excluded_exports)
        overlapping_exports = sorted(included & excluded)
        if overlapping_exports:
            raise ValueError(
                f"included_exports and excluded_exports overlap: {overlapping_exports}"
            )

        required_exports = set(self.required_train_eligibility_export_ids)
        if not required_exports:
            return self
        required_artifact_ids = set(self.required_train_eligibility_artifact_ids)
        if not required_artifact_ids:
            raise ValueError(
                "successor fit corpus requires train eligibility artifact IDs"
            )

        duplicate_ref_exports = sorted(
            {
                ref.export_id
                for ref in self.train_eligibility_refs
                if sum(
                    1
                    for candidate in self.train_eligibility_refs
                    if candidate.export_id == ref.export_id
                )
                > 1
            }
        )
        if duplicate_ref_exports:
            raise ValueError(
                f"duplicate train eligibility refs: {duplicate_ref_exports}"
            )

        available_fit_exports = included or {self.export_id}
        undeclared_required_exports = sorted(required_exports - available_fit_exports)
        if undeclared_required_exports:
            raise ValueError(
                "required train eligibility exports must appear in the fit corpus: "
                f"{undeclared_required_exports}"
            )

        refs_by_export = {ref.export_id: ref for ref in self.train_eligibility_refs}
        missing_or_unapproved_exports = sorted(
            export_id
            for export_id in required_exports
            if refs_by_export.get(export_id) is None
            or refs_by_export[export_id].status != "train_eligible"
            or refs_by_export[export_id].approved_by != "danielczar"
        )
        if missing_or_unapproved_exports:
            raise ValueError(
                "successor fit corpus requires train_eligible refs approved by "
                f"danielczar: {missing_or_unapproved_exports}"
            )
        ref_artifact_ids = {
            f"{ref.dataset_id}:{ref.export_id}:train_eligibility"
            for ref in self.train_eligibility_refs
            if ref.export_id in required_exports
        }
        missing_required_artifact_ids = sorted(required_artifact_ids - ref_artifact_ids)
        if missing_required_artifact_ids:
            raise ValueError(
                "successor fit corpus requires train eligibility refs for artifact "
                f"IDs: {missing_required_artifact_ids}"
            )
        unexpected_ref_artifact_ids = sorted(ref_artifact_ids - required_artifact_ids)
        if unexpected_ref_artifact_ids:
            raise ValueError(
                "successor fit corpus train eligibility refs must match required "
                f"artifact IDs: {unexpected_ref_artifact_ids}"
            )
        return self


class SidecarStateRef(SpecBaseModel):
    """Reference one sidecar state, optionally bound to a scoring corpus."""

    sidecar_state_id: SidecarStateId
    sidecar_recipe_id: SidecarRecipeId
    state_role: SidecarStateRole
    fit_corpus_ref: SidecarCorpusRef | None = None
    score_corpus_ref: SidecarCorpusRef | None = None
    materialization_mode: SidecarMaterializationMode | None = None
    state_generation: str | None = None
    refit_from_state_id: SidecarStateId | None = None
    artifact_fingerprint: str | None = None

    @model_validator(mode="after")
    def validate_state_usage(self) -> "SidecarStateRef":
        """Reject heldout/fresh scoring when fit and score corpora overlap."""

        if self.state_role == "successor_refit":
            if self.refit_from_state_id is None:
                raise ValueError("successor_refit states require refit_from_state_id")
            if self.fit_corpus_ref is None:
                raise ValueError("successor_refit states require fit_corpus_ref")
            if not self.fit_corpus_ref.required_train_eligibility_export_ids:
                raise ValueError(
                    "successor_refit states require explicit train eligibility exports"
                )
        if (
            self.materialization_mode
            not in {"heldout_safe_transform", "fresh_transform"}
            or self.fit_corpus_ref is None
            or self.score_corpus_ref is None
        ):
            return self
        if self.state_role not in {
            "heldout_safe_final_fit",
            "frozen_reference",
            "successor_refit",
        }:
            raise ValueError(
                "heldout/fresh transforms require a heldout-safe, frozen-reference, "
                "or successor-refit state"
            )
        if not self.fit_corpus_ref.included_exports:
            raise ValueError(
                "heldout/fresh fit corpus requires explicit included_exports"
            )
        if not self.score_corpus_ref.included_exports:
            raise ValueError(
                "heldout/fresh score corpus requires explicit included_exports"
            )

        fit_exports = set(self.fit_corpus_ref.included_exports)
        score_exports = set(self.score_corpus_ref.included_exports)
        overlapping_exports = sorted(fit_exports & score_exports)
        if overlapping_exports:
            raise ValueError(
                "heldout/fresh scoring corpus overlaps fitted state corpus: "
                f"{overlapping_exports}"
            )
        return self


class SidecarStateSetRef(SpecBaseModel):
    """Reference a set of sidecar states used for OOF/state-set frames."""

    state_set_id: str = Field(min_length=1)
    sidecar_recipe_id: SidecarRecipeId
    state_refs: tuple[SidecarStateRef, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_state_set(self) -> "SidecarStateSetRef":
        """Require unique state IDs and a single recipe family per state set."""

        state_ids = [str(ref.sidecar_state_id) for ref in self.state_refs]
        duplicate_state_ids = sorted(
            state_id for state_id in set(state_ids) if state_ids.count(state_id) > 1
        )
        if duplicate_state_ids:
            raise ValueError(f"duplicate sidecar state refs: {duplicate_state_ids}")

        mismatched_recipe_ids = sorted(
            {
                str(ref.sidecar_recipe_id)
                for ref in self.state_refs
                if ref.sidecar_recipe_id != self.sidecar_recipe_id
            }
        )
        if mismatched_recipe_ids:
            raise ValueError(
                f"state set contains refs from other recipes: {mismatched_recipe_ids}"
            )
        return self


class SemanticPackageabilityCheckResult(SpecBaseModel):
    """Represent semantic packageability and its first-class blockers."""

    packageability: SemanticPackageability
    required_package_kind: RequiredPackageKind = "none"
    reason: str = Field(min_length=1)
    blocking: bool = False
    package_validation_status: PackageValidationStatus | None = None

    @model_validator(mode="after")
    def validate_packageability_blockers(self) -> "SemanticPackageabilityCheckResult":
        """Keep packageability status distinct from missing package proof."""

        if self.packageability in {"unknown", "forbidden", "diagnostic_only"}:
            if not self.blocking:
                raise ValueError(f"{self.packageability} packageability must block")
        if (
            self.packageability == "packageable_if_scorer_exists"
            and self.required_package_kind == "none"
        ):
            raise ValueError(
                "packageable_if_scorer_exists requires required_package_kind"
            )
        if self.packageability == "packageable_if_scorer_exists" and not self.blocking:
            raise ValueError("packageable_if_scorer_exists must block until packaged")
        if (
            self.packageability == "packageable"
            and self.required_package_kind != "none"
        ):
            raise ValueError("packageable results must not require a missing package")
        if (
            self.package_validation_status == "passed"
            and self.packageability != "packageable"
        ):
            raise ValueError("only packageable results may have passed validation")
        return self


class RouteConditionSpec(SpecBaseModel):
    """Describe one mechanically validated V1 route condition."""

    kind: Literal["column_value", "threshold"]
    column: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    operator: RouteConditionOperator = "=="
    value: str | int | float | bool

    @model_validator(mode="after")
    def validate_condition_shape(self) -> "RouteConditionSpec":
        """Keep route predicates small enough to validate mechanically."""

        if self.kind == "column_value" and self.operator not in {"==", "!=", "="}:
            raise ValueError("column_value route conditions require equality operators")
        if self.kind == "threshold" and self.operator == "=":
            raise ValueError("threshold route conditions require comparison operators")
        return self


class StackRoutePolicy(SpecBaseModel):
    """Declare pass/fail/default routing for one decision-stack stage."""

    pass_condition: RouteConditionSpec | str
    fail_condition: RouteConditionSpec | str
    pass_route: str = Field(min_length=1)
    pass_route_outcome: StackRouteOutcome = "next_stage"
    fail_route: TerminalRoute
    default_route: StackRouteOutcome = "forbidden"

    @model_validator(mode="after")
    def validate_fail_closed_routes(self) -> "StackRoutePolicy":
        """Keep V1 route policies fail-closed on ambiguous default routes."""

        if self.default_route != "forbidden":
            raise ValueError(
                "V1 stack route policies require default_route='forbidden'"
            )
        if self.pass_route_outcome not in {"next_stage", "final_candidate_set"}:
            raise ValueError("pass_route_outcome must route to a stage or final set")
        _validate_route_condition(self.pass_condition, context="pass_condition")
        _validate_route_condition(self.fail_condition, context="fail_condition")
        return self


class DenominatorAccountingContract(SpecBaseModel):
    """Represent full-denominator accounting requirements and fixture counts."""

    mode: DenominatorAccountingMode = "preserve_full_denominator"
    require_input_count: bool = True
    require_pass_count: bool = True
    require_fail_count: bool = True
    require_terminal_reason_column: bool = True
    no_silent_drops: bool = True
    root_row_count: int | None = Field(default=None, ge=0)
    input_count: int | None = Field(default=None, ge=0)
    pass_count: int | None = Field(default=None, ge=0)
    fail_count: int | None = Field(default=None, ge=0)
    abstain_count: int | None = Field(default=None, ge=0)
    no_score_count: int | None = Field(default=None, ge=0)
    denominator_accounting_report_ref: str | None = None

    @model_validator(mode="after")
    def validate_full_denominator_contract(self) -> "DenominatorAccountingContract":
        """Validate full-denominator counts when a fixture declares them."""

        if self.mode == "preserve_full_denominator" and not self.no_silent_drops:
            raise ValueError("preserve_full_denominator requires no_silent_drops")
        required_counts = (
            self.root_row_count,
            self.input_count,
            self.pass_count,
            self.fail_count,
            self.abstain_count,
            self.no_score_count,
        )
        if any(count is None for count in required_counts):
            return self
        assert self.root_row_count is not None
        assert self.input_count is not None
        assert self.pass_count is not None
        assert self.fail_count is not None
        assert self.abstain_count is not None
        assert self.no_score_count is not None
        if self.input_count != self.root_row_count:
            raise ValueError("input_count must match root_row_count")
        accounted_rows = (
            self.pass_count + self.fail_count + self.abstain_count + self.no_score_count
        )
        if accounted_rows != self.root_row_count:
            raise ValueError("pass/fail/abstain/no-score counts must reconcile")
        return self


def _validate_route_condition(
    condition: RouteConditionSpec | str,
    *,
    context: str,
) -> None:
    """Reject route strings that look like executable or open-ended code."""

    if isinstance(condition, RouteConditionSpec):
        return
    normalized = f" {condition.strip().lower()} "
    if any(token in condition for token in _UNSAFE_ROUTE_CONDITION_TOKENS):
        raise ValueError(f"{context} must be a named value or threshold predicate")
    if any(token in normalized for token in (" import ", " lambda ", " and ", " or ")):
        raise ValueError(f"{context} must not be an executable expression")
    if _ROUTE_CONDITION_PATTERN.fullmatch(condition) is None:
        raise ValueError(f"{context} must be a named value or threshold predicate")
