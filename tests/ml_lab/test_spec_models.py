"""Tests for ML lab spec model validation."""

from __future__ import annotations

from typing import get_args

import pytest
from pydantic import ValidationError

from dev.ml_lab.lib.constants import (
    CONSUMES_POPULATIONS,
    DENOMINATOR_ACCOUNTING_MODES,
    DECISION_STACK_STATUSES,
    DECISION_POWERS,
    FEATURE_TIME_CLASSES,
    FIT_TIME_LABEL_DEPENDENCIES,
    FIT_UNIVERSES,
    FOLD_SAFETIES,
    FUNNEL_POSITIONS,
    HARD_GATE_ACTION_SEMANTICS,
    HARD_GATE_MISSING_COLUMN_POLICIES,
    HARD_GATE_MISSING_VALUE_POLICIES,
    HARD_GATE_PREDICATE_OPERATORS,
    HARD_GATE_RULE_ACTIONS,
    HARD_GATE_RULE_STATUSES,
    LABEL_AVAILABILITY_POLICIES,
    PACKAGE_VALIDATION_STATUSES,
    REQUIRED_PACKAGE_KINDS,
    ROUTE_CONDITION_OPERATORS,
    SCORED_ROW_DEPENDENCIES,
    SCORE_UNIVERSES,
    SEMANTIC_COMPONENT_ROLES,
    SEMANTIC_FEATURE_ROLES,
    SEMANTIC_OUTPUT_KINDS,
    SEMANTIC_PACKAGEABILITIES,
    SIDECAR_MATERIALIZATION_MODES,
    SIDECAR_PROMOTION_STATUSES,
    SIDECAR_STATE_ROLES,
    STACK_OUTPUT_KINDS,
    STACK_ROUTE_OUTCOMES,
    STACK_STAGE_KINDS,
    TARGET_DEPENDENCIES,
    TERMINAL_ROUTES,
    TRAIN_ELIGIBILITY_STATUSES,
)
from dev.ml_lab.lib.specs.datasets import DatasetSpec
from dev.ml_lab.lib.specs.features import FeatureSpec
from dev.ml_lab.lib.specs.filtered_universes import FilteredUniverseSpec
from dev.ml_lab.lib.specs.hard_gate_rule_sets import HardGateRuleSetSpec
from dev.ml_lab.lib.specs.labels import LabelSpec
from dev.ml_lab.lib.specs.label_sources import LabelSourceSpec
from dev.ml_lab.lib.specs.common import (
    DenominatorAccountingContract,
    OutputColumnDescriptor,
    RouteConditionSpec,
    SemanticPackageabilityCheckResult,
    SidecarCorpusRef,
    SidecarStateRef,
    SidecarStateSetRef,
    StackRoutePolicy,
    TargetAccessAudit,
    TrainEligibilityRef,
    TrainingPolicySpec,
)
from dev.ml_lab.lib.specs.decisions import ThresholdPolicySpec
from dev.ml_lab.lib.specs.pipelines import PipelineSpec
from dev.ml_lab.lib.specs.research_families import ResearchFamilySpec
from dev.ml_lab.lib.specs.relational import (
    RelationalOutputColumnSpec,
    RelationalRuntimeFeatureSpec,
    RelationalSidecarSpec,
)
from dev.ml_lab.lib.specs.sidecar_recipes import SidecarRecipeSpec
from dev.ml_lab.lib.specs.splits import SplitSpec
from dev.ml_lab.lib.specs.stages import DecisionStageSpec, PredictionStageSpec
from dev.ml_lab.lib.specs.targets import TargetRecipeSpec
from dev.ml_lab.lib.specs.tasks import TaskSpec
from dev.ml_lab.lib.specs.timing_profiles import FreshPumpSwapTimingProfileSourceSpec
from dev.ml_lab.lib.types import (
    ArtifactKind,
    ConsumesPopulation,
    DenominatorAccountingMode,
    DecisionStackStatus,
    DecisionPower,
    FeatureTimeClass,
    FitTimeLabelDependency,
    FitUniverse,
    FoldSafety,
    FunnelPosition,
    HardGateActionSemantics,
    HardGateMissingColumnPolicy,
    HardGateMissingValuePolicy,
    HardGatePredicateOperator,
    HardGateRuleAction,
    HardGateRuleStatus,
    LabelAvailabilityPolicy,
    PackageValidationStatus,
    RequiredPackageKind,
    RouteConditionOperator,
    ScoreUniverse,
    ScoredRowDependency,
    SemanticComponentRole,
    SemanticFeatureRole,
    SemanticOutputKind,
    SemanticPackageability,
    SidecarMaterializationMode,
    SidecarPromotionStatus,
    SidecarStateRole,
    StackOutputKind,
    StackRouteOutcome,
    StackStageKind,
    TargetDependency,
    TerminalRoute,
    TrainEligibilityStatus,
)


def test_oof_training_requires_split_count() -> None:
    """OOF training should require an explicit split count."""

    with pytest.raises(ValidationError):
        TrainingPolicySpec(mode="oof_kfold")


def test_training_policy_accepts_balanced_column_sample_weighting() -> None:
    """Training policies should allow honest class and source-row weighting."""

    policy = TrainingPolicySpec.model_validate(
        {
            "mode": "full_fit",
            "sample_weighting": {
                "mode": "balanced_binary_x_column_value",
                "column_value": {
                    "column": "source_dataset_id",
                    "weights": {
                        "dataset_1": 1.0,
                        "dataset_2": 0.5,
                        "dataset_3": 2.0,
                    },
                    "default_weight": 1.0,
                    "missing_weight": 0.25,
                },
            },
        }
    )

    assert policy.sample_weighting.mode == "balanced_binary_x_column_value"
    assert policy.sample_weighting.column_value is not None
    assert policy.sample_weighting.column_value.weights["dataset_3"] == 2.0


def test_training_policy_rejects_column_weighting_without_column_payload() -> None:
    """Column-value weighting modes should fail closed without a column map."""

    with pytest.raises(ValidationError, match="requires column_value"):
        TrainingPolicySpec.model_validate(
            {
                "mode": "full_fit",
                "sample_weighting": {"mode": "column_value"},
            }
        )


def test_training_policy_rejects_non_positive_sample_weights() -> None:
    """Declarative row weights must stay positive."""

    with pytest.raises(ValidationError, match="must be positive"):
        TrainingPolicySpec.model_validate(
            {
                "mode": "full_fit",
                "sample_weighting": {
                    "mode": "column_value",
                    "column_value": {
                        "column": "source_dataset_id",
                        "weights": {"dataset_1": 0.0},
                    },
                },
            }
        )


