"""Hard-gate rule-set specs for reusable ML lab decision rules."""

from __future__ import annotations

from pydantic import Field, model_validator

from dev.ml_lab.lib.specs.base import IdentifiedSpec, SpecBaseModel
from dev.ml_lab.lib.types import (
    DecisionStackStatus,
    HardGateActionSemantics,
    HardGateMissingColumnPolicy,
    HardGateMissingValuePolicy,
    HardGatePredicateOperator,
    HardGateRuleAction,
    HardGateRuleSetId,
    HardGateRuleStatus,
)

_COLUMN_PATTERN = r"^[A-Za-z_][A-Za-z0-9_]*$"
_RULE_ID_PATTERN = r"^[A-Za-z_][A-Za-z0-9_]*$"


class HardGateInputContractSpec(SpecBaseModel):
    """Declare the input columns a hard-gate rule set may inspect."""

    required_columns: tuple[str, ...] = Field(
        min_length=1,
        json_schema_extra={"uniqueItems": True},
    )
    forbidden_decision_columns: tuple[str, ...] = Field(
        default_factory=tuple,
        json_schema_extra={"uniqueItems": True},
    )

    @model_validator(mode="after")
    def validate_columns(self) -> "HardGateInputContractSpec":
        """Reject duplicate or contradictory input-column declarations."""

        duplicate_required = _duplicates(self.required_columns)
        if duplicate_required:
            raise ValueError(f"required_columns must be unique: {duplicate_required}")
        duplicate_forbidden = _duplicates(self.forbidden_decision_columns)
        if duplicate_forbidden:
            raise ValueError(
                f"forbidden_decision_columns must be unique: {duplicate_forbidden}"
            )
        forbidden_inputs = sorted(
            set(self.required_columns) & set(self.forbidden_decision_columns)
        )
        if forbidden_inputs:
            raise ValueError(
                "required_columns cannot include forbidden decision columns: "
                f"{forbidden_inputs}"
            )
        return self


class HardGateOutputContractSpec(SpecBaseModel):
    """Declare the columns emitted by a hard-gate rule-set materialization."""

    emit_per_rule_columns: bool = True
    final_hit_column: str = Field(default="hard_gate_kill", pattern=_COLUMN_PATTERN)
    first_reason_column: str = Field(
        default="hard_gate_first_rule_id",
        pattern=_COLUMN_PATTERN,
    )
    all_reasons_column: str = Field(
        default="hard_gate_rule_ids",
        pattern=_COLUMN_PATTERN,
    )
    per_rule_hit_column_prefix: str = Field(
        default="hard_gate_rule_",
        pattern=_COLUMN_PATTERN,
    )
    per_rule_hit_column_suffix: str = "_hit"

    @model_validator(mode="after")
    def validate_output_columns(self) -> "HardGateOutputContractSpec":
        """Keep generated output-column names parseable and collision-free."""

        fixed_columns = (
            self.final_hit_column,
            self.first_reason_column,
            self.all_reasons_column,
        )
        duplicate_fixed = _duplicates(fixed_columns)
        if duplicate_fixed:
            raise ValueError(f"output columns must be unique: {duplicate_fixed}")
        if not self.per_rule_hit_column_suffix:
            raise ValueError("per_rule_hit_column_suffix cannot be empty")
        return self

    def output_columns_for_rules(self, rule_ids: tuple[str, ...]) -> tuple[str, ...]:
        """Return the full materialized output column set for a rule set."""

        output_columns = [
            self.final_hit_column,
            self.first_reason_column,
            self.all_reasons_column,
        ]
        if self.emit_per_rule_columns:
            output_columns.extend(
                f"{self.per_rule_hit_column_prefix}{rule_id}{self.per_rule_hit_column_suffix}"
                for rule_id in rule_ids
            )
        return tuple(output_columns)


