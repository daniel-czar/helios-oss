"""Tests for the decision funnel runner scaffold."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from helios.prediction.funnel import (
    AUDIT_ONLY_QUEUE_DISPOSITION,
    TRADING_CLAIMABLE_QUEUE_DISPOSITION,
    DecisionFunnelAdapterError,
    DecisionFunnelRetryableNoDecisionError,
    DecisionFunnelRunner,
    FixtureCompatibilityStageEvaluator,
    FixtureRuleEvaluator,
    FixtureTieBreakEvaluator,
    FunnelContext,
    ModelStageEvaluation,
    RuleEvaluation,
    RetryableNoDecision,
    TieBreakEvaluation,
    TerminalDecision,
    parse_decision_funnel_manifest,
)
from helios.prediction.funnel.contracts import DecisionFunnelExecutionError
from helios.prediction.prediction_engine import PredictionEngine, PredictionError


def _valid_manifest() -> dict[str, object]:
    """Return a valid active A-only manifest."""

    return {
        "runtime_family": "decision_funnel_v1",
        "runtime_version": "pumpswap_decision_funnel_v1.0.0",
        "models": [
            {
                "id": "model_a",
                "status": "active",
                "artifact_name": "specialist_model_a",
                "artifact_version": "1.0.0",
                "consumes": ["base_features"],
                "terminal_routes": {
                    "buy": "model_a_buy",
                    "no_buy": "model_a_no_buy",
                },
            }
        ],
        "terminal_mapping": {
            "buy_routes": ["model_a_buy"],
            "no_buy_routes": ["model_a_no_buy", "stage1_reject"],
        },
        "arbitration": {"status": "active", "priority": ["model_a"]},
    }


def _active_model_manifest(model_id: str) -> dict[str, object]:
    """Return one active model manifest item."""

    return {
        "id": model_id,
        "status": "active",
        "artifact_name": f"{model_id}_artifact",
        "artifact_version": "1.0.0",
        "consumes": ["base_features"],
        "terminal_routes": {
            "buy": f"{model_id}_buy",
            "no_buy": f"{model_id}_no_buy",
        },
    }


def _multi_active_manifest(
    *,
    model_ids: list[str] | None = None,
    priority: list[str] | None = None,
    aggregate_no_buy: bool = True,
    tie_break_status: str = "inactive",
) -> dict[str, object]:
    """Return a multi-specialist active manifest for arbitration tests."""

    active_model_ids = model_ids or ["model_a", "model_b", "model_c"]
    no_buy_routes = [f"{model_id}_no_buy" for model_id in active_model_ids]
    if aggregate_no_buy:
        no_buy_routes.append("all_active_specialists_abstain")
    return {
        "runtime_family": "decision_funnel_v1",
        "runtime_version": "pumpswap_decision_funnel_v1.0.0",
        "models": [_active_model_manifest(model_id) for model_id in active_model_ids],
        "terminal_mapping": {
            "buy_routes": [f"{model_id}_buy" for model_id in active_model_ids],
            "no_buy_routes": no_buy_routes,
        },
        "arbitration": {
            "status": "active",
            "priority": priority or active_model_ids,
            "tie_break": {
                "id": "routing_tie_break_v1",
                "status": tie_break_status,
            },
        },
    }


def _context(pool_address: str = "PoolA") -> FunnelContext:
    """Return a minimal execution context for runner tests."""

    return FunnelContext(
        pool_address=pool_address,
        main_token_address="MainToken",
        pool_created_at=1_777_777_700,
        prediction_time=1_777_777_820,
        entry_liquidity_usd=Decimal("6400"),
        base_features={},
    )


class _RecordingRuleEvaluator:
    """Rule evaluator that records manifest execution order."""

    def __init__(self, evaluation: RuleEvaluation, calls: list[str]) -> None:
        """Initialize with a fixed evaluation and shared call log."""

        self.evaluation = evaluation
        self.calls = calls

    def evaluate(
        self,
        _context: FunnelContext,
        _stage_set: object,
        rule_id: str,
    ) -> RuleEvaluation:
        """Record the rule id and return the configured evaluation."""

        self.calls.append(rule_id)
        return self.evaluation


def test_runner_owns_typed_manifest_state() -> None:
    """Runner creation parses the manifest into typed config state."""

    runner = DecisionFunnelRunner.from_manifest_payload(_valid_manifest())

    assert runner.runtime_version == "pumpswap_decision_funnel_v1.0.0"
    assert runner.manifest.models[0].model_id == "model_a"


def test_runner_unsupported_active_stage_is_retryable_no_decision() -> None:
    """Unsupported active execution avoids fake terminal no-buy rows."""

    runner = DecisionFunnelRunner.from_manifest_payload(_valid_manifest())

    outcome = runner.execute(_context())

    assert isinstance(outcome, RetryableNoDecision)
    assert outcome.failure_code == "ActiveStageEvaluatorUnavailable"
    with pytest.raises(
        DecisionFunnelRetryableNoDecisionError,
        match="No evaluator",
    ):
        runner.to_prediction_result(
            outcome,
            pool_address="PoolA",
            main_token_address="MainToken",
        )


def test_runner_executes_fixture_compatibility_buy_stage() -> None:
    """Fixture compatibility stage can reproduce a legacy [1] signal."""

    runner = DecisionFunnelRunner.from_manifest_payload(
        _valid_manifest(),
        model_evaluators={
            "model_a": FixtureCompatibilityStageEvaluator.from_prediction_sets(
                {"PoolA": [1]},
                buy_probability_by_pool={"PoolA": "0.91"},
                entry_liquidity_usd_by_pool={"PoolA": "7500"},
            )
        },
    )

    result = runner.generate_frontier_prediction(
        "PoolA",
        "MainToken",
        datetime(2026, 5, 11, tzinfo=timezone.utc),
    )

    assert result["buy_prediction_set"] == [1]
    assert result["queue_disposition"] == "trading_claimable"
    assert result["decision_route"] == "model_a_buy"
    assert result["decision_reason"] == "fixture_compatibility_buy"
    assert result["buy_probability"] == 0.91
    assert result["entry_liquidity_usd"] == 7500.0


def test_terminal_buy_attaches_active_resolved_exit_policy() -> None:
    """Mapped terminal buy routes serialize only resolved exit metadata."""

    manifest = _valid_manifest()
    manifest["exit_policies"] = [
        {
            "id": "model_a_exit_v1",
            "status": "active",
            "policy_version": "1.0.0",
            "target_multiple": "3.5",
            "max_hold_seconds": 7200,
            "buy_routes": ["model_a_buy"],
        }
    ]
    runner = DecisionFunnelRunner.from_manifest_payload(
        manifest,
        model_evaluators={
            "model_a": FixtureCompatibilityStageEvaluator.from_prediction_sets(
                {"PoolA": [1]},
                buy_probability_by_pool={"PoolA": "0.91"},
            )
        },
    )

    result = runner.generate_frontier_prediction(
        "PoolA",
        "MainToken",
        datetime(2026, 5, 11, tzinfo=timezone.utc),
    )

    assert result["buy_prediction_set"] == [1]
    assert result["decision_route"] == "model_a_buy"
    assert result["exit_policy_id"] == "model_a_exit_v1"
    assert result["exit_policy_version"] == "1.0.0"
    assert result["exit_target_multiple"] == 3.5
    assert result["exit_max_hold_seconds"] == 7200


def test_runner_executes_fixture_compatibility_no_buy_stage() -> None:
    """Fixture compatibility stage can reproduce a legacy [0] signal."""

    runner = DecisionFunnelRunner.from_manifest_payload(
        _valid_manifest(),
        model_evaluators={
            "model_a": FixtureCompatibilityStageEvaluator.from_prediction_sets(
                {"PoolA": [0]},
                entry_liquidity_usd_by_pool={"PoolA": "4200"},
            )
        },
    )

    result = runner.generate_frontier_prediction(
        "PoolA",
        "MainToken",
        datetime(2026, 5, 11, tzinfo=timezone.utc),
    )

    assert result["buy_prediction_set"] == [0]
    assert result["queue_disposition"] == "audit_only"
    assert result["decision_route"] == "model_a_no_buy"
    assert result["decision_reason"] == "fixture_compatibility_no_buy"
    assert result["buy_probability"] is None
    assert result["entry_liquidity_usd"] == 4200.0
    assert result["exit_policy_id"] is None
    assert result["exit_target_multiple"] is None
    assert result["exit_max_hold_seconds"] is None


def test_runner_unsupported_fixture_signal_is_retryable() -> None:
    """Unsupported compatibility fixture output remains non-terminal."""

    runner = DecisionFunnelRunner.from_manifest_payload(
        _valid_manifest(),
        model_evaluators={
            "model_a": FixtureCompatibilityStageEvaluator.from_prediction_sets(
                {"PoolA": [0, 1]},
            )
        },
    )

    outcome = runner.execute(_context())

    assert isinstance(outcome, RetryableNoDecision)
    assert outcome.failure_code == "UnsupportedFixturePredictionSet"


def test_priority_arbitration_selects_highest_priority_buy() -> None:
    """A+B+C arbitration selects the first buy in manifest priority order."""

    runner = DecisionFunnelRunner.from_manifest_payload(
        _multi_active_manifest(priority=["model_b", "model_a", "model_c"]),
        model_evaluators={
            "model_a": FixtureCompatibilityStageEvaluator(
                evaluations_by_pool={
                    "PoolA": ModelStageEvaluation(
                        outcome="buy",
                        reason="model_a_buy",
                        score=Decimal("0.91"),
                    )
                }
            ),
            "model_b": FixtureCompatibilityStageEvaluator(
                evaluations_by_pool={
                    "PoolA": ModelStageEvaluation(
                        outcome="buy",
                        reason="model_b_buy",
                        score=Decimal("0.88"),
                    )
                }
            ),
            "model_c": FixtureCompatibilityStageEvaluator(
                evaluations_by_pool={
                    "PoolA": ModelStageEvaluation(
                        outcome="buy",
                        reason="model_c_buy",
                        score=Decimal("0.95"),
                    )
                }
            ),
        },
    )

    result = runner.generate_frontier_prediction(
        "PoolA",
        "MainToken",
        datetime(2026, 5, 11, tzinfo=timezone.utc),
    )

    assert result["buy_prediction_set"] == [1]
    assert result["decision_route"] == "model_b_buy"
    assert result["decision_reason"] == "model_b_buy"
    assert [item["stage_id"] for item in result["decision_trace"]["stage_results"]] == [
        "model_b",
        "model_a",
        "model_c",
    ]


def test_higher_priority_no_buy_does_not_block_lower_priority_buy() -> None:
    """A no-buy specialist does not prematurely stop multi-active arbitration."""

    runner = DecisionFunnelRunner.from_manifest_payload(
        _multi_active_manifest(
            model_ids=["model_a", "model_b"],
            priority=["model_b", "model_a"],
        ),
        model_evaluators={
            "model_b": FixtureCompatibilityStageEvaluator(
                evaluations_by_pool={
                    "PoolA": ModelStageEvaluation(
                        outcome="no_buy",
                        reason="model_b_reject",
                    )
                }
            ),
            "model_a": FixtureCompatibilityStageEvaluator(
                evaluations_by_pool={
                    "PoolA": ModelStageEvaluation(
                        outcome="buy",
                        reason="model_a_buy",
                        score=Decimal("0.77"),
                    )
                }
            ),
        },
    )

    result = runner.generate_frontier_prediction(
        "PoolA",
        "MainToken",
        datetime(2026, 5, 11, tzinfo=timezone.utc),
    )

    assert result["buy_prediction_set"] == [1]
    assert result["decision_route"] == "model_a_buy"
    assert [item["stage_id"] for item in result["decision_trace"]["stage_results"]] == [
        "model_b",
        "model_a",
    ]


def test_all_active_specialists_no_buy_maps_to_aggregate_route() -> None:
    """No active buy maps to explicit aggregate no-buy when declared."""

    runner = DecisionFunnelRunner.from_manifest_payload(
        _multi_active_manifest(
            model_ids=["model_a", "model_b"],
            priority=["model_b", "model_a"],
            aggregate_no_buy=True,
        ),
        model_evaluators={
            "model_b": FixtureCompatibilityStageEvaluator(
                evaluations_by_pool={
                    "PoolA": ModelStageEvaluation(
                        outcome="no_buy",
                        reason="model_b_reject",
                    )
                }
            ),
            "model_a": FixtureCompatibilityStageEvaluator(
                evaluations_by_pool={
                    "PoolA": ModelStageEvaluation(
                        outcome="abstain",
                        reason="model_a_abstain",
                    )
                }
            ),
        },
    )

    result = runner.generate_frontier_prediction(
        "PoolA",
        "MainToken",
        datetime(2026, 5, 11, tzinfo=timezone.utc),
    )

    assert result["buy_prediction_set"] == [0]
    assert result["queue_disposition"] == "audit_only"
    assert result["decision_route"] == "all_active_specialists_abstain"
    assert result["decision_reason"] == "all_active_specialists_abstain"


def test_unmapped_all_active_specialists_no_buy_is_retryable() -> None:
    """Multi-active all-abstain/no-buy does not invent terminal [0]."""

    runner = DecisionFunnelRunner.from_manifest_payload(
        _multi_active_manifest(
            model_ids=["model_a", "model_b"],
            priority=["model_b", "model_a"],
            aggregate_no_buy=False,
        ),
        model_evaluators={
            "model_b": FixtureCompatibilityStageEvaluator(
                evaluations_by_pool={
                    "PoolA": ModelStageEvaluation(
                        outcome="no_buy",
                        reason="model_b_reject",
                    )
                }
            ),
            "model_a": FixtureCompatibilityStageEvaluator(
                evaluations_by_pool={
                    "PoolA": ModelStageEvaluation(
                        outcome="abstain",
                        reason="model_a_abstain",
                    )
                }
            ),
        },
    )

    outcome = runner.execute(_context())

    assert isinstance(outcome, RetryableNoDecision)
    assert outcome.failure_code == "AllActiveStagesAbstainedUnmapped"


def test_inactive_pending_and_diagnostic_models_cannot_create_live_buy() -> None:
    """Only active specialist outputs participate in live arbitration."""

    manifest = {
        "runtime_family": "decision_funnel_v1",
        "runtime_version": "pumpswap_decision_funnel_v1.0.0",
        "models": [
            _active_model_manifest("model_a"),
            {
                "id": "model_b",
                "status": "inactive",
                "terminal_routes": {"buy": "model_b_buy", "no_buy": "model_b_no_buy"},
            },
            {
                "id": "model_c",
                "status": "pending",
                "terminal_routes": {"buy": "model_c_buy", "no_buy": "model_c_no_buy"},
            },
            {
                "id": "model_shadow",
                "status": "diagnostic",
                "terminal_routes": {
                    "buy": "model_shadow_buy",
                    "no_buy": "model_shadow_no_buy",
                },
            },
        ],
        "terminal_mapping": {
            "buy_routes": ["model_a_buy"],
            "no_buy_routes": ["model_a_no_buy"],
        },
        "arbitration": {
            "status": "active",
            "priority": ["model_b", "model_c", "model_shadow", "model_a"],
        },
    }
    inactive_evaluator = MagicMock()
    inactive_evaluator.evaluate.side_effect = AssertionError("inactive model ran")
    pending_evaluator = MagicMock()
    pending_evaluator.evaluate.side_effect = AssertionError("pending model ran")
    runner = DecisionFunnelRunner.from_manifest_payload(
        manifest,
        model_evaluators={
            "model_a": FixtureCompatibilityStageEvaluator(
                evaluations_by_pool={
                    "PoolA": ModelStageEvaluation(
                        outcome="buy",
                        reason="model_a_buy",
                    )
                }
            ),
            "model_b": inactive_evaluator,
            "model_c": pending_evaluator,
            "model_shadow": FixtureCompatibilityStageEvaluator(
                evaluations_by_pool={
                    "PoolA": ModelStageEvaluation(
                        outcome="buy",
                        reason="shadow_positive",
                    )
                }
            ),
        },
    )

    result = runner.generate_frontier_prediction(
        "PoolA",
        "MainToken",
        datetime(2026, 5, 11, tzinfo=timezone.utc),
    )

    assert result["buy_prediction_set"] == [1]
    assert result["decision_route"] == "model_a_buy"
    assert [item["stage_id"] for item in result["decision_trace"]["stage_results"]] == [
        "model_shadow",
        "model_a",
    ]
    assert result["decision_trace"]["stage_results"][0]["outcome"] == "diagnostic"
    inactive_evaluator.evaluate.assert_not_called()
    pending_evaluator.evaluate.assert_not_called()


def test_active_tie_break_without_evaluator_is_retryable() -> None:
    """Active tie-break topology requires an injected evaluator."""

    runner = DecisionFunnelRunner.from_manifest_payload(
        _multi_active_manifest(
            model_ids=["model_a", "model_b"],
            priority=["model_b", "model_a"],
            tie_break_status="active",
        ),
        model_evaluators={
            "model_b": FixtureCompatibilityStageEvaluator(
                evaluations_by_pool={
                    "PoolA": ModelStageEvaluation(
                        outcome="buy",
                        reason="model_b_buy",
                    )
                }
            ),
            "model_a": FixtureCompatibilityStageEvaluator(
                evaluations_by_pool={
                    "PoolA": ModelStageEvaluation(
                        outcome="buy",
                        reason="model_a_buy",
                    )
                }
            ),
        },
    )

    outcome = runner.execute(_context())

    assert isinstance(outcome, RetryableNoDecision)
    assert outcome.failure_code == "ActiveTieBreakEvaluatorUnavailable"


def test_active_tie_break_selects_declared_buy_route_and_records_trace() -> None:
    """Tie-break can override priority only through a declared active buy route."""

    runner = DecisionFunnelRunner.from_manifest_payload(
        _multi_active_manifest(
            model_ids=["model_a", "model_b"],
            priority=["model_b", "model_a"],
            tie_break_status="active",
        ),
        model_evaluators={
            "model_b": FixtureCompatibilityStageEvaluator(
                evaluations_by_pool={
                    "PoolA": ModelStageEvaluation(
                        outcome="buy",
                        reason="model_b_buy",
                        score=Decimal("0.88"),
                    )
                }
            ),
            "model_a": FixtureCompatibilityStageEvaluator(
                evaluations_by_pool={
                    "PoolA": ModelStageEvaluation(
                        outcome="buy",
                        reason="model_a_buy",
                        score=Decimal("0.91"),
                    )
                }
            ),
        },
        tie_break_evaluators={
            "routing_tie_break_v1": FixtureTieBreakEvaluator(
                evaluations_by_pool={
                    "PoolA": TieBreakEvaluation(
                        selected_route_id="model_a_buy",
                        selected_model_id="model_a",
                        reason="tie_break_prefers_model_a",
                        score=Decimal("0.93"),
                        emitted={
                            "tie_break_family": "fixture",
                            "raw_payload": ["model_a", "model_b"],
                            "oversized_note": "x" * 300,
                            "non_finite_score": float("inf"),
                        },
                    )
                }
            )
        },
    )

    result = runner.generate_frontier_prediction(
        "PoolA",
        "MainToken",
        datetime(2026, 5, 11, tzinfo=timezone.utc),
    )

    assert result["buy_prediction_set"] == [1]
    assert result["decision_route"] == "model_a_buy"
    assert result["decision_reason"] == "tie_break_prefers_model_a"
    tie_break_trace = result["decision_trace"]["stage_results"][-1]
    assert tie_break_trace == {
        "stage_id": "routing_tie_break_v1",
        "status": "active",
        "outcome": "buy",
        "reason": "tie_break_prefers_model_a",
        "score": "0.93",
        "emitted": {
            "models_considered": ["model_b", "model_a"],
            "scores_considered": {"model_b": "0.88", "model_a": "0.91"},
            "selected_route_id": "model_a_buy",
            "selected_model_id": "model_a",
            "tie_break_family": "fixture",
            "_omitted_non_compact_field_count": 3,
        },
    }


def test_active_tie_break_invalid_route_is_retryable_before_serialization() -> None:
    """Tie-break cannot select undeclared, inactive, diagnostic, or no-buy routes."""

    runner = DecisionFunnelRunner.from_manifest_payload(
        _multi_active_manifest(
            model_ids=["model_a", "model_b"],
            priority=["model_b", "model_a"],
            tie_break_status="active",
        ),
        model_evaluators={
            "model_b": FixtureCompatibilityStageEvaluator(
                evaluations_by_pool={
                    "PoolA": ModelStageEvaluation(
                        outcome="buy",
                        reason="model_b_buy",
                    )
                }
            ),
            "model_a": FixtureCompatibilityStageEvaluator(
                evaluations_by_pool={
                    "PoolA": ModelStageEvaluation(
                        outcome="buy",
                        reason="model_a_buy",
                    )
                }
            ),
        },
        tie_break_evaluators={
            "routing_tie_break_v1": FixtureTieBreakEvaluator(
                evaluations_by_pool={
                    "PoolA": TieBreakEvaluation(
                        selected_route_id="model_a_no_buy",
                        reason="tie_break_selected_no_buy_route",
                    )
                }
            )
        },
    )

    outcome = runner.execute(_context())

    assert isinstance(outcome, RetryableNoDecision)
    assert outcome.failure_code == "ActiveTieBreakRouteInvalid"


def test_active_hard_gate_pass_allows_model_evaluation_and_traces_rule() -> None:
    """Active hard-gate pass contributes compact trace before model scoring."""

    manifest = _valid_manifest()
    manifest["stage_sets"] = [
        {
            "id": "stage1_cascade_v1",
            "kind": "hard_gate",
            "status": "active",
            "enabled_rules": ["gate_liquidity"],
        }
    ]
    runner = DecisionFunnelRunner.from_manifest_payload(
        manifest,
        rule_evaluators={
            "gate_liquidity": FixtureRuleEvaluator(
                evaluations_by_pool={
                    "PoolA": RuleEvaluation(
                        outcome="pass",
                        reason="entry_liquidity_floor_met",
                        score=Decimal("6400"),
                        emitted={
                            "observed_liquidity_usd": Decimal("6400"),
                            "raw_feature_vector": [1, 2, 3],
                        },
                    )
                }
            )
        },
        model_evaluators={
            "model_a": FixtureCompatibilityStageEvaluator.from_prediction_sets(
                {"PoolA": [1]},
                buy_probability_by_pool={"PoolA": "0.91"},
            )
        },
    )

    result = runner.generate_frontier_prediction(
        "PoolA",
        "MainToken",
        datetime(2026, 5, 11, tzinfo=timezone.utc),
    )

    assert result["buy_prediction_set"] == [1]
    stage_results = result["decision_trace"]["stage_results"]
    assert stage_results[0] == {
        "stage_id": "gate_liquidity",
        "status": "active",
        "outcome": "pass",
        "reason": "entry_liquidity_floor_met",
        "score": "6400",
        "emitted": {
            "rule_id": "gate_liquidity",
            "stage_set_id": "stage1_cascade_v1",
            "observed_liquidity_usd": "6400",
            "_omitted_non_compact_field_count": 1,
        },
    }
    assert stage_results[1]["stage_id"] == "model_a"


def test_active_hard_gate_reject_maps_to_terminal_no_buy_when_route_declared() -> None:
    """Rule reject becomes audit-only [0] only with a mapped terminal route."""

    manifest = _valid_manifest()
    manifest["stage_sets"] = [
        {
            "id": "stage1_cascade_v1",
            "kind": "hard_gate",
            "status": "active",
            "enabled_rules": ["gate_liquidity"],
            "terminal_routes": {"reject": "stage1_reject"},
        }
    ]
    model_evaluator = MagicMock()
    runner = DecisionFunnelRunner.from_manifest_payload(
        manifest,
        rule_evaluators={
            "gate_liquidity": FixtureRuleEvaluator(
                evaluations_by_pool={
                    "PoolA": RuleEvaluation(
                        outcome="reject",
                        reason="entry_liquidity_floor_not_met",
                        emitted={"observed_liquidity_usd": Decimal("1200")},
                    )
                }
            )
        },
        model_evaluators={"model_a": model_evaluator},
    )

    outcome = runner.execute(_context())

    assert isinstance(outcome, TerminalDecision)
    assert outcome.buy_prediction_set == [0]
    assert outcome.queue_disposition == "audit_only"
    assert outcome.route_id == "stage1_reject"
    assert outcome.reason == "entry_liquidity_floor_not_met"
    assert outcome.stage_results[0].stage_id == "gate_liquidity"
    model_evaluator.evaluate.assert_not_called()


def test_unmapped_hard_gate_reject_is_retryable_no_terminal() -> None:
    """Unmapped rule rejects do not invent durable terminal [0] rows."""

    manifest = _valid_manifest()
    manifest["stage_sets"] = [
        {
            "id": "stage1_cascade_v1",
            "kind": "hard_gate",
            "status": "active",
            "enabled_rules": ["gate_liquidity"],
        }
    ]
    model_evaluator = MagicMock()
    runner = DecisionFunnelRunner.from_manifest_payload(
        manifest,
        rule_evaluators={
            "gate_liquidity": FixtureRuleEvaluator(
                evaluations_by_pool={
                    "PoolA": RuleEvaluation(
                        outcome="reject",
                        reason="entry_liquidity_floor_not_met",
                    )
                }
            )
        },
        model_evaluators={"model_a": model_evaluator},
    )

    outcome = runner.execute(_context())

    assert isinstance(outcome, RetryableNoDecision)
    assert outcome.failure_code == "HardGateRejectRouteUnmapped"
    model_evaluator.evaluate.assert_not_called()


def test_missing_active_rule_evaluator_fails_runner_construction() -> None:
    """Active hard-gate rules cannot pass without executable evaluators."""

    manifest = _valid_manifest()
    manifest["stage_sets"] = [
        {
            "id": "stage1_cascade_v1",
            "kind": "hard_gate",
            "status": "active",
            "enabled_rules": ["sql_pruning_only_min_liquidity"],
        }
    ]
    with pytest.raises(
        DecisionFunnelExecutionError,
        match="Active hard-gate rules require registered evaluators",
    ):
        DecisionFunnelRunner.from_manifest_payload(
            manifest,
            model_evaluators={
                "model_a": FixtureCompatibilityStageEvaluator.from_prediction_sets(
                    {"PoolA": [1]}
                )
            },
        )


def test_active_empty_hard_gate_fails_runner_construction() -> None:
    """Active hard-gate stage sets cannot construct as no-op gates."""

    manifest = _valid_manifest()
    manifest["stage_sets"] = [
        {
            "id": "stage1_cascade_v1",
            "kind": "hard_gate",
            "status": "active",
            "enabled_rules": [],
        }
    ]

    with pytest.raises(
        DecisionFunnelExecutionError,
        match="Active hard-gate stage sets must declare enabled_rules",
    ):
        DecisionFunnelRunner.from_manifest_payload(manifest)


def test_direct_runner_construction_rejects_missing_active_rule_evaluator() -> None:
    """The active-rule invariant also holds for direct runner construction."""

    manifest_payload = _valid_manifest()
    manifest_payload["stage_sets"] = [
        {
            "id": "stage1_cascade_v1",
            "kind": "hard_gate",
            "status": "active",
            "enabled_rules": ["gate_liquidity"],
        }
    ]

    with pytest.raises(
        DecisionFunnelExecutionError,
        match="Active hard-gate rules require registered evaluators",
    ):
        DecisionFunnelRunner(manifest=parse_decision_funnel_manifest(manifest_payload))


def test_direct_runner_construction_rejects_active_empty_hard_gate() -> None:
    """Direct runner construction enforces the active no-op gate invariant."""

    manifest_payload = _valid_manifest()
    manifest_payload["stage_sets"] = [
        {
            "id": "stage1_cascade_v1",
            "kind": "hard_gate",
            "status": "active",
            "enabled_rules": [],
        }
    ]

    with pytest.raises(
        DecisionFunnelExecutionError,
        match="Active hard-gate stage sets must declare enabled_rules",
    ):
        DecisionFunnelRunner(manifest=parse_decision_funnel_manifest(manifest_payload))


@pytest.mark.parametrize("status", ["inactive", "pending", "diagnostic"])
def test_non_active_empty_hard_gates_do_not_block_runner_construction(
    status: str,
) -> None:
    """Only active empty hard gates are construction blockers."""

    manifest_payload = _valid_manifest()
    manifest_payload["stage_sets"] = [
        {
            "id": f"stage1_{status}",
            "kind": "hard_gate",
            "status": status,
            "enabled_rules": [],
        }
    ]

    runner = DecisionFunnelRunner.from_manifest_payload(manifest_payload)
    direct_runner = DecisionFunnelRunner(
        manifest=parse_decision_funnel_manifest(manifest_payload)
    )

    assert runner.manifest.stage_sets[0].status == status
    assert direct_runner.manifest.stage_sets[0].status == status


def test_inactive_and_pending_hard_gate_stage_sets_do_not_execute() -> None:
    """Inactive and pending hard-gate stage sets are topology only."""

    manifest = _valid_manifest()
    manifest["stage_sets"] = [
        {
            "id": "stage1_inactive",
            "kind": "hard_gate",
            "status": "inactive",
            "enabled_rules": ["inactive_rule"],
        },
        {
            "id": "stage1_pending",
            "kind": "hard_gate",
            "status": "pending",
            "enabled_rules": ["pending_rule"],
        },
    ]
    rule_evaluator = MagicMock()
    rule_evaluator.evaluate.side_effect = AssertionError("rule should not execute")
    runner = DecisionFunnelRunner.from_manifest_payload(
        manifest,
        rule_evaluators={
            "inactive_rule": rule_evaluator,
            "pending_rule": rule_evaluator,
        },
        model_evaluators={
            "model_a": FixtureCompatibilityStageEvaluator.from_prediction_sets(
                {"PoolA": [1]}
            )
        },
    )

    result = runner.generate_frontier_prediction(
        "PoolA",
        "MainToken",
        datetime(2026, 5, 11, tzinfo=timezone.utc),
    )

    rule_evaluator.evaluate.assert_not_called()
    assert [item["stage_id"] for item in result["decision_trace"]["stage_results"]] == [
        "model_a"
    ]


def test_diagnostic_hard_gate_is_trace_only_before_active_model() -> None:
    """Diagnostic hard-gate rejects cannot block or create terminal no-buy."""

    manifest = _valid_manifest()
    manifest["stage_sets"] = [
        {
            "id": "stage1_shadow",
            "kind": "hard_gate",
            "status": "diagnostic",
            "enabled_rules": ["shadow_liquidity"],
        }
    ]
    runner = DecisionFunnelRunner.from_manifest_payload(
        manifest,
        rule_evaluators={
            "shadow_liquidity": FixtureRuleEvaluator(
                evaluations_by_pool={
                    "PoolA": RuleEvaluation(
                        outcome="reject",
                        reason="shadow_liquidity_floor_not_met",
                        score=Decimal("1200"),
                    )
                }
            )
        },
        model_evaluators={
            "model_a": FixtureCompatibilityStageEvaluator.from_prediction_sets(
                {"PoolA": [1]}
            )
        },
    )

    result = runner.generate_frontier_prediction(
        "PoolA",
        "MainToken",
        datetime(2026, 5, 11, tzinfo=timezone.utc),
    )

    assert result["buy_prediction_set"] == [1]
    assert result["decision_trace"]["stage_results"][0] == {
        "stage_id": "shadow_liquidity",
        "status": "diagnostic",
        "outcome": "diagnostic",
        "reason": "shadow_liquidity_floor_not_met",
        "score": "1200",
        "emitted": {
            "rule_id": "shadow_liquidity",
            "stage_set_id": "stage1_shadow",
            "diagnostic_outcome": "reject",
        },
    }
    assert result["decision_trace"]["stage_results"][1]["stage_id"] == "model_a"


def test_multiple_active_rules_execute_in_order_and_short_circuit_on_reject() -> None:
    """Enabled rules execute in manifest order and stop on terminal reject."""

    manifest = _valid_manifest()
    manifest["stage_sets"] = [
        {
            "id": "stage1_cascade_v1",
            "kind": "hard_gate",
            "status": "active",
            "enabled_rules": ["rule_a", "rule_b", "rule_c"],
            "terminal_routes": {"reject": "stage1_reject"},
        }
    ]
    calls: list[str] = []
    model_evaluator = MagicMock()
    runner = DecisionFunnelRunner.from_manifest_payload(
        manifest,
        rule_evaluators={
            "rule_a": _RecordingRuleEvaluator(
                RuleEvaluation(outcome="pass", reason="rule_a_passed"),
                calls,
            ),
            "rule_b": _RecordingRuleEvaluator(
                RuleEvaluation(outcome="reject", reason="rule_b_rejected"),
                calls,
            ),
            "rule_c": _RecordingRuleEvaluator(
                RuleEvaluation(outcome="pass", reason="rule_c_passed"),
                calls,
            ),
        },
        model_evaluators={"model_a": model_evaluator},
    )

    outcome = runner.execute(_context())

    assert calls == ["rule_a", "rule_b"]
    assert isinstance(outcome, TerminalDecision)
    assert [result.stage_id for result in outcome.stage_results] == [
        "rule_a",
        "rule_b",
    ]
    assert outcome.route_id == "stage1_reject"
    model_evaluator.evaluate.assert_not_called()


def test_runner_preserves_zero_probability_and_liquidity_values() -> None:
    """Evaluator zero values are explicit values, not missingness."""

    runner = DecisionFunnelRunner.from_manifest_payload(
        _valid_manifest(),
        model_evaluators={
            "model_a": FixtureCompatibilityStageEvaluator.from_prediction_sets(
                {"PoolA": [0]},
                buy_probability_by_pool={"PoolA": "0"},
                entry_liquidity_usd_by_pool={"PoolA": "0"},
            )
        },
    )

    result = runner.generate_frontier_prediction(
        "PoolA",
        "MainToken",
        datetime(2026, 5, 11, tzinfo=timezone.utc),
    )

    assert result["buy_probability"] == 0.0
    assert result["entry_liquidity_usd"] == 0.0


def test_diagnostic_stage_adds_trace_without_live_buy_route() -> None:
    """Diagnostic evaluator buy output is trace-only and cannot create [1]."""

    manifest = {
        "runtime_family": "decision_funnel_v1",
        "runtime_version": "pumpswap_decision_funnel_v1.0.0",
        "models": [
            {
                "id": "shadow_compatibility",
                "status": "diagnostic",
                "terminal_routes": {
                    "buy": "shadow_buy",
                    "no_buy": "shadow_no_buy",
                },
            }
        ],
        "terminal_mapping": {
            "buy_routes": [],
            "no_buy_routes": ["no_active_buying_stage"],
        },
        "arbitration": {"status": "inactive", "priority": ["shadow_compatibility"]},
    }
    runner = DecisionFunnelRunner.from_manifest_payload(
        manifest,
        model_evaluators={
            "shadow_compatibility": FixtureCompatibilityStageEvaluator(
                evaluations_by_pool={
                    "PoolA": ModelStageEvaluation(
                        outcome="buy",
                        reason="shadow_positive",
                        score=Decimal("0.98"),
                        emitted={"shadow_route": "shadow_buy"},
                    )
                }
            )
        },
    )

    result = runner.generate_frontier_prediction(
        "PoolA",
        "MainToken",
        datetime(2026, 5, 11, tzinfo=timezone.utc),
    )

    assert result["buy_prediction_set"] == [0]
    assert result["queue_disposition"] == "audit_only"
    assert result["decision_route"] == "no_active_buying_stage"
    assert result["decision_trace"]["stage_results"] == [
        {
            "stage_id": "shadow_compatibility",
            "status": "diagnostic",
            "outcome": "diagnostic",
            "reason": "shadow_positive",
            "score": "0.98",
            "emitted": {
                "shadow_route": "shadow_buy",
                "diagnostic_outcome": "buy",
            },
        }
    ]


def test_runner_maps_durable_terminal_decision() -> None:
    """Runner-owned adapter path maps durable terminal no-buy to audit-only [0]."""

    runner = DecisionFunnelRunner.from_manifest_payload(_valid_manifest())
    decision = runner.durable_terminal_decision(
        TerminalDecision(
            outcome="no_buy",
            durability="durable_terminal",
            queue_disposition=AUDIT_ONLY_QUEUE_DISPOSITION,
            route_id="stage1_reject",
            reason="rule_reject",
            funnel_version=runner.runtime_version,
            buy_prediction_set=[0],
            buy_probability=None,
            entry_liquidity_usd=Decimal("2500"),
        )
    )

    result = runner.to_prediction_result(
        decision,
        pool_address="PoolA",
        main_token_address="MainToken",
    )

    assert result["buy_prediction_set"] == [0]
    assert result["queue_disposition"] == "audit_only"
    assert result["buy_probability"] is None


def test_runner_rejects_retryable_no_buy_route_before_adapter() -> None:
    """Runner cannot serialize retryable infrastructure routes as terminal [0]."""

    runner = DecisionFunnelRunner.from_manifest_payload(_valid_manifest())
    decision = TerminalDecision(
        outcome="no_buy",
        durability="durable_terminal",
        queue_disposition=AUDIT_ONLY_QUEUE_DISPOSITION,
        route_id="infrastructure_unavailable",
        reason="infrastructure_unavailable",
        funnel_version=runner.runtime_version,
        buy_prediction_set=[0],
        buy_probability=None,
        entry_liquidity_usd=None,
    )

    with pytest.raises(DecisionFunnelAdapterError, match="Retryable"):
        runner.to_prediction_result(
            decision,
            pool_address="PoolA",
            main_token_address="MainToken",
        )


def test_runner_rejects_unmapped_live_buy_route_before_adapter() -> None:
    """Runner cannot serialize diagnostic or orphan buy routes as live [1]."""

    runner = DecisionFunnelRunner.from_manifest_payload(_valid_manifest())
    decision = TerminalDecision(
        outcome="buy",
        durability="durable_terminal",
        queue_disposition=TRADING_CLAIMABLE_QUEUE_DISPOSITION,
        route_id="diagnostic_shadow_buy",
        reason="shadow_score_positive",
        funnel_version=runner.runtime_version,
        buy_prediction_set=[1],
        buy_probability=Decimal("0.88"),
        entry_liquidity_usd=Decimal("6400"),
    )

    with pytest.raises(DecisionFunnelAdapterError, match="not declared"):
        runner.to_prediction_result(
            decision,
            pool_address="PoolA",
            main_token_address="MainToken",
        )


def test_runner_retryable_no_decision_raises_typed_exception() -> None:
    """Retryable no-decision is explicit and non-terminal."""

    runner = DecisionFunnelRunner.from_manifest_payload(_valid_manifest())

    with pytest.raises(DecisionFunnelRetryableNoDecisionError):
        runner.retryable_no_decision(
            RetryableNoDecision(
                reason="active_artifact_unavailable",
                failure_code="ArtifactUnavailable",
                message="artifact temporarily unavailable",
            )
        )


def test_prediction_engine_wraps_runner_no_decision_for_retry_path(
    mock_app_config,
    mocker,
) -> None:
    """Engine facade converts runner no-decision into slice-2 retry errors."""

    config = mock_app_config
    config.FRONTIER_RUNTIME_FAMILY = "decision_funnel_v1"
    config.ENABLE_EXIT_MODEL_PREDICTIONS = False
    config.PREDICTION_FUNNEL_ARTIFACT_NAME = "decision_funnel_v1_manifest"
    config.PREDICTION_FUNNEL_ARTIFACT_VERSION = "1.0.0"
    config.MODEL_DIR = "/tmp/models"
    loader_class = mocker.patch("helios.prediction.prediction_engine.ModelLoader")
    loader_class.return_value.get_artifact.side_effect = [
        _valid_manifest(),
        {
            "artifact_kind": "decision_funnel_model_stage",
            "model_id": "model_a",
            "validation_status": "passed",
            "consumes": ["base_features"],
            "terminal_routes": {
                "buy": "model_a_buy",
                "no_buy": "model_a_no_buy",
            },
            "output_fields": ["outcome", "score"],
            "evaluator_kind": "production_scorer_future",
        },
    ]

    engine = PredictionEngine(prediction_dal=MagicMock(), config=config)

    with pytest.raises(PredictionError, match="unsupported_model_stage_artifact"):
        engine.generate_frontier_prediction(
            "PoolA",
            "MainToken",
            datetime(2026, 5, 11, tzinfo=timezone.utc),
        )