def test_sidecar_contract_literal_vocabularies_are_frozen() -> None:
    """P0 sidecar vocabulary should be centralized in types and constants."""

    assert tuple(get_args(SidecarPromotionStatus)) == SIDECAR_PROMOTION_STATUSES
    assert tuple(get_args(TargetDependency)) == TARGET_DEPENDENCIES
    assert tuple(get_args(SemanticPackageability)) == SEMANTIC_PACKAGEABILITIES
    assert tuple(get_args(SidecarMaterializationMode)) == SIDECAR_MATERIALIZATION_MODES
    assert tuple(get_args(SidecarStateRole)) == SIDECAR_STATE_ROLES
    assert tuple(get_args(LabelAvailabilityPolicy)) == LABEL_AVAILABILITY_POLICIES
    assert tuple(get_args(DecisionStackStatus)) == DECISION_STACK_STATUSES
    assert tuple(get_args(StackStageKind)) == STACK_STAGE_KINDS
    assert tuple(get_args(StackRouteOutcome)) == STACK_ROUTE_OUTCOMES
    assert tuple(get_args(TerminalRoute)) == TERMINAL_ROUTES
    assert tuple(get_args(DenominatorAccountingMode)) == DENOMINATOR_ACCOUNTING_MODES
    assert tuple(get_args(PackageValidationStatus)) == PACKAGE_VALIDATION_STATUSES
    assert tuple(get_args(RequiredPackageKind)) == REQUIRED_PACKAGE_KINDS
    assert tuple(get_args(TrainEligibilityStatus)) == TRAIN_ELIGIBILITY_STATUSES
    assert tuple(get_args(SemanticComponentRole)) == SEMANTIC_COMPONENT_ROLES
    assert tuple(get_args(FunnelPosition)) == FUNNEL_POSITIONS
    assert tuple(get_args(DecisionPower)) == DECISION_POWERS
    assert tuple(get_args(SemanticFeatureRole)) == SEMANTIC_FEATURE_ROLES
    assert tuple(get_args(FeatureTimeClass)) == FEATURE_TIME_CLASSES
    assert tuple(get_args(FitTimeLabelDependency)) == FIT_TIME_LABEL_DEPENDENCIES
    assert tuple(get_args(ScoredRowDependency)) == SCORED_ROW_DEPENDENCIES
    assert tuple(get_args(FoldSafety)) == FOLD_SAFETIES
    assert tuple(get_args(FitUniverse)) == FIT_UNIVERSES
    assert tuple(get_args(ScoreUniverse)) == SCORE_UNIVERSES
    assert tuple(get_args(SemanticOutputKind)) == SEMANTIC_OUTPUT_KINDS
    assert tuple(get_args(StackOutputKind)) == STACK_OUTPUT_KINDS
    assert tuple(get_args(ConsumesPopulation)) == CONSUMES_POPULATIONS
    assert tuple(get_args(RouteConditionOperator)) == ROUTE_CONDITION_OPERATORS
    assert tuple(get_args(HardGateRuleStatus)) == HARD_GATE_RULE_STATUSES
    assert tuple(get_args(HardGateRuleAction)) == HARD_GATE_RULE_ACTIONS
    assert tuple(get_args(HardGateActionSemantics)) == HARD_GATE_ACTION_SEMANTICS
    assert (
        tuple(get_args(HardGateMissingColumnPolicy))
        == HARD_GATE_MISSING_COLUMN_POLICIES
    )
    assert (
        tuple(get_args(HardGateMissingValuePolicy)) == HARD_GATE_MISSING_VALUE_POLICIES
    )
    assert tuple(get_args(HardGatePredicateOperator)) == HARD_GATE_PREDICATE_OPERATORS
    assert {
        "sidecar_state",
        "sidecar_frame",
        "sidecar_package",
        "train_eligibility",
    }.issubset(set(get_args(ArtifactKind)))


def test_sidecar_common_models_accept_output_and_reject_status_typos() -> None:
    """P0 helper models should validate literals before full specs exist."""

    output = OutputColumnDescriptor.model_validate(
        {"name": "organic_quality_score", "kind": "score"}
    )

    assert output.name == "organic_quality_score"
    condition = RouteConditionSpec.model_validate(
        {"kind": "column_value", "column": "gate_output", "operator": "=", "value": 1}
    )

    assert condition.column == "gate_output"
    with pytest.raises(ValidationError):
        OutputColumnDescriptor.model_validate(
            {"name": "organic_quality_score", "kind": "scroe"}
        )
    with pytest.raises(ValidationError):
        StackRoutePolicy.model_validate(
            {
                "pass_condition": "gate_output == 1",
                "fail_condition": "gate_output == 0",
                "pass_route": "organic_quality",
                "fail_route": "terminal_ignore",
            }
        )
    with pytest.raises(ValidationError, match="named value or threshold predicate"):
        StackRoutePolicy.model_validate(
            {
                "pass_condition": "__import__('os').system('true')",
                "fail_condition": "gate_output == 0",
                "pass_route": "organic_quality",
                "fail_route": "terminal_no_touch",
            }
        )


def test_sidecar_recipe_spec_accepts_valid_minimal_recipe() -> None:
    """P1 sidecar recipes should describe algorithm/schema, not fit corpus."""

    recipe = SidecarRecipeSpec.model_validate(_sidecar_recipe_payload())

    assert recipe.sidecar_recipe_id == "organic_quality_reference_v1"
    assert recipe.spec_id == "organic_quality_reference_v1"
    assert recipe.target_dependency == "fit_only"
    assert not hasattr(recipe, "dataset_id")
    assert not hasattr(recipe, "export_id")
    assert not hasattr(recipe, "split_id")


@pytest.mark.parametrize(
    "field_name",
    ["cutoff_minutes", "forbidden_transform_columns", "promotion_status_floor"],
)
def test_sidecar_recipe_spec_requires_explicit_mechanical_fields(
    field_name: str,
) -> None:
    """Contract fields consumed by later phases should not be implicit defaults."""

    payload = _sidecar_recipe_payload()
    del payload[field_name]

    with pytest.raises(ValidationError, match=field_name):
        SidecarRecipeSpec.model_validate(payload)


@pytest.mark.parametrize(
    ("mutations", "message"),
    [
        ({"sidecar_recipe_id": "organic_quality_reference"}, "versioned"),
        ({"input_columns": ["feature_a", "feature_a"]}, "input_columns"),
        (
            {
                "output_columns": [
                    {"name": "organic_quality_score", "kind": "score"},
                    {"name": "organic_quality_score", "kind": "rank"},
                ]
            },
            "output_columns",
        ),
        (
            {"output_columns": [{"name": "pool_address", "kind": "score"}]},
            "join_keys",
        ),
        (
            {
                "target_dependency": "none",
                "fit_label_view_id": "labels_v1",
                "fit_label_fields": ["organic_label"],
            },
            "forbids fit label",
        ),
        (
            {
                "target_dependency": "diagnostic_only",
                "promotion_status_floor": "recipe_backed",
            },
            "diagnostic_only",
        ),
    ],
)
def test_sidecar_recipe_spec_rejects_bad_recipe_contracts(
    mutations: dict[str, object],
    message: str,
) -> None:
    """P1 recipe validation should fail closed on obvious bad shapes."""

    payload = _sidecar_recipe_payload()
    payload.update(mutations)

    with pytest.raises(ValidationError, match=message):
        SidecarRecipeSpec.model_validate(payload)


def test_target_access_audit_rejects_passing_transform_target_reads() -> None:
    """Target-blind transform audits should fail closed on labels or targets."""

    audit = TargetAccessAudit.model_validate(
        {
            "forbidden_transform_columns": ("r_realizable",),
            "loaded_feature_sources": ("features.parquet",),
            "loaded_label_sources": (),
            "loaded_target_sources": (),
            "evaluation_deferred_until_after_freeze": True,
            "passed": True,
        }
    )

    assert audit.passed is True
    with pytest.raises(ValidationError, match="label sources"):
        TargetAccessAudit.model_validate(
            {
                "loaded_feature_sources": ("features.parquet",),
                "loaded_label_sources": ("labels.parquet",),
                "loaded_target_sources": (),
                "passed": True,
            }
        )


