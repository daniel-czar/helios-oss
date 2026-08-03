# helios/orchestrator/pipeline/cycle_pipeline.py
"""CyclePipeline: executor for orchestrator stages.

Responsible for sequencing stages, handling errors according to stage
criticality, and emitting basic observability (stage and cycle durations,
error counters). Metrics are optional and initialized lazily.
"""

from __future__ import annotations

import time
import logging
from typing import Callable, List

from helios.orchestrator.pipeline.interfaces import (
    Stage,
    CycleContext,
    CriticalStageError,
    RecoverableStageError,
    StageAbort,
)
from helios.monitoring.metrics_base import (
    CounterMetricProtocol,
    HistogramMetricProtocol,
    init_metrics,
)


logger = logging.getLogger(__name__)


class CyclePipeline:
    """Executor for the staged RPC pipeline.

    Manages flow control, error handling, and optional observability hooks.
    """

    def __init__(self, stages: List[Stage], metric_service_label: str = "rpc") -> None:
        self.stages = stages
        self._metrics_initialized = False
        self._metric_service_label = metric_service_label

        # Lazy metrics (created on first execute)
        self._m_stage_duration: HistogramMetricProtocol | None = None
        self._m_stage_errors: CounterMetricProtocol | None = None
        self._m_cycle_duration: HistogramMetricProtocol | None = None

    def _ensure_metrics(self) -> None:
        if self._metrics_initialized:
            return
        try:
            factory = init_metrics(self._metric_service_label)
            self._m_stage_duration = factory.mk_histogram(
                "stage_duration_seconds",
                "Duration of pipeline stage",
                labelnames=("stage",),
                buckets=(0.01, 0.05, 0.1, 0.5, 1.0, 2.0, 5.0, 10.0),
            )
            self._m_stage_errors = factory.mk_counter(
                "stage_errors_total",
                "Errors in pipeline stage",
                labelnames=("stage", "type"),
            )
            self._m_cycle_duration = factory.mk_histogram(
                "cycle_duration_seconds",
                "Total duration of pipeline cycle",
                buckets=(0.1, 0.5, 1.0, 5.0, 10.0, 15.0, 20.0),
            )
        except Exception:
            # Metrics are optional; suppress init failures
            pass
        finally:
            self._metrics_initialized = True

    def _record_metric_best_effort(
        self, description: str, metric_call: Callable[[], None]
    ) -> None:
        """Execute an optional metric update without affecting control flow."""
        try:
            metric_call()
        except Exception as metric_exc:
            try:
                logger.warning(
                    "Failed to record %s metric: %s",
                    description,
                    metric_exc,
                )
            except Exception:
                pass

    async def execute(self, ctx: CycleContext) -> CycleContext:
        """Run all configured stages in order and return the final context."""
        self._ensure_metrics()
        cycle_start = time.time()

        try:
            for stage in self.stages:
                # Pre-stage check: abort if fatal WS flag is present
                if ctx.ws_fatal:
                    try:
                        logger.warning(
                            "Aborting pipeline cycle due to ws_fatal flag in context"
                        )
                    except Exception:
                        pass
                    break

                stage_start = time.time()
                try:
                    # Execute Stage
                    ctx = await stage.process(ctx)

                    # Metrics & audit
                    duration = time.time() - stage_start
                    ctx = ctx.add_audit(stage.name, duration)
                    stage_duration_metric = self._m_stage_duration
                    if stage_duration_metric is not None:
                        self._record_metric_best_effort(
                            f"stage_duration for {stage.name}",
                            lambda: stage_duration_metric.labels(
                                stage=stage.name
                            ).observe(duration),
                        )

                except StageAbort as e:
                    # Controlled exit (e.g., no pools to process)
                    try:
                        logger.debug(f"Pipeline aborted at stage '{stage.name}': {e}")
                    except Exception:
                        pass
                    break

                except CriticalStageError as e:
                    # Fatal error for this cycle
                    try:
                        logger.error(f"Critical failure in stage '{stage.name}': {e}")
                    except Exception:
                        pass
                    critical_errors_metric = self._m_stage_errors
                    if critical_errors_metric is not None:
                        self._record_metric_best_effort(
                            f"critical stage_error for {stage.name}",
                            lambda: critical_errors_metric.labels(
                                stage=stage.name, type="critical"
                            ).inc(),
                        )
                    break

                except RecoverableStageError as e:
                    # Log and continue
                    try:
                        logger.warning(
                            f"Recoverable error in stage '{stage.name}': {e}"
                        )
                    except Exception:
                        pass
                    ctx = ctx.add_warning(stage.name, str(e))
                    recoverable_errors_metric = self._m_stage_errors
                    if recoverable_errors_metric is not None:
                        self._record_metric_best_effort(
                            f"recoverable stage_error for {stage.name}",
                            lambda: recoverable_errors_metric.labels(
                                stage=stage.name, type="recoverable"
                            ).inc(),
                        )
                    continue

                except Exception as e:
                    # Unexpected exception — treat based on manifest criticality
                    try:
                        logger.exception(
                            f"Unexpected exception in stage '{stage.name}': {e}"
                        )
                    except Exception:
                        pass
                    unexpected_errors_metric = self._m_stage_errors
                    if unexpected_errors_metric is not None:
                        self._record_metric_best_effort(
                            f"unexpected stage_error for {stage.name}",
                            lambda: unexpected_errors_metric.labels(
                                stage=stage.name, type="unexpected"
                            ).inc(),
                        )
                    if getattr(stage, "manifest").critical:
                        break
                    else:
                        ctx = ctx.add_warning(stage.name, f"Unexpected: {e}")
                        continue

        finally:
            # Always record cycle duration
            cycle_duration = time.time() - cycle_start
            cycle_duration_metric = self._m_cycle_duration
            if cycle_duration_metric is not None:
                self._record_metric_best_effort(
                    "cycle_duration",
                    lambda: cycle_duration_metric.observe(cycle_duration),
                )

        return ctx
