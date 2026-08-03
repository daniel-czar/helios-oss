"""Research-family authoring source models for generated ML lab specs."""

from __future__ import annotations

import re
from math import isclose
from typing import Literal

from pydantic import Field, model_validator

from dev.ml_lab.lib.specs.base import IdentifiedSpec, SpecBaseModel
from dev.ml_lab.lib.specs.common import TrainingPolicySpec
from dev.ml_lab.lib.specs.features import FeatureColumnSpec, PreprocessingPolicySpec
from dev.ml_lab.lib.specs.splits import SplitPartitionSpec
from dev.ml_lab.lib.types import JSONValue

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_]*$")
_TARGET_RECIPE_RE = re.compile(r"^(?P<prefix>[a-z0-9_]+)_v(?P<version>\d+)$")
_TEMPLATE_TOKEN = "{cutoff}"


def _validate_id(value: str, *, field_name: str) -> None:
    """Reject path-like or non-canonical identifiers before rendering."""

    if _ID_RE.fullmatch(value) is None:
        raise ValueError(
            f"{field_name} must contain only lowercase letters, digits, and underscores"
        )


def render_cutoff_template(template: str, *, cutoff_minutes: int) -> str:
    """Render the single supported research-family template token.

    Args:
        template: Source template containing zero or more ``{cutoff}`` tokens.
        cutoff_minutes: Cutoff minute value to substitute.

    Returns:
        str: The rendered template value.

    Raises:
        ValueError: If unsupported format braces remain after substitution.
    """

    rendered = template.replace(_TEMPLATE_TOKEN, str(cutoff_minutes))
    if "{" in rendered or "}" in rendered:
        raise ValueError(
            f"unsupported template token in {template!r}; only {_TEMPLATE_TOKEN} is supported"
        )
    return rendered


def target_field_for_recipe(target_recipe_id: str, *, cutoff_minutes: int) -> str:
    """Return the canonical cutoff field for a target recipe.

    Args:
        target_recipe_id: Versioned target recipe id, for example
            ``r_realizable_60s_v1``.
        cutoff_minutes: Cutoff minute value.

    Returns:
        str: The concrete target-field name.

    Raises:
        ValueError: If the target recipe id is not versioned.
    """

    match = _TARGET_RECIPE_RE.fullmatch(target_recipe_id)
    if match is None:
        raise ValueError("target_recipe_id must end with a version suffix like _v1")
    return f"{match.group('prefix')}_at_{cutoff_minutes}min"


class ResearchFamilySplitPartitionSpec(SplitPartitionSpec):
    """Describe a generated seeded split partition for a research family."""

    ratio: float = Field(gt=0.0, lt=1.0)


class ResearchFamilySplitProfileSpec(SpecBaseModel):
    """Describe the label-rooted split sibling generated for a family."""

    split_id: str
    title: str
    seed: int
    partitions: list[ResearchFamilySplitPartitionSpec] = Field(min_length=1)
    label_view_id: str
    stratify_fields: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_split_profile(self) -> "ResearchFamilySplitProfileSpec":
        """Require canonical generated identifiers."""

        _validate_id(self.split_id, field_name="split_id")
        total_ratio = sum(partition.ratio for partition in self.partitions)
        if not isclose(total_ratio, 1.0, rel_tol=0.0, abs_tol=1e-9):
            raise ValueError(
                "research-family split_profile partition ratios must sum to 1.0"
            )
        return self


class ResearchFamilyFeatureProfileSpec(SpecBaseModel):
    """Describe one generated feature-frame profile across cutoffs."""

    profile_id: str
    feature_frame_id_template: str
    title_template: str
    aggregation_windows: list[str] = Field(default_factory=list)
    feature_columns: list[FeatureColumnSpec] = Field(min_length=1)
    preprocessing: PreprocessingPolicySpec = Field(
        default_factory=PreprocessingPolicySpec
    )

    @model_validator(mode="after")
    def validate_feature_profile(self) -> "ResearchFamilyFeatureProfileSpec":
        """Require cutoff-visible generated feature ids."""

        _validate_id(self.profile_id, field_name="profile_id")
        if _TEMPLATE_TOKEN not in self.feature_frame_id_template:
            raise ValueError("feature_frame_id_template must include {cutoff}")
        return self


class ResearchFamilyTaskProfileSpec(SpecBaseModel):
    """Describe one generated supervised task profile across cutoffs."""

    profile_id: str
    task_id_template: str
    title_template: str
    framing: Literal["discriminator", "estimator", "anomaly_screen"]
    supervision_mode: Literal["supervised", "weakly_supervised", "unsupervised"]
    label_role: Literal["target", "filter", "auxiliary", "none"]
    target_kind: Literal["binary", "multiclass", "regression", "ranking"]
    target_field_template: str
    target_definition_template: str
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

    @model_validator(mode="after")
    def validate_task_profile(self) -> "ResearchFamilyTaskProfileSpec":
        """Require cutoff-visible generated task ids and fields."""

        _validate_id(self.profile_id, field_name="profile_id")
        if _TEMPLATE_TOKEN not in self.task_id_template:
            raise ValueError("task_id_template must include {cutoff}")
        if _TEMPLATE_TOKEN not in self.target_field_template:
            raise ValueError("target_field_template must include {cutoff}")
        return self