def test_sidecar_state_lifecycle_represents_ad_scoring_e_and_ade_scoring_f() -> None:
    """A-D can score E, then approved A-D+E can score F as a new state."""

    ad_fit = _sidecar_corpus(
        corpus_id="pull_ad_fit_v1",
        export_id="A_D",
        included_exports=("A", "B", "C", "D"),
        excluded_exports=("E",),
        label_availability_policy="fit_only_labels_allowed",
    )
    e_score = _sidecar_corpus(
        corpus_id="pull_e_score_v1",
        dataset_id="pull_e_v1",
        export_id="E",
        included_exports=("E",),
        label_availability_policy="transform_targets_forbidden",
    )
    ad_scores_e = SidecarStateRef.model_validate(
        {
            "sidecar_state_id": "organic_quality_ad_v1",
            "sidecar_recipe_id": "organic_quality_recipe_v1",
            "state_role": "heldout_safe_final_fit",
            "fit_corpus_ref": ad_fit.model_dump(mode="json"),
            "score_corpus_ref": e_score.model_dump(mode="json"),
            "materialization_mode": "heldout_safe_transform",
            "state_generation": "ad_v1",
        }
    )

    train_eligibility = TrainEligibilityRef.model_validate(
        {
            "dataset_id": "pull_e_v1",
            "export_id": "E",
            "status": "train_eligible",
            "approved_by": "danielczar",
            "manifest_path": (
                "dev/ml_lab/datasets/pull_e_v1/exports/E/"
                "train_eligibility/manifest.json"
            ),
            "artifact_fingerprint": "train_eligibility_fp_v1",
        }
    )
    ade_fit = _sidecar_corpus(
        corpus_id="pull_ade_fit_v1",
        export_id="A_D_E",
        included_exports=("A", "B", "C", "D", "E"),
        excluded_exports=("F",),
        label_availability_policy="fit_only_labels_allowed",
        required_train_eligibility_export_ids=("E",),
        required_train_eligibility_artifact_ids=("pull_e_v1:E:train_eligibility",),
        train_eligibility_refs=(train_eligibility,),
    )
    f_score = _sidecar_corpus(
        corpus_id="pull_f_score_v1",
        dataset_id="pull_f_v1",
        export_id="F",
        included_exports=("F",),
        label_availability_policy="transform_targets_forbidden",
    )
    ade_scores_f = SidecarStateRef.model_validate(
        {
            "sidecar_state_id": "organic_quality_ade_v1",
            "sidecar_recipe_id": "organic_quality_recipe_v1",
            "state_role": "successor_refit",
            "fit_corpus_ref": ade_fit.model_dump(mode="json"),
            "score_corpus_ref": f_score.model_dump(mode="json"),
            "materialization_mode": "fresh_transform",
            "state_generation": "ade_v1",
            "refit_from_state_id": "organic_quality_ad_v1",
        }
    )

    assert ad_scores_e.score_corpus_ref is not None
    assert ad_scores_e.score_corpus_ref.export_id == "E"
    assert ade_scores_f.fit_corpus_ref is not None
    assert "E" in ade_scores_f.fit_corpus_ref.included_exports
    assert ade_scores_f.score_corpus_ref is not None
    assert ade_scores_f.score_corpus_ref.export_id == "F"


def test_sidecar_state_ref_rejects_heldout_score_from_fit_export() -> None:
    """A state whose fit corpus includes E must not score E as heldout/fresh."""

    fit_with_e = _sidecar_corpus(
        corpus_id="pull_ade_fit_v1",
        export_id="A_D_E",
        included_exports=("A", "B", "C", "D", "E"),
        label_availability_policy="fit_only_labels_allowed",
    )
    e_score = _sidecar_corpus(
        corpus_id="pull_e_score_v1",
        dataset_id="pull_e_v1",
        export_id="E",
        included_exports=("E",),
        label_availability_policy="transform_targets_forbidden",
    )

    with pytest.raises(ValidationError, match="overlaps fitted state corpus"):
        SidecarStateRef.model_validate(
            {
                "sidecar_state_id": "organic_quality_ade_v1",
                "sidecar_recipe_id": "organic_quality_recipe_v1",
                "state_role": "heldout_safe_final_fit",
                "fit_corpus_ref": fit_with_e.model_dump(mode="json"),
                "score_corpus_ref": e_score.model_dump(mode="json"),
                "materialization_mode": "heldout_safe_transform",
            }
        )


def test_sidecar_state_ref_requires_explicit_exports_for_heldout_overlap_check() -> (
    None
):
    """Heldout/fresh state refs must not fall back to export_id for overlap proof."""

    fit_corpus = _sidecar_corpus(
        corpus_id="pull_ad_fit_v1",
        export_id="A_D",
        included_exports=("A", "B", "C", "D"),
        label_availability_policy="fit_only_labels_allowed",
    )
    ambiguous_score = _sidecar_corpus(
        corpus_id="pull_e_score_v1",
        dataset_id="pull_e_v1",
        export_id="E",
        included_exports=(),
        label_availability_policy="transform_targets_forbidden",
    )

    with pytest.raises(ValidationError, match="score corpus requires explicit"):
        SidecarStateRef.model_validate(
            {
                "sidecar_state_id": "organic_quality_ad_v1",
                "sidecar_recipe_id": "organic_quality_recipe_v1",
                "state_role": "heldout_safe_final_fit",
                "fit_corpus_ref": fit_corpus.model_dump(mode="json"),
                "score_corpus_ref": ambiguous_score.model_dump(mode="json"),
                "materialization_mode": "heldout_safe_transform",
            }
        )


def test_sidecar_state_ref_requires_train_eligibility_for_successor_refit() -> None:
    """Successor refits should not omit explicit train-eligibility refs."""

    fit_without_eligibility = _sidecar_corpus(
        corpus_id="pull_ade_fit_v1",
        export_id="A_D_E",
        included_exports=("A", "B", "C", "D", "E"),
        label_availability_policy="fit_only_labels_allowed",
    )
    f_score = _sidecar_corpus(
        corpus_id="pull_f_score_v1",
        dataset_id="pull_f_v1",
        export_id="F",
        included_exports=("F",),
        label_availability_policy="transform_targets_forbidden",
    )

    with pytest.raises(ValidationError, match="train eligibility exports"):
        SidecarStateRef.model_validate(
            {
                "sidecar_state_id": "organic_quality_ade_v1",
                "sidecar_recipe_id": "organic_quality_recipe_v1",
                "state_role": "successor_refit",
                "fit_corpus_ref": fit_without_eligibility.model_dump(mode="json"),
                "score_corpus_ref": f_score.model_dump(mode="json"),
                "materialization_mode": "fresh_transform",
                "state_generation": "ade_v1",
                "refit_from_state_id": "organic_quality_ad_v1",
            }
        )


def test_sidecar_state_ref_rejects_fresh_transform_from_oof_state() -> None:
    """Fold-local OOF states must not masquerade as fresh scorers."""

    fold_fit = _sidecar_corpus(
        corpus_id="pull_ad_fold_fit_v1",
        export_id="A_D_fold_train",
        included_exports=("A_D_fold_train",),
        label_availability_policy="fit_only_labels_allowed",
    )
    e_score = _sidecar_corpus(
        corpus_id="pull_e_score_v1",
        dataset_id="pull_e_v1",
        export_id="E",
        included_exports=("E",),
        label_availability_policy="transform_targets_forbidden",
    )

    with pytest.raises(ValidationError, match="heldout-safe"):
        SidecarStateRef.model_validate(
            {
                "sidecar_state_id": "organic_quality_fold_0_v1",
                "sidecar_recipe_id": "organic_quality_recipe_v1",
                "state_role": "fold_local_oof",
                "fit_corpus_ref": fold_fit.model_dump(mode="json"),
                "score_corpus_ref": e_score.model_dump(mode="json"),
                "materialization_mode": "fresh_transform",
                "state_generation": "ad_fold_0_v1",
            }
        )


def test_sidecar_state_set_ref_represents_oof_and_heldout_state_roles() -> None:
    """OOF frames need fold-local states plus a heldout-safe scoring state."""

    ad_train = _sidecar_corpus(
        corpus_id="pull_ad_train_fold_v1",
        export_id="A_D_train",
        included_exports=("A_D_train",),
        label_availability_policy="fit_only_labels_allowed",
    )
    ad_holdout = _sidecar_corpus(
        corpus_id="pull_ad_holdout_v1",
        export_id="A_D_holdout",
        included_exports=("A_D_holdout",),
        label_availability_policy="transform_targets_forbidden",
    )
    state_set = SidecarStateSetRef.model_validate(
        {
            "state_set_id": "organic_quality_oof_state_set_v1",
            "sidecar_recipe_id": "organic_quality_recipe_v1",
            "state_refs": [
                {
                    "sidecar_state_id": "organic_quality_fold_0_v1",
                    "sidecar_recipe_id": "organic_quality_recipe_v1",
                    "state_role": "fold_local_oof",
                    "fit_corpus_ref": ad_train.model_dump(mode="json"),
                    "score_corpus_ref": ad_train.model_dump(mode="json"),
                    "materialization_mode": "train_oof",
                    "state_generation": "ad_fold_0_v1",
                },
                {
                    "sidecar_state_id": "organic_quality_ad_final_v1",
                    "sidecar_recipe_id": "organic_quality_recipe_v1",
                    "state_role": "heldout_safe_final_fit",
                    "fit_corpus_ref": ad_train.model_dump(mode="json"),
                    "score_corpus_ref": ad_holdout.model_dump(mode="json"),
                    "materialization_mode": "heldout_safe_transform",
                    "state_generation": "ad_final_v1",
                },
            ],
        }
    )

    assert {ref.state_role for ref in state_set.state_refs} == {
        "fold_local_oof",
        "heldout_safe_final_fit",
    }


