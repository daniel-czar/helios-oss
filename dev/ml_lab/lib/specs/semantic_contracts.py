"""Semantic component and feature contract specs for ML lab sidecars."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from dev.ml_lab.lib.specs.base import IdentifiedSpec, SpecBaseModel
from dev.ml_lab.lib.specs.common import SemanticPackageabilityCheckResult
from dev.ml_lab.lib.types import (
    DecisionPower,
    DecisionStackStatus,
    FeatureTimeClass,
    FitTimeLabelDependency,
    FitUniverse,
    FoldSafety,
    FunnelPosition,
    RequiredPackageKind,
    ScoreUniverse,
    ScoredRowDependency,
    SemanticComponentId,
    SemanticComponentRole,
    SemanticContractId,
    SemanticFeatureRole,
    SemanticOutputKind,
    SemanticPackageability,
    SidecarMaterializationMode,
    SidecarRecipeId,
    SidecarStateRole,
)

_BLOCKING_PACKAGEABILITIES = frozenset(
    {"unknown", "forbidden", "diagnostic_only", "packageable_if_scorer_exists"}
)
_FRESH_PACKAGEABLE_MODES = frozenset({"heldout_safe_transform", "fresh_transform"})


class SemanticComponentContract(SpecBaseModel):
    """Classify one component's decision-system role and packageability."""

    component_id: SemanticComponentId
    component_name: str = Field(min_length=1)
    component_role: SemanticComponentRole
    funnel_position: FunnelPosition
    decision_power: DecisionPower
    fit_universe: FitUniverse
    score_universe: ScoreUniverse
    learned_state_role: SidecarStateRole | Literal["none"] = "none"
    score_materialization_mode: SidecarMaterializationMode | Literal["none"] = "none"
    output_kind: SemanticOutputKind
    promotion_status: DecisionStackStatus
    packageability_check: SemanticPackageabilityCheckResult
    mechanical_contract_ref: str | None = None
    sidecar_recipe_id: SidecarRecipeId | None = None
    source_refs: tuple[str, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def validate_component_packageability(self) -> "SemanticComponentContract":
        """Fail closed on component lifecycle modes that cannot score fresh rows."""

        if not _claims_packageability(self.packageability_check.packageability):
            return self
        if (
            self.score_materialization_mode != "none"
            and self.score_materialization_mode
            not in {*_FRESH_PACKAGEABLE_MODES, "train_oof"}
        ):
            raise ValueError(
                "packageable components require a heldout-safe or fresh "
                "materialization mode"
            )
        return self


class SemanticFeatureContract(SpecBaseModel):
    """Classify one reusable feature or sidecar output column."""

    feature_name: str = Field(min_length=1)
    source_component_id: SemanticComponentId
    feature_role: SemanticFeatureRole
    feature_time_class: FeatureTimeClass
    score_time_available: bool
    fit_time_label_dependency: FitTimeLabelDependency
    scored_row_label_dependency: ScoredRowDependency
    scored_row_future_dependency: ScoredRowDependency
    fold_safety: FoldSafety
    learned_state_role: SidecarStateRole | Literal["none"] = "none"
    score_materialization_mode: SidecarMaterializationMode | Literal["none"] = "none"
    pull_e_packageability: SemanticPackageability
    live_packageability: SemanticPackageability
    required_package_kind: RequiredPackageKind = "none"
    analysis_only: bool = False
    mechanical_contract_ref: str | None = None
    sidecar_recipe_id: SidecarRecipeId | None = None
    reason: str = Field(min_length=1)
    source_refs: tuple[str, ...] = Field(default_factory=tuple)

    @model_validator(mode="before")
    @classmethod
    def reject_old_conditional_packageability(cls, data: object) -> object:
        """Reject the pre-V1 conditional packageability phrase."""

        if isinstance(data, dict):
            for field_name in ("pull_e_packageability", "live_packageability"):
                if data.get(field_name) == "packageable_if_reference_package_exists":
                    raise ValueError(
                        "packageable_if_reference_package_exists is not V1; use "
                        "packageable_if_scorer_exists with required_package_kind"
                    )
        return data

    @model_validator(mode="after")
    def validate_semantic_permissions(self) -> "SemanticFeatureContract":
        """Fail closed on target leakage and fresh-scoring permission hazards."""

        diagnostic_only = (
            self.pull_e_packageability == "diagnostic_only"
            and self.live_packageability == "diagnostic_only"
        )
        if (
            self.feature_time_class == "posthoc_diagnostic"
            and self.score_time_available
            and not self.analysis_only
            and not diagnostic_only
        ):
            raise ValueError(
                "posthoc_diagnostic features are score-time available only for "
                "explicit analysis-only or diagnostic-only contracts"
            )
        if self.feature_time_class == "forbidden_target" and self.score_time_available:
            raise ValueError(
                "forbidden_target features must not be score-time available"
            )
        if self.feature_time_class in {"posthoc_diagnostic", "forbidden_target"}:
            self._require_not_packageable(
                "post-hoc or forbidden-target features cannot be packageable"
            )

        if self.scored_row_label_dependency == "forbidden":
            if _claims_packageability(self.pull_e_packageability):
                raise ValueError(
                    "scored-row label dependency blocks Pull E packageability"
                )
            if _claims_packageability(self.live_packageability):
                raise ValueError(
                    "scored-row label dependency blocks live packageability"
                )
        if self.scored_row_future_dependency == "forbidden":
            if _claims_packageability(self.pull_e_packageability):
                raise ValueError(
                    "scored-row future dependency blocks Pull E packageability"
                )
            if _claims_packageability(self.live_packageability):
                raise ValueError(
                    "scored-row future dependency blocks live packageability"
                )

        if (
            self.pull_e_packageability == "packageable_if_scorer_exists"
            or self.live_packageability == "packageable_if_scorer_exists"
        ) and self.required_package_kind == "none":
            raise ValueError(
                "packageable_if_scorer_exists requires required_package_kind"
            )
        if (
            self.pull_e_packageability == "packageable"
            and self.live_packageability == "packageable"
            and self.required_package_kind != "none"
        ):
            raise ValueError("packageable features must not require a missing package")

        direct_packageable = (
            self.pull_e_packageability == "packageable"
            or self.live_packageability == "packageable"
        )
        any_packageability_claim = _claims_packageability(
            self.pull_e_packageability
        ) or _claims_packageability(self.live_packageability)
        if direct_packageable and self.score_materialization_mode == "train_oof":
            raise ValueError("train_oof outputs cannot be fresh packageable")
        if direct_packageable and self.learned_state_role == "fold_local_oof":
            raise ValueError("fold_local_oof outputs cannot be fresh packageable")
        if (
            any_packageability_claim
            and self.score_materialization_mode != "none"
            and self.score_materialization_mode
            not in {*_FRESH_PACKAGEABLE_MODES, "train_oof"}
        ):
            raise ValueError(
                "packageable features require a heldout-safe or fresh "
                "materialization mode"
            )
        return self

    def _require_not_packageable(self, message: str) -> None:
        """Reject feature-time classes that claim fresh packageability."""

        if _claims_packageability(self.pull_e_packageability) or _claims_packageability(
            self.live_packageability
        ):
            raise ValueError(message)

    @property
    def blocks_packageability(self) -> bool:
        """Return whether either fresh packageability field blocks P4 pass."""

        return (
            self.pull_e_packageability in _BLOCKING_PACKAGEABILITIES
            or self.live_packageability in _BLOCKING_PACKAGEABILITIES
        )


def _claims_packageability(packageability: SemanticPackageability) -> bool:
    """Return whether a semantic field claims direct or conditional packageability."""

    return packageability in {"packageable", "packageable_if_scorer_exists"}


class SemanticContractSpec(IdentifiedSpec):
    """Describe semantic permissions for components and their output columns."""

    semantic_contract_id: SemanticContractId
    contract_name: str | None = None
    status: DecisionStackStatus
    components: tuple[SemanticComponentContract, ...] = Field(min_length=1)
    features: tuple[SemanticFeatureContract, ...] = Field(default_factory=tuple)
    reason: str | None = None
    source_refs: tuple[str, ...] = Field(default_factory=tuple)

    @property
    def spec_id(self) -> str:
        """Return the semantic contract identifier."""

        return str(self.semantic_contract_id)

    @model_validator(mode="after")
    def validate_local_uniqueness(self) -> "SemanticContractSpec":
        """Require stable local component and feature identifiers."""

        component_ids = tuple(
            str(component.component_id) for component in self.components
        )
        duplicate_component_ids = _duplicates(component_ids)
        if duplicate_component_ids:
            raise ValueError(f"duplicate component IDs: {duplicate_component_ids}")

        feature_names = tuple(feature.feature_name for feature in self.features)
        duplicate_feature_names = _duplicates(feature_names)
        if duplicate_feature_names:
            raise ValueError(f"duplicate feature names: {duplicate_feature_names}")
        return self


def _duplicates(values: tuple[str, ...]) -> list[str]:
    """Return duplicate strings in stable sorted order."""

    return sorted({value for value in values if values.count(value) > 1})