class HardGatePredicateSpec(SpecBaseModel):
    """Represent one compound hard-gate predicate without arbitrary code eval."""

    all_of: tuple["HardGatePredicateSpec", ...] = Field(
        default_factory=tuple,
        alias="all",
        min_length=1,
    )
    any_of: tuple["HardGatePredicateSpec", ...] = Field(
        default_factory=tuple,
        alias="any",
        min_length=1,
    )
    not_: "HardGatePredicateSpec | None" = Field(default=None, alias="not")
    field: str | None = Field(default=None, pattern=_COLUMN_PATTERN)
    op: HardGatePredicateOperator | None = None
    value: str | int | float | bool | None = None
    values: tuple[str | int | float | bool, ...] = Field(default_factory=tuple)
    lower: int | float | None = None
    upper: int | float | None = None
    center: int | float | None = None
    tolerance: int | float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_predicate_shape(self) -> "HardGatePredicateSpec":
        """Require either one logical node or one scalar condition."""

        has_leaf = self.field is not None or self.op is not None
        branch_count = sum(
            (
                bool(self.all_of),
                bool(self.any_of),
                self.not_ is not None,
                has_leaf,
            )
        )
        if branch_count != 1:
            raise ValueError(
                "predicate must define exactly one of all, any, not, or a leaf condition"
            )
        if not has_leaf:
            return self
        if self.field is None or self.op is None:
            raise ValueError("leaf predicates require both field and op")
        self._validate_leaf_payload()
        return self

    def _validate_leaf_payload(self) -> None:
        """Validate the operator-specific scalar payload for a leaf predicate."""

        assert self.op is not None
        comparison_ops = {"==", "!=", ">", ">=", "<", "<="}
        if self.op in comparison_ops:
            if self.value is None:
                raise ValueError(f"operator '{self.op}' requires value")
            self._reject_payload("values", "lower", "upper", "center", "tolerance")
            return
        if self.op in {"in", "not_in"}:
            if not self.values:
                raise ValueError(f"operator '{self.op}' requires values")
            self._reject_payload("value", "lower", "upper", "center", "tolerance")
            return
        if self.op == "between":
            if self.lower is None or self.upper is None:
                raise ValueError("operator 'between' requires lower and upper")
            if self.lower > self.upper:
                raise ValueError("between lower cannot exceed upper")
            self._reject_payload("value", "values", "center", "tolerance")
            return
        if self.op == "within_abs":
            if self.center is None or self.tolerance is None:
                raise ValueError("operator 'within_abs' requires center and tolerance")
            self._reject_payload("value", "values", "lower", "upper")
            return
        if self.op in {"is_missing", "is_present"}:
            self._reject_payload(
                "value",
                "values",
                "lower",
                "upper",
                "center",
                "tolerance",
            )
            return
        raise ValueError(f"unsupported predicate operator '{self.op}'")

    def _reject_payload(self, *field_names: str) -> None:
        """Reject payload fields that do not belong to the selected operator."""

        populated: list[str] = []
        for field_name in field_names:
            field_value = getattr(self, field_name)
            if field_value is None:
                continue
            if isinstance(field_value, tuple) and not field_value:
                continue
            populated.append(field_name)
        if populated:
            raise ValueError(
                f"operator '{self.op}' does not allow payload fields: {populated}"
            )

    def referenced_fields(self) -> tuple[str, ...]:
        """Return predicate field references in stable first-seen order."""

        fields: list[str] = []
        self._append_referenced_fields(fields)
        return tuple(fields)

    def _append_referenced_fields(self, fields: list[str]) -> None:
        """Append predicate field references to an existing accumulator."""

        if self.field is not None and self.field not in fields:
            fields.append(self.field)
        for child in self.all_of:
            child._append_referenced_fields(fields)
        for child in self.any_of:
            child._append_referenced_fields(fields)
        if self.not_ is not None:
            self.not_._append_referenced_fields(fields)


class HardGateCollateralPolicySpec(SpecBaseModel):
    """Document accepted collateral and why it is allowed."""

    accepted_collateral: bool
    note: str = Field(min_length=1)


class HardGateExpectedSnapshotSpec(SpecBaseModel):
    """Record expected denominator/effect counts for one evaluation snapshot."""

    snapshot_id: str = Field(min_length=1)
    denominator: int = Field(ge=0)
    expected_final_counts: dict[str, int] = Field(default_factory=dict)
    expected_rule_hits: dict[str, int] = Field(default_factory=dict)
    tolerance_mode: str = Field(default="exact")

    @model_validator(mode="after")
    def validate_counts(self) -> "HardGateExpectedSnapshotSpec":
        """Reject negative expected-count values."""

        negative_counts = {
            key: value
            for key, value in {
                **self.expected_final_counts,
                **self.expected_rule_hits,
            }.items()
            if value < 0
        }
        if negative_counts:
            raise ValueError(f"expected counts cannot be negative: {negative_counts}")
        return self


