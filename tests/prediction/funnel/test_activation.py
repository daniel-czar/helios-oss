"""Tests for decision-funnel activation verification."""

from __future__ import annotations

from copy import deepcopy

from helios.prediction.funnel.activation import verify_decision_funnel_activation
from helios.prediction.funnel.rules import FixtureRuleEvaluator


def _manifest() -> dict[str, object]:
    """Return a valid activation-ready funnel manifest."""

    return {
        "runtime_family": "decision_funnel_v1",
        "runtime_version": "pumpswap_decision_funnel_v1.0.0",
        "stage_sets": [
            {
                "id": "stage1_cascade_v1",
                "kind": "hard_gate",
                "status": "active",
                "enabled_rules": ["g0", "g1"],
                "terminal_routes": {"reject": "stage1_reject"},
            }
        ],
        "sidecars": [
            {
                "id": "neighborhood_similarity_v1",
                "status": "active",
                "package_artifact_name": "sidecar_package_neighborhood_similarity_v1",
                "package_artifact_version": "1.0.0",
                "mode": "fresh_transform",
                "required_for": ["model_b"],
                "fail_behavior": "fail_closed",
                "output_columns": ["neighbor_label_ratio"],
            },
            {
                "id": "shadow_neighbors_v1",
                "status": "diagnostic",
                "fail_behavior": "diagnostic_only",
                "output_columns": ["shadow_ratio"],
            },
        ],
        "models": [
            {
                "id": "model_b",
                "status": "active",
                "artifact_name": "specialist_model_b",
                "artifact_version": "1.0.0",
                "consumes": [
                    "base_features",
                    "sidecar.neighborhood_similarity_v1",
                ],
                "terminal_routes": {
                    "buy": "model_b_buy",
                    "no_buy": "model_b_no_buy",
                },
            },
            {
                "id": "model_c",
                "status": "pending",
                "artifact_name": "specialist_model_c",
                "artifact_version": "1.0.0",
            },
        ],
        "terminal_mapping": {
            "buy_routes": ["model_b_buy"],
            "no_buy_routes": ["stage1_reject", "model_b_no_buy"],
        },
        "arbitration": {"status": "active", "priority": ["model_b"]},
        "exit_policies": [
            {
                "id": "default_current_runtime_exit",
                "status": "active",
                "source": "existing_runtime_default",
            }
        ],
    }


def _sidecar_package() -> dict[str, object]:
    """Return a valid promoted sidecar package manifest."""

    return {
        "artifact_kind": "sidecar_package",
        "sidecar_package_id": "neighborhood_similarity_package_v1",
        "artifact_fingerprint": "package_fp_v1",
        "required_sidecar_recipe_ids": ["neighborhood_similarity_recipe_v1"],
        "required_sidecar_state_refs": [
            {
                "sidecar_state_id": "neighborhood_state_v1",
                "sidecar_recipe_id": "neighborhood_similarity_recipe_v1",
                "artifact_fingerprint": "state_fp_v1",
            }
        ],
        "required_sidecar_frame_refs": [
            {
                "dataset_id": "fresh_pumpswap_eval_v1",
                "sidecar_frame_id": "neighborhood_similarity_frame_v1",
                "artifact_fingerprint": "frame_fp_v1",
            }
        ],
        "expected_output_schemas": {
            "fresh_pumpswap_eval_v1:neighborhood_similarity_frame_v1": [
                {"name": "neighbor_label_ratio", "kind": "score"}
            ]
        },
        "expected_materialization_modes": {
            "fresh_pumpswap_eval_v1:neighborhood_similarity_frame_v1": (
                "fresh_transform"
            )
        },
        "package_validation_status": "passed",
        "required_package_kind": "scorer",
        "semantic_validation_required": True,
        "semantic_contract_refs": ["neighborhood_similarity_semantic_v1"],
        "target_access_audit": {
            "loaded_label_sources": [],
            "loaded_target_sources": [],
            "evaluation_deferred_until_after_freeze": True,
            "passed": True,
        },
        "upstream_artifacts": [
            {
                "artifact_kind": "sidecar_state",
                "artifact_id": "neighborhood_state_v1",
                "artifact_fingerprint": "state_fp_v1",
            },
            {
                "artifact_kind": "sidecar_frame",
                "artifact_id": (
                    "fresh_pumpswap_eval_v1:neighborhood_similarity_frame_v1"
                ),
                "artifact_fingerprint": "frame_fp_v1",
            },
            {
                "artifact_kind": "semantic_contract",
                "artifact_id": "neighborhood_similarity_semantic_v1",
                "artifact_fingerprint": "semantic_fp_v1",
            },
        ],
    }


