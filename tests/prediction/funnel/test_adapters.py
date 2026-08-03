"""Tests for decision funnel storage adapters."""

from __future__ import annotations

from decimal import Decimal

import pytest

from helios.prediction.funnel.adapters import (
    prediction_result_from_funnel_outcome,
    terminal_decision_to_prediction_result,
)
from helios.prediction.funnel.contracts import (
    AUDIT_ONLY_QUEUE_DISPOSITION,
    TRADING_CLAIMABLE_QUEUE_DISPOSITION,
    DecisionFunnelRetryableNoDecisionError,
    ExitPolicyRef,
    RetryableNoDecision,
    SidecarProvenance,
    StageResult,
    TerminalDecision,
)


def test_terminal_buy_maps_to_singleton_one() -> None:
    """Terminal buy decisions map to [1] and remain trading-claimable."""

    decision = TerminalDecision(
        outcome="buy",
        durability="durable_terminal",
        queue_disposition=TRADING_CLAIMABLE_QUEUE_DISPOSITION,
        route_id="model_a_buy",
        reason="model_a_threshold_met",
        funnel_version="pumpswap_decision_funnel_v1.0.0",
        buy_prediction_set=[1],
        buy_probability=Decimal("0.91"),
        entry_liquidity_usd=Decimal("6400.25"),
        stage_results=(
            StageResult(
                stage_id="model_a",
                status="active",
                outcome="buy",
                reason="threshold_met",
                score=Decimal("0.91"),
            ),
        ),
    )

    result = terminal_decision_to_prediction_result(
        decision,
        pool_address="PoolA",
        main_token_address="MainToken",
        feature_hash_t15="hash15",
    )

    assert result["buy_prediction_set"] == [1]
    assert result["queue_disposition"] == "trading_claimable"
    assert result["buy_probability"] == 0.91
    assert result["entry_liquidity_usd"] == 6400.25
    assert result["frontier_model_version"] == "pumpswap_decision_funnel_v1.0.0"
    assert result["decision_route"] == "model_a_buy"
    assert result["exit_policy_id"] is None


def test_terminal_buy_serializes_resolved_exit_policy() -> None:
    """Terminal buy projection carries only resolved exit metadata fields."""

    decision = TerminalDecision(
        outcome="buy",
        durability="durable_terminal",
        queue_disposition=TRADING_CLAIMABLE_QUEUE_DISPOSITION,
        route_id="model_a_buy",
        reason="model_a_threshold_met",
        funnel_version="pumpswap_decision_funnel_v1.0.0",
        buy_prediction_set=[1],
        buy_probability=Decimal("0.91"),
        entry_liquidity_usd=Decimal("6400.25"),
        exit_policy=ExitPolicyRef(
            policy_id="model_a_exit_v1",
            policy_version="1.0.0",
            target_multiple=Decimal("3.5"),
            max_hold_seconds=7200,
        ),
    )

    result = terminal_decision_to_prediction_result(
        decision,
        pool_address="PoolA",
        main_token_address="MainToken",
    )

    assert result["buy_prediction_set"] == [1]
    assert result["exit_policy_id"] == "model_a_exit_v1"
    assert result["exit_policy_version"] == "1.0.0"
    assert result["exit_target_multiple"] == 3.5
    assert result["exit_max_hold_seconds"] == 7200


def test_durable_no_buy_maps_to_audit_only_zero_without_fake_probability() -> None:
    """Pre-model terminal no-buy keeps buy_probability nullable."""

    decision = TerminalDecision(
        outcome="no_buy",
        durability="durable_terminal",
        queue_disposition=AUDIT_ONLY_QUEUE_DISPOSITION,
        route_id="stage1_reject",
        reason="entry_liquidity_floor_not_met",
        funnel_version="pumpswap_decision_funnel_v1.0.0",
        buy_prediction_set=[0],
        buy_probability=None,
        entry_liquidity_usd=Decimal("1200.00"),
        stage_results=(
            StageResult(
                stage_id="stage1_cascade_v1",
                status="active",
                outcome="reject",
                reason="entry_liquidity_floor_not_met",
                score=None,
                emitted={"entry_liquidity_floor_usd": "5000"},
            ),
        ),
        sidecar_provenance=(
            SidecarProvenance(
                sidecar_id="neighborhood",
                package_id="sidecar_package_neighborhood:1.0.0",
                recipe_id="neighborhood_similarity_v1",
                state_id="state_1",
                frame_id=None,
                payload_fingerprint="sha256:abc",
                materialization_mode="fresh_transform",
            ),
        ),
    )

    result = terminal_decision_to_prediction_result(
        decision,
        pool_address="PoolA",
        main_token_address="MainToken",
    )

    assert result["buy_prediction_set"] == [0]
    assert result["queue_disposition"] == "audit_only"
    assert result["buy_probability"] is None
    assert result["feature_hash_t15"] is None
    assert result["decision_reason"] == "entry_liquidity_floor_not_met"
    assert result["decision_trace"] == {
        "schema_version": "decision_trace_v1",
        "funnel_version": "pumpswap_decision_funnel_v1.0.0",
        "outcome": "no_buy",
        "route_id": "stage1_reject",
        "reason": "entry_liquidity_floor_not_met",
        "stage_results": [
            {
                "stage_id": "stage1_cascade_v1",
                "status": "active",
                "outcome": "reject",
                "reason": "entry_liquidity_floor_not_met",
                "score": None,
                "emitted": {"entry_liquidity_floor_usd": "5000"},
            }
        ],
    }
    assert result["sidecar_versions"] == {
        "neighborhood": "sidecar_package_neighborhood:1.0.0"
    }
    assert result["sidecar_provenance"] == [
        {
            "sidecar_id": "neighborhood",
            "package_id": "sidecar_package_neighborhood:1.0.0",
            "recipe_id": "neighborhood_similarity_v1",
            "state_id": "state_1",
            "frame_id": None,
            "payload_fingerprint": "sha256:abc",
            "materialization_mode": "fresh_transform",
        }
    ]


def test_retryable_no_decision_does_not_map_to_prediction_result() -> None:
    """Retryable no-decision outcomes do not fabricate terminal outbox rows."""

    outcome = RetryableNoDecision(
        reason="active_artifact_unavailable",
        failure_code="ArtifactUnavailable",
        message="active artifact was temporarily unavailable",
        retry_after_seconds=30,
    )

    with pytest.raises(
        DecisionFunnelRetryableNoDecisionError,
        match="temporarily unavailable",
    ):
        prediction_result_from_funnel_outcome(
            outcome,
            pool_address="PoolA",
            main_token_address="MainToken",
        )
