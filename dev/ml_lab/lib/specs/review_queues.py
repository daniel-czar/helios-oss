"""Review queue spec models for the ML lab workspace."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from dev.ml_lab.lib.specs.base import IdentifiedSpec, SpecBaseModel
from dev.ml_lab.lib.types import JSONValue


class SelectionRuleSpec(SpecBaseModel):
    """Describe one review-queue selection predicate."""

    field: str
    operator: Literal["eq", "ne", "gt", "ge", "lt", "le", "in"]
    value: JSONValue


class SortRuleSpec(SpecBaseModel):
    """Describe one review-queue ordering clause."""

    field: str
    direction: Literal["asc", "desc"] = "desc"


ReviewQueueEvidencePolicy = Literal["linked_bundle_if_available"]


class ReviewQueueSpec(IdentifiedSpec):
    """Describe a human review queue contract."""

    review_queue_id: str
    dataset_id: str
    label_view_id: str
    selection: list[SelectionRuleSpec] = Field(default_factory=list)
    priority_order: list[SortRuleSpec] = Field(default_factory=list)
    evidence_policy: ReviewQueueEvidencePolicy = "linked_bundle_if_available"
    summary_fields: list[str] = Field(default_factory=list)

    @property
    def spec_id(self) -> str:
        """Return the review-queue identifier."""

        return self.review_queue_id