def test_stack_route_policy_represents_hard_gate_denominator_accounting() -> None:
    """The N=8000 hard-gate example should be representable before P3/P4."""

    route_policy = StackRoutePolicy.model_validate(
        {
            "pass_condition": "hard_scam_filter_output == 1",
            "fail_condition": "hard_scam_filter_output == 0",
            "pass_route": "organic_quality_score",
            "pass_route_outcome": "next_stage",
            "fail_route": "terminal_no_touch",
            "default_route": "forbidden",
        }
    )
    denominator = DenominatorAccountingContract.model_validate(
        {
            "mode": "preserve_full_denominator",
            "root_row_count": 8000,
            "input_count": 8000,
            "pass_count": 1250,
            "fail_count": 6750,
            "abstain_count": 0,
            "no_score_count": 0,
            "require_terminal_reason_column": True,
            "no_silent_drops": True,
        }
    )

    assert route_policy.fail_route == "terminal_no_touch"
    assert denominator.root_row_count == 8000


def test_hard_gate_rule_set_accepts_compound_predicates() -> None:
    """Hard-gate rule sets should express reusable compound rule predicates."""

    spec = HardGateRuleSetSpec.model_validate(
        {
            "schema_version": "v1",
            "title": "Fixture Hard Gate Rule Set",
            "rule_set_id": "fixture_hard_gate_rules_v1",
            "status": "promotion_candidate",
            "domain": "fresh_pumpswap",
            "action_semantics": "kill_if_any_rule_matches",
            "root_universe_ref": "fixture/full_denominator",
            "input_contract": {
                "required_columns": [
                    "mono_ratio",
                    "unique_swap_ratio",
                    "init_quote_sol",
                ],
                "forbidden_decision_columns": ["current_label"],
            },
            "output_contract": {
                "final_hit_column": "fixture_gate_kill",
                "first_reason_column": "fixture_gate_first_rule_id",
                "all_reasons_column": "fixture_gate_rule_ids",
                "per_rule_hit_column_prefix": "fixture_gate_rule_",
            },
            "rules": [
                {
                    "rule_id": "mono_unique_or_liq_band",
                    "title": "Mono Unique Or Liquidity Band",
                    "status": "accepted",
                    "family": "stairs_red_signature",
                    "required_columns": [
                        "mono_ratio",
                        "unique_swap_ratio",
                        "init_quote_sol",
                    ],
                    "predicate": {
                        "all": [
                            {"field": "mono_ratio", "op": ">=", "value": 0.8333},
                            {
                                "any": [
                                    {
                                        "field": "unique_swap_ratio",
                                        "op": ">",
                                        "value": 0.9,
                                    },
                                    {
                                        "field": "init_quote_sol",
                                        "op": "within_abs",
                                        "center": 84.99,
                                        "tolerance": 0.001,
                                    },
                                ]
                            },
                        ]
                    },
                    "rationale": "Synthetic fixture for compound hard-gate predicates.",
                    "collateral_policy": {
                        "accepted_collateral": True,
                        "note": "Synthetic fixture only.",
                    },
                }
            ],
            "evaluation_contract": {
                "label_columns": ["current_label"],
                "protected_cohorts": ["emerald"],
                "expected_snapshots": [
                    {
                        "snapshot_id": "fixture_snapshot",
                        "denominator": 10,
                        "expected_final_counts": {"red": 1, "green": 9},
                    }
                ],
            },
        }
    )

    assert spec.spec_id == "fixture_hard_gate_rules_v1"
    assert spec.rules[0].predicate.referenced_fields() == (
        "mono_ratio",
        "unique_swap_ratio",
        "init_quote_sol",
    )
    assert spec.output_columns() == (
        "fixture_gate_kill",
        "fixture_gate_first_rule_id",
        "fixture_gate_rule_ids",
        "fixture_gate_rule_mono_unique_or_liq_band_hit",
    )


def test_hard_gate_rule_set_rejects_forbidden_decision_columns() -> None:
    """Hard-gate predicates must not inspect evaluation-only label columns."""

    with pytest.raises(ValidationError, match="forbidden decision columns"):
        HardGateRuleSetSpec.model_validate(
            {
                "schema_version": "v1",
                "title": "Bad Fixture Hard Gate Rule Set",
                "rule_set_id": "bad_fixture_hard_gate_rules_v1",
                "status": "exploratory",
                "domain": "fresh_pumpswap",
                "action_semantics": "kill_if_any_rule_matches",
                "root_universe_ref": "fixture/full_denominator",
                "input_contract": {
                    "required_columns": ["green_label"],
                    "forbidden_decision_columns": ["green_label"],
                },
                "rules": [
                    {
                        "rule_id": "bad_label_rule",
                        "title": "Bad Label Rule",
                        "status": "candidate",
                        "family": "fixture",
                        "required_columns": ["green_label"],
                        "predicate": {
                            "field": "green_label",
                            "op": "==",
                            "value": True,
                        },
                        "rationale": "This should fail because labels are forbidden.",
                    }
                ],
            }
        )


def test_hard_gate_rule_set_rejects_invalid_predicate_payloads() -> None:
    """Operator-specific payloads should be mechanically validated."""

    with pytest.raises(ValidationError, match="requires center and tolerance"):
        HardGateRuleSetSpec.model_validate(
            {
                "schema_version": "v1",
                "title": "Bad Predicate Fixture",
                "rule_set_id": "bad_predicate_fixture_v1",
                "status": "exploratory",
                "domain": "fresh_pumpswap",
                "action_semantics": "kill_if_any_rule_matches",
                "root_universe_ref": "fixture/full_denominator",
                "input_contract": {"required_columns": ["init_quote_sol"]},
                "rules": [
                    {
                        "rule_id": "bad_within_abs",
                        "title": "Bad Within Abs",
                        "status": "candidate",
                        "family": "fixture",
                        "required_columns": ["init_quote_sol"],
                        "predicate": {
                            "field": "init_quote_sol",
                            "op": "within_abs",
                            "center": 84.99,
                        },
                        "rationale": "This should fail because tolerance is missing.",
                    }
                ],
            }
        )


def test_train_eligibility_ref_blocks_missing_successor_fit_approval() -> None:
    """Successor fit corpora must not infer train eligibility."""

    with pytest.raises(ValidationError, match="artifact IDs"):
        _sidecar_corpus(
            corpus_id="pull_ade_fit_v1",
            export_id="A_D_E",
            included_exports=("A", "B", "C", "D", "E"),
            label_availability_policy="fit_only_labels_allowed",
            required_train_eligibility_export_ids=("E",),
        )
    with pytest.raises(ValidationError, match="train_eligible refs"):
        _sidecar_corpus(
            corpus_id="pull_ade_fit_v1",
            export_id="A_D_E",
            included_exports=("A", "B", "C", "D", "E"),
            label_availability_policy="fit_only_labels_allowed",
            required_train_eligibility_export_ids=("E",),
            required_train_eligibility_artifact_ids=("pull_e_v1:E:train_eligibility",),
        )

    with pytest.raises(ValidationError, match="approved_by='danielczar'"):
        TrainEligibilityRef.model_validate(
            {
                "dataset_id": "pull_e_v1",
                "export_id": "E",
                "status": "train_eligible",
                "approved_by": "other_user",
                "manifest_path": (
                    "dev/ml_lab/datasets/pull_e_v1/exports/E/"
                    "train_eligibility/manifest.json"
                ),
                "artifact_fingerprint": "train_eligibility_fp_v1",
            }
        )
    with pytest.raises(ValidationError):
        TrainEligibilityRef.model_validate(
            {
                "dataset_id": "pull_e_v1",
                "export_id": "E",
                "status": "train_eligible",
                "approved_by": True,
                "manifest_path": (
                    "dev/ml_lab/datasets/pull_e_v1/exports/E/"
                    "train_eligibility/manifest.json"
                ),
                "artifact_fingerprint": "train_eligibility_fp_v1",
            }
        )


