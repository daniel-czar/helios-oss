"""Adapters from funnel decisions to storage-facing prediction rows."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from helios.prediction.funnel.contracts import (
    DecisionFunnelRetryableNoDecisionError,
    FunnelExecutionOutcome,
    RetryableNoDecision,
    SidecarProvenance,
    StageResult,
    TerminalDecision,
)


def prediction_result_from_funnel_outcome(
    outcome: FunnelExecutionOutcome,
    *,
    pool_address: str,
    main_token_address: str,
    feature_hash_t15: str | None = None,
) -> dict[str, Any]:
    """Project a funnel outcome to the current prediction outbox shape."""

    if isinstance(outcome, RetryableNoDecision):
        raise DecisionFunnelRetryableNoDecisionError(outcome.message)
    return terminal_decision_to_prediction_result(
        outcome,
        pool_address=pool_address,
        main_token_address=main_token_address,
        feature_hash_t15=feature_hash_t15,
    )


def terminal_decision_to_prediction_result(
    decision: TerminalDecision,
    *,
    pool_address: str,
    main_token_address: str,
    feature_hash_t15: str | None = None,
) -> dict[str, Any]:
    """Serialize a durable terminal decision for `insert_frontier_prediction`."""

    exit_policy = decision.exit_policy
    sidecar_provenance = [
        _sidecar_provenance_to_dict(provenance)
        for provenance in decision.sidecar_provenance
    ]
    return {
        "pool_address": pool_address,
        "main_token_address": main_token_address,
        "buy_probability": _decimal_to_float_or_none(decision.buy_probability),
        "buy_prediction_set": list(decision.buy_prediction_set),
        "entry_liquidity_usd": _decimal_to_float_or_none(decision.entry_liquidity_usd),
        "feature_hash_t15": feature_hash_t15,
        "frontier_model_version": decision.funnel_version,
        "queue_disposition": decision.queue_disposition,
        "decision_funnel_version": decision.funnel_version,
        "decision_route": decision.route_id,
        "decision_reason": decision.reason,
        "decision_trace": _decision_trace_to_dict(decision),
        "sidecar_versions": _sidecar_versions(sidecar_provenance),
        "sidecar_provenance": sidecar_provenance,
        "exit_policy_id": None if exit_policy is None else exit_policy.policy_id,
        "exit_policy_version": (
            None if exit_policy is None else exit_policy.policy_version
        ),
        "exit_target_multiple": (
            None
            if exit_policy is None
            else _decimal_to_float_or_none(exit_policy.target_multiple)
        ),
        "exit_max_hold_seconds": (
            None if exit_policy is None else exit_policy.max_hold_seconds
        ),
    }


def _decision_trace_to_dict(decision: TerminalDecision) -> dict[str, object]:
    """Build compact inline trace JSON for a terminal decision."""

    return {
        "schema_version": "decision_trace_v1",
        "funnel_version": decision.funnel_version,
        "outcome": decision.outcome,
        "route_id": decision.route_id,
        "reason": decision.reason,
        "stage_results": [
            _stage_result_to_dict(stage_result)
            for stage_result in decision.stage_results
        ],
    }


def _stage_result_to_dict(stage_result: StageResult) -> dict[str, object]:
    """Serialize one compact stage result for inline trace storage."""

    return {
        "stage_id": stage_result.stage_id,
        "status": stage_result.status,
        "outcome": stage_result.outcome,
        "reason": stage_result.reason,
        "score": _decimal_to_str_or_none(stage_result.score),
        "emitted": dict(stage_result.emitted),
    }


def _sidecar_provenance_to_dict(
    provenance: SidecarProvenance,
) -> dict[str, object]:
    """Serialize one sidecar provenance entry for inline storage."""

    payload: dict[str, object] = {
        "sidecar_id": provenance.sidecar_id,
        "package_id": provenance.package_id,
        "recipe_id": provenance.recipe_id,
        "state_id": provenance.state_id,
        "frame_id": provenance.frame_id,
        "payload_fingerprint": provenance.payload_fingerprint,
        "materialization_mode": provenance.materialization_mode,
    }
    if provenance.package_fingerprint is not None:
        payload["package_fingerprint"] = provenance.package_fingerprint
    if provenance.state_fingerprint is not None:
        payload["state_fingerprint"] = provenance.state_fingerprint
    if provenance.frame_fingerprint is not None:
        payload["frame_fingerprint"] = provenance.frame_fingerprint
    return payload


def _sidecar_versions(
    provenance_entries: Sequence[Mapping[str, object]],
) -> dict[str, object]:
    """Return a compact sidecar version map keyed by sidecar id."""

    versions: dict[str, object] = {}
    for entry in provenance_entries:
        sidecar_id = entry.get("sidecar_id")
        package_id = entry.get("package_id")
        if isinstance(sidecar_id, str) and package_id is not None:
            versions[sidecar_id] = package_id
    return versions


def _decimal_to_float_or_none(value: Decimal | None) -> float | None:
    """Convert optional Decimal values at the storage boundary."""

    if value is None:
        return None
    return float(value)


def _decimal_to_str_or_none(value: Decimal | None) -> str | None:
    """Convert optional Decimal trace values without precision loss."""

    if value is None:
        return None
    return str(value)
