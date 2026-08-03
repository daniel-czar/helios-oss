"""Tests for decision funnel manifest validation."""

from __future__ import annotations

from copy import deepcopy
from decimal import Decimal

import pytest

from helios.prediction.funnel import (
    DecisionFunnelManifestError,
    parse_decision_funnel_manifest,
)


def _active_model(
    model_id: str,
    *,
    consumes: list[str] | None = None,
    status: str = "active",
) -> dict[str, object]:
    """Return one model-stage manifest item for tests."""

    return {
        "id": model_id,
        "status": status,
        "artifact_name": f"{model_id}_artifact",
        "artifact_version": "1.0.0",
        "consumes": consumes or ["base_features"],
        "terminal_routes": {
            "buy": f"{model_id}_buy",
            "no_buy": f"{model_id}_no_buy",
        },
    }


def _manifest(
    *,
    models: list[dict[str, object]] | None = None,
    sidecars: list[dict[str, object]] | None = None,
    terminal_mapping: dict[str, object] | None = None,
    arbitration: dict[str, object] | None = None,
) -> dict[str, object]:
    """Return a valid decision_funnel_v1 manifest baseline."""

    manifest: dict[str, object] = {
        "runtime_family": "decision_funnel_v1",
        "runtime_version": "pumpswap_decision_funnel_v1.0.0",
        "stage_sets": [
            {
                "id": "stage1_cascade_v1",
                "kind": "hard_gate",
                "status": "active",
                "enabled_rules": ["g0", "g1"],
            }
        ],
        "models": models or [_active_model("model_a")],
        "terminal_mapping": terminal_mapping
        or {
            "buy_routes": ["model_a_buy"],
            "no_buy_routes": ["model_a_no_buy", "stage1_reject"],
        },
        "arbitration": arbitration
        or {
            "status": "active",
            "priority": ["model_a"],
            "tie_break": {"id": "routing_tie_break_v1", "status": "inactive"},
        },
        "exit_policies": [
            {
                "id": "default_current_runtime_exit",
                "status": "active",
                "source": "existing_runtime_default",
            }
        ],
    }
    if sidecars is not None:
        manifest["sidecars"] = sidecars
    return manifest


def test_valid_a_only_manifest_parses() -> None:
    """A single active A model can own live buy/no-buy routes."""

    manifest = parse_decision_funnel_manifest(_manifest())

    assert manifest.runtime_version == "pumpswap_decision_funnel_v1.0.0"
    assert manifest.models[0].model_id == "model_a"
    assert manifest.terminal_mapping.buy_routes == ("model_a_buy",)


def test_valid_a_c_manifest_parses_with_b_pending() -> None:
    """Pending B topology can exist without artifact preflight or live routes."""

    models = [
        _active_model("model_a"),
        {"id": "model_b", "status": "pending"},
        _active_model("model_c"),
    ]
    manifest = parse_decision_funnel_manifest(
        _manifest(
            models=models,
            terminal_mapping={
                "buy_routes": ["model_a_buy", "model_c_buy"],
                "no_buy_routes": ["model_a_no_buy", "model_c_no_buy"],
            },
            arbitration={
                "status": "active",
                "priority": ["model_b", "model_a", "model_c"],
            },
        )
    )

    assert [model.status for model in manifest.models] == [
        "active",
        "pending",
        "active",
    ]


def test_valid_a_b_c_manifest_parses_with_active_sidecar() -> None:
    """A+B+C can parse when B's required sidecar is active and packaged."""

    models = [
        _active_model("model_a"),
        _active_model("model_b", consumes=["base_features", "sidecar.neighborhood"]),
        _active_model("model_c"),
    ]
    manifest = parse_decision_funnel_manifest(
        _manifest(
            models=models,
            sidecars=[
                {
                    "id": "neighborhood",
                    "status": "active",
                    "package_artifact_name": "sidecar_package_neighborhood",
                    "package_artifact_version": "1.0.0",
                    "required_for": ["model_b"],
                    "fail_behavior": "fail_closed",
                    "output_columns": ["neighbor_label_ratio"],
                }
            ],
            terminal_mapping={
                "buy_routes": ["model_a_buy", "model_b_buy", "model_c_buy"],
                "no_buy_routes": [
                    "model_a_no_buy",
                    "model_b_no_buy",
                    "model_c_no_buy",
                ],
            },
            arbitration={
                "status": "active",
                "priority": ["model_b", "model_a", "model_c"],
            },
        )
    )

    assert manifest.sidecars[0].sidecar_id == "neighborhood"


def test_pending_model_artifact_is_not_required() -> None:
    """Pending and inactive models can appear before final artifacts exist."""

    payload = _manifest(
        models=[
            {"id": "model_a", "status": "pending"},
            {"id": "model_b", "status": "inactive"},
        ],
        terminal_mapping={"buy_routes": [], "no_buy_routes": ["stage1_reject"]},
        arbitration={"status": "inactive", "priority": ["model_a", "model_b"]},
    )

    manifest = parse_decision_funnel_manifest(payload)

    assert [model.artifact_name for model in manifest.models] == [None, None]