def test_semantic_packageability_check_models_blocker_semantics() -> None:
    """Conditional packageability should name the missing package kind."""

    blocker = SemanticPackageabilityCheckResult.model_validate(
        {
            "packageability": "forbidden",
            "required_package_kind": "none",
            "reason": "post-hoc target-derived feature",
            "blocking": True,
        }
    )
    conditional = SemanticPackageabilityCheckResult.model_validate(
        {
            "packageability": "packageable_if_scorer_exists",
            "required_package_kind": "reference_package",
            "reason": "A-D reference package must exist before Pull E scoring.",
            "blocking": True,
        }
    )

    assert blocker.blocking is True
    assert conditional.required_package_kind == "reference_package"
    assert conditional.blocking is True
    with pytest.raises(ValidationError, match="requires required_package_kind"):
        SemanticPackageabilityCheckResult.model_validate(
            {
                "packageability": "packageable_if_scorer_exists",
                "required_package_kind": "none",
                "reason": "missing scorer",
            }
        )
    with pytest.raises(ValidationError, match="must block"):
        SemanticPackageabilityCheckResult.model_validate(
            {
                "packageability": "packageable_if_scorer_exists",
                "required_package_kind": "scorer",
                "reason": "missing scorer",
                "blocking": False,
            }
        )


def test_threshold_policy_requires_at_least_one_bound() -> None:
    """Threshold policies should reject boundless definitions."""

    with pytest.raises(ValidationError):
        ThresholdPolicySpec(
            type="threshold",
            input_head={"stage_id": "stage_a", "head_id": "head_a"},
            field="primary_value",
        )


def test_pipeline_requires_unique_node_ids() -> None:
    """Pipeline node identifiers should be unique."""

    with pytest.raises(ValidationError):
        PipelineSpec.model_validate(
            {
                "schema_version": "v1",
                "title": "Duplicate Node Pipeline",
                "pipeline_id": "duplicate_nodes_v1",
                "dataset_id": "dataset_v1",
                "export_id": "export_v1",
                "split_id": "split_v1",
                "nodes": [
                    {
                        "id": "repeat",
                        "kind": "pipeline_evaluator",
                        "report_policy": {
                            "include_stage_metrics": True,
                            "include_economic_metrics": True,
                            "include_filtered_denominator_disclosure": True,
                        },
                    },
                    {
                        "id": "repeat",
                        "kind": "pipeline_evaluator",
                        "report_policy": {
                            "include_stage_metrics": True,
                            "include_economic_metrics": True,
                            "include_filtered_denominator_disclosure": True,
                        },
                    },
                ],
            }
        )


def test_label_spec_requires_source_columns_to_exist_in_output_columns() -> None:
    """Label specs should reject source columns that are not declared outputs."""

    with pytest.raises(ValidationError, match="source_columns must exist"):
        LabelSpec.model_validate(
            {
                "schema_version": "v1",
                "title": "Bad Label Spec",
                "label_view_id": "labels_v1",
                "dataset_id": "dataset_v1",
                "export_id": "export_v1",
                "source_columns": ["missing_source"],
                "output_columns": [
                    {"name": "pool_address", "kind": "string"},
                    {"name": "r_realizable", "kind": "numeric"},
                ],
                "primary_outcome_field": "r_realizable",
            }
        )


def test_label_spec_rejects_duplicate_output_columns() -> None:
    """Label specs should reject duplicate output column names."""

    with pytest.raises(ValidationError, match="duplicate names"):
        LabelSpec.model_validate(
            {
                "schema_version": "v1",
                "title": "Duplicate Label Columns",
                "label_view_id": "labels_v1",
                "dataset_id": "dataset_v1",
                "export_id": "export_v1",
                "source_columns": ["r_realizable"],
                "output_columns": [
                    {"name": "pool_address", "kind": "string"},
                    {"name": "pool_address", "kind": "string"},
                    {"name": "r_realizable", "kind": "numeric"},
                ],
                "primary_outcome_field": "r_realizable",
            }
        )


def test_label_source_spec_requires_membership_output_column() -> None:
    """Membership TXT label-source specs should declare their normalized output."""

    with pytest.raises(ValidationError, match="membership_output_column"):
        LabelSourceSpec.model_validate(
            {
                "schema_version": "v1",
                "title": "Bad Blacklist",
                "label_source_id": "bad_blacklist_v1",
                "dataset_id": "dataset_v1",
                "export_id": "export_v1",
                "source_kind": "membership_txt",
                "source_path": "blacklist.txt",
                "parser_version": "membership_txt_pool_address_v1",
            }
        )


def test_label_source_spec_rejects_duplicate_csv_outputs() -> None:
    """CSV label-source mappings should not collapse multiple meanings into one field."""

    with pytest.raises(ValidationError, match="normalized output columns"):
        LabelSourceSpec.model_validate(
            {
                "schema_version": "v1",
                "title": "Duplicate Manual Labels",
                "label_source_id": "manual_labels_v1",
                "dataset_id": "dataset_v1",
                "export_id": "export_v1",
                "source_kind": "csv_column_mapping",
                "source_path": "manual.csv",
                "parser_version": "csv_pool_address_column_mapping_v1",
                "column_mapping": [
                    {
                        "source_column": "label_a",
                        "output_column": "manual_label",
                        "kind": "string",
                    },
                    {
                        "source_column": "label_b",
                        "output_column": "manual_label",
                        "kind": "string",
                    },
                ],
            }
        )


def test_fresh_pumpswap_timing_profiles_validate_whole_minute_counts() -> None:
    """Fresh PumpSwap T+n profiles should validate minute-derived window counts."""

    source = FreshPumpSwapTimingProfileSourceSpec.model_validate(
        {
            "schema_version": "v1",
            "title": "Fresh PumpSwap T+n Timing Profiles",
            "timing_profile_source_id": "fresh_pumpswap_tn_v1",
            "profiles": [
                _fresh_pumpswap_timing_profile("fresh_pumpswap_t2_v1", 2, 8),
                _fresh_pumpswap_timing_profile("fresh_pumpswap_t3_v1", 3, 12),
                _fresh_pumpswap_timing_profile("fresh_pumpswap_t5_v1", 5, 20),
            ],
        }
    )

    assert [profile.closed_window_count for profile in source.profiles] == [8, 12, 20]


def test_fresh_pumpswap_timing_profile_rejects_second_level_offsets() -> None:
    """T+n v1 should fail closed on fractional or second-level offsets."""

    payload = _fresh_pumpswap_timing_profile("fresh_pumpswap_t150s_v1", 2.5, 10)

    with pytest.raises(ValidationError, match="whole-minute"):
        FreshPumpSwapTimingProfileSourceSpec.model_validate(
            {
                "schema_version": "v1",
                "title": "Fresh PumpSwap T+n Timing Profiles",
                "timing_profile_source_id": "fresh_pumpswap_tn_v1",
                "profiles": [payload],
            }
        )


def test_fresh_pumpswap_timing_profile_rejects_mismatched_target_field() -> None:
    """Timing profile target-field suffixes should match the decision offset."""

    payload = _fresh_pumpswap_timing_profile("fresh_pumpswap_t3_v1", 3, 12)
    payload["target_field"] = "r_realizable_60s_at_2min"

    with pytest.raises(ValidationError, match="minute suffix"):
        FreshPumpSwapTimingProfileSourceSpec.model_validate(
            {
                "schema_version": "v1",
                "title": "Fresh PumpSwap T+n Timing Profiles",
                "timing_profile_source_id": "fresh_pumpswap_tn_v1",
                "profiles": [payload],
            }
        )


