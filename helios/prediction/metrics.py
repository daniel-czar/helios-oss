# helios/prediction/metrics.py
"""Prometheus metrics for the prediction service.

Tracks prediction counts, latencies, and operational health metrics.
"""

import asyncio
import logging
from collections import Counter as DictCounter
from collections.abc import Callable
from datetime import datetime, timezone

from prometheus_client import REGISTRY, generate_latest

from helios.config import AppConfig
from helios.constants import PREDICTION_HEARTBEAT_INTERVAL_SECONDS
from helios.monitoring.monitoring_utils import send_telegram_notification
from helios.monitoring.metrics_base import init_metrics, DEFAULT_BUCKETS
from helios.prediction.funnel.activation import (
    DECISION_FUNNEL_TOPOLOGY_COMPONENTS,
    DecisionFunnelTopologySummary,
)


def _log_best_effort(
    log_call: Callable[..., object], message: str, *args: object, **kwargs: object
) -> None:
    try:
        log_call(message, *args, **kwargs)
    except Exception:
        pass


class PredictionMetricsManager:
    """
    Aggregates and reports operational metrics for the Prediction Service.
    This version includes the M1 fix for resilient counter resets.
    """

    def __init__(self, config: AppConfig):
        self.config = config
        self.logger = logging.getLogger(self.__class__.__name__)
        self._lock = asyncio.Lock()
        # Interval counters/latencies for heartbeat (reset after send)
        self._interval_counters: DictCounter[str] = DictCounter()
        self._latencies_ms: list[float] = []
        self.last_heartbeat_ts = datetime.now(timezone.utc)

        # Prometheus metrics
        factory = init_metrics(
            "prediction", enabled=getattr(config, "METRICS_ENABLED", True)
        )
        self.cnt_frontier = factory.mk_counter(
            "frontier_predictions_total", "Frontier predictions produced"
        )
        self.cnt_exit = factory.mk_counter(
            "exit_predictions_total", "Exit predictions produced"
        )
        self.cnt_errors = factory.mk_counter(
            "errors_total", "Prediction errors", labelnames=("type",)
        )
        self.h_latency = factory.mk_histogram(
            "latency_seconds",
            "Prediction latency",
            buckets=DEFAULT_BUCKETS,
            labelnames=("kind",),
        )
        self.g_decision_funnel_topology = factory.mk_gauge(
            "decision_funnel_topology_components",
            "Decision funnel active topology component counts",
            labelnames=("runtime_family", "component"),
        )

    def _reset_interval(self):
        """Reset only interval counters/latencies (Prometheus counters are cumulative)."""
        self._interval_counters = DictCounter()
        self._latencies_ms = []

    async def increment_frontier_predictions(self, count: int = 1):
        async with self._lock:
            self._interval_counters["frontier_predictions"] += count
        self.cnt_frontier.inc(count)

    async def increment_exit_predictions(self, count: int = 1):
        async with self._lock:
            self._interval_counters["exit_predictions"] += count
        self.cnt_exit.inc(count)

    async def increment_prediction_errors(
        self, error_type: str = "unexpected", count: int = 1
    ):
        async with self._lock:
            self._interval_counters["prediction_errors"] += count
        # Bound error types to a small set
        allowed = {
            "db_fetch",
            "frontier_processing",
            "exit_processing",
            "prediction_failure",
            "unexpected",
        }
        t = error_type if error_type in allowed else "unexpected"
        self.cnt_errors.labels(type=t).inc(count)

    async def record_prediction_latency(
        self, latency_ms: float, *, kind: str = "frontier"
    ):
        async with self._lock:
            self._latencies_ms.append(latency_ms)
        k = kind if kind in {"frontier", "exit"} else "frontier"
        self.h_latency.labels(kind=k).observe(max(0.0, float(latency_ms) / 1000.0))

    def set_decision_funnel_topology_summary(
        self,
        summary: DecisionFunnelTopologySummary,
    ) -> None:
        """Publish bounded decision-funnel topology counts for startup visibility."""

        runtime_family = (
            summary.runtime_family
            if summary.runtime_family == "decision_funnel_v1"
            else "unknown"
        )
        for component, count in summary.metric_components().items():
            if component not in DECISION_FUNNEL_TOPOLOGY_COMPONENTS:
                component = "unknown"
            try:
                self.g_decision_funnel_topology.labels(
                    runtime_family=runtime_family,
                    component=component,
                ).set(max(0.0, float(count)))
            except Exception as exc:
                _log_best_effort(
                    self.logger.warning,
                    "Failed to update decision funnel topology metric: %s",
                    exc,
                )

    async def run_heartbeat_loop(self) -> None:
        """
        The main async loop for this manager. Runs indefinitely, sending a
        heartbeat message at the configured interval.
        """
        _log_best_effort(
            self.logger.info,
            f"Starting heartbeat loop. Will send updates every "
            f"{PREDICTION_HEARTBEAT_INTERVAL_SECONDS} seconds.",
        )
        while True:
            await asyncio.sleep(PREDICTION_HEARTBEAT_INTERVAL_SECONDS)
            # Wrap in try/finally to guarantee counter reset
            try:
                await self._send_heartbeat()
            except Exception as e:
                _log_best_effort(
                    self.logger.error, f"Failed to send heartbeat: {e}", exc_info=True
                )
            finally:
                async with self._lock:
                    self._reset_interval()

    async def _send_heartbeat(self) -> None:
        """
        Formats the summary message from current counter values and sends it
        via Telegram. The reset is now handled in the calling loop.
        """
        async with self._lock:
            now = datetime.now(timezone.utc)
            interval_seconds = (now - self.last_heartbeat_ts).total_seconds()
            frontier_count = self._interval_counters["frontier_predictions"]
            exit_count = self._interval_counters["exit_predictions"]
            error_count = self._interval_counters["prediction_errors"]
            frontier_rate = (
                (frontier_count / interval_seconds) * 60 if interval_seconds > 0 else 0
            )
            exit_rate = (
                (exit_count / interval_seconds) * 60 if interval_seconds > 0 else 0
            )
            avg_latency = (
                sum(self._latencies_ms) / len(self._latencies_ms)
                if self._latencies_ms
                else 0
            )

            message = (
                f"--- Helios Prediction Service Heartbeat ---\n"
                f"Instance ID: {getattr(self.config, 'WORKER_ID', 'default')}\n"
                f"Timestamp: {now.strftime('%Y-%m-%d %H:%M:%S UTC')}\n"
                f"--------------------------------------\n"
                f"📊 Metrics (last {interval_seconds:.0f}s):\n"
                f"  - Frontier Predictions: {frontier_count} (~{frontier_rate:.1f}/min)\n"
                f"  - Exit Predictions:   {exit_count} (~{exit_rate:.1f}/min)\n"
                f"  - Total Errors:         {error_count}\n"
                f"  - Avg. Latency:         {avg_latency:.0f} ms\n"
            )

            _log_best_effort(self.logger.info, "Sending heartbeat to Telegram...")
            await send_telegram_notification(message, self.config)

    async def get_prometheus_metrics(self) -> str:
        """Compatibility: return prometheus_client output; not used by HTTP route."""
        try:
            return generate_latest(REGISTRY).decode()
        except Exception:
            return "# metrics unavailable\n"