def test_active_model_artifact_is_required() -> None:
    """Active model stages cannot start without artifact refs."""

    payload = _manifest(models=[{"id": "model_a", "status": "active"}])

    with pytest.raises(DecisionFunnelManifestError, match="Active model 'model_a'"):
        parse_decision_funnel_manifest(payload)


def test_active_sidecar_package_artifact_is_required() -> None:
    """Active sidecars require package artifact refs."""

    payload = _manifest(
        models=[
            _active_model("model_b", consumes=["base_features", "sidecar.neighborhood"])
        ],
        sidecars=[
            {
                "id": "neighborhood",
                "status": "active",
                "required_for": ["model_b"],
                "fail_behavior": "fail_closed",
            }
        ],
        terminal_mapping={
            "buy_routes": ["model_b_buy"],
            "no_buy_routes": ["model_b_no_buy"],
        },
        arbitration={"status": "active", "priority": ["model_b"]},
    )

    with pytest.raises(DecisionFunnelManifestError, match="Active sidecar"):
        parse_decision_funnel_manifest(payload)


def test_inactive_required_sidecar_cannot_be_consumed_by_active_stage() -> None:
    """Active model stages cannot consume inactive sidecars."""

    payload = _manifest(
        models=[
            _active_model("model_b", consumes=["base_features", "sidecar.neighborhood"])
        ],
        sidecars=[
            {
                "id": "neighborhood",
                "status": "inactive",
                "package_artifact_name": "sidecar_package_neighborhood",
                "package_artifact_version": "1.0.0",
                "required_for": ["model_b"],
                "fail_behavior": "fail_closed",
            }
        ],
        terminal_mapping={
            "buy_routes": ["model_b_buy"],
            "no_buy_routes": ["model_b_no_buy"],
        },
        arbitration={"status": "active", "priority": ["model_b"]},
    )

    with pytest.raises(DecisionFunnelManifestError, match="must be active"):
        parse_decision_funnel_manifest(payload)


def test_duplicate_stage_model_sidecar_ids_reject() -> None:
    """Ids are unique across stage, model, and sidecar namespaces."""

    payload = _manifest(
        models=[_active_model("stage1_cascade_v1")],
        terminal_mapping={
            "buy_routes": ["stage1_cascade_v1_buy"],
            "no_buy_routes": ["stage1_cascade_v1_no_buy"],
        },
        arbitration={"status": "active", "priority": ["stage1_cascade_v1"]},
    )

    with pytest.raises(DecisionFunnelManifestError, match="Duplicate"):
        parse_decision_funnel_manifest(payload)


def test_retryable_terminal_no_buy_route_rejects() -> None:
    """Retryable infrastructure/topology states cannot be terminal [0] routes."""

    payload = _manifest(
        terminal_mapping={
            "buy_routes": ["model_a_buy"],
            "no_buy_routes": ["model_a_no_buy", "infrastructure_unavailable"],
        }
    )

    with pytest.raises(DecisionFunnelManifestError, match="retryable"):
        parse_decision_funnel_manifest(payload)


def test_active_stage_set_kind_must_be_closed_set() -> None:
    """Manifest-first preflight rejects unknown active stage kinds."""

    payload = _manifest()
    payload["stage_sets"] = [
        {
            "id": "stage1_cascade_v1",
            "kind": "nonsense",
            "status": "active",
            "enabled_rules": ["g0"],
        }
    ]

    with pytest.raises(DecisionFunnelManifestError, match="Invalid stage kind"):
        parse_decision_funnel_manifest(payload)


def test_active_hard_gate_reject_route_must_be_terminal_mapped() -> None:
    """Active hard-gate terminal reject routes must be manifest no-buy routes."""

    payload = _manifest()
    payload["stage_sets"] = [
        {
            "id": "stage1_cascade_v1",
            "kind": "hard_gate",
            "status": "active",
            "enabled_rules": ["g0"],
            "terminal_routes": {"reject": "unmapped_stage1_reject"},
        }
    ]

    with pytest.raises(DecisionFunnelManifestError, match="reject route"):
        parse_decision_funnel_manifest(payload)


def test_diagnostic_hard_gate_reject_route_cannot_be_live_terminal() -> None:
    """Diagnostic hard-gate route declarations cannot map to live no-buy routes."""

    payload = _manifest()
    payload["stage_sets"] = [
        {
            "id": "stage1_shadow",
            "kind": "hard_gate",
            "status": "diagnostic",
            "enabled_rules": ["g0"],
            "terminal_routes": {"reject": "stage1_reject"},
        }
    ]

    with pytest.raises(DecisionFunnelManifestError, match="diagnostic"):
        parse_decision_funnel_manifest(payload)


