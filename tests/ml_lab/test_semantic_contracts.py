"""Tests for P3 semantic contracts and decision-stack validation."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Callable

import pytest
import yaml  # type: ignore[import-untyped]

from dev.ml_lab.lib.specs.loaders import SpecLoaderError
from dev.ml_lab.lib.specs.validation import SpecValidationError, validate_spec_tree


def test_valid_semantic_contract_fixture_loads_and_validates(tmp_path: Path) -> None:
    """Representative taxonomy examples should fit the semantic contract model."""

    spec_root = tmp_path / "specs"
    _write_semantic_contract(spec_root, _semantic_contract_payload())

    loaded_specs = validate_spec_tree(spec_root)

    contract = loaded_specs.semantic_contracts["fresh_pumpswap_semantic_v1"]
    feature_names = {feature.feature_name for feature in contract.features}
    assert {
        "hybrid_candidate_score",
        "primary_leaf_emerald_share",
        "canonical_349__random_forest__oof_score",
        "nearest_emerald_distance",
    } <= feature_names
    conditional = next(
        feature
        for feature in contract.features
        if feature.feature_name == "nearest_emerald_distance"
    )
    assert conditional.pull_e_packageability == "packageable_if_scorer_exists"
    assert conditional.required_package_kind == "reference_package"
    assert conditional.blocks_packageability is True


def test_semantic_contract_rejects_duplicate_component_ids(tmp_path: Path) -> None:
    """Component IDs should be locally unique within a semantic contract."""

    spec_root = tmp_path / "specs"
    payload = _semantic_contract_payload()
    duplicate_component = deepcopy(payload["components"][0])
    assert isinstance(payload["components"], list)
    payload["components"].append(duplicate_component)
    _write_semantic_contract(spec_root, payload)

    with pytest.raises(SpecLoaderError, match="duplicate component IDs"):
        validate_spec_tree(spec_root)


def test_semantic_contract_rejects_duplicate_feature_names(tmp_path: Path) -> None:
    """Feature names should be locally unique within a semantic contract."""

    spec_root = tmp_path / "specs"
    payload = _semantic_contract_payload()
    duplicate_feature = deepcopy(payload["features"][0])
    assert isinstance(payload["features"], list)
    payload["features"].append(duplicate_feature)
    _write_semantic_contract(spec_root, payload)

    with pytest.raises(SpecLoaderError, match="duplicate feature names"):
        validate_spec_tree(spec_root)


def test_semantic_contract_rejects_unknown_feature_source_component(
    tmp_path: Path,
) -> None:
    """Feature source components should resolve in the loaded semantic register."""

    spec_root = tmp_path / "specs"
    payload = _semantic_contract_payload()
    features = payload["features"]
    assert isinstance(features, list)
    unknown_source_feature = dict(features[0])
    unknown_source_feature["source_component_id"] = "missing_component_v1"
    features[0] = unknown_source_feature
    _write_semantic_contract(spec_root, payload)

    with pytest.raises(
        SpecValidationError, match="references missing source component"
    ):
        validate_spec_tree(spec_root)


@pytest.mark.parametrize(
    "mutation",
    [
        {
            "feature_time_class": "posthoc_diagnostic",
            "score_time_available": False,
            "pull_e_packageability": "packageable",
        },
        {
            "feature_time_class": "forbidden_target",
            "score_time_available": True,
            "pull_e_packageability": "packageable",
        },
    ],
)
def test_posthoc_or_forbidden_target_feature_cannot_be_pull_e_packageable(
    tmp_path: Path,
    mutation: dict[str, object],
) -> None:
    """Post-hoc and forbidden target-derived columns should not pass as Pull E inputs."""

    spec_root = tmp_path / "specs"
    payload = _semantic_contract_payload()
    _mutate_feature(payload, "hybrid_candidate_score", mutation)
    _write_semantic_contract(spec_root, payload)

    with pytest.raises(SpecLoaderError):
        validate_spec_tree(spec_root)


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (
            {
                "scored_row_label_dependency": "forbidden",
                "pull_e_packageability": "packageable",
            },
            "label dependency blocks Pull E",
        ),
        (
            {
                "scored_row_future_dependency": "forbidden",
                "pull_e_packageability": "forbidden",
                "live_packageability": "packageable",
            },
            "future dependency blocks live",
        ),
    ],
)
def test_scored_row_dependency_blocks_fresh_packageability(
    tmp_path: Path,
    mutation: dict[str, object],
    message: str,
) -> None:
    """Scored-row label or future dependence should block fresh packageability."""

    spec_root = tmp_path / "specs"
    payload = _semantic_contract_payload()
    _mutate_feature(payload, "primary_leaf_emerald_share", mutation)
    _write_semantic_contract(spec_root, payload)

    with pytest.raises(SpecLoaderError, match=message):
        validate_spec_tree(spec_root)


def test_refit_state_is_not_a_packageable_score_materialization_mode(
    tmp_path: Path,
) -> None:
    """refit_state is state lifecycle provenance, not a scored-row feature mode."""

    spec_root = tmp_path / "specs"
    payload = _semantic_contract_payload()
    _mutate_feature(
        payload,
        "primary_leaf_emerald_share",
        {"score_materialization_mode": "refit_state"},
    )
    _write_semantic_contract(spec_root, payload)

    with pytest.raises(SpecLoaderError, match="heldout-safe or fresh"):
        validate_spec_tree(spec_root)


def test_refit_state_is_not_a_packageable_component_mode(
    tmp_path: Path,
) -> None:
    """Component packageability cannot certify a fitted-state lifecycle marker."""

    spec_root = tmp_path / "specs"
    payload = _semantic_contract_payload()
    _mutate_component(
        payload,
        "organic_quality_reference_v1",
        {"score_materialization_mode": "refit_state"},
    )
    _write_semantic_contract(spec_root, payload)

    with pytest.raises(SpecLoaderError, match="packageable components require"):
        validate_spec_tree(spec_root)


def test_live_only_packageable_feature_cannot_use_refit_state_mode(
    tmp_path: Path,
) -> None:
    """Live packageability should obey the same fresh-score lifecycle modes."""

    spec_root = tmp_path / "specs"
    payload = _semantic_contract_payload()
    _mutate_feature(
        payload,
        "primary_leaf_emerald_share",
        {
            "pull_e_packageability": "forbidden",
            "live_packageability": "packageable",
            "score_materialization_mode": "refit_state",
        },
    )
    _write_semantic_contract(spec_root, payload)

    with pytest.raises(SpecLoaderError, match="packageable features require"):
        validate_spec_tree(spec_root)


def test_old_reference_package_conditional_phrase_is_rejected(
    tmp_path: Path,
) -> None:
    """V1 should use packageable_if_scorer_exists plus required_package_kind."""

    spec_root = tmp_path / "specs"
    payload = _semantic_contract_payload()
    _mutate_feature(
        payload,
        "nearest_emerald_distance",
        {"pull_e_packageability": "packageable_if_reference_package_exists"},
    )
    _write_semantic_contract(spec_root, payload)

    with pytest.raises(
        SpecLoaderError, match="packageable_if_reference_package_exists"
    ):
        validate_spec_tree(spec_root)


def test_conditional_packageability_requires_package_kind(
    tmp_path: Path,
) -> None:
    """Conditional scorer/reference packageability should stay blocking."""

    spec_root = tmp_path / "specs"
    payload = _semantic_contract_payload()
    _mutate_feature(
        payload,
        "nearest_emerald_distance",
        {"required_package_kind": "none"},
    )
    _write_semantic_contract(spec_root, payload)

    with pytest.raises(SpecLoaderError, match="requires required_package_kind"):
        validate_spec_tree(spec_root)


def test_oof_and_fold_local_outputs_cannot_be_fresh_packageable(
    tmp_path: Path,
) -> None:
    """Train OOF/fold-local surfaces should require a final-fit scorer equivalent."""

    spec_root = tmp_path / "specs"
    payload = _semantic_contract_payload()
    _mutate_feature(
        payload,
        "canonical_349__random_forest__oof_score",
        {
            "pull_e_packageability": "packageable",
            "live_packageability": "forbidden",
            "required_package_kind": "none",
        },
    )
    _write_semantic_contract(spec_root, payload)

    with pytest.raises(SpecLoaderError, match="train_oof|fold_local_oof"):
        validate_spec_tree(spec_root)


def test_sidecar_recipe_references_must_resolve_when_present(
    tmp_path: Path,
) -> None:
    """Semantic sidecar references should point at loaded sidecar recipe specs."""

    spec_root = tmp_path / "specs"
    payload = _semantic_contract_payload()
    _mutate_component(
        payload,
        "organic_quality_reference_v1",
        {"sidecar_recipe_id": "organic_quality_reference_v1"},
    )
    _mutate_feature(
        payload,
        "nearest_emerald_distance",
        {"sidecar_recipe_id": "organic_quality_reference_v1"},
    )
    _write_semantic_contract(spec_root, payload)

    with pytest.raises(SpecValidationError, match="references missing sidecar recipe"):
        validate_spec_tree(spec_root)

    _write_sidecar_recipe(spec_root, _sidecar_recipe_payload())
    loaded_specs = validate_spec_tree(spec_root)

    assert "organic_quality_reference_v1" in loaded_specs.sidecar_recipes


def test_duplicate_component_ids_across_contracts_are_ambiguous(
    tmp_path: Path,
) -> None:
    """Stack component references should not be ambiguous across contracts."""

    spec_root = tmp_path / "specs"
    first_payload = _semantic_contract_payload()
    second_payload = _semantic_contract_payload()
    second_payload["semantic_contract_id"] = "fresh_pumpswap_semantic_copy_v1"
    second_payload["title"] = "Fresh PumpSwap Semantic Copy V1"
    _write_semantic_contract(spec_root, first_payload)
    _write_semantic_contract(
        spec_root,
        second_payload,
        filename="fresh_pumpswap_semantic_copy_v1.yaml",
    )

    with pytest.raises(SpecValidationError, match="unique across loaded contracts"):
        validate_spec_tree(spec_root)


def test_valid_decision_stack_hard_gate_fixture_loads_and_validates(
    tmp_path: Path,
) -> None:
    """A hard scam filter can route failures terminally and passes downstream."""

    spec_root = tmp_path / "specs"
    _write_semantic_contract(spec_root, _semantic_contract_payload())
    _write_decision_stack(spec_root, _decision_stack_payload())

    loaded_specs = validate_spec_tree(spec_root)

    stack = loaded_specs.decision_stacks["fresh_stack_scam_gate_then_quality_v1"]
    assert stack.stages[0].route_policy.fail_route == "terminal_no_touch"
    assert stack.stages[0].denominator_accounting.root_row_count == 8000


def test_decision_stack_rejects_duplicate_stage_ids(tmp_path: Path) -> None:
    """Stage IDs should be locally unique."""

    spec_root = tmp_path / "specs"
    _write_semantic_contract(spec_root, _semantic_contract_payload())
    payload = _decision_stack_payload()
    duplicate_stage = deepcopy(payload["stages"][0])
    assert isinstance(payload["stages"], list)
    payload["stages"].append(duplicate_stage)
    _write_decision_stack(spec_root, payload)

    with pytest.raises(SpecLoaderError, match="duplicate stage IDs"):
        validate_spec_tree(spec_root)


def test_decision_stack_rejects_unknown_component_id(tmp_path: Path) -> None:
    """Decision stack stages should reference semantic components."""

    spec_root = tmp_path / "specs"
    _write_semantic_contract(spec_root, _semantic_contract_payload())
    payload = _decision_stack_payload()
    stages = payload["stages"]
    assert isinstance(stages, list)
    bad_stage = dict(stages[0])
    bad_stage["component_id"] = "missing_component_v1"
    stages[0] = bad_stage
    _write_decision_stack(spec_root, payload)

    with pytest.raises(SpecValidationError, match="missing semantic component"):
        validate_spec_tree(spec_root)


def test_hard_gate_without_fail_closed_default_route_fails(tmp_path: Path) -> None:
    """Hard gates should not have ambiguous default routing in V1."""

    spec_root = tmp_path / "specs"
    _write_semantic_contract(spec_root, _semantic_contract_payload())
    payload = _decision_stack_payload()
    route_policy = _first_stage_route_policy(payload)
    route_policy["default_route"] = "terminal_abstain"
    _write_decision_stack(spec_root, payload)

    with pytest.raises(SpecLoaderError, match="default_route='forbidden'"):
        validate_spec_tree(spec_root)


def test_terminal_route_without_reason_column_fails(tmp_path: Path) -> None:
    """Terminal fail routes need a reason column for operator accounting."""

    spec_root = tmp_path / "specs"
    _write_semantic_contract(spec_root, _semantic_contract_payload())
    payload = _decision_stack_payload()
    stages = payload["stages"]
    assert isinstance(stages, list)
    first_stage = dict(stages[0])
    first_stage.pop("terminal_reason_column")
    stages[0] = first_stage
    _write_decision_stack(spec_root, payload)

    with pytest.raises(SpecValidationError, match="terminal_reason_column"):
        validate_spec_tree(spec_root)


@pytest.mark.parametrize(
    "payload_factory",
    [
        lambda: _unknown_route_stack_payload(),
        lambda: _backward_route_stack_payload(),
    ],
)
def test_decision_stack_rejects_unknown_or_backward_route_targets(
    tmp_path: Path,
    payload_factory: Callable[[], dict[str, object]],
) -> None:
    """V1 stack routes should only point forward or to final/terminal routes."""

    spec_root = tmp_path / "specs"
    _write_semantic_contract(spec_root, _semantic_contract_payload())
    payload = payload_factory()
    _write_decision_stack(spec_root, payload)

    with pytest.raises(SpecValidationError, match="unknown stage|later stage"):
        validate_spec_tree(spec_root)


def test_decision_stack_rejects_unreachable_named_route_population(
    tmp_path: Path,
) -> None:
    """A named-route consumer must consume a route emitted by an earlier stage."""

    spec_root = tmp_path / "specs"
    _write_semantic_contract(spec_root, _semantic_contract_payload())
    payload = _decision_stack_payload()
    stages = payload["stages"]
    if not isinstance(stages, list):
        raise TypeError("stages fixture must be a list")
    stages.append(
        {
            "stage_id": "organic_quality_stage",
            "component_id": "organic_quality_reference_v1",
            "stage_kind": "scorer",
            "consumes_population": "named_route",
            "consumes_route": "ghost_route",
            "required_input_columns": ["hard_scam_filter_output"],
            "emitted_columns": ["organic_quality_score"],
            "route_policy": {
                "pass_condition": {
                    "kind": "threshold",
                    "column": "organic_quality_score",
                    "operator": ">=",
                    "value": 0.75,
                },
                "fail_condition": {
                    "kind": "threshold",
                    "column": "organic_quality_score",
                    "operator": "<",
                    "value": 0.75,
                },
                "pass_route": "pass_to_organic_quality",
                "pass_route_outcome": "final_candidate_set",
                "fail_route": "terminal_no_touch",
                "default_route": "forbidden",
            },
            "denominator_accounting": {"mode": "preserve_full_denominator"},
            "terminal_reason_column": "organic_quality_terminal_reason",
        }
    )
    _write_decision_stack(spec_root, payload)

    with pytest.raises(SpecValidationError, match="consumes unknown prior route"):
        validate_spec_tree(spec_root)


def test_denominator_counts_must_reconcile_to_root_count(tmp_path: Path) -> None:
    """Full-denominator reports should reconcile pass/fail/abstain/no-score rows."""

    spec_root = tmp_path / "specs"
    _write_semantic_contract(spec_root, _semantic_contract_payload())
    payload = _decision_stack_payload()
    denominator = _first_stage_denominator(payload)
    denominator["pass_count"] = 1200
    _write_decision_stack(spec_root, payload)

    with pytest.raises(SpecLoaderError, match="counts must reconcile"):
        validate_spec_tree(spec_root)


def test_survivor_only_denominator_evidence_fails_full_denominator_stack(
    tmp_path: Path,
) -> None:
    """A full-denominator stack should reject survivor-only evidence."""

    spec_root = tmp_path / "specs"
    _write_semantic_contract(spec_root, _semantic_contract_payload())
    payload = _decision_stack_payload()
    denominator = _first_stage_denominator(payload)
    denominator["mode"] = "survivor_only"
    _write_decision_stack(spec_root, payload)

    with pytest.raises(SpecValidationError, match="survivor-only"):
        validate_spec_tree(spec_root)


def _write_semantic_contract(
    spec_root: Path,
    payload: dict[str, object],
    *,
    filename: str = "fresh_pumpswap_semantic_v1.yaml",
) -> None:
    """Write one semantic contract fixture under a temporary spec root."""

    _write_yaml_payload(spec_root / "semantic_contracts" / filename, payload)


def _write_decision_stack(spec_root: Path, payload: dict[str, object]) -> None:
    """Write one decision-stack fixture under a temporary spec root."""

    _write_yaml_payload(
        spec_root / "decision_stacks" / "fresh_stack_scam_gate_then_quality_v1.yaml",
        payload,
    )


def _write_sidecar_recipe(spec_root: Path, payload: dict[str, object]) -> None:
    """Write one sidecar recipe fixture under a temporary spec root."""

    _write_yaml_payload(
        spec_root / "sidecar_recipes" / "organic_quality_reference_v1.yaml",
        payload,
    )


def _write_yaml_payload(path: Path, payload: dict[str, object]) -> None:
    """Write one YAML payload to disk."""

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")


def _mutate_component(
    payload: dict[str, object],
    component_id: str,
    mutation: dict[str, object],
) -> None:
    """Apply a shallow mutation to one component fixture."""

    components = payload["components"]
    if not isinstance(components, list):
        raise TypeError("components fixture must be a list")
    for index, component in enumerate(components):
        if not isinstance(component, dict):
            raise TypeError("component fixture must be a mapping")
        if component["component_id"] == component_id:
            mutated_component = dict(component)
            mutated_component.update(mutation)
            components[index] = mutated_component
            return
    raise AssertionError(f"unknown component fixture: {component_id}")


def _mutate_feature(
    payload: dict[str, object],
    feature_name: str,
    mutation: dict[str, object],
) -> None:
    """Apply a shallow mutation to one feature fixture."""

    features = payload["features"]
    if not isinstance(features, list):
        raise TypeError("features fixture must be a list")
    for index, feature in enumerate(features):
        if not isinstance(feature, dict):
            raise TypeError("feature fixture must be a mapping")
        if feature["feature_name"] == feature_name:
            mutated_feature = dict(feature)
            mutated_feature.update(mutation)
            features[index] = mutated_feature
            return
    raise AssertionError(f"unknown feature fixture: {feature_name}")


def _first_stage_route_policy(payload: dict[str, object]) -> dict[str, object]:
    """Return the first-stage route policy from a stack payload."""

    stages = payload["stages"]
    if not isinstance(stages, list) or not isinstance(stages[0], dict):
        raise TypeError("stages fixture must be a list of mappings")
    route_policy = stages[0]["route_policy"]
    if not isinstance(route_policy, dict):
        raise TypeError("route_policy fixture must be a mapping")
    return route_policy


def _first_stage_denominator(payload: dict[str, object]) -> dict[str, object]:
    """Return the first-stage denominator contract from a stack payload."""

    stages = payload["stages"]
    if not isinstance(stages, list) or not isinstance(stages[0], dict):
        raise TypeError("stages fixture must be a list of mappings")
    denominator = stages[0]["denominator_accounting"]
    if not isinstance(denominator, dict):
        raise TypeError("denominator_accounting fixture must be a mapping")
    return denominator


def _semantic_contract_payload() -> dict[str, object]:
    """Return a representative P3 semantic contract fixture."""

    return {
        "schema_version": "v1",
        "semantic_contract_id": "fresh_pumpswap_semantic_v1",
        "title": "Fresh PumpSwap Semantic Contract V1",
        "contract_name": "Fresh PumpSwap Semantic Contract V1",
        "status": "promotion_candidate",
        "components": [
            {
                "component_id": "g1_hard_scam_filter_rule_v1",
                "component_name": "G1 Hard Scam Filter Rule V1",
                "component_role": "gate",
                "funnel_position": "scam_filter",
                "decision_power": "neckbreaker",
                "fit_universe": "none",
                "score_universe": "pull_e",
                "learned_state_role": "none",
                "score_materialization_mode": "none",
                "output_kind": "flag",
                "promotion_status": "promotion_candidate",
                "packageability_check": {
                    "packageability": "packageable",
                    "required_package_kind": "none",
                    "reason": "Pure score-time hard gate.",
                    "blocking": False,
                },
            },
            {
                "component_id": "organic_quality_reference_v1",
                "component_name": "Organic Quality Reference V1",
                "component_role": "geometry_reference",
                "funnel_position": "organic_quality",
                "decision_power": "strong_gate",
                "fit_universe": "pull_ad",
                "score_universe": "pull_e",
                "learned_state_role": "heldout_safe_final_fit",
                "score_materialization_mode": "heldout_safe_transform",
                "output_kind": "score",
                "promotion_status": "promotion_candidate",
                "packageability_check": {
                    "packageability": "packageable_if_scorer_exists",
                    "required_package_kind": "reference_package",
                    "reason": "Reference package must be proven before P4 pass.",
                    "blocking": True,
                },
            },
            {
                "component_id": "hybrid_candidate_diagnostic_v1",
                "component_name": "Hybrid Candidate Diagnostic V1",
                "component_role": "diagnostic",
                "funnel_position": "review_surface",
                "decision_power": "diagnostic_only",
                "fit_universe": "sealed_holdout_forbidden",
                "score_universe": "diagnostic_ad_only",
                "learned_state_role": "diagnostic_state",
                "score_materialization_mode": "diagnostic_transform",
                "output_kind": "score",
                "promotion_status": "diagnostic_only",
                "packageability_check": {
                    "packageability": "forbidden",
                    "required_package_kind": "none",
                    "reason": "Post-hoc outcome-derived diagnostic.",
                    "blocking": True,
                },
            },
        ],
        "features": [
            {
                "feature_name": "hard_scam_filter_output",
                "source_component_id": "g1_hard_scam_filter_rule_v1",
                "feature_role": "policy_flag",
                "feature_time_class": "ex_ante",
                "score_time_available": True,
                "fit_time_label_dependency": "none",
                "scored_row_label_dependency": "none",
                "scored_row_future_dependency": "none",
                "fold_safety": "not_applicable",
                "learned_state_role": "none",
                "score_materialization_mode": "none",
                "pull_e_packageability": "packageable",
                "live_packageability": "packageable",
                "required_package_kind": "none",
                "reason": "Hard rule output uses score-time state only.",
            },
            {
                "feature_name": "primary_leaf_emerald_share",
                "source_component_id": "organic_quality_reference_v1",
                "feature_role": "fitted_geometry",
                "feature_time_class": "fit_label_reference",
                "score_time_available": True,
                "fit_time_label_dependency": "ad_labels",
                "scored_row_label_dependency": "none",
                "scored_row_future_dependency": "none",
                "fold_safety": "final_fit_only",
                "learned_state_role": "heldout_safe_final_fit",
                "score_materialization_mode": "heldout_safe_transform",
                "pull_e_packageability": "packageable",
                "live_packageability": "packageable",
                "required_package_kind": "none",
                "reason": "A-D labels define leaf reference; Pull E contributes only T3 features.",
            },
            {
                "feature_name": "canonical_349__random_forest__oof_score",
                "source_component_id": "organic_quality_reference_v1",
                "feature_role": "model_prediction",
                "feature_time_class": "oof_prediction",
                "score_time_available": True,
                "fit_time_label_dependency": "fold_train_labels",
                "scored_row_label_dependency": "none",
                "scored_row_future_dependency": "none",
                "fold_safety": "fold_safe",
                "learned_state_role": "fold_local_oof",
                "score_materialization_mode": "train_oof",
                "pull_e_packageability": "packageable_if_scorer_exists",
                "live_packageability": "packageable_if_scorer_exists",
                "required_package_kind": "scorer",
                "reason": "Pull E needs a final-fit scorer equivalent, not the AD OOF column.",
            },
            {
                "feature_name": "nearest_emerald_distance",
                "source_component_id": "organic_quality_reference_v1",
                "feature_role": "distance",
                "feature_time_class": "fit_label_reference",
                "score_time_available": True,
                "fit_time_label_dependency": "historical_reference_labels",
                "scored_row_label_dependency": "none",
                "scored_row_future_dependency": "none",
                "fold_safety": "final_fit_only",
                "learned_state_role": "heldout_safe_final_fit",
                "score_materialization_mode": "fresh_transform",
                "pull_e_packageability": "packageable_if_scorer_exists",
                "live_packageability": "packageable_if_scorer_exists",
                "required_package_kind": "reference_package",
                "reason": "A-D emerald anchors require a reference package proof.",
            },
            {
                "feature_name": "hybrid_candidate_score",
                "source_component_id": "hybrid_candidate_diagnostic_v1",
                "feature_role": "diagnostic_label",
                "feature_time_class": "posthoc_diagnostic",
                "score_time_available": False,
                "fit_time_label_dependency": "ad_outcomes",
                "scored_row_label_dependency": "forbidden",
                "scored_row_future_dependency": "forbidden",
                "fold_safety": "not_fold_safe",
                "learned_state_role": "diagnostic_state",
                "score_materialization_mode": "diagnostic_transform",
                "pull_e_packageability": "forbidden",
                "live_packageability": "forbidden",
                "required_package_kind": "none",
                "reason": "Formula includes realized outcome and post-hoc provenance pieces.",
            },
        ],
    }


def _decision_stack_payload() -> dict[str, object]:
    """Return a representative hard-gate decision-stack fixture."""

    return {
        "schema_version": "v1",
        "decision_stack_id": "fresh_stack_scam_gate_then_quality_v1",
        "title": "Fresh Stack Scam Gate Then Quality V1",
        "stack_name": "Fresh Stack Scam Gate Then Quality V1",
        "stack_status": "promotion_candidate",
        "root_universe_ref": "pull_e_v1/full_denominator",
        "root_row_count_contract": "preserve_full_denominator",
        "root_input_columns": ["pool_address", "hard_scam_filter_output"],
        "stack_output_kind": "filtered_population",
        "stages": [
            {
                "stage_id": "hard_scam_filter",
                "component_id": "g1_hard_scam_filter_rule_v1",
                "stage_kind": "hard_gate",
                "consumes_population": "root",
                "required_input_columns": ["hard_scam_filter_output"],
                "emitted_columns": [
                    "hard_scam_filter_output",
                    "hard_scam_terminal_reason",
                ],
                "route_policy": {
                    "pass_condition": {
                        "kind": "column_value",
                        "column": "hard_scam_filter_output",
                        "operator": "=",
                        "value": "pass",
                    },
                    "fail_condition": {
                        "kind": "column_value",
                        "column": "hard_scam_filter_output",
                        "operator": "=",
                        "value": "no_touch",
                    },
                    "pass_route": "pass_to_organic_quality",
                    "pass_route_outcome": "final_candidate_set",
                    "fail_route": "terminal_no_touch",
                    "default_route": "forbidden",
                },
                "denominator_accounting": {
                    "mode": "preserve_full_denominator",
                    "root_row_count": 8000,
                    "input_count": 8000,
                    "pass_count": 1250,
                    "fail_count": 6750,
                    "abstain_count": 0,
                    "no_score_count": 0,
                    "denominator_accounting_report_ref": "reports/full_denominator.json",
                },
                "terminal_reason_column": "hard_scam_terminal_reason",
            }
        ],
        "final_outputs": {
            "selected_route": "pass_to_organic_quality",
            "terminal_routes": ["terminal_no_touch"],
            "required_reports": [
                "full_denominator_counts",
                "terminal_reason_counts",
            ],
            "output_columns": [
                "hard_scam_filter_output",
                "hard_scam_terminal_reason",
            ],
        },
    }


def _unknown_route_stack_payload() -> dict[str, object]:
    """Return a stack payload whose pass route references a missing stage."""

    payload = _decision_stack_payload()
    route_policy = _first_stage_route_policy(payload)
    route_policy["pass_route"] = "missing_stage"
    route_policy["pass_route_outcome"] = "next_stage"
    return payload


def _backward_route_stack_payload() -> dict[str, object]:
    """Return a two-stage stack payload with a backward pass route."""

    payload = _decision_stack_payload()
    stages = payload["stages"]
    if not isinstance(stages, list) or not isinstance(stages[0], dict):
        raise TypeError("stages fixture must be a list of mappings")
    first_stage = stages[0]
    route_policy = first_stage["route_policy"]
    if not isinstance(route_policy, dict):
        raise TypeError("route_policy fixture must be a mapping")
    route_policy["pass_route"] = "organic_quality_stage"
    route_policy["pass_route_outcome"] = "next_stage"
    stages.append(
        {
            "stage_id": "organic_quality_stage",
            "component_id": "organic_quality_reference_v1",
            "stage_kind": "scorer",
            "consumes_population": "prior_stage_pass",
            "required_input_columns": ["hard_scam_filter_output"],
            "emitted_columns": ["organic_quality_score"],
            "route_policy": {
                "pass_condition": {
                    "kind": "threshold",
                    "column": "organic_quality_score",
                    "operator": ">=",
                    "value": 0.75,
                },
                "fail_condition": {
                    "kind": "threshold",
                    "column": "organic_quality_score",
                    "operator": "<",
                    "value": 0.75,
                },
                "pass_route": "hard_scam_filter",
                "pass_route_outcome": "next_stage",
                "fail_route": "terminal_no_touch",
                "default_route": "forbidden",
            },
            "denominator_accounting": {
                "mode": "preserve_full_denominator",
            },
            "terminal_reason_column": "organic_quality_terminal_reason",
        }
    )
    return payload


def _sidecar_recipe_payload() -> dict[str, object]:
    """Return a valid sidecar-recipe YAML payload for reference tests."""

    return {
        "schema_version": "v1",
        "sidecar_recipe_id": "organic_quality_reference_v1",
        "title": "Organic Quality Reference V1",
        "recipe_kind": "supervised_transform",
        "implementation": {
            "module": "dev.ml_lab.lib.sidecars.recipes",
            "fit_function": "fit_proving_score",
            "transform_function": "transform_proving_score",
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
