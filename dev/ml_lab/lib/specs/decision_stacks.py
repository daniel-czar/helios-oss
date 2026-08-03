"""Decision-stack contract specs for ML lab semantic packageability."""

from __future__ import annotations

from pydantic import Field, model_validator

from dev.ml_lab.lib.specs.base import IdentifiedSpec, SpecBaseModel
from dev.ml_lab.lib.specs.common import (
    DenominatorAccountingContract,
    StackRoutePolicy,
)
from dev.ml_lab.lib.types import (
    ConsumesPopulation,
    DecisionStackId,
    DecisionStackStatus,
    DenominatorAccountingMode,
    SemanticComponentId,
    StackOutputKind,
    StackStageKind,
    StageId,
    TerminalRoute,
)


class StackFinalOutputsContract(SpecBaseModel):
    """Declare final stack outputs and required denominator reports."""

    selected_route: str = Field(min_length=1)
    terminal_routes: tuple[TerminalRoute, ...] = Field(min_length=1)
    required_reports: tuple[
        str,
        ...,
    ] = Field(min_length=1)
    output_columns: tuple[str, ...] = Field(default_factory=tuple)


class StackStageContract(SpecBaseModel):
    """Describe one stage in a decision-stack semantic overlay."""

    stage_id: StageId
    component_id: SemanticComponentId
    stage_kind: StackStageKind
    consumes_population: ConsumesPopulation
    consumes_route: str | None = None
    required_input_columns: tuple[str, ...] = Field(default_factory=tuple)
    emitted_columns: tuple[str, ...] = Field(default_factory=tuple)
    hard_gate_rule_set_refs: tuple[str, ...] = Field(
        default_factory=tuple,
        json_schema_extra={"uniqueItems": True},
    )
    route_policy: StackRoutePolicy
    denominator_accounting: DenominatorAccountingContract
    terminal_reason_column: str | None = None

    @model_validator(mode="after")
    def validate_stage_contract(self) -> "StackStageContract":
        """Require named routes and stable stage column sets."""

        if self.consumes_population == "named_route" and self.consumes_route is None:
            raise ValueError("named_route stages require consumes_route")
        if (
            self.consumes_population != "named_route"
            and self.consumes_route is not None
        ):
            raise ValueError("consumes_route is valid only for named_route stages")

        duplicate_required_inputs = _duplicates(self.required_input_columns)
        if duplicate_required_inputs:
            raise ValueError(
                f"required_input_columns must be unique: {duplicate_required_inputs}"
            )
        duplicate_emitted_columns = _duplicates(self.emitted_columns)
        if duplicate_emitted_columns:
            raise ValueError(
                f"emitted_columns must be unique: {duplicate_emitted_columns}"
            )
        duplicate_rule_set_refs = _duplicates(self.hard_gate_rule_set_refs)
        if duplicate_rule_set_refs:
            raise ValueError(
                f"hard_gate_rule_set_refs must be unique: {duplicate_rule_set_refs}"
            )
        if self.hard_gate_rule_set_refs and self.stage_kind != "hard_gate":
            raise ValueError(
                "hard_gate_rule_set_refs are valid only for hard_gate stages"
            )
        return self


class DecisionStackContract(IdentifiedSpec):
    """Describe decision-stack routing, terminal outcomes, and denominator rules."""

    decision_stack_id: DecisionStackId
    stack_name: str = Field(min_length=1)
    stack_status: DecisionStackStatus
    root_universe_ref: str = Field(min_length=1)
    root_row_count_contract: DenominatorAccountingMode = "preserve_full_denominator"
    root_input_columns: tuple[str, ...] = Field(default_factory=tuple)
    stack_output_kind: StackOutputKind
    stages: tuple[StackStageContract, ...] = Field(min_length=1)
    final_outputs: StackFinalOutputsContract

    @property
    def spec_id(self) -> str:
        """Return the decision-stack identifier."""

        return str(self.decision_stack_id)

    @model_validator(mode="after")
    def validate_local_stack_contract(self) -> "DecisionStackContract":
        """Require local stage and root-input identifiers to be unique."""

        stage_ids = tuple(str(stage.stage_id) for stage in self.stages)
        duplicate_stage_ids = _duplicates(stage_ids)
        if duplicate_stage_ids:
            raise ValueError(f"duplicate stage IDs: {duplicate_stage_ids}")

        duplicate_root_inputs = _duplicates(self.root_input_columns)
        if duplicate_root_inputs:
            raise ValueError(
                f"root_input_columns must be unique: {duplicate_root_inputs}"
            )
        return self


def _duplicates(values: tuple[str, ...]) -> list[str]:
    """Return duplicate strings in stable sorted order."""

    return sorted({value for value in values if values.count(value) > 1})