class HardGateEvaluationContractSpec(SpecBaseModel):
    """Describe labels and cohorts allowed only for post-hoc evaluation."""

    label_columns: tuple[str, ...] = Field(
        default_factory=tuple,
        json_schema_extra={"uniqueItems": True},
    )
    protected_cohorts: tuple[str, ...] = Field(
        default_factory=tuple,
        json_schema_extra={"uniqueItems": True},
    )
    expected_snapshots: tuple[HardGateExpectedSnapshotSpec, ...] = Field(
        default_factory=tuple,
    )

    @model_validator(mode="after")
    def validate_evaluation_contract(self) -> "HardGateEvaluationContractSpec":
        """Keep evaluation-only labels and cohorts unique."""

        duplicate_labels = _duplicates(self.label_columns)
        if duplicate_labels:
            raise ValueError(f"label_columns must be unique: {duplicate_labels}")
        duplicate_cohorts = _duplicates(self.protected_cohorts)
        if duplicate_cohorts:
            raise ValueError(f"protected_cohorts must be unique: {duplicate_cohorts}")
        snapshot_ids = tuple(
            snapshot.snapshot_id for snapshot in self.expected_snapshots
        )
        duplicate_snapshots = _duplicates(snapshot_ids)
        if duplicate_snapshots:
            raise ValueError(
                f"expected snapshot IDs must be unique: {duplicate_snapshots}"
            )
        return self


class HardGateRuleSpec(SpecBaseModel):
    """Declare one named hard-gate rule and its auditable predicate."""

    rule_id: str = Field(pattern=_RULE_ID_PATTERN)
    title: str = Field(min_length=1)
    status: HardGateRuleStatus
    family: str = Field(min_length=1)
    action: HardGateRuleAction = "kill"
    required_columns: tuple[str, ...] = Field(
        min_length=1,
        json_schema_extra={"uniqueItems": True},
    )
    missing_value_policy: HardGateMissingValuePolicy | None = None
    predicate: HardGatePredicateSpec
    rationale: str = Field(min_length=1)
    collateral_policy: HardGateCollateralPolicySpec | None = None
    evidence_refs: tuple[str, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def validate_rule_contract(self) -> "HardGateRuleSpec":
        """Require rule metadata to match its predicate."""

        duplicate_columns = _duplicates(self.required_columns)
        if duplicate_columns:
            raise ValueError(f"required_columns must be unique: {duplicate_columns}")
        predicate_fields = set(self.predicate.referenced_fields())
        missing_required = sorted(predicate_fields - set(self.required_columns))
        if missing_required:
            raise ValueError(
                f"required_columns must include predicate fields: {missing_required}"
            )
        return self


class HardGateRuleSetSpec(IdentifiedSpec):
    """Declare a reusable, validated hard-gate rule set."""

    rule_set_id: HardGateRuleSetId
    status: DecisionStackStatus
    domain: str = Field(min_length=1)
    action_semantics: HardGateActionSemantics
    root_universe_ref: str = Field(min_length=1)
    default_missing_value_policy: HardGateMissingValuePolicy = "no_match"
    default_missing_column_policy: HardGateMissingColumnPolicy = "validation_error"
    input_contract: HardGateInputContractSpec
    output_contract: HardGateOutputContractSpec = Field(
        default_factory=HardGateOutputContractSpec
    )
    rules: tuple[HardGateRuleSpec, ...] = Field(min_length=1)
    evaluation_contract: HardGateEvaluationContractSpec | None = None

    @property
    def spec_id(self) -> str:
        """Return the hard-gate rule-set identifier."""

        return str(self.rule_set_id)

    @model_validator(mode="after")
    def validate_rule_set_contract(self) -> "HardGateRuleSetSpec":
        """Validate local rule IDs, columns, and action semantics."""

        rule_ids = tuple(rule.rule_id for rule in self.rules)
        duplicate_rule_ids = _duplicates(rule_ids)
        if duplicate_rule_ids:
            raise ValueError(f"rule IDs must be unique: {duplicate_rule_ids}")

        input_columns = set(self.input_contract.required_columns)
        forbidden_columns = set(self.input_contract.forbidden_decision_columns)
        for rule in self.rules:
            undeclared_columns = sorted(set(rule.required_columns) - input_columns)
            if undeclared_columns:
                raise ValueError(
                    f"rule '{rule.rule_id}' references undeclared input columns: "
                    f"{undeclared_columns}"
                )
            forbidden_rule_columns = sorted(
                set(rule.predicate.referenced_fields()) & forbidden_columns
            )
            if forbidden_rule_columns:
                raise ValueError(
                    f"rule '{rule.rule_id}' references forbidden decision columns: "
                    f"{forbidden_rule_columns}"
                )
            if (
                self.action_semantics == "diagnostic_flags_only"
                and rule.action == "kill"
            ):
                raise ValueError(
                    "diagnostic_flags_only rule sets cannot contain kill rules"
                )
        return self

    def output_columns(self) -> tuple[str, ...]:
        """Return all columns this rule-set materialization must emit."""

        return self.output_contract.output_columns_for_rules(
            tuple(rule.rule_id for rule in self.rules)
        )


def _duplicates(values: tuple[str, ...]) -> list[str]:
    """Return duplicate strings in stable sorted order."""

    return sorted({value for value in values if values.count(value) > 1})
