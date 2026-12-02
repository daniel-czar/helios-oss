"""Unit tests for `helios.trading.entry.screening.TradeScreener`."""

from __future__ import annotations

import importlib.util
import logging
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest

from helios.config import AppConfig
from helios.security.token_safety_checker import (
    TokenSafetyChecker,
    TokenSafetyFlags,
    TokenSafetyResult,
)
from helios.trading.metrics import TradingMetricsManager


def _load_trade_screener() -> type:
    screening_path = (
        Path(__file__).resolve().parents[3]
        / "helios"
        / "trading"
        / "entry"
        / "screening.py"
    )
    spec = importlib.util.spec_from_file_location(
        "tests._screening_under_test", screening_path
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Failed to load module spec for {screening_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.TradeScreener


TradeScreener = _load_trade_screener()


class TestTradeScreenerCheckTokenSecurity:
    @pytest.mark.asyncio
    async def test_cleanup_is_noop(self, mock_app_config: AppConfig) -> None:
        """Cleanup is a no-op for the in-house checker wrapper."""
        checker = create_autospec(TokenSafetyChecker, instance=True, spec_set=True)
        checker.check_token_safety = AsyncMock()
        metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)

        screener = TradeScreener(
            config=mock_app_config, checker=checker, metrics=metrics
        )

        await screener.cleanup()
        checker.check_token_safety.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_check_token_security_disabled_returns_disabled_status(
        self, mock_app_config: AppConfig
    ) -> None:
        """Bypasses security checks when `SECURITY_CHECK_ENABLED` is false."""
        mock_app_config.SECURITY_CHECK_ENABLED = False

        checker = create_autospec(TokenSafetyChecker, instance=True, spec_set=True)
        checker.check_token_safety = AsyncMock()
        metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
        metrics.increment_sniffer_checks = AsyncMock()
        metrics.increment_sniffer_errors = AsyncMock()

        screener = TradeScreener(
            config=mock_app_config, checker=checker, metrics=metrics
        )

        passes, reason, result = await screener.check_token_security(
            token_address="token_1",
            pool_address="pool_1",
        )

        assert (passes, reason, result) == (True, None, {"status": "disabled"})
        checker.check_token_safety.assert_not_awaited()
        metrics.increment_sniffer_checks.assert_not_awaited()
        metrics.increment_sniffer_errors.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_check_token_security_checker_missing_bypasses_with_warning(
        self, mock_app_config: AppConfig, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Bypasses with a warning when `checker` is None."""
        mock_app_config.SECURITY_CHECK_ENABLED = True
        metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
        metrics.increment_sniffer_checks = AsyncMock()
        metrics.increment_sniffer_errors = AsyncMock()

        screener = TradeScreener(config=mock_app_config, checker=None, metrics=metrics)

        caplog.set_level(logging.WARNING, logger="TradeScreener")
        passes, reason, result = await screener.check_token_security(
            token_address="token_1",
            pool_address="pool_1",
        )

        assert (passes, reason, result) == (True, None, {"status": "not_initialized"})
        assert "bypassing security check" in caplog.text
        metrics.increment_sniffer_checks.assert_not_awaited()
        metrics.increment_sniffer_errors.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_check_token_security_checker_missing_logger_failure_still_bypasses(
        self, mock_app_config: AppConfig
    ) -> None:
        """Logger failures must not override the missing-checker bypass path."""
        mock_app_config.SECURITY_CHECK_ENABLED = True
        metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
        metrics.increment_sniffer_checks = AsyncMock()
        metrics.increment_sniffer_errors = AsyncMock()

        screener = TradeScreener(config=mock_app_config, checker=None, metrics=metrics)
        logger = MagicMock()
        logger.warning.side_effect = RuntimeError("logger broken")
        screener.logger = logger

        passes, reason, result = await screener.check_token_security(
            token_address="token_1",
            pool_address="pool_1",
        )

        assert (passes, reason, result) == (True, None, {"status": "not_initialized"})
        metrics.increment_sniffer_checks.assert_not_awaited()
        metrics.increment_sniffer_errors.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_check_token_security_safe_result_increments_checks_and_returns_dict(
        self, mock_app_config: AppConfig
    ) -> None:
        """Converts a safe `TokenSafetyResult` into the expected dict shape."""
        mock_app_config.SECURITY_CHECK_ENABLED = True

        checked_at = datetime(2025, 1, 1, tzinfo=timezone.utc)
        result = TokenSafetyResult(
            safe=True,
            checked_at=checked_at,
            block_reasons=[],
            flags=TokenSafetyFlags(
                has_mint_authority=True,
                has_freeze_authority=False,
                is_token_2022=False,
                has_transfer_hook=False,
                no_observed_sells=False,
                sell_count_30m=3,
            ),
        )

        checker = create_autospec(TokenSafetyChecker, instance=True, spec_set=True)
        checker.check_token_safety = AsyncMock(return_value=result)
        metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
        metrics.increment_sniffer_checks = AsyncMock(return_value=None)
        metrics.increment_sniffer_errors = AsyncMock(return_value=None)

        screener = TradeScreener(
            config=mock_app_config, checker=checker, metrics=metrics
        )

        passes, reason, result_dict = await screener.check_token_security(
            token_address="token_1",
            pool_address="pool_1",
        )

        assert passes is True
        assert reason is None
        assert result_dict["safe"] is True
        assert result_dict["provider"] == "inhouse"
        assert result_dict["checked_at"] == checked_at.isoformat()
        assert result_dict["block_reasons"] == []
        assert result_dict["flags"] == {
            "has_mint_authority": True,
            "has_freeze_authority": False,
            "is_token_2022": False,
            "has_transfer_hook": False,
            "no_observed_sells": False,
            "sell_count_30m": 3,
            "mint_info_unavailable": False,
        }
        checker.check_token_safety.assert_awaited_once_with(
            token_mint="token_1",
            pool_address="pool_1",
        )
        metrics.increment_sniffer_checks.assert_awaited_once()
        metrics.increment_sniffer_errors.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_check_token_security_safe_result_metric_failure_still_returns_safe_result(
        self, mock_app_config: AppConfig
    ) -> None:
        """A sniffer-check metric outage must not fail-close a safe result."""
        mock_app_config.SECURITY_CHECK_ENABLED = True

        checked_at = datetime(2025, 1, 1, tzinfo=timezone.utc)
        result = TokenSafetyResult(
            safe=True,
            checked_at=checked_at,
            block_reasons=[],
            flags=TokenSafetyFlags(
                has_mint_authority=True,
                has_freeze_authority=False,
                is_token_2022=False,
                has_transfer_hook=False,
                no_observed_sells=False,
                sell_count_30m=3,
            ),
        )

        checker = create_autospec(TokenSafetyChecker, instance=True, spec_set=True)
        checker.check_token_safety = AsyncMock(return_value=result)
        metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
        metrics.increment_sniffer_checks = AsyncMock(
            side_effect=RuntimeError("metric down")
        )
        metrics.increment_sniffer_errors = AsyncMock(return_value=None)

        screener = TradeScreener(
            config=mock_app_config, checker=checker, metrics=metrics
        )

        passes, reason, result_dict = await screener.check_token_security(
            token_address="token_1",
            pool_address="pool_safe_metric",
        )

        assert passes is True
        assert reason is None
        assert result_dict["safe"] is True
        assert result_dict["provider"] == "inhouse"
        assert result_dict["checked_at"] == checked_at.isoformat()
        metrics.increment_sniffer_checks.assert_awaited_once()
        metrics.increment_sniffer_errors.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_check_token_security_unsafe_result_returns_first_reason_and_logs_warning(
        self, mock_app_config: AppConfig, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Returns the first block reason and emits a warning when token is unsafe."""
        mock_app_config.SECURITY_CHECK_ENABLED = True

        checked_at = datetime(2025, 1, 1, tzinfo=timezone.utc)
        result = TokenSafetyResult(
            safe=False,
            checked_at=checked_at,
            block_reasons=["freeze_authority_present", "empirical_honeypot_no_sells"],
            flags=TokenSafetyFlags(
                has_mint_authority=False,
                has_freeze_authority=True,
                is_token_2022=True,
                has_transfer_hook=False,
                no_observed_sells=True,
                sell_count_30m=0,
            ),
        )

        checker = create_autospec(TokenSafetyChecker, instance=True, spec_set=True)
        checker.check_token_safety = AsyncMock(return_value=result)
        metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
        metrics.increment_sniffer_checks = AsyncMock(return_value=None)
        metrics.increment_sniffer_errors = AsyncMock(return_value=None)

        screener = TradeScreener(
            config=mock_app_config, checker=checker, metrics=metrics
        )

        caplog.set_level(logging.WARNING, logger="TradeScreener")
        passes, reason, result_dict = await screener.check_token_security(
            token_address="token_1",
            pool_address="pool_unsafe",
        )

        assert passes is False
        assert reason == "freeze_authority_present"
        assert result_dict["safe"] is False
        assert result_dict["block_reasons"] == [
            "freeze_authority_present",
            "empirical_honeypot_no_sells",
        ]
        assert "Security blocked pool_unsafe: freeze_authority_present" in caplog.text
        assert "freeze=True" in caplog.text
        assert "hook=False" in caplog.text
        assert "honeypot=True" in caplog.text
        metrics.increment_sniffer_checks.assert_awaited_once()
        metrics.increment_sniffer_errors.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_check_token_security_unsafe_result_logger_failure_still_blocks(
        self, mock_app_config: AppConfig
    ) -> None:
        """Logger failures must not override the unsafe-token block decision."""
        mock_app_config.SECURITY_CHECK_ENABLED = True

        checked_at = datetime(2025, 1, 1, tzinfo=timezone.utc)
        result = TokenSafetyResult(
            safe=False,
            checked_at=checked_at,
            block_reasons=["freeze_authority_present"],
            flags=TokenSafetyFlags(
                has_mint_authority=False,
                has_freeze_authority=True,
                is_token_2022=False,
                has_transfer_hook=False,
                no_observed_sells=False,
                sell_count_30m=0,
            ),
        )

        checker = create_autospec(TokenSafetyChecker, instance=True, spec_set=True)
        checker.check_token_safety = AsyncMock(return_value=result)
        metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
        metrics.increment_sniffer_checks = AsyncMock(return_value=None)
        metrics.increment_sniffer_errors = AsyncMock(return_value=None)

        screener = TradeScreener(
            config=mock_app_config, checker=checker, metrics=metrics
        )
        logger = MagicMock()
        logger.warning.side_effect = RuntimeError("logger broken")
        screener.logger = logger

        passes, reason, result_dict = await screener.check_token_security(
            token_address="token_1",
            pool_address="pool_unsafe",
        )

        assert passes is False
        assert reason == "freeze_authority_present"
        assert result_dict["safe"] is False
        metrics.increment_sniffer_checks.assert_awaited_once()
        metrics.increment_sniffer_errors.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_check_token_security_unsafe_result_without_reasons_uses_fallback_reason(
        self, mock_app_config: AppConfig
    ) -> None:
        """Uses fallback reason when blocked but `block_reasons` is empty."""
        mock_app_config.SECURITY_CHECK_ENABLED = True

        result = TokenSafetyResult(
            safe=False,
            checked_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
            block_reasons=[],
            flags=TokenSafetyFlags(),
        )

        checker = create_autospec(TokenSafetyChecker, instance=True, spec_set=True)
        checker.check_token_safety = AsyncMock(return_value=result)
        metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
        metrics.increment_sniffer_checks = AsyncMock(return_value=None)
        metrics.increment_sniffer_errors = AsyncMock(return_value=None)

        screener = TradeScreener(
            config=mock_app_config, checker=checker, metrics=metrics
        )

        passes, reason, _result_dict = await screener.check_token_security(
            token_address="token_1",
            pool_address="pool_unsafe",
        )

        assert passes is False
        assert reason == "security_blocked"
        metrics.increment_sniffer_checks.assert_awaited_once()
        metrics.increment_sniffer_errors.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_check_token_security_checker_exception_fails_closed_and_increments_errors(
        self, mock_app_config: AppConfig
    ) -> None:
        """Fails closed (blocks trade) and increments sniffer errors when checker raises."""
        mock_app_config.SECURITY_CHECK_ENABLED = True

        checker = create_autospec(TokenSafetyChecker, instance=True, spec_set=True)
        checker.check_token_safety = AsyncMock(side_effect=RuntimeError("rpc down"))
        metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
        metrics.increment_sniffer_checks = AsyncMock(return_value=None)
        metrics.increment_sniffer_errors = AsyncMock(return_value=None)

        screener = TradeScreener(
            config=mock_app_config, checker=checker, metrics=metrics
        )

        passes, reason, result_dict = await screener.check_token_security(
            token_address="token_1",
            pool_address="pool_err",
        )

        assert passes is False
        assert reason == "security_check_error"
        assert result_dict["status"] == "error"
        assert result_dict["message"] == "rpc down"
        metrics.increment_sniffer_checks.assert_not_awaited()
        metrics.increment_sniffer_errors.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_check_token_security_checker_exception_metric_failure_still_fails_closed(
        self, mock_app_config: AppConfig
    ) -> None:
        """Sniffer error metrics must not override fail-closed checker errors."""
        mock_app_config.SECURITY_CHECK_ENABLED = True

        checker = create_autospec(TokenSafetyChecker, instance=True, spec_set=True)
        checker.check_token_safety = AsyncMock(side_effect=RuntimeError("rpc down"))
        metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
        metrics.increment_sniffer_checks = AsyncMock(return_value=None)
        metrics.increment_sniffer_errors = AsyncMock(
            side_effect=RuntimeError("metric down")
        )

        screener = TradeScreener(
            config=mock_app_config, checker=checker, metrics=metrics
        )

        passes, reason, result_dict = await screener.check_token_security(
            token_address="token_1",
            pool_address="pool_err",
        )

        assert passes is False
        assert reason == "security_check_error"
        assert result_dict["status"] == "error"
        assert result_dict["message"] == "rpc down"
        metrics.increment_sniffer_checks.assert_not_awaited()
        metrics.increment_sniffer_errors.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_check_token_security_checker_exception_logger_failures_still_fail_closed(
        self, mock_app_config: AppConfig
    ) -> None:
        """Logger failures must not override the fail-closed checker error path."""
        mock_app_config.SECURITY_CHECK_ENABLED = True

        checker = create_autospec(TokenSafetyChecker, instance=True, spec_set=True)
        checker.check_token_safety = AsyncMock(side_effect=RuntimeError("rpc down"))
        metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
        metrics.increment_sniffer_checks = AsyncMock(return_value=None)
        metrics.increment_sniffer_errors = AsyncMock(
            side_effect=RuntimeError("metric down")
        )

        screener = TradeScreener(
            config=mock_app_config, checker=checker, metrics=metrics
        )
        logger = MagicMock()
        logger.error.side_effect = RuntimeError("logger error broken")
        logger.warning.side_effect = RuntimeError("logger warning broken")
        screener.logger = logger

        passes, reason, result_dict = await screener.check_token_security(
            token_address="token_1",
            pool_address="pool_err",
        )

        assert passes is False
        assert reason == "security_check_error"
        assert result_dict["status"] == "error"
        assert result_dict["message"] == "rpc down"
        metrics.increment_sniffer_checks.assert_not_awaited()
        metrics.increment_sniffer_errors.assert_awaited_once()
