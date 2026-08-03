"""Decision-policy models for the ML lab workspace."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, model_validator

from dev.ml_lab.lib.specs.base import SpecBaseModel
from dev.ml_lab.lib.specs.common import HeadRef


class ThresholdPolicySpec(SpecBaseModel):
    """Threshold a single input head."""

    type: Literal["threshold"]
    input_head: HeadRef
    field: str
    ge: float | None = None
    gt: float | None = None
    le: float | None = None
    lt: float | None = None

    @model_validator(mode="after")
    def validate_bounds(self) -> "ThresholdPolicySpec":
        """Require at least one threshold bound."""

        if all(bound is None for bound in (self.ge, self.gt, self.le, self.lt)):
            raise ValueError("threshold policy requires at least one bound")
        return self


class TopKPolicySpec(SpecBaseModel):
    """Select the top K rows from one input head."""

    type: Literal["top_k"]
    input_head: HeadRef
    field: str
    k: int = Field(ge=1)


class BudgetPolicySpec(SpecBaseModel):
    """Select rows from one input head within a budget."""

    type: Literal["budget"]
    input_head: HeadRef
    field: str
    budget_limit: float = Field(gt=0)


class RulePolicySpec(SpecBaseModel):
    """Carry a deferred rule expression without runtime execution semantics."""

    type: Literal["rule"]
    input_head: HeadRef
    expression: str


DecisionPolicySpec = Annotated[
    ThresholdPolicySpec | TopKPolicySpec | BudgetPolicySpec | RulePolicySpec,
    Field(discriminator="type"),
]