class ResearchFamilyPipelineProfileSpec(SpecBaseModel):
    """Describe one generated single-stage pipeline profile across cutoffs."""

    profile_id: str
    pipeline_id_template: str
    title_template: str
    feature_profile_id: str
    task_profile_id: str
    model_id: str
    prediction_stage_id: str = "buy_stage"
    output_head_id: str = "buy_binary"
    decision_stage_id: str = "final_decision"
    evaluator_stage_id: str = "end_to_end_eval"
    decision_threshold_ge: float = 0.5
    training_policy: TrainingPolicySpec

    @model_validator(mode="after")
    def validate_pipeline_profile(self) -> "ResearchFamilyPipelineProfileSpec":
        """Require cutoff-visible generated pipeline ids."""

        _validate_id(self.profile_id, field_name="profile_id")
        if _TEMPLATE_TOKEN not in self.pipeline_id_template:
            raise ValueError("pipeline_id_template must include {cutoff}")
        for field_name in (
            "prediction_stage_id",
            "output_head_id",
            "decision_stage_id",
            "evaluator_stage_id",
        ):
            _validate_id(str(getattr(self, field_name)), field_name=field_name)
        return self


class ResearchFamilyKMeansProfileSpec(SpecBaseModel):
    """Describe one generated K-means reference pipeline profile across cutoffs."""

    profile_id: str
    pipeline_id_template: str
    title_template: str
    feature_profile_id: str
    task_profile_id: str
    model_id: str
    prediction_stage_id: str = "buy_stage"
    output_head_id: str = "buy_binary"
    evaluator_stage_id: str = "kmeans_eval"
    pipeline_evaluator_stage_id: str = "pipeline_eval"
    transform_id_template: str
    input_columns: list[str] = Field(min_length=1)
    params: dict[str, JSONValue] = Field(default_factory=dict)
    nearest_distance_column: str = "kmeans_nearest_distance"
    margin_column: str | None = "kmeans_margin"
    centroid_distance_prefix: str | None = "kmeans_centroid_dist"
    cluster_label_column: str = "kmeans_cluster_id"
    overlay_label_field: str
    sidecar_sink: Literal["run_local", "stage_evaluator_only"] = "stage_evaluator_only"
    training_policy: TrainingPolicySpec
    evaluation_metrics: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_kmeans_profile(self) -> "ResearchFamilyKMeansProfileSpec":
        """Require cutoff-visible generated K-means pipeline ids."""

        _validate_id(self.profile_id, field_name="profile_id")
        if _TEMPLATE_TOKEN not in self.pipeline_id_template:
            raise ValueError("kmeans pipeline_id_template must include {cutoff}")
        if _TEMPLATE_TOKEN not in self.transform_id_template:
            raise ValueError("kmeans transform_id_template must include {cutoff}")
        for field_name in (
            "prediction_stage_id",
            "output_head_id",
            "evaluator_stage_id",
            "pipeline_evaluator_stage_id",
            "overlay_label_field",
            "nearest_distance_column",
            "cluster_label_column",
        ):
            _validate_id(str(getattr(self, field_name)), field_name=field_name)
        if self.margin_column is not None:
            _validate_id(self.margin_column, field_name="margin_column")
        if self.centroid_distance_prefix is not None:
            _validate_id(
                self.centroid_distance_prefix,
                field_name="centroid_distance_prefix",
            )
        if len(self.input_columns) != len(set(self.input_columns)):
            raise ValueError("kmeans input_columns must be unique")
        output_names = [self.nearest_distance_column, self.cluster_label_column]
        if self.margin_column is not None:
            output_names.append(self.margin_column)
        if self.centroid_distance_prefix is not None:
            output_names.append(self.centroid_distance_prefix)
        if len(output_names) != len(set(output_names)):
            raise ValueError("kmeans output column names must be unique")
        return self