def _model_artifact() -> dict[str, object]:
    """Return a valid active model-stage artifact manifest."""

    return {
        "artifact_kind": "decision_funnel_model_stage",
        "model_id": "model_b",
        "validation_status": "passed",
        "consumes": ["base_features", "sidecar.neighborhood_similarity_v1"],
        "terminal_routes": {
            "buy": "model_b_buy",
            "no_buy": "model_b_no_buy",
        },
        "output_fields": ["outcome", "score"],
        "evaluator_kind": "production_scorer_future",
    }


def _rule_evaluators() -> dict[str, FixtureRuleEvaluator]:
    """Return executable fixture evaluators for active hard-gate rules."""

    evaluator = FixtureRuleEvaluator(evaluations_by_pool={})
    return {"g0": evaluator, "g1": evaluator}


def test_activation_verifier_succeeds_with_active_bundle() -> None:
    """Active manifest, model, and required sidecar contracts verify together."""

    calls: list[tuple[str, str]] = []

    def load_artifact(name: str, version: str) -> object:
        calls.append((name, version))
        if name.startswith("sidecar_package"):
            return _sidecar_package()
        if name.startswith("specialist_model"):
            return _model_artifact()
        raise AssertionError(f"unexpected artifact {name}:{version}")

    result = verify_decision_funnel_activation(
        _manifest(),
        artifact_loader=load_artifact,
        rule_evaluators=_rule_evaluators(),
    )

    assert result.ok
    assert result.summary is not None
    assert result.summary.active_hard_gate_stage_sets == 1
    assert result.summary.active_hard_gate_rules == 2
    assert result.summary.active_specialist_models == 1
    assert result.summary.active_required_sidecars == 1
    assert result.summary.diagnostic_sidecars == 1
    assert result.summary.loaded_model_artifacts == 1
    assert result.summary.loaded_sidecar_packages == 1
    assert calls == [
        ("sidecar_package_neighborhood_similarity_v1", "1.0.0"),
        ("specialist_model_b", "1.0.0"),
    ]


def test_activation_verifier_fails_active_rules_without_evaluators() -> None:
    """Active enabled_rules require executable rule evaluators before startup."""

    result = verify_decision_funnel_activation(
        _manifest(),
        artifact_loader=lambda _name, _version: _model_artifact(),
    )

    assert not result.ok
    assert result.issues == (
        "Active hard-gate rules require registered evaluators; "
        "missing 2 rule evaluator(s).",
    )


def test_activation_verifier_fails_missing_active_model_artifact() -> None:
    """Missing active model artifacts fail activation without leaking raw refs."""

    def load_artifact(name: str, _version: str) -> object:
        if name.startswith("sidecar_package"):
            return _sidecar_package()
        raise FileNotFoundError("missing /tmp/models/secret_model.json")

    result = verify_decision_funnel_activation(
        _manifest(),
        artifact_loader=load_artifact,
        rule_evaluators=_rule_evaluators(),
    )

    assert not result.ok
    assert any(issue.startswith("model artifact:") for issue in result.issues)
    assert "secret_model" not in " ".join(result.issues)
    assert "specialist_model_b" not in " ".join(result.issues)


