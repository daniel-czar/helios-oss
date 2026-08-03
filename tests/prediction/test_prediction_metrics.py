# tests/prediction/test_prediction_metrics.py
"""Unit tests for `helios.prediction.metrics.PredictionMetricsManager`."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Final
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from prometheus_client import CollectorRegistry, REGISTRY, generate_latest

from helios.config import AppConfig
from helios.monitoring import metrics_base
from helios.prediction.funnel.activation import DecisionFunnelTopologySummary
from helios.prediction.metrics import PredictionMetricsManager


def _reset_metrics_base_state() -> None:
    with metrics_base._factory_lock:
        metrics_base._factory_cache.clear()
        metrics_base._factory_conflicts_logged.clear()
    metrics_base._collectors_registered = False
    metrics_base._collectors_registered_by_registry.clear()


def _get_metric_value(prefix: str) -> float:
    text = generate_latest(REGISTRY).decode()
    for line in text.splitlines():
        if line.startswith(prefix + " "):
            return float(line.split()[-1])
    return 0.0


@pytest.fixture
def metrics_manager(
    mock_app_config: AppConfig, reset_prometheus_registry
) -> PredictionMetricsManager:
    """PredictionMetricsManager bound to a fresh Prometheus REGISTRY."""
    mock_app_config.METRICS_ENABLED = True
    mock_app_config.WORKER_ID = "test_worker"
    return PredictionMetricsManager(mock_app_config)


class TestDisabledMode:
    @pytest.mark.asyncio
    async def test_metrics_disabled_uses_noop_handles_and_preserves_internal_state(
        self, mock_app_config: AppConfig
    ) -> None:
        """Disabled mode keeps worker bookkeeping but exports no live samples."""
        mock_app_config.METRICS_ENABLED = False
        mock_app_config.WORKER_ID = "disabled_worker"
        registry = CollectorRegistry()

        with (
            patch("helios.monitoring.metrics_base.REGISTRY", new=registry),
            patch("helios.prediction.metrics.REGISTRY", new=registry),
        ):
            _reset_metrics_base_state()
            manager = PredictionMetricsManager(mock_app_config)

            await manager.increment_frontier_predictions(2)
            await manager.increment_prediction_errors("db_fetch")
            await manager.record_prediction_latency(150.0, kind="exit")

            text = await manager.get_prometheus_metrics()

            assert manager.cnt_frontier.__class__.__name__ == "_NoOpCounter"
            assert manager.cnt_errors.__class__.__name__ == "_NoOpCounter"
            assert manager.h_latency.__class__.__name__ == "_NoOpHistogram"
            assert manager._interval_counters["frontier_predictions"] == 2
            assert manager._interval_counters["prediction_errors"] == 1
            assert manager._latencies_ms == [150.0]
            assert "helios_prediction_" not in text

        _reset_metrics_base_state()


class TestInitialization:
    def test_initial_state(self, metrics_manager: PredictionMetricsManager) -> None:
        """Starts with empty interval counters/latencies and a populated heartbeat timestamp."""
        assert metrics_manager._interval_counters["frontier_predictions"] == 0
        assert metrics_manager._interval_counters["exit_predictions"] == 0
        assert metrics_manager._interval_counters["prediction_errors"] == 0
        assert metrics_manager._latencies_ms == []
        assert isinstance(metrics_manager.last_heartbeat_ts, datetime)


class TestCounters:
    @pytest.mark.asyncio
    async def test_increment_frontier_predictions_updates_interval_and_prometheus(
        self, metrics_manager: PredictionMetricsManager
    ) -> None:
        """Increments both interval counters and the Prometheus counter."""
        base = _get_metric_value("helios_prediction_frontier_predictions_total")

        await metrics_manager.increment_frontier_predictions()
        await metrics_manager.increment_frontier_predictions(5)

        assert metrics_manager._interval_counters["frontier_predictions"] == 6
        assert (
            _get_metric_value("helios_prediction_frontier_predictions_total")
            >= base + 6
        )

    @pytest.mark.asyncio
    async def test_increment_exit_predictions_updates_interval_and_prometheus(
        self, metrics_manager: PredictionMetricsManager
    ) -> None:
        """Increments both interval counters and the Prometheus counter."""
        base = _get_metric_value("helios_prediction_exit_predictions_total")

        await metrics_manager.increment_exit_predictions()
        await metrics_manager.increment_exit_predictions(3)

        assert metrics_manager._interval_counters["exit_predictions"] == 4
        assert _get_metric_value("helios_prediction_exit_predictions_total") >= base + 4

    @pytest.mark.asyncio
    async def test_increment_prediction_errors_bounds_unknown_to_unexpected(
        self, metrics_manager: PredictionMetricsManager
    ) -> None:
        """Unknown error types are recorded under the `unexpected` label."""
        base_unexpected = _get_metric_value(
            'helios_prediction_errors_total{type="unexpected"}'
        )

        await metrics_manager.increment_prediction_errors("not_a_real_type", 2)

        assert metrics_manager._interval_counters["prediction_errors"] == 2
        assert (
            _get_metric_value('helios_prediction_errors_total{type="unexpected"}')
            >= base_unexpected + 2
        )

    @pytest.mark.asyncio
    async def test_increment_prediction_errors_accumulates_for_same_label(
        self, metrics_manager: PredictionMetricsManager
    ) -> None:
        """Repeated increments for a label accumulate (guards against assignment bugs)."""
        label: Final[str] = 'helios_prediction_errors_total{type="db_fetch"}'
        base = _get_metric_value(label)

        await metrics_manager.increment_prediction_errors("db_fetch", 2)
        await metrics_manager.increment_prediction_errors("db_fetch", 3)
        await metrics_manager.increment_prediction_errors("db_fetch", 1)

        assert metrics_manager._interval_counters["prediction_errors"] == 6
        assert _get_metric_value(label) >= base + 6


class TestDecisionFunnelTopologyMetrics:
    def test_set_decision_funnel_topology_summary_exports_bounded_labels(
        self,
        metrics_manager: PredictionMetricsManager,
    ) -> None:
        """Funnel topology metrics use closed-set labels and counts only."""

        summary = DecisionFunnelTopologySummary(
            runtime_family="decision_funnel_v1",
            runtime_version="pumpswap_decision_funnel_v1.0.0",
            active_hard_gate_stage_sets=1,
            active_hard_gate_rules=2,
            active_specialist_models=1,
            active_required_sidecars=0,
            diagnostic_sidecars=0,
            terminal_buy_routes=1,
            terminal_no_buy_routes=2,
            active_tie_breaks=0,
            active_exit_policies=1,
            loaded_model_artifacts=1,
            loaded_sidecar_packages=0,
        )

        metrics_manager.set_decision_funnel_topology_summary(summary)

        output = generate_latest(REGISTRY).decode()
        assert "helios_prediction_decision_funnel_topology_components" in output
        assert 'runtime_family="decision_funnel_v1"' in output
        assert 'component="active_specialist_models"' in output
        assert "model_a_buy" not in output
        assert "pumpswap_decision_funnel_v1.0.0" not in output


class TestLatency:
    @pytest.mark.asyncio
    async def test_record_prediction_latency_appends_ms_and_updates_histogram(
        self, metrics_manager: PredictionMetricsManager
    ) -> None:
        """Records ms internally and observes seconds in the histogram with bounded kind."""
        await metrics_manager.record_prediction_latency(150.0, kind="frontier")
        await metrics_manager.record_prediction_latency(200.0, kind="exit")
        await metrics_manager.record_prediction_latency(123.0, kind="unknown")

        assert metrics_manager._latencies_ms == [150.0, 200.0, 123.0]

        out = generate_latest(REGISTRY).decode()
        assert 'helios_prediction_latency_seconds_count{kind="frontier"}' in out
        assert 'helios_prediction_latency_seconds_count{kind="exit"}' in out

    @pytest.mark.asyncio
    async def test_record_prediction_latency_clamps_negative_to_zero(
        self, metrics_manager: PredictionMetricsManager
    ) -> None:
        """Negative latencies are observed as 0 seconds."""
        await metrics_manager.record_prediction_latency(-123.0, kind="frontier")

        assert metrics_manager._latencies_ms == [-123.0]
        assert (
            _get_metric_value('helios_prediction_latency_seconds_sum{kind="frontier"}')
            == 0.0
        )
        assert (
            _get_metric_value(
                'helios_prediction_latency_seconds_count{kind="frontier"}'
            )
            == 1.0
        )


class TestHeartbeat:
    @pytest.mark.asyncio
    async def test_send_heartbeat_formats_message_with_rates_and_calls_telegram(
        self, metrics_manager: PredictionMetricsManager
    ) -> None:
        """Formats a summary message and sends it via Telegram."""
        fixed_now = datetime(2024, 1, 1, 0, 1, 0, tzinfo=timezone.utc)
        metrics_manager.last_heartbeat_ts = fixed_now - timedelta(seconds=60)

        await metrics_manager.increment_frontier_predictions(10)
        await metrics_manager.increment_exit_predictions(5)
        await metrics_manager.increment_prediction_errors("db_fetch", 2)
        await metrics_manager.record_prediction_latency(100.0)
        await metrics_manager.record_prediction_latency(200.0)

        with (
            patch("helios.prediction.metrics.datetime", wraps=datetime) as mock_dt,
            patch(
                "helios.prediction.metrics.send_telegram_notification",
                new=AsyncMock(return_value=None),
            ) as mock_telegram,
        ):
            mock_dt.now.return_value = fixed_now

            await metrics_manager._send_heartbeat()

        (message, config) = mock_telegram.await_args.args
        assert config is metrics_manager.config
        assert "Instance ID: test_worker" in message
        assert "Frontier Predictions: 10 (~10.0/min)" in message
        assert "Exit Predictions:   5 (~5.0/min)" in message
        assert "Total Errors:         2" in message
        assert "Avg. Latency:" in message

    @pytest.mark.asyncio
    async def test_send_heartbeat_defaults_worker_id_when_missing(
        self, mock_app_config: AppConfig, reset_prometheus_registry
    ) -> None:
        """Uses `default` when WORKER_ID is missing from config."""
        mock_app_config.METRICS_ENABLED = True
        del mock_app_config.WORKER_ID
        manager = PredictionMetricsManager(mock_app_config)

        with patch(
            "helios.prediction.metrics.send_telegram_notification",
            new=AsyncMock(return_value=None),
        ) as mock_telegram:
            await manager._send_heartbeat()

        message = mock_telegram.await_args.args[0]
        assert "Instance ID: default" in message

    @pytest.mark.asyncio
    async def test_run_heartbeat_loop_resets_interval_when_cancelled_during_send(
        self, metrics_manager: PredictionMetricsManager
    ) -> None:
        """Always resets interval counters/latencies in `finally`, even on cancellation."""
        await metrics_manager.increment_frontier_predictions(5)
        await metrics_manager.record_prediction_latency(123.0)

        with (
            patch(
                "helios.prediction.metrics.asyncio.sleep",
                new=AsyncMock(return_value=None),
            ),
            patch.object(
                metrics_manager,
                "_send_heartbeat",
                new=AsyncMock(side_effect=asyncio.CancelledError),
            ),
        ):
            with pytest.raises(asyncio.CancelledError):
                await metrics_manager.run_heartbeat_loop()

        assert metrics_manager._interval_counters["frontier_predictions"] == 0
        assert metrics_manager._latencies_ms == []

    @pytest.mark.asyncio
    async def test_run_heartbeat_loop_resets_interval_when_send_fails(
        self, metrics_manager: PredictionMetricsManager
    ) -> None:
        """Resets interval counters/latencies even when heartbeat send raises Exception."""
        await metrics_manager.increment_frontier_predictions(5)
        await metrics_manager.record_prediction_latency(123.0)

        sleep = AsyncMock(side_effect=[None, asyncio.CancelledError])
        with (
            patch("helios.prediction.metrics.asyncio.sleep", new=sleep),
            patch.object(
                metrics_manager,
                "_send_heartbeat",
                new=AsyncMock(side_effect=RuntimeError("boom")),
            ),
        ):
            with pytest.raises(asyncio.CancelledError):
                await metrics_manager.run_heartbeat_loop()

        assert metrics_manager._interval_counters["frontier_predictions"] == 0
        assert metrics_manager._latencies_ms == []

    @pytest.mark.asyncio
    async def test_run_heartbeat_loop_logger_failure_still_resets_and_continues(
        self, metrics_manager: PredictionMetricsManager
    ) -> None:
        """Heartbeat-loop error logging is best-effort and must not abort the loop."""
        await metrics_manager.increment_frontier_predictions(5)
        await metrics_manager.record_prediction_latency(123.0)
        metrics_manager.logger.error = MagicMock(
            side_effect=RuntimeError("logger down")
        )

        sleep = AsyncMock(side_effect=[None, asyncio.CancelledError])
        with (
            patch("helios.prediction.metrics.asyncio.sleep", new=sleep),
            patch.object(
                metrics_manager,
                "_send_heartbeat",
                new=AsyncMock(side_effect=RuntimeError("boom")),
            ),
        ):
            with pytest.raises(asyncio.CancelledError):
                await metrics_manager.run_heartbeat_loop()

        assert metrics_manager._interval_counters["frontier_predictions"] == 0
        assert metrics_manager._latencies_ms == []

    @pytest.mark.asyncio
    async def test_send_heartbeat_logger_failure_still_sends_notification(
        self, metrics_manager: PredictionMetricsManager
    ) -> None:
        """Best-effort info logging must not block the heartbeat notification itself."""
        metrics_manager.logger.info = MagicMock(side_effect=RuntimeError("logger down"))

        with patch(
            "helios.prediction.metrics.send_telegram_notification",
            new=AsyncMock(return_value=None),
        ) as mock_telegram:
            await metrics_manager._send_heartbeat()

        mock_telegram.assert_awaited_once()


class TestGetPrometheusMetrics:
    @pytest.mark.asyncio
    async def test_get_prometheus_metrics_returns_registry_text(
        self, metrics_manager: PredictionMetricsManager
    ) -> None:
        """Returns decoded `generate_latest(REGISTRY)` output."""
        text = await metrics_manager.get_prometheus_metrics()
        assert "helios_prediction_frontier_predictions_total" in text

    @pytest.mark.asyncio
    async def test_get_prometheus_metrics_error_returns_unavailable(
        self, metrics_manager: PredictionMetricsManager
    ) -> None:
        """Returns a stable fallback string when registry serialization fails."""
        with patch(
            "helios.prediction.metrics.generate_latest",
            side_effect=RuntimeError("boom"),
        ):
            assert (
                await metrics_manager.get_prometheus_metrics()
                == "# metrics unavailable\n"
            )