class ResearchFamilySpec(IdentifiedSpec):
    """Describe one non-loaded research family source."""

    family_id: str
    renderer_id: Literal["research_family_renderer_v1"] = "research_family_renderer_v1"
    dataset_id: str
    export_id: str
    label_view_id: str
    target_recipe_id: str
    base_representation_id: str
    cutoff_minutes: list[int] = Field(
        min_length=1,
        json_schema_extra={"uniqueItems": True},
    )
    split_profile: ResearchFamilySplitProfileSpec
    feature_profiles: list[ResearchFamilyFeatureProfileSpec] = Field(min_length=1)
    task_profiles: list[ResearchFamilyTaskProfileSpec] = Field(min_length=1)
    pipeline_profiles: list[ResearchFamilyPipelineProfileSpec] = Field(min_length=1)
    kmeans_profiles: list[ResearchFamilyKMeansProfileSpec] = Field(default_factory=list)

    @property
    def spec_id(self) -> str:
        """Return the family identifier."""

        return self.family_id

    @model_validator(mode="after")
    def validate_family_contract(self) -> "ResearchFamilySpec":
        """Keep family sources narrow, deterministic, and cutoff-honest."""

        _validate_id(self.family_id, field_name="family_id")
        if self.cutoff_minutes != sorted(set(self.cutoff_minutes)):
            raise ValueError("cutoff_minutes must be unique and sorted ascending")
        if self.split_profile.label_view_id != self.label_view_id:
            raise ValueError(
                "split_profile.label_view_id must match the family label_view_id"
            )

        feature_profile_ids = [profile.profile_id for profile in self.feature_profiles]
        if len(feature_profile_ids) != len(set(feature_profile_ids)):
            raise ValueError("feature profile ids must be unique")
        task_profile_ids = [profile.profile_id for profile in self.task_profiles]
        if len(task_profile_ids) != len(set(task_profile_ids)):
            raise ValueError("task profile ids must be unique")
        pipeline_profile_ids = [
            profile.profile_id for profile in self.pipeline_profiles
        ]
        if len(pipeline_profile_ids) != len(set(pipeline_profile_ids)):
            raise ValueError("pipeline profile ids must be unique")
        kmeans_profile_ids = [profile.profile_id for profile in self.kmeans_profiles]
        if len(kmeans_profile_ids) != len(set(kmeans_profile_ids)):
            raise ValueError("kmeans profile ids must be unique")

        feature_profile_id_set = set(feature_profile_ids)
        task_profile_id_set = set(task_profile_ids)
        for profile in self.pipeline_profiles:
            if profile.feature_profile_id not in feature_profile_id_set:
                raise ValueError(
                    f"pipeline profile '{profile.profile_id}' references missing feature profile "
                    f"'{profile.feature_profile_id}'"
                )
            if profile.task_profile_id not in task_profile_id_set:
                raise ValueError(
                    f"pipeline profile '{profile.profile_id}' references missing task profile "
                    f"'{profile.task_profile_id}'"
                )
        for profile in self.kmeans_profiles:
            if profile.feature_profile_id not in feature_profile_id_set:
                raise ValueError(
                    f"kmeans profile '{profile.profile_id}' references missing feature profile "
                    f"'{profile.feature_profile_id}'"
                )
            if profile.task_profile_id not in task_profile_id_set:
                raise ValueError(
                    f"kmeans profile '{profile.profile_id}' references missing task profile "
                    f"'{profile.task_profile_id}'"
                )

        for feature_profile in self.feature_profiles:
            invalid_sources = sorted(
                {
                    column.source
                    for column in feature_profile.feature_columns
                    if column.source != self.base_representation_id
                }
            )
            if invalid_sources:
                raise ValueError(
                    "feature columns must use base_representation_id as their source: "
                    f"{invalid_sources}"
                )

        rendered_ids: list[str] = [self.split_profile.split_id]
        for cutoff in self.cutoff_minutes:
            expected_target_field = target_field_for_recipe(
                self.target_recipe_id,
                cutoff_minutes=cutoff,
            )
            for task_profile in self.task_profiles:
                target_field = render_cutoff_template(
                    task_profile.target_field_template,
                    cutoff_minutes=cutoff,
                )
                if target_field != expected_target_field:
                    raise ValueError(
                        "task target_field_template must render to the canonical "
                        f"target recipe field '{expected_target_field}'"
                    )
                rendered_ids.append(
                    render_cutoff_template(
                        task_profile.task_id_template,
                        cutoff_minutes=cutoff,
                    )
                )
            for feature_profile in self.feature_profiles:
                rendered_ids.append(
                    render_cutoff_template(
                        feature_profile.feature_frame_id_template,
                        cutoff_minutes=cutoff,
                    )
                )
            for pipeline_profile in self.pipeline_profiles:
                rendered_ids.append(
                    render_cutoff_template(
                        pipeline_profile.pipeline_id_template,
                        cutoff_minutes=cutoff,
                    )
                )
            for kmeans_profile in self.kmeans_profiles:
                rendered_ids.append(
                    render_cutoff_template(
                        kmeans_profile.pipeline_id_template,
                        cutoff_minutes=cutoff,
                    )
                )

        for rendered_id in rendered_ids:
            _validate_id(rendered_id, field_name="rendered id")
        if len(rendered_ids) != len(set(rendered_ids)):
            raise ValueError("rendered spec ids must be unique")
        return self
