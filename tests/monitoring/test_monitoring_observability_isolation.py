"""Tests proving that logger failures in monitoring infra don't escape to callers.

The meta-irony: the observability layer itself had unprotected logger calls.
Each test injects a broken logger and asserts the primary path completes.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _broken_logger() -> MagicMock:
    """Logger where every method raises."""
    lg = MagicMock()
    for method in ("debug", "info", "warning", "error", "exception"):
        getattr(lg, method).side_effect = RuntimeError(f"logger.{method} broken")
    return lg


# ===========================================================================
# metrics_base.py
# ===========================================================================


class TestRegisterStandardCollectorIsolation:
    """Logger failure in _register_standard_collector must not propagate."""

    def test_logger_failure_on_registration_error_does_not_raise(self) -> None:
        from helios.monitoring.metrics_base import _register_standard_collector

        # A collector that raises a non-duplicate ValueError
        def bad_collector(registry=None):
            raise ValueError("something unexpected")

        with patch("helios.monitoring.metrics_base.logger", _broken_logger()):
            # Should not raise despite both collector AND logger failing
            _register_standard_collector(bad_collector, "BadCollector")

    def test_logger_failure_on_generic_error_does_not_raise(self) -> None:
        from helios.monitoring.metrics_base import _register_standard_collector

        def bad_collector(registry=None):
            raise RuntimeError("collector init failed")

        with patch("helios.monitoring.metrics_base.logger", _broken_logger()):
            _register_standard_collector(bad_collector, "BadCollector")


class TestMetricsEndpointIsolation:
    """Logger failure in /metrics error handler must still return error Response."""

    def test_logger_failure_returns_error_response(self) -> None:
        from helios.monitoring.metrics_base import mount_metrics_endpoint

        app = MagicMock()
        # Capture the route function registered via @app.get("/metrics")
        route_fn = None

        def capture_route(path):
            def decorator(fn):
                nonlocal route_fn
                route_fn = fn
                return fn

            return decorator

        app.get = capture_route
        mount_metrics_endpoint(app, enabled=True)

        assert route_fn is not None

        # Make generate_latest raise, AND break the logger
        with (
            patch(
                "helios.monitoring.metrics_base.generate_latest",
                side_effect=RuntimeError("registry exploded"),
            ),
            patch("helios.monitoring.metrics_base.logger", _broken_logger()),
        ):
            response = route_fn()

        # Should get the error Response, not a RuntimeError from the logger
        assert response is not None
        assert b"Error generating metrics" in response.body


# ===========================================================================
# monitoring_utils.py — count_active_boosts
# ===========================================================================


class TestCountActiveBoostsIsolation:
    """Logger failure after successful boost count must not fall to except handler."""

    @pytest.mark.asyncio
    async def test_logger_failure_after_success_preserves_count(self) -> None:
        from helios.monitoring.monitoring_utils import PipelineRunMetrics

        metrics = PipelineRunMetrics()
        mock_db = MagicMock()
        mock_db.get_all_active_boosts = AsyncMock(
            return_value={"pool1": "2026-01-01", "pool2": "2026-01-02"}
        )

        with patch("helios.monitoring.monitoring_utils.logging") as mock_logging:
            mock_logging.getLogger.return_value = _broken_logger()
            await metrics.count_active_boosts(mock_db)

        # The count was set BEFORE the logger.debug that failed
        assert metrics.pools_with_boost == 2

    @pytest.mark.asyncio
    async def test_logger_failure_in_except_does_not_raise(self) -> None:
        from helios.monitoring.monitoring_utils import PipelineRunMetrics

        metrics = PipelineRunMetrics()
        mock_db = MagicMock()
        mock_db.get_all_active_boosts = AsyncMock(side_effect=RuntimeError("DB down"))

        with patch("helios.monitoring.monitoring_utils.logging") as mock_logging:
            mock_logging.getLogger.return_value = _broken_logger()
            # Should not raise despite both DB AND logger failing
            await metrics.count_active_boosts(mock_db)

        assert metrics.pools_with_boost == 0


# ===========================================================================
# monitoring_utils.py — send_telegram_notification
# ===========================================================================


class TestSendTelegramNotificationIsolation:
    """Logger failure after successful send must not return False (same-family)."""

    @pytest.mark.asyncio
    async def test_logger_failure_after_send_returns_true(self) -> None:
        """If bot.send_message succeeds but logger.info raises, the function
        must still return True — not fall into except and return False."""
        from helios.monitoring.monitoring_utils import send_telegram_notification

        mock_config = MagicMock()
        mock_config.TELEGRAM_BOT_TOKEN = "fake-token"
        mock_config.TELEGRAM_CHAT_ID = "fake-chat"

        mock_bot_instance = MagicMock()
        mock_bot_instance.send_message = AsyncMock(return_value=None)

        broken = _broken_logger()

        with (
            patch(
                "helios.monitoring.monitoring_utils.actual_logging_module"
            ) as mock_log_mod,
            patch(
                "helios.monitoring.monitoring_utils.Bot", return_value=mock_bot_instance
            ),
            # Make the Bot.__module__ check pass (not the dummy)
            patch("helios.monitoring.monitoring_utils.Bot.__module__", "telegram"),
        ):
            mock_log_mod.getLogger.return_value = broken
            result = await send_telegram_notification("test message", mock_config)

        assert result is True
        mock_bot_instance.send_message.assert_called_once()

    @pytest.mark.asyncio
    async def test_missing_config_logger_failure_returns_false(self) -> None:
        """Logger failure when config is missing must still return False."""
        from helios.monitoring.monitoring_utils import send_telegram_notification

        mock_config = MagicMock()
        mock_config.TELEGRAM_BOT_TOKEN = None
        mock_config.TELEGRAM_CHAT_ID = None

        broken = _broken_logger()

        with patch(
            "helios.monitoring.monitoring_utils.actual_logging_module"
        ) as mock_log_mod:
            mock_log_mod.getLogger.return_value = broken
            result = await send_telegram_notification("test", mock_config)

        assert result is False

    @pytest.mark.asyncio
    async def test_telegram_error_logger_failure_returns_false(self) -> None:
        """Logger failure in TelegramError except must still return False."""
        from helios.monitoring.monitoring_utils import (
            send_telegram_notification,
            TelegramError,
        )

        mock_config = MagicMock()
        mock_config.TELEGRAM_BOT_TOKEN = "fake-token"
        mock_config.TELEGRAM_CHAT_ID = "fake-chat"

        mock_bot_instance = MagicMock()
        mock_bot_instance.send_message = AsyncMock(
            side_effect=TelegramError("API error")
        )

        broken = _broken_logger()

        with (
            patch(
                "helios.monitoring.monitoring_utils.actual_logging_module"
            ) as mock_log_mod,
            patch(
                "helios.monitoring.monitoring_utils.Bot", return_value=mock_bot_instance
            ),
            patch("helios.monitoring.monitoring_utils.Bot.__module__", "telegram"),
        ):
            mock_log_mod.getLogger.return_value = broken
            result = await send_telegram_notification("test", mock_config)

        assert result is False