def _fresh_pumpswap_timing_profile(
    timing_profile_id: str,
    offset_minutes: int | float,
    closed_window_count: int,
) -> dict[str, object]:
    """Return a minimal Fresh PumpSwap timing-profile payload."""

    return {
        "timing_profile_id": timing_profile_id,
        "decision_offset_minutes": offset_minutes,
        "feature_cutoff_minutes": offset_minutes,
        "closed_window_size_seconds": 15,
        "closed_window_count": closed_window_count,
        "target_horizon_seconds": 60,
        "target_entry_base": "decision_time_price",
        "target_field": f"r_realizable_60s_at_{int(offset_minutes)}min",
        "winner_floor": 3.49,
        "bucket_thresholds": {
            "original_labeled_winner_cutoff": 3.78069219681134,
            "near_winner": 3.5,
            "hard_loser": 2.5,
            "medium_loser": 1.5,
        },
        "label_reuse_policy": {
            "key": "pool_address",
            "trusted_values": ["organic", "manipulated", "unclear"],
            "source_fields": [
                "organic_manipulated_label",
                "organic_manipulated_comment",
            ],
        },
    }


def test_label_spec_requires_cutoff_target_semantics() -> None:
    """Cutoff-sensitive target fields should carry explicit semantic metadata."""

    with pytest.raises(ValidationError, match="requires target_semantics"):
        LabelSpec.model_validate(
            {
                "schema_version": "v1",
                "title": "Bad Research Labels",
                "label_view_id": "research_labels_v1",
                "dataset_id": "dataset_v1",
                "export_id": "export_v1",
                "source_columns": ["r_realizable_60s_at_2min"],
                "target_matrix_sources": [
                    {
                        "target_matrix_id": "r_realizable_60s_v1",
                        "columns": ["r_realizable_60s_at_2min"],
                    }
                ],
                "output_columns": [
                    {"name": "pool_address", "kind": "string"},
                    {"name": "r_realizable_60s_at_2min", "kind": "numeric"},
                ],
                "primary_outcome_field": "r_realizable_60s_at_2min",
            }
        )


def test_label_spec_rejects_target_semantic_cutoff_name_mismatch() -> None:
    """Target semantic cutoff metadata should match the visible field name."""

    with pytest.raises(ValidationError, match="must match its field name"):
        LabelSpec.model_validate(
            {
                "schema_version": "v1",
                "title": "Mismatched Research Labels",
                "label_view_id": "research_labels_v1",
                "dataset_id": "dataset_v1",
                "export_id": "export_v1",
                "source_columns": ["r_realizable_60s_at_2min"],
                "target_matrix_sources": [
                    {
                        "target_matrix_id": "r_realizable_60s_v1",
                        "columns": ["r_realizable_60s_at_2min"],
                    }
                ],
                "output_columns": [
                    {"name": "pool_address", "kind": "string"},
                    {
                        "name": "r_realizable_60s_at_2min",
                        "kind": "numeric",
                        "target_semantics": {
                            "target_recipe_id": "r_realizable_60s_v1",
                            "source_target_matrix_id": "r_realizable_60s_v1",
                            "cutoff_minutes": 15,
                        },
                    },
                ],
                "primary_outcome_field": "r_realizable_60s_at_2min",
            }
        )


def test_dataset_spec_requires_explicit_source_bundle() -> None:
    """Dataset specs should declare the supported source-bundle contract explicitly."""

    with pytest.raises(ValidationError, match="source_bundle"):
        DatasetSpec.model_validate(
            {
                "schema_version": "v1",
                "title": "Dataset Missing Source Bundle",
                "dataset_id": "dataset_v1",
                "membership_oracle_path": "dev/data/dataset_v1/pool_list.csv",
                "horizon": "t15_to_exit",
                "required_source_tables": ["pool_metadata"],
                "export_ids": ["export_v1"],
                "default_export_id": "export_v1",
                "representation_ids": ["dense_grid_15s_v1"],
                "default_representation_id": "dense_grid_15s_v1",
            }
        )


def test_dataset_spec_accepts_prod_db_dense_15s_source_bundle() -> None:
    """Dataset specs should support the read-only prod dense 15s source bundle."""

    spec = DatasetSpec.model_validate(
        {
            "schema_version": "v1",
            "title": "Prod Dense Dataset",
            "dataset_id": "prod_dense_v1",
            "membership_oracle_path": "dev/data/prod_pool_list.csv",
            "source_bundle": {
                "kind": "prod_db_dense_15s_v1",
                "closed_window_source": "volume_windows_15s",
                "state_source": "pool_timeseries",
                "state_join_policy": "asof_lte_window_end",
            },
            "horizon": "t15_to_exit",
            "required_source_tables": [
                "pool_metadata",
                "pool_timeseries",
                "windows_15s_grid_source",
            ],
            "export_ids": ["prod_export_v1"],
            "default_export_id": "prod_export_v1",
            "representation_ids": ["dense_grid_15s_v1"],
            "default_representation_id": "dense_grid_15s_v1",
        }
    )

    assert spec.source_bundle.kind == "prod_db_dense_15s_v1"
    assert spec.source_bundle.closed_window_source == "volume_windows_15s"
    assert spec.source_bundle.state_join_policy == "asof_lte_window_end"


def test_target_recipe_spec_requires_visible_horizon_and_expected_fields() -> None:
    """Target recipes should fail closed on hidden horizon or drifted output names."""

    with pytest.raises(ValidationError, match="output_columns must match"):
        TargetRecipeSpec.model_validate(
            {
                "schema_version": "v1",
                "title": "Bad Target Recipe",
                "target_recipe_id": "r_realizable_60s_v1",
                "target_input_source_kind": "frozen_export_raw_tables_v1",
                "recipe_kind": "r_realizable_custom",
                "required_source_tables": [
                    "pool_membership",
                    "windows_15s_grid_source",
                    "pool_timeseries",
                    "pool_metadata",
                ],
                "source_algorithm_provenance": ("validated_script.py",),
                "output_columns": ["r_realizable_at_2min"],
                "parameters": {
                    "persistence_seconds": 60,
                    "max_drop_pct": 0.1,
                    "min_liq_during_persistence_usd": 5000,
                    "min_liq_at_entry_usd": 5000,
                    "exit_at_inception_min": 60,
                    "cutoff_minutes": [2],
                },
            }
        )


def test_target_recipe_spec_requires_unique_source_algorithm_provenance() -> None:
    """Target recipes should reject duplicate provenance entries."""

    with pytest.raises(
        ValidationError,
        match="source_algorithm_provenance must be unique",
    ):
        TargetRecipeSpec.model_validate(
            {
                "schema_version": "v1",
                "title": "Duplicate Provenance Target Recipe",
                "target_recipe_id": "r_realizable_60s_v1",
                "target_input_source_kind": "frozen_export_raw_tables_v1",
                "recipe_kind": "r_realizable_custom",
                "required_source_tables": [
                    "pool_membership",
                    "windows_15s_grid_source",
                    "pool_timeseries",
                    "pool_metadata",
                ],
                "source_algorithm_provenance": [
                    "validated_script.py",
                    "validated_script.py",
                ],
                "output_columns": ["r_realizable_60s_at_2min"],
                "parameters": {
                    "persistence_seconds": 60,
                    "max_drop_pct": 0.1,
                    "min_liq_during_persistence_usd": 5000,
                    "min_liq_at_entry_usd": 5000,
                    "exit_at_inception_min": 60,
                    "cutoff_minutes": [2],
                },
            }
        )