def test_diagnostic_stage_is_trace_only() -> None:
    """Diagnostic model routes cannot be mapped to live buy decisions."""

    payload = _manifest(
        models=[
            _active_model("model_a"),
            _active_model("model_shadow", status="diagnostic"),
        ],
        terminal_mapping={
            "buy_routes": ["model_a_buy", "model_shadow_buy"],
            "no_buy_routes": ["model_a_no_buy"],
        },
        arbitration={"status": "active", "priority": ["model_a", "model_shadow"]},
    )

    with pytest.raises(DecisionFunnelManifestError, match="diagnostic model"):
        parse_decision_funnel_manifest(payload)


def test_active_model_routes_must_be_terminal_mapped() -> None:
    """Active model terminal routes must appear in the manifest mapping."""

    payload = _manifest(
        terminal_mapping={
            "buy_routes": ["some_other_buy"],
            "no_buy_routes": ["model_a_no_buy"],
        }
    )

    with pytest.raises(DecisionFunnelManifestError, match="buy route"):
        parse_decision_funnel_manifest(payload)


def test_live_buy_routes_must_be_owned_by_active_models() -> None:
    """Terminal buy routes cannot name orphan topology routes."""

    payload = _manifest(
        terminal_mapping={
            "buy_routes": ["model_a_buy", "orphan_buy"],
            "no_buy_routes": ["model_a_no_buy"],
        }
    )

    with pytest.raises(DecisionFunnelManifestError, match="owned by active model"):
        parse_decision_funnel_manifest(payload)


def test_arbitration_refs_must_exist() -> None:
    """Arbitration priority references are validated against declared models."""

    payload = deepcopy(_manifest())
    payload["arbitration"] = {"status": "active", "priority": ["model_a", "model_z"]}

    with pytest.raises(DecisionFunnelManifestError, match="unknown model 'model_z'"):
        parse_decision_funnel_manifest(payload)


def test_active_tie_break_requires_active_arbitration() -> None:
    """An active tie-break cannot run under inactive arbitration."""

    payload = deepcopy(_manifest())
    payload["arbitration"] = {
        "status": "inactive",
        "priority": ["model_a"],
        "tie_break": {"id": "routing_tie_break_v1", "status": "active"},
    }

    with pytest.raises(DecisionFunnelManifestError, match="Active tie-break"):
        parse_decision_funnel_manifest(payload)


def test_active_resolved_exit_policy_must_map_live_buy_route() -> None:
    """Route-specific exit policies are explicit resolved buy-route metadata."""

    payload = _manifest()
    payload["exit_policies"] = [
        {
            "id": "model_a_exit_v1",
            "status": "active",
            "policy_version": "1.0.0",
            "target_multiple": "3.5",
            "max_hold_seconds": 7200,
            "buy_routes": ["model_a_buy"],
        }
    ]

    manifest = parse_decision_funnel_manifest(payload)

    assert manifest.exit_policies[0].policy_id == "model_a_exit_v1"
    assert manifest.exit_policies[0].target_multiple == Decimal("3.5")
    assert manifest.exit_policies[0].max_hold_seconds == 7200
    assert manifest.exit_policies[0].buy_routes == ("model_a_buy",)


def test_active_unresolved_route_specific_exit_policy_rejects() -> None:
    """Active route-specific exit policy declarations must be resolved."""

    payload = _manifest()
    payload["exit_policies"] = [
        {
            "id": "model_a_exit_v1",
            "status": "active",
            "buy_routes": ["model_a_buy"],
        }
    ]

    with pytest.raises(DecisionFunnelManifestError, match="unresolved"):
        parse_decision_funnel_manifest(payload)


def test_active_exit_policy_non_hour_hold_rejects() -> None:
    """Outbox seconds must persist exactly into hour-based open_positions."""

    payload = _manifest()
    payload["exit_policies"] = [
        {
            "id": "model_a_exit_v1",
            "status": "active",
            "target_multiple": "3.5",
            "max_hold_seconds": 5400,
            "buy_routes": ["model_a_buy"],
        }
    ]

    with pytest.raises(DecisionFunnelManifestError, match="whole hours"):
        parse_decision_funnel_manifest(payload)


def test_existing_runtime_default_exit_policy_cannot_map_route() -> None:
    """Default-runtime source remains default behavior, not a route override."""

    payload = _manifest()
    payload["exit_policies"] = [
        {
            "id": "default_current_runtime_exit",
            "status": "active",
            "source": "existing_runtime_default",
            "buy_routes": ["model_a_buy"],
        }
    ]

    with pytest.raises(DecisionFunnelManifestError, match="existing_runtime_default"):
        parse_decision_funnel_manifest(payload)
