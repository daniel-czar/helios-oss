"""Rule-stage evaluator contracts for the decision funnel runner.

Rules in this module are runner-terminal only: they apply to candidates that
already reached `DecisionFunnelRunner`. SQL-pruning-only filters belong in the
candidate query path and must not be represented as runner terminal traces.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal, Protocol

from helios.prediction.funnel.contracts import FunnelContext, StageResult
from helios.prediction.funnel.manifest import (
    ACTIVE_STATUS,
    DecisionFunnelManifest,
    StageSetConfig,
)


RuleOutcome = Literal["pass", "reject", "error"]

MAX_RULE_EMITTED_FIELDS = 16
MAX_RULE_EMITTED_STRING_LENGTH = 256


@dataclass(frozen=True)
class RuleEvaluation:
    """Typed result emitted by one deterministic rule evaluator."""

    outcome: RuleOutcome
    reason: str
    score: Decimal | None = None
    emitted: Mapping[str, object] = field(default_factory=dict)
    route_id: str | None = None
    failure_code: str | None = None


class RuleEvaluator(Protocol):
    """Callable evaluator for one manifest-enabled rule id."""

    def evaluate(
        self,
        context: FunnelContext,
        stage_set: StageSetConfig,
        rule_id: str,
    ) -> RuleEvaluation:
        """Evaluate one manifest-enabled deterministic rule."""


def missing_active_hard_gate_rule_ids(
    manifest: DecisionFunnelManifest,
    rule_evaluators: Mapping[str, RuleEvaluator],
) -> tuple[str, ...]:
    """Return active hard-gate rule ids without executable evaluators."""

    missing: list[str] = []
    for stage_set in manifest.stage_sets:
        if stage_set.status != ACTIVE_STATUS or stage_set.kind != "hard_gate":
            continue
        for rule_id in stage_set.enabled_rules:
            if rule_id not in rule_evaluators and rule_id not in missing:
                missing.append(rule_id)
    return tuple(missing)


@dataclass(frozen=True)
class FixtureRuleEvaluator:
    """Fixture evaluator that returns configured rule outcomes by pool."""

    evaluations_by_pool: Mapping[str, RuleEvaluation]
    default_evaluation: RuleEvaluation | None = None

    def evaluate(
        self,
        context: FunnelContext,
        _stage_set: StageSetConfig,
        _rule_id: str,
    ) -> RuleEvaluation:
        """Return the configured fixture evaluation for the pool."""

        evaluation = self.evaluations_by_pool.get(context.pool_address)
        if evaluation is not None:
            return evaluation
        if self.default_evaluation is not None:
            return self.default_evaluation
        return RuleEvaluation(
            outcome="error",
            reason="fixture_rule_pool_missing",
            failure_code="FixtureRulePoolMissing",
        )


def rule_stage_result(
    *,
    rule_id: str,
    stage_set: StageSetConfig,
    evaluation: RuleEvaluation,
    diagnostic: bool = False,
) -> StageResult:
    """Convert one rule evaluation into compact inline trace output."""

    emitted: dict[str, object] = {
        "rule_id": rule_id,
        "stage_set_id": stage_set.stage_id,
    }
    route_id = evaluation.route_id or stage_set.terminal_reject_route
    if route_id is not None:
        emitted["route_id"] = route_id
    if diagnostic:
        emitted["diagnostic_outcome"] = evaluation.outcome
    emitted.update(compact_rule_emitted_fields(evaluation.emitted))
    return StageResult(
        stage_id=rule_id,
        status=stage_set.status,
        outcome="diagnostic" if diagnostic else evaluation.outcome,
        reason=evaluation.reason,
        score=evaluation.score,
        emitted=emitted,
    )


def compact_rule_emitted_fields(emitted: Mapping[str, object]) -> dict[str, object]:
    """Return compact JSON-safe rule emissions for inline outbox trace."""

    compact: dict[str, object] = {}
    omitted_count = 0
    for index, (key, value) in enumerate(emitted.items()):
        if index >= MAX_RULE_EMITTED_FIELDS:
            omitted_count += 1
            continue
        if not isinstance(key, str) or not key:
            omitted_count += 1
            continue
        compact_value = _compact_scalar(value)
        if compact_value is _OMITTED:
            omitted_count += 1
            continue
        compact[key] = compact_value
    if omitted_count:
        compact["_omitted_non_compact_field_count"] = omitted_count
    return compact


class _Omitted:
    """Sentinel for values that must not enter compact rule trace."""


_OMITTED = _Omitted()


def _compact_scalar(value: object) -> object:
    """Return a compact JSON-safe scalar or an omission sentinel."""

    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            return _OMITTED
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            return _OMITTED
        return str(value)
    if isinstance(value, str):
        if len(value) > MAX_RULE_EMITTED_STRING_LENGTH:
            return _OMITTED
        return value
    return _OMITTED