def test_target_recipe_spec_rejects_legacy_output_fields_alias() -> None:
    """Target recipes should require the canonical output_columns field name."""

    with pytest.raises(ValidationError, match="output_columns"):
        TargetRecipeSpec.model_validate(
            {
                "schema_version": "v1",
                "title": "Legacy Target Recipe",
                "target_recipe_id": "r_realizable_60s_v1",
                "target_input_source_kind": "frozen_export_raw_tables_v1",
                "recipe_kind": "r_realizable_custom",
                "required_source_tables": [
                    "pool_membership",
                    "windows_15s_grid_source",
                    "pool_timeseries",
                    "pool_metadata",
                ],
                "source_algorithm_provenance": ["validated_script.py"],
                "output_fields": ["r_realizable_60s_at_2min"],
                "parameters": {
                    "persistence_seconds": 60,
                    "max_drop_pct": 0.1,
                    "min_liq_during_persistence_usd": 5000,
                    "min_liq_at_entry_usd": 5000,
                    "exit_at_inception_min": 60,
                    "cutoff_minutes": [2],
                },
            }
        )


def test_research_family_spec_rejects_mismatched_target_template() -> None:
    """Research families should render cutoff-honest target fields."""

    with pytest.raises(ValidationError, match="canonical target recipe field"):
        ResearchFamilySpec.model_validate(
            {
                "schema_version": "v1",
                "title": "Bad Research Family",
                "family_id": "frontier_buy_cutoff_proving_v1",
                "dataset_id": "dataset_v1",
                "export_id": "export_v1",
                "label_view_id": "research_label_matrix_v1",
                "target_recipe_id": "r_realizable_60s_v1",
                "base_representation_id": "dense_grid_15s_v1",
                "cutoff_minutes": [2, 15],
                "split_profile": {
                    "split_id": "pool_split_seed42_research_label_matrix_v1",
                    "title": "Research Split",
                    "seed": 42,
                    "partitions": [
                        {"name": "train", "ratio": 0.7},
                        {"name": "validation", "ratio": 0.15},
                        {"name": "test", "ratio": 0.15},
                    ],
                    "label_view_id": "research_label_matrix_v1",
                },
                "feature_profiles": [
                    {
                        "profile_id": "frontier_buy",
                        "feature_frame_id_template": "frontier_t{cutoff}_research_buy_v1",
                        "title_template": "Frontier T{cutoff} Research Buy",
                        "feature_columns": [
                            {
                                "name": "liquidity_usd",
                                "source": "dense_grid_15s_v1",
                            }
                        ],
                    }
                ],
                "task_profiles": [
                    {
                        "profile_id": "buy_binary",
                        "task_id_template": "buy_binary_t{cutoff}_research_v1",
                        "title_template": "Buy Binary T{cutoff}",
                        "framing": "discriminator",
                        "supervision_mode": "supervised",
                        "label_role": "target",
                        "target_kind": "binary",
                        "target_field_template": "r_wrong_60s_at_{cutoff}min",
                        "target_definition_template": "r_wrong_60s_at_{cutoff}min >= 2.0",
                        "default_output_kind": "binary_score",
                        "primary_metric": "average_precision",
                        "evaluation_metrics": ["average_precision"],
                    }
                ],
                "pipeline_profiles": [
                    {
                        "profile_id": "single_stage",
                        "pipeline_id_template": "frontier_buy_t{cutoff}_research_v1",
                        "title_template": "Frontier Buy T{cutoff}",
                        "feature_profile_id": "frontier_buy",
                        "task_profile_id": "buy_binary",
                        "model_id": "lgbm_buy_v1",
                        "training_policy": {
                            "mode": "oof_kfold",
                            "n_splits": 5,
                        },
                    }
                ],
            }
        )


def test_research_family_spec_requires_split_label_root_to_match_family() -> None:
    """Generated splits should not root on a different label view than pipelines."""

    with pytest.raises(ValidationError, match="split_profile.label_view_id"):
        ResearchFamilySpec.model_validate(
            {
                "schema_version": "v1",
                "title": "Split Mismatch Research Family",
                "family_id": "frontier_buy_cutoff_proving_v1",
                "dataset_id": "dataset_v1",
                "export_id": "export_v1",
                "label_view_id": "research_label_matrix_v1",
                "target_recipe_id": "r_realizable_60s_v1",
                "base_representation_id": "dense_grid_15s_v1",
                "cutoff_minutes": [2],
                "split_profile": {
                    "split_id": "pool_split_seed42_research_label_matrix_v1",
                    "title": "Research Split",
                    "seed": 42,
                    "partitions": [
                        {"name": "train", "ratio": 0.7},
                        {"name": "validation", "ratio": 0.15},
                        {"name": "test", "ratio": 0.15},
                    ],
                    "label_view_id": "r_realizable_scam_v3",
                },
                "feature_profiles": [
                    {
                        "profile_id": "frontier_buy",
                        "feature_frame_id_template": "frontier_t{cutoff}_research_buy_v1",
                        "title_template": "Frontier T{cutoff} Research Buy",
                        "feature_columns": [
                            {
                                "name": "liquidity_usd",
                                "source": "dense_grid_15s_v1",
                            }
                        ],
                    }
                ],
                "task_profiles": [
                    {
                        "profile_id": "buy_binary",
                        "task_id_template": "buy_binary_t{cutoff}_research_v1",
                        "title_template": "Buy Binary T{cutoff}",
                        "framing": "discriminator",
                        "supervision_mode": "supervised",
                        "label_role": "target",
                        "target_kind": "binary",
                        "target_field_template": "r_realizable_60s_at_{cutoff}min",
                        "target_definition_template": "r_realizable_60s_at_{cutoff}min >= 2.0",
                        "default_output_kind": "binary_score",
                        "primary_metric": "average_precision",
                        "evaluation_metrics": ["average_precision"],
                    }
                ],
                "pipeline_profiles": [
                    {
                        "profile_id": "single_stage",
                        "pipeline_id_template": "frontier_buy_t{cutoff}_research_v1",
                        "title_template": "Frontier Buy T{cutoff}",
                        "feature_profile_id": "frontier_buy",
                        "task_profile_id": "buy_binary",
                        "model_id": "lgbm_buy_v1",
                        "training_policy": {
                            "mode": "oof_kfold",
                            "n_splits": 5,
                        },
                    }
                ],
            }
        )


def test_task_spec_requires_target_field_for_target_label_role() -> None:
    """Supervised target tasks should expose the exact field they train on."""

    with pytest.raises(ValidationError, match="target_field"):
        TaskSpec.model_validate(
            {
                "schema_version": "v1",
                "title": "Missing Target Field",
                "task_id": "missing_target_field_v1",
                "framing": "discriminator",
                "supervision_mode": "supervised",
                "label_role": "target",
                "target_kind": "binary",
                "label_view_id": "labels_v1",
                "label_fields": ["r_realizable_60s_at_2min"],
                "target_definition": "r_realizable_60s_at_2min >= 2.0",
                "cutoff_minutes": 2,
                "default_output_kind": "binary_score",
                "primary_metric": "average_precision",
                "evaluation_metrics": ["average_precision"],
            }
        )


def test_split_spec_requires_pool_address_grouping() -> None:
    """Run 3b split specs should enforce pool-address grouping."""

    with pytest.raises(ValidationError, match="group_key must be 'pool_address'"):
        SplitSpec.model_validate(
            {
                "schema_version": "v1",
                "title": "Bad Group Key Split",
                "split_id": "bad_split_v1",
                "dataset_id": "dataset_v1",
                "export_id": "export_v1",
                "group_key": "token_mint",
                "seed": 42,
                "partitions": [
                    {"name": "train", "ratio": 0.7},
                    {"name": "test", "ratio": 0.3},
                ],
            }
        )


def test_feature_spec_requires_train_only_fit_for_learned_preprocessing() -> None:
    """Learned preprocessing should fail closed when fit_on_train_only is disabled."""

    with pytest.raises(ValidationError, match="fit_on_train_only=true"):
        FeatureSpec.model_validate(
            {
                "schema_version": "v1",
                "title": "Bad Feature Spec",
                "feature_frame_id": "frontier_t15_v1",
                "dataset_id": "dataset_v1",
                "export_id": "export_v1",
                "representation_ids": ["dense_grid_15s_v1"],
                "cutoff": "t15",
                "feature_columns": [
                    {
                        "name": "liquidity_usd",
                        "source": "dense_grid_15s_v1",
                    }
                ],
                "preprocessing": {
                    "normalize": True,
                    "imputation": "median",
                    "fit_on_train_only": False,
                },
            }
        )


