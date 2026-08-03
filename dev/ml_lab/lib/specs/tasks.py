"""Task spec models for the ML lab workspace."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from dev.ml_lab.lib.specs.base import IdentifiedSpec
from dev.ml_lab.lib.specs.common import PredictionHeadSpec


class TaskSpec(IdentifiedSpec):
    """Describe one ML task contract."""

    task_id: str
    framing: Literal["discriminator", "estimator", "anomaly_screen"]
    supervision_mode: Literal["supervised", "weakly_supervised", "unsupervised"]
    label_role: Literal["target", "filter", "auxiliary", "none"]
    target_kind: Literal["binary", "multiclass", "regression", "ranking"]
    label_view_id: str | None = None
    label_fields: list[str] = Field(default_factory=list)
    target_field: str | None = None
    target_definition: str | None = None
    cutoff_minutes: int | None = Field(default=None, ge=1)
    default_output_kind: Literal[
        "binary_score",
        "multiclass_distribution",
        "regression_value",
        "rank_score",
        "anomaly_score",
        "prediction_set",
    ]
    primary_metric: str
    evaluation_metrics: list[str] = Field(min_length=1)
    prevalence_interpretation: Literal["enriched_dataset", "rebased_live", "none"] = (
        "enriched_dataset"
    )

    @property
    def spec_id(self) -> str:
        """Return the task identifier."""

        return self.task_id

    @model_validator(mode="after")
    def validate_supervision_contract(self) -> "TaskSpec":
        """Ensure label usage matches the declared supervision mode."""

        if self.supervision_mode == "unsupervised":
            if self.label_role not in {"none", "auxiliary"}:
                raise ValueError(
                    "unsupervised tasks may only use label_role 'none' or 'auxiliary'"
                )
            if self.label_fields and self.label_role == "none":
                raise ValueError(
                    "unsupervised tasks with label_role 'none' cannot declare label_fields"
                )
        if self.label_role != "none" and self.supervision_mode != "unsupervised":
            if self.label_view_id is None:
                raise ValueError(
                    "supervised or weakly supervised tasks that consume labels need label_view_id"
                )
            if not self.label_fields:
                raise ValueError(
                    "supervised or weakly supervised tasks that consume labels need label_fields"
                )
            if self.label_role == "target":
                if self.target_field is None:
                    raise ValueError("target label_role tasks need target_field")
                if self.target_field not in self.label_fields:
                    raise ValueError("target_field must be included in label_fields")
        return self


class TaskBundleSpec(IdentifiedSpec):
    """Describe a small multi-head task bundle."""

    task_bundle_id: str
    task_ids: list[str] = Field(min_length=1)
    heads: list[PredictionHeadSpec] = Field(min_length=1)

    @property
    def spec_id(self) -> str:
        """Return the task-bundle identifier."""

        return self.task_bundle_id
