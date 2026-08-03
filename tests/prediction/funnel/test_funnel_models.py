"""Tests for decision-funnel specialist model artifact registration."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import cast

import pytest

from helios.prediction.funnel import (
    DecisionFunnelRunner,
    ModelStageArtifactValidationError,
    ModelStageEvaluation,
    RetryableNoDecision,
    build_model_stage_evaluators_from_manifest,
    parse_decision_funnel_manifest,
)
from helios.prediction.funnel.contracts import FunnelContext
from helios.prediction.funnel.manifest import ModelStageConfig


def _active_model_manifest() -> dict[str, object]:
    """Return a minimal active model manifest."""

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
            },
            {
                "id": "model_b",
                "status": "pending",
                "artifact_name": "specialist_model_b",
                "artifact_version": "1.0.0",
            },
            {
                "id": "model_c",
                "status": "inactive",
                "artifact_name": "specialist_model_c",
                "artifact_version": "1.0.0",
            },
        ],
        "terminal_mapping": {
            "buy_routes": ["model_a_buy"],
            "no_buy_routes": ["model_a_no_buy"],
        },
        "arbitration": {"status": "active", "priority": ["model_a"]},
    }


def _model_artifact(
    *,
    evaluator_kind: str = "fixture_pool_map",
    model_id: str = "model_a",
    consumes: list[str] | None = None,
    validation_status: str = "passed",
) -> dict[str, object]:
    """Return a supported fixture model-stage artifact."""

    return {
        "artifact_kind": "decision_funnel_model_stage",
        "model_id": model_id,
        "stage_id": model_id,
        "validation_status": validation_status,
        "consumes": consumes or ["base_features"],
        "terminal_routes": {
            "buy": f"{model_id}_buy",
            "no_buy": f"{model_id}_no_buy",
        },
        "output_fields": [
            "outcome",
            "score",
            "buy_probability",
            "entry_liquidity_usd",
        ],
        "evaluator_kind": evaluator_kind,
        "threshold_refs": [
            {"artifact_name": f"{model_id}_thresholds", "artifact_version": "1.0.0"}
        ],
        "calibration_refs": [f"{model_id}_calibration:1.0.0"],
        "fixture_evaluations": {
            "PoolA": {
                "outcome": "buy",
                "reason": "artifact_fixture_buy",
                "score": "0.82",
                "buy_probability": "0",
                "entry_liquidity_usd": "0",
                "emitted": {
                    "artifact_family": "fixture",
                    "raw_vector": [1, 2, 3],
                    "long_note": "x" * 300,
                },
            }
        },
    }


def _context() -> FunnelContext:
    """Return a minimal funnel context."""

    return FunnelContext(
        pool_address="PoolA",
        main_token_address="MainToken",
        pool_created_at=1_777_777_700,
        prediction_time=1_777_777_820,
        entry_liquidity_usd=Decimal("6400"),
        base_features={},
    )


def test_active_model_artifact_registers_supported_evaluator() -> None:
    """Active model refs load and register an evaluator through the factory seam."""

    manifest = parse_decision_funnel_manifest(_active_model_manifest())
    calls: list[tuple[str, str]] = []

    def load_artifact(name: str, version: str) -> object:
        calls.append((name, version))
        return _model_artifact()

    evaluators = build_model_stage_evaluators_from_manifest(
        manifest,
        artifact_loader=load_artifact,
    )

    assert calls == [("specialist_model_a", "1.0.0")]
    assert tuple(evaluators) == ("model_a",)

    runner = DecisionFunnelRunner(
        manifest=manifest,
        model_evaluators=evaluators,
    )
    result = runner.generate_frontier_prediction(
        "PoolA",
        "MainToken",
        datetime(2026, 5, 11, tzinfo=timezone.utc),
    )

    assert result["buy_prediction_set"] == [1]
    assert result["queue_disposition"] == "trading_claimable"
    assert result["decision_route"] == "model_a_buy"
    assert result["decision_reason"] == "artifact_fixture_buy"
    assert result["buy_probability"] == 0.0
    assert result["entry_liquidity_usd"] == 0.0
    assert result["decision_trace"]["stage_results"][0]["emitted"] == {
        "artifact_family": "fixture",
        "_omitted_non_compact_field_count": 2,
    }


def test_malformed_active_model_artifact_fails_startup_validation() -> None:
    """Malformed active model artifacts fail before runner execution."""

    manifest = parse_decision_funnel_manifest(_active_model_manifest())

    with pytest.raises(ModelStageArtifactValidationError, match="validation status"):
        build_model_stage_evaluators_from_manifest(
            manifest,
            artifact_loader=lambda _name, _version: _model_artifact(
                validation_status="failed"
            ),
        )


def test_missing_active_model_artifact_fails_startup_validation() -> None:
    """Active model artifact loader failures are startup/preflight failures."""

    manifest = parse_decision_funnel_manifest(_active_model_manifest())

    def load_artifact(_name: str, _version: str) -> object:
        raise FileNotFoundError("missing model artifact")

    with pytest.raises(ModelStageArtifactValidationError, match="Failed to load"):
        build_model_stage_evaluators_from_manifest(
            manifest,
            artifact_loader=load_artifact,
        )


def test_diagnostic_model_artifact_load_failure_is_optional() -> None:
    """Diagnostic model artifacts may be unavailable without blocking startup."""

    payload = _active_model_manifest()
    models = payload["models"]
    assert isinstance(models, list)
    models[0] = {
        "id": "model_a",
        "status": "diagnostic",
        "artifact_name": "specialist_model_a",
        "artifact_version": "1.0.0",
        "consumes": ["base_features"],
        "terminal_routes": {
            "buy": "model_a_buy",
            "no_buy": "model_a_no_buy",
        },
    }
    payload["terminal_mapping"] = {"buy_routes": [], "no_buy_routes": []}
    manifest = parse_decision_funnel_manifest(payload)

    def load_artifact(_name: str, _version: str) -> object:
        raise FileNotFoundError("missing diagnostic model artifact")

    evaluators = build_model_stage_evaluators_from_manifest(
        manifest,
        artifact_loader=load_artifact,
    )

    assert evaluators == {}


def test_model_artifact_rejects_input_and_route_mismatch() -> None:
    """Artifact contracts must align with manifest inputs and terminal routes."""

    manifest = parse_decision_funnel_manifest(_active_model_manifest())

    with pytest.raises(ModelStageArtifactValidationError, match="declares consumes"):
        build_model_stage_evaluators_from_manifest(
            manifest,
            artifact_loader=lambda _name, _version: _model_artifact(
                consumes=["base_features", "sidecar.neighborhood_similarity_v1"]
            ),
        )

    route_mismatch = _model_artifact()
    terminal_routes = route_mismatch["terminal_routes"]
    assert isinstance(terminal_routes, dict)
    terminal_routes["buy"] = "unexpected_buy_route"
    with pytest.raises(ModelStageArtifactValidationError, match="buy route"):
        build_model_stage_evaluators_from_manifest(
            manifest,
            artifact_loader=lambda _name, _version: route_mismatch,
        )


def test_declared_empty_validation_status_fails_artifact_validation() -> None:
    """Validation-status aliases do not mask explicitly empty primary values."""

    manifest = parse_decision_funnel_manifest(_active_model_manifest())
    payload = _model_artifact()
    payload["validation_status"] = ""
    payload["package_validation_status"] = "passed"

    with pytest.raises(ModelStageArtifactValidationError, match="validation_status"):
        build_model_stage_evaluators_from_manifest(
            manifest,
            artifact_loader=lambda _name, _version: payload,
        )


def test_declared_empty_threshold_ref_fails_artifact_validation() -> None:
    """Threshold/calibration refs are validated when declared, even if falsey."""

    manifest = parse_decision_funnel_manifest(_active_model_manifest())
    payload = _model_artifact()
    payload.pop("threshold_refs")
    payload["threshold_ref"] = ""

    with pytest.raises(ModelStageArtifactValidationError, match="threshold_refs"):
        build_model_stage_evaluators_from_manifest(
            manifest,
            artifact_loader=lambda _name, _version: payload,
        )


def test_unsupported_active_model_artifact_is_retryable_at_call_time() -> None:
    """Validated but unsupported scorer shapes fail closed without terminal `[0]`."""

    manifest = parse_decision_funnel_manifest(_active_model_manifest())
    runner = DecisionFunnelRunner.from_manifest_payload(
        _active_model_manifest(),
        model_artifact_loader=lambda _name, _version: _model_artifact(
            evaluator_kind="production_scorer_future"
        ),
    )

    outcome = runner.execute(_context())

    assert tuple(runner.model_evaluators) == ("model_a",)
    assert runner.manifest == manifest
    assert isinstance(outcome, RetryableNoDecision)
    assert outcome.failure_code == "UnsupportedModelStageArtifactShape"


class _InvalidOutcomeEvaluator:
    """Evaluator that emits an invalid literal-style outcome at runtime."""

    def evaluate(
        self,
        _context: FunnelContext,
        _stage: ModelStageConfig,
    ) -> ModelStageEvaluation:
        """Return an invalid outcome for runtime validation."""

        return ModelStageEvaluation(
            outcome=cast(object, "maybe_buy"),
            reason="invalid_outcome",
        )


class _NonFiniteScoreEvaluator:
    """Evaluator that emits a non-finite model score."""

    def evaluate(
        self,
        _context: FunnelContext,
        _stage: ModelStageConfig,
    ) -> ModelStageEvaluation:
        """Return a non-finite score for runtime validation."""

        return ModelStageEvaluation(
            outcome="buy",
            reason="non_finite_score",
            score=Decimal("NaN"),
        )


def test_model_output_validation_rejects_invalid_outcome_and_score() -> None:
    """Evaluator outputs validate before arbitration can serialize decisions."""

    runner = DecisionFunnelRunner.from_manifest_payload(
        _active_model_manifest(),
        model_evaluators={"model_a": _InvalidOutcomeEvaluator()},
    )
    invalid_outcome = runner.execute(_context())

    assert isinstance(invalid_outcome, RetryableNoDecision)
    assert invalid_outcome.failure_code == "ModelStageEvaluationValidationError"

    runner = DecisionFunnelRunner.from_manifest_payload(
        _active_model_manifest(),
        model_evaluators={"model_a": _NonFiniteScoreEvaluator()},
    )
    non_finite_score = runner.execute(_context())

    assert isinstance(non_finite_score, RetryableNoDecision)
    assert non_finite_score.failure_code == "ModelStageEvaluationValidationError"