def test_filtered_universe_requires_immutable_sibling_lineage() -> None:
    """Filtered universes should not reuse the source lineage identifier."""

    with pytest.raises(ValidationError, match="immutable sibling"):
        FilteredUniverseSpec.model_validate(
            {
                "schema_version": "v1",
                "title": "Bad Filtered Universe",
                "filtered_universe_id": "behavior_trajectory_t15_v1",
                "lineage_kind": "immutable_filtered_sibling",
                "universe_scope": "official_experiment",
                "source_lineage": {
                    "dataset_id": "helios_research_v1",
                    "export_id": "export_seed_v1",
                    "feature_frame_id": "behavior_trajectory_t15_v1",
                    "feature_frame_artifact_fingerprint": "feature_fp_v1",
                    "split_id": "pool_split_seed42_v1",
                    "split_artifact_fingerprint": "split_fp_v1",
                    "cohort_key": "pool_address",
                },
                "filter": {
                    "field": "liquidity_usd_locf_step_03",
                    "comparator": ">=",
                    "value": 5000.0,
                    "null_policy": "exclude",
                    "source_lineage_id": "behavior_trajectory_t15_v1",
                },
                "preserve_all_row_diagnostics": True,
                "denominator_disclosure": {
                    "total_source_rows": 10,
                    "total_filtered_rows": 5,
                    "source_split_counts": {
                        "train": 7,
                        "validation": 2,
                        "test": 1,
                    },
                    "filtered_split_counts": {
                        "train": 4,
                        "validation": 1,
                        "test": 0,
                    },
                    "null_filtered_rows": 1,
                },
                "cohort_fingerprint": "cohort_fp_v1",
                "filtered_universe_fingerprint": "universe_fp_v1",
            }
        )


def test_relational_output_spec_rejects_cluster_labels_as_stage_features() -> None:
    """Cluster-label outputs should stay audit-only in the shared contract."""

    with pytest.raises(ValidationError, match="audit_only"):
        RelationalOutputColumnSpec(
            name="cluster_id",
            kind="cluster_label",
            output_mode="stage_feature",
        )


def test_relational_output_spec_accepts_target_task_id_for_neighbor_ratio() -> None:
    """Neighbor-label outputs may reference a binary task instead of a raw label field."""

    output = RelationalOutputColumnSpec(
        name="winner_neighbor_ratio",
        kind="neighbor_label_ratio",
        target_task_id="buy_binary",
    )

    assert output.target_task_id == "buy_binary"
    assert output.label_field is None


def test_relational_output_spec_rejects_multiple_label_sources() -> None:
    """Neighbor-label outputs should declare exactly one label source."""

    with pytest.raises(
        ValidationError,
        match="exactly one of label_field or target_task_id",
    ):
        RelationalOutputColumnSpec(
            name="winner_neighbor_ratio",
            kind="neighbor_label_ratio",
            label_field="r_realizable",
            target_task_id="buy_binary",
        )


def test_relational_sidecar_spec_rejects_multiple_label_sources() -> None:
    """Retrieval sidecars should not mix raw-label and task-target sources."""

    with pytest.raises(
        ValidationError,
        match="at most one of label_field or target_task_id",
    ):
        RelationalSidecarSpec(
            kind="retrieval_rows",
            sink="run_local",
            label_field="r_realizable",
            target_task_id="buy_binary",
        )


def test_prediction_stage_accepts_relational_runtime_features() -> None:
    """Prediction stages should expose the shared relational declaration surface."""

    stage = PredictionStageSpec.model_validate(
        {
            "id": "buy_stage",
            "kind": "prediction_stage",
            "feature_frame_id": "frontier_t15_v1",
            "model_id": "lgbm_buy_v1",
            "output_heads": [
                {
                    "head_id": "buy_binary",
                    "task_id": "buy_binary",
                    "output_kind": "binary_score",
                }
            ],
            "relational_runtime_features": [
                {
                    "transform_id": "trader_kmeans_v1",
                    "method": "kmeans_centroid_features",
                    "input_columns": [
                        "pool_age_seconds",
                        "liquidity_usd",
                        "volume_15s",
                    ],
                    "params": {"n_clusters": 2, "random_state": 42},
                    "output_columns": [
                        {
                            "name": "kmeans_nearest_distance",
                            "kind": "nearest_centroid_distance",
                        },
                        {
                            "name": "kmeans_cluster_id",
                            "kind": "cluster_label",
                            "output_mode": "audit_only",
                        },
                    ],
                }
            ],
        }
    )

    assert stage.relational_runtime_features[0].transform_id == "trader_kmeans_v1"


def test_non_prediction_stage_rejects_relational_runtime_features() -> None:
    """Non-prediction nodes should fail closed on relational declarations."""

    with pytest.raises(ValidationError, match="relational_runtime_features"):
        DecisionStageSpec.model_validate(
            {
                "id": "buy_gate",
                "kind": "decision_stage",
                "policy": ThresholdPolicySpec(
                    type="threshold",
                    input_head={"stage_id": "buy_stage", "head_id": "buy_binary"},
                    field="primary_value",
                    ge=0.5,
                ).model_dump(mode="json"),
                "relational_runtime_features": [
                    RelationalRuntimeFeatureSpec(
                        transform_id="bad_transform",
                        method="kmeans_centroid_features",
                        input_columns=["feature_a"],
                        params={"n_clusters": 2, "random_state": 42},
                        output_columns=[
                            RelationalOutputColumnSpec(
                                name="distance",
                                kind="nearest_centroid_distance",
                            )
                        ],
                    ).model_dump(mode="json")
                ],
            }
        )


def _sidecar_corpus(
    *,
    corpus_id: str,
    export_id: str,
    label_availability_policy: str,
    dataset_id: str = "pull_ad_v1",
    source_feature_frame_id: str = "behavior_trajectory_t15_v1",
    split_id: str = "pool_split_seed42_v1",
    included_exports: tuple[str, ...] = (),
    excluded_exports: tuple[str, ...] = (),
    required_train_eligibility_export_ids: tuple[str, ...] = (),
    required_train_eligibility_artifact_ids: tuple[str, ...] = (),
    train_eligibility_refs: tuple[TrainEligibilityRef, ...] = (),
) -> SidecarCorpusRef:
    """Return one sidecar corpus-ref helper payload for P0 model tests."""

    return SidecarCorpusRef.model_validate(
        {
            "corpus_id": corpus_id,
            "dataset_id": dataset_id,
            "export_id": export_id,
            "source_feature_frame_id": source_feature_frame_id,
            "split_id": split_id,
            "included_exports": included_exports,
            "excluded_exports": excluded_exports,
            "label_availability_policy": label_availability_policy,
            "required_train_eligibility_export_ids": (
                required_train_eligibility_export_ids
            ),
            "required_train_eligibility_artifact_ids": (
                required_train_eligibility_artifact_ids
            ),
            "train_eligibility_refs": [
                ref.model_dump(mode="json") for ref in train_eligibility_refs
            ],
        }
    )


def _sidecar_recipe_payload() -> dict[str, object]:
    """Return one valid sidecar-recipe spec payload for P1 tests."""

    return {
        "schema_version": "v1",
        "sidecar_recipe_id": "organic_quality_reference_v1",
        "title": "Organic Quality Reference V1",
        "recipe_kind": "supervised_transform",
        "implementation": {
            "module": "dev.ml_lab.lib.sidecars.organic_quality",
            "fit_function": "fit",
            "transform_function": "transform",
        },
        "cutoff_minutes": 15,
        "row_grain": "pool_address_split",
        "join_keys": ["pool_address", "split"],
        "input_columns": ["feature_a", "feature_b"],
        "forbidden_transform_columns": ["r_realizable", "organic_label"],
        "target_dependency": "fit_only",
        "fit_label_view_id": "labels_v1",
        "fit_label_fields": ["organic_label"],
        "output_columns": [{"name": "organic_quality_score", "kind": "score"}],
        "promotion_status_floor": "recipe_backed",
    }
