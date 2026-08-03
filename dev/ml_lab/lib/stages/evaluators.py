"""Evaluator routing and reporting adapters for Phase 5 execution."""

from __future__ import annotations

from dev.ml_lab.lib.evaluate import (
    EvaluationError,
    decision_boundary_report,
    default_stage_local_report,
    run_pipeline_evaluator,
    run_stage_evaluator,
)


class EvaluatorExecutionError(EvaluationError):
    """Raised when evaluator-node routing cannot complete cleanly."""


__all__ = [
    "EvaluatorExecutionError",
    "decision_boundary_report",
    "default_stage_local_report",
    "run_pipeline_evaluator",
    "run_stage_evaluator",
]
