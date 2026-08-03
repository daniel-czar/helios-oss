"""Specialist arbitration contracts for the decision funnel runner."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol

from helios.prediction.funnel.contracts import (
    FunnelContext,
    SidecarProvenance,
    StageResult,
)
from helios.prediction.funnel.manifest import (
    ACTIVE_STATUS,
    ModelStageConfig,
    TieBreakConfig,
)
from helios.prediction.funnel.models import ModelStageEvaluation
from helios.prediction.funnel.sidecars import SidecarStageInputs


MAX_TIE_BREAK_EMITTED_FIELDS = 16
MAX_TIE_BREAK_EMITTED_STRING_LENGTH = 256


@dataclass(frozen=True)
class SpecialistModelOutput:
    """One active specialist evaluation collected before arbitration."""

    model_stage: ModelStageConfig
    evaluation: ModelStageEvaluation
    stage_result: StageResult
    sidecar_inputs: SidecarStageInputs

    @property
    def model_id(self) -> str:
        """Return the specialist model id."""

        return self.model_stage.model_id

    @property
    def buy_route(self) -> str | None:
        """Return the specialist buy route."""

        return self.model_stage.buy_route

    @property
    def score(self) -> Decimal | None:
        """Return the specialist score when present."""

        return self.evaluation.score


@dataclass(frozen=True)
class TieBreakEvaluation:
    """Typed result emitted by an injected routing tie-break evaluator."""

    selected_route_id: str
    reason: str
    selected_model_id: str | None = None
    score: Decimal | None = None
    emitted: Mapping[str, object] = field(default_factory=dict)


class TieBreakEvaluator(Protocol):
    """Callable evaluator for one manifest-declared routing tie-break."""

    def evaluate(
        self,
        context: FunnelContext,
        outputs: Sequence[SpecialistModelOutput],
        tie_break: TieBreakConfig,
    ) -> TieBreakEvaluation:
        """Evaluate active specialist outputs and choose one live buy route."""


@dataclass(frozen=True)
class FixtureTieBreakEvaluator:
    """Fixture tie-break evaluator for tests and shadow wiring."""

    evaluations_by_pool: Mapping[str, TieBreakEvaluation]
    default_evaluation: TieBreakEvaluation | None = None

    def evaluate(
        self,
        context: FunnelContext,
        _outputs: Sequence[SpecialistModelOutput],
        _tie_break: TieBreakConfig,
    ) -> TieBreakEvaluation:
        """Return the configured fixture evaluation for the pool."""

        evaluation = self.evaluations_by_pool.get(context.pool_address)
        if evaluation is not None:
            return evaluation
        if self.default_evaluation is not None:
            return self.default_evaluation
        return TieBreakEvaluation(
            selected_route_id="",
            reason="fixture_tie_break_pool_missing",
        )


def active_tie_break_config(tie_break: TieBreakConfig | None) -> TieBreakConfig | None:
    """Return the active tie-break config, if one is enabled."""

    if tie_break is None or tie_break.status != ACTIVE_STATUS:
        return None
    return tie_break


def tie_break_stage_result(
    *,
    tie_break: TieBreakConfig,
    evaluation: TieBreakEvaluation,
    outputs: Sequence[SpecialistModelOutput],
) -> StageResult:
    """Build compact tie-break trace without model internals."""

    emitted: dict[str, object] = {
        "models_considered": [output.model_id for output in outputs],
        "scores_considered": {
            output.model_id: _decimal_to_str_or_none(output.score) for output in outputs
        },
        "selected_route_id": evaluation.selected_route_id,
    }
    if evaluation.selected_model_id is not None:
        emitted["selected_model_id"] = evaluation.selected_model_id
    emitted.update(_compact_tie_break_emitted_fields(evaluation.emitted))
    return StageResult(
        stage_id=tie_break.tie_break_id,
        status=tie_break.status,
        outcome="buy",
        reason=evaluation.reason,
        score=evaluation.score,
        emitted=emitted,
    )


def sidecar_provenance_for_outputs(
    outputs: Sequence[SpecialistModelOutput],
) -> tuple[SidecarProvenance, ...]:
    """Return compact provenance from all evaluated active specialists."""

    provenance: list[SidecarProvenance] = []
    for output in outputs:
        provenance.extend(output.sidecar_inputs.provenance)
    return tuple(provenance)


def _compact_tie_break_emitted_fields(
    emitted: Mapping[str, object],
) -> dict[str, object]:
    """Return compact scalar tie-break fields for inline trace."""

    compact: dict[str, object] = {}
    omitted_count = 0
    for index, (key, value) in enumerate(emitted.items()):
        if index >= MAX_TIE_BREAK_EMITTED_FIELDS:
            omitted_count += 1
            continue
        if not isinstance(key, str) or not key:
            omitted_count += 1
            continue
        compact_value = _compact_scalar(value)
        if compact_value is not _OMITTED:
            compact[key] = compact_value
        else:
            omitted_count += 1
    if omitted_count:
        compact["_omitted_non_compact_field_count"] = omitted_count
    return compact


class _Omitted:
    """Sentinel for values that must not enter compact tie-break trace."""


_OMITTED = _Omitted()


def _compact_scalar(value: object) -> object:
    """Return a compact JSON-safe scalar or an omission sentinel."""

    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            return _OMITTED
        return value
    if isinstance(value, str):
        if len(value) > MAX_TIE_BREAK_EMITTED_STRING_LENGTH:
            return _OMITTED
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            return _OMITTED
        return str(value)
    return _OMITTED


def _decimal_to_str_or_none(value: Decimal | None) -> str | None:
    """Return a Decimal as text for compact trace storage."""

    if value is None:
        return None
    return str(value)