def test_activation_verifier_fails_malformed_required_sidecar_package() -> None:
    """Malformed required sidecar package manifests fail activation."""

    package = _sidecar_package()
    package["package_validation_status"] = "failed"

    def load_artifact(name: str, _version: str) -> object:
        if name.startswith("sidecar_package"):
            return package
        return _model_artifact()

    result = verify_decision_funnel_activation(
        _manifest(),
        artifact_loader=load_artifact,
        rule_evaluators=_rule_evaluators(),
    )

    assert not result.ok
    assert any(issue.startswith("sidecar package:") for issue in result.issues)


def test_activation_verifier_does_not_load_pending_or_inactive_refs() -> None:
    """Pending/inactive topology refs do not become activation blockers."""

    payload = _manifest()
    sidecars = payload["sidecars"]
    assert isinstance(sidecars, list)
    assert isinstance(sidecars[0], dict)
    sidecars[0]["status"] = "inactive"
    sidecars[0]["required_for"] = []
    models = payload["models"]
    assert isinstance(models, list)
    models[0]["status"] = "pending"
    payload["terminal_mapping"] = {"buy_routes": [], "no_buy_routes": ["stage1_reject"]}
    payload["arbitration"] = {"status": "inactive", "priority": ["model_b"]}

    calls: list[tuple[str, str]] = []

    def load_artifact(name: str, version: str) -> object:
        calls.append((name, version))
        raise AssertionError("pending/inactive refs should not load")

    result = verify_decision_funnel_activation(
        payload,
        artifact_loader=load_artifact,
        rule_evaluators=_rule_evaluators(),
    )

    assert result.ok
    assert calls == []
    assert result.summary is not None
    assert result.summary.active_specialist_models == 0
    assert result.summary.loaded_model_artifacts == 0
    assert result.summary.loaded_sidecar_packages == 0


def test_activation_verifier_requires_active_models_in_arbitration_priority() -> None:
    """Activation topology requires active specialists to be covered by arbitration."""

    payload = deepcopy(_manifest())
    payload["arbitration"] = {"status": "active", "priority": ["model_c"]}

    result = verify_decision_funnel_activation(
        payload,
        artifact_loader=lambda _name, _version: _model_artifact(),
        rule_evaluators=_rule_evaluators(),
    )

    assert not result.ok
    assert result.issues == (
        "Active arbitration priority must include every active specialist model; "
        "missing 1 active model(s).",
    )


def test_activation_verifier_accepts_active_resolved_route_specific_exit_policy() -> (
    None
):
    """Activation allows active resolved exit policies linked to live buy routes."""

    payload = deepcopy(_manifest())
    payload["exit_policies"] = [
        {
            "id": "model_b_exit_v1",
            "status": "active",
            "target_multiple": 3,
            "max_hold_seconds": 7200,
            "buy_routes": ["model_b_buy"],
        }
    ]

    result = verify_decision_funnel_activation(
        payload,
        artifact_loader=lambda name, _version: (
            _sidecar_package()
            if name.startswith("sidecar_package")
            else _model_artifact()
        ),
        rule_evaluators=_rule_evaluators(),
    )

    assert result.ok
    assert result.summary is not None
    assert result.summary.active_exit_policies == 1


def test_activation_verifier_rejects_active_unresolved_exit_policy() -> None:
    """Activation continues to reject active unresolved exit-policy declarations."""

    payload = deepcopy(_manifest())
    payload["exit_policies"] = [
        {
            "id": "model_b_exit_v1",
            "status": "active",
            "buy_routes": ["model_b_buy"],
        }
    ]

    result = verify_decision_funnel_activation(
        payload,
        artifact_loader=lambda _name, _version: _model_artifact(),
        rule_evaluators=_rule_evaluators(),
    )

    assert not result.ok
    assert "unresolved" in result.issues[0]
