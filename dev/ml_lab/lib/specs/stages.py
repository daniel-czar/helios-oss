"""Pipeline-stage models for the ML lab workspace."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from dev.ml_lab.lib.specs.base import SpecBaseModel
from dev.ml_lab.lib.specs.common import (
    HeadRef,
    PredictionHeadSpec,
    ReportPolicySpec,
    TrainingPolicySpec,
)
from dev.ml_lab.lib.specs.decisions import DecisionPolicySpec
from dev.ml_lab.lib.specs.ensembles import EnsemblePolicySpec
from dev.ml_lab.lib.specs.relational import RelationalRuntimeFeatureSpec


class StageNodeBase(SpecBaseModel):
    """Common fields shared by all pipeline nodes."""

    id: str
    depends_on: list[str] = Field(default_factory=list)
    description: str | None = None


class PredictionStageSpec(StageNodeBase):
    """Describe one predictive stage."""

    kind: Literal["prediction_stage"]
    feature_frame_id: str
    model_id: str
    output_heads: list[PredictionHeadSpec] = Field(min_length=1)
    training_policy: TrainingPolicySpec = Field(
        default_factory=lambda: TrainingPolicySpec(mode="full_fit")
    )
    relational_runtime_features: list[RelationalRuntimeFeatureSpec] = Field(
        default_factory=list
    )


class DecisionStageSpec(StageNodeBase):
    """Describe one typed decision stage."""

    kind: Literal["decision_stage"]
    policy: DecisionPolicySpec


class EnsembleStageSpec(StageNodeBase):
    """Describe one narrow compatible-head ensemble stage."""

    kind: Literal["ensemble_stage"]
    inputs: list[HeadRef] = Field(min_length=1)
    policy: EnsemblePolicySpec
    output_head: PredictionHeadSpec


class StageEvaluatorSpec(StageNodeBase):
    """Describe optional stage-specific diagnostics."""

    kind: Literal["stage_evaluator"]
    target_stage_id: str
    label_view_id: str | None = None
    metrics: list[str] = Field(default_factory=list)


class PipelineEvaluatorSpec(StageNodeBase):
    """Describe end-to-end pipeline reporting."""

    kind: Literal["pipeline_evaluator"]
    report_policy: ReportPolicySpec = Field(default_factory=ReportPolicySpec)


StageNodeSpec = Annotated[
    PredictionStageSpec
    | DecisionStageSpec
    | EnsembleStageSpec
    | StageEvaluatorSpec
    | PipelineEvaluatorSpec,
    Field(discriminator="kind"),
]
