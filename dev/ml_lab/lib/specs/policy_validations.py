"""Policy-validation contract specs for frozen ML-lab evaluation lanes."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, model_validator

from dev.ml_lab.lib.specs.base import IdentifiedSpec, SpecBaseModel


Comparator = Literal[">=", ">", "<=", "<", "==", "!="]


class PolicyValidationDatasetSpec(SpecBaseModel):
    """Describe the dataset and exports bound to a policy-validation contract."""

    dataset_id: str = Field(min_length=1)
    export_ids: tuple[str, ...] = Field(min_length=1)
    root_population_id: str = Field(min_length=1)
    root_population_description: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_export_ids(self) -> "PolicyValidationDatasetSpec":
        """Require stable, unique export identifiers."""

        duplicates = _duplicates(self.export_ids)
        if duplicates:
            raise ValueError(f"export_ids must be unique: {duplicates}")
        return self


class PolicyValidationDenominatorSpec(SpecBaseModel):
    """Declare root and policy denominators for a validation lane."""

    root_denominator_id: str = Field(min_length=1)
    policy_denominator_id: str = Field(min_length=1)
    policy_denominator_source: str = Field(min_length=1)
    expected_root_rows: int | None = Field(default=None, ge=0)
    expected_policy_rows: int | None = Field(default=None, ge=0)
    denominator_accounting_mode: Literal[
        "preserve_full_denominator",
        "survivor_only",
        "diagnostic_subset",
    ] = "preserve_full_denominator"
    no_silent_drops: bool = True
    notes: str | None = None


class PolicyPrerequisiteStageSpec(SpecBaseModel):
    """Describe a prerequisite stage that must run before policy evaluation."""

    stage_id: str = Field(min_length=1)
    stage_kind: Literal[
        "hard_gate_rule_set",
        "decision_stack",
        "score_materialization",
    ]
    ref_id: str | None = None
    required: bool = True
    input_population_ref: str = Field(min_length=1)
    output_population_ref: str = Field(min_length=1)
    notes: str | None = None

    @model_validator(mode="after")
    def validate_reference(self) -> "PolicyPrerequisiteStageSpec":
        """Require references for repo-spec-backed prerequisite stages."""

        if self.stage_kind in {"hard_gate_rule_set", "decision_stack"}:
            if self.ref_id is None:
                raise ValueError(f"{self.stage_kind} prerequisite requires ref_id")
        return self


class PolicyOutcomeSpec(SpecBaseModel):
    """Describe one outcome evaluated after policy scoring is frozen."""

    outcome_id: str = Field(min_length=1)
    source_column: str = Field(min_length=1)
    comparator: Comparator
    value: float
    role: Literal["primary", "diagnostic"]


class PolicyScoreColumnSpec(SpecBaseModel):
    """Describe one required materialized score/rank column."""

    column: str = Field(min_length=1)
    role: Literal[
        "primary_policy",
        "sidecar_context",
        "neural_sidecar",
        "raw_path",
        "policy_score",
        "support_score",
    ]
    source_lane: str = Field(min_length=1)
    diagnostic_only: bool = False
    formula: str | None = None


class PolicyScoreSurfaceSpec(SpecBaseModel):
    """Declare the frozen score frame consumed by policy validation."""

    materialization_id: str = Field(min_length=1)
    materialization_status: Literal[
        "required_before_validation",
        "materialized",
        "diagnostic_only",
    ]
    score_frame_ref: str = Field(min_length=1)
    join_keys: tuple[str, ...] = Field(min_length=1)
    target_access_policy: Literal["targets_forbidden_until_after_score_freeze"]
    rank_normalization: Literal["descending_percentile_rank_0_1"]
    required_columns: tuple[str, ...] = Field(min_length=1)
    score_columns: tuple[PolicyScoreColumnSpec, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_columns(self) -> "PolicyScoreSurfaceSpec":
        """Require stable score-surface column declarations."""

        duplicate_join_keys = _duplicates(self.join_keys)
        if duplicate_join_keys:
            raise ValueError(f"join_keys must be unique: {duplicate_join_keys}")
        duplicate_required_columns = _duplicates(self.required_columns)
        if duplicate_required_columns:
            raise ValueError(
                f"required_columns must be unique: {duplicate_required_columns}"
            )
        score_column_names = tuple(score.column for score in self.score_columns)
        duplicate_score_columns = _duplicates(score_column_names)
        if duplicate_score_columns:
            raise ValueError(f"score_columns must be unique: {duplicate_score_columns}")
        missing_declarations = sorted(
            column
            for column in score_column_names
            if column not in set(self.required_columns)
        )
        if missing_declarations:
            raise ValueError(
                "score_columns must also be present in required_columns: "
                f"{missing_declarations}"
            )
        return self


class TopKFrontierSelectionRuleSpec(SpecBaseModel):
    """Evaluate top-K frontiers for a continuous policy scorer."""

    type: Literal["top_k_frontier"]
    score_column: str = Field(min_length=1)
    descending: bool = True
    top_k_values: tuple[int, ...] = Field(min_length=1)
    threshold_values: tuple[float, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def validate_values(self) -> "TopKFrontierSelectionRuleSpec":
        """Require unique top-K and threshold values."""

        duplicate_top_k = _duplicates_int(self.top_k_values)
        if duplicate_top_k:
            raise ValueError(f"top_k_values must be unique: {duplicate_top_k}")
        duplicate_thresholds = _duplicates_float(self.threshold_values)
        if duplicate_thresholds:
            raise ValueError(f"threshold_values must be unique: {duplicate_thresholds}")
        return self


class ThresholdSelectionRuleSpec(SpecBaseModel):
    """Select rows by thresholding one score column."""

    type: Literal["threshold"]
    score_column: str = Field(min_length=1)
    comparator: Comparator
    value: float


class VoteThresholdSelectionRuleSpec(SpecBaseModel):
    """Select rows where enough input columns meet a common threshold."""

    type: Literal["vote_threshold"]
    input_columns: tuple[str, ...] = Field(min_length=1)
    comparator: Comparator
    value: float
    minimum_votes: int = Field(ge=1)

    @model_validator(mode="after")
    def validate_vote_columns(self) -> "VoteThresholdSelectionRuleSpec":
        """Require unique vote inputs and feasible vote count."""

        duplicates = _duplicates(self.input_columns)
        if duplicates:
            raise ValueError(f"input_columns must be unique: {duplicates}")
        if self.minimum_votes > len(self.input_columns):
            raise ValueError("minimum_votes cannot exceed input column count")
        return self


class PrimaryTopKWithSupportSelectionRuleSpec(SpecBaseModel):
    """Select primary top-K rows confirmed by one or more support columns."""

    type: Literal["primary_top_k_with_support_threshold"]
    primary_score_column: str = Field(min_length=1)
    primary_top_k: int = Field(ge=1)
    support_columns: tuple[str, ...] = Field(min_length=1)
    support_comparator: Comparator
    support_value: float
    minimum_supports: int = Field(ge=1)

    @model_validator(mode="after")
    def validate_supports(self) -> "PrimaryTopKWithSupportSelectionRuleSpec":
        """Require unique supports and feasible support count."""

        duplicates = _duplicates(self.support_columns)
        if duplicates:
            raise ValueError(f"support_columns must be unique: {duplicates}")
        if self.minimum_supports > len(self.support_columns):
            raise ValueError("minimum_supports cannot exceed support column count")
        return self


PolicySelectionRuleSpec = Annotated[
    TopKFrontierSelectionRuleSpec
    | ThresholdSelectionRuleSpec
    | VoteThresholdSelectionRuleSpec
    | PrimaryTopKWithSupportSelectionRuleSpec,
    Field(discriminator="type"),
]


class BuyPolicySpec(SpecBaseModel):
    """Declare one frozen buy-policy selection rule."""

    policy_id: str = Field(min_length=1)
    target_outcome_id: str = Field(min_length=1)
    selection_rule: PolicySelectionRuleSpec
    required_score_columns: tuple[str, ...] = Field(min_length=1)
    production_eligibility: Literal[
        "fresh_validation_candidate",
        "diagnostic_only",
        "blocked",
    ]
    uses_diagnostic_support: bool
    no_pull_f_tuning: bool = True
    notes: str | None = None

    @model_validator(mode="after")
    def validate_policy_columns(self) -> "BuyPolicySpec":
        """Require unique required columns."""

        duplicates = _duplicates(self.required_score_columns)
        if duplicates:
            raise ValueError(f"required_score_columns must be unique: {duplicates}")
        return self


class ValidationSuiteSpec(SpecBaseModel):
    """Bind a set of frozen policies into one validation suite."""

    policy_contract_ids: tuple[str, ...] = Field(min_length=1)
    primary_outcome_id: str = Field(min_length=1)
    diagnostic_outcome_ids: tuple[str, ...] = Field(default_factory=tuple)
    no_tuning_on_pull_f: bool = True
    required_reports: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_suite_refs(self) -> "ValidationSuiteSpec":
        """Require stable suite references and reports."""

        duplicate_policies = _duplicates(self.policy_contract_ids)
        if duplicate_policies:
            raise ValueError(
                f"policy_contract_ids must be unique: {duplicate_policies}"
            )
        duplicate_outcomes = _duplicates(self.diagnostic_outcome_ids)
        if duplicate_outcomes:
            raise ValueError(
                f"diagnostic_outcome_ids must be unique: {duplicate_outcomes}"
            )
        duplicate_reports = _duplicates(self.required_reports)
        if duplicate_reports:
            raise ValueError(f"required_reports must be unique: {duplicate_reports}")
        return self


class PolicyValidationEvaluationSpec(SpecBaseModel):
    """Declare required evaluation metrics and slices."""

    required_metrics: tuple[str, ...] = Field(min_length=1)
    report_slices: tuple[str, ...] = Field(default_factory=tuple)
    false_positive_audits: tuple[str, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def validate_evaluation_fields(self) -> "PolicyValidationEvaluationSpec":
        """Require stable evaluation declarations."""

        duplicate_metrics = _duplicates(self.required_metrics)
        if duplicate_metrics:
            raise ValueError(f"required_metrics must be unique: {duplicate_metrics}")
        duplicate_slices = _duplicates(self.report_slices)
        if duplicate_slices:
            raise ValueError(f"report_slices must be unique: {duplicate_slices}")
        duplicate_audits = _duplicates(self.false_positive_audits)
        if duplicate_audits:
            raise ValueError(
                f"false_positive_audits must be unique: {duplicate_audits}"
            )
        return self


class PolicyValidationContractSpec(IdentifiedSpec):
    """Describe a frozen policy-validation contract or suite."""

    policy_validation_contract_id: str = Field(min_length=1)
    contract_kind: Literal["validation_suite", "buy_policy"]
    status: Literal["draft", "active", "retired"] = "active"
    dataset: PolicyValidationDatasetSpec
    denominator: PolicyValidationDenominatorSpec
    prerequisite_stages: tuple[PolicyPrerequisiteStageSpec, ...] = Field(min_length=1)
    score_surface: PolicyScoreSurfaceSpec
    outcomes: tuple[PolicyOutcomeSpec, ...] = Field(min_length=1)
    policy: BuyPolicySpec | None = None
    suite: ValidationSuiteSpec | None = None
    evaluation: PolicyValidationEvaluationSpec

    @property
    def spec_id(self) -> str:
        """Return the policy-validation contract identifier."""

        return self.policy_validation_contract_id

    @model_validator(mode="after")
    def validate_contract_kind_payload(self) -> "PolicyValidationContractSpec":
        """Require the payload shape to match the contract kind."""

        outcome_ids = tuple(outcome.outcome_id for outcome in self.outcomes)
        duplicate_outcomes = _duplicates(outcome_ids)
        if duplicate_outcomes:
            raise ValueError(f"outcomes must be unique: {duplicate_outcomes}")
        if self.contract_kind == "buy_policy":
            if self.policy is None:
                raise ValueError("buy_policy contracts require policy")
            if self.suite is not None:
                raise ValueError("buy_policy contracts must not declare suite")
            if self.policy.target_outcome_id not in outcome_ids:
                raise ValueError("policy target_outcome_id must be present in outcomes")
        if self.contract_kind == "validation_suite":
            if self.suite is None:
                raise ValueError("validation_suite contracts require suite")
            if self.policy is not None:
                raise ValueError("validation_suite contracts must not declare policy")
            if self.suite.primary_outcome_id not in outcome_ids:
                raise ValueError("suite primary_outcome_id must be present in outcomes")
            missing_diagnostics = sorted(
                outcome_id
                for outcome_id in self.suite.diagnostic_outcome_ids
                if outcome_id not in outcome_ids
            )
            if missing_diagnostics:
                raise ValueError(
                    "suite diagnostic_outcome_ids must be present in outcomes: "
                    f"{missing_diagnostics}"
                )
        return self


def selection_rule_columns(rule: PolicySelectionRuleSpec) -> tuple[str, ...]:
    """Return score-surface columns referenced by a selection rule."""

    if isinstance(rule, TopKFrontierSelectionRuleSpec):
        return (rule.score_column,)
    if isinstance(rule, ThresholdSelectionRuleSpec):
        return (rule.score_column,)
    if isinstance(rule, VoteThresholdSelectionRuleSpec):
        return rule.input_columns
    if isinstance(rule, PrimaryTopKWithSupportSelectionRuleSpec):
        return (rule.primary_score_column, *rule.support_columns)
    raise TypeError(f"unsupported selection rule type: {type(rule).__name__}")


def _duplicates(values: tuple[str, ...]) -> list[str]:
    """Return duplicate strings in stable sorted order."""

    return sorted({value for value in values if values.count(value) > 1})


def _duplicates_int(values: tuple[int, ...]) -> list[int]:
    """Return duplicate integers in stable sorted order."""

    return sorted({value for value in values if values.count(value) > 1})


def _duplicates_float(values: tuple[float, ...]) -> list[float]:
    """Return duplicate floats in stable sorted order."""

    return sorted({value for value in values if values.count(value) > 1})
