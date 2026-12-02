"""
Integration test: in-house security screening fails closed on checker errors.

This exercises the real TradingWorker/EntryProcessor/TradeScreener wiring while
mocking DB and the underlying TokenSafetyChecker implementation.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest

from helios.database.trading import TradingDataAccess
from helios.trading.engine import DecisionAndRiskEngine
from helios.trading.logger import ExecutedTradesLogger
from helios.trading.metrics import TradingMetricsManager
from helios.trading.registry import OpenPositionRegistry
from helios.trading.worker import TradingWorker

pytestmark = pytest.mark.integration


class _Cfg:
    TRADING_ENABLED = True
    SECURITY_CHECK_ENABLED = True
    ENABLE_SOL_INPUT = False
    SOLANA_RPC_ENDPOINTS: list[str] = []

    MIN_RESERVE_CAPITAL_USD = Decimal("0")
    MIN_TRADE_SIZE_USD = Decimal("10")
    MAX_TRADE_SIZE_USD = Decimal("100")
    FIXED_TRADE_SIZE_USD = Decimal("0")
    RISK_PCT = Decimal("0.10")

    MIN_LIQ_USD = Decimal("1000")
    ENTRY_ELIGIBILITY_MIN_LIQUIDITY_USD = Decimal("5000")
    SKIP_LIQUIDITY_FRESHNESS_CHECK = False


@pytest.mark.asyncio
async def test_security_checker_exception_blocks_trade_and_reconciles_as_blocked(
    mock_db_core: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If TokenSafetyChecker raises, the trade is blocked (fail-safe) and claim is cleared."""

    class _ExplodingChecker:
        async def check_token_safety(self, *, token_mint: str, pool_address: str):
            raise RuntimeError("rpc error")

    def _return_exploding_checker(
        _self: Any, _cfg: Any, _db: Any, _executor: Any
    ) -> Any:
        return _ExplodingChecker()

    monkeypatch.setattr(
        TradingWorker, "_initialize_security_checker", _return_exploding_checker
    )

    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_and_lock_unprocessed_predictions = AsyncMock(
        return_value=[
            {
                "pool_address": "pool_sec_err",
                "main_token_address": "token_xyz",
                "ts_utc": datetime.now(timezone.utc),
                "buy_prediction_set": [1],
                "buy_probability": 0.9,
                "entry_liquidity_usd": Decimal("5000"),
                "quote_mint": "USDC",
            }
        ]
    )
    trading_dao.get_pool_liquidity_age_seconds = AsyncMock(return_value=None)
    trading_dao.mark_predictions_skipped = AsyncMock(return_value=None)
    trading_dao.get_recent_positions_for_pool = AsyncMock(return_value=[])
    trading_dao.get_latest_liquidity_with_timestamp = AsyncMock(
        return_value={
            "liquidity_usd": Decimal("5000"),
            "timestamp": datetime.now(timezone.utc),
        }
    )
    trading_dao.update_security_result = AsyncMock(return_value=None)
    trading_dao.mark_prediction_blocked = AsyncMock(return_value=None)
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)
    trading_dao.clear_claims_and_mark_processed = AsyncMock(return_value=None)

    bankroll = MagicMock()
    bankroll.get_available_capital = AsyncMock(return_value=Decimal("1000"))
    bankroll.reserve_capital_atomic = AsyncMock()

    executor = MagicMock()
    executor.buy = AsyncMock()

    registry = create_autospec(OpenPositionRegistry, instance=True, spec_set=True)
    trade_logger = create_autospec(ExecutedTradesLogger, instance=True, spec_set=True)

    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
    metrics.increment_sniffer_checks = AsyncMock(return_value=None)
    metrics.increment_sniffer_errors = AsyncMock(return_value=None)
    metrics.increment_sniffer_blocked = AsyncMock(return_value=None)
    metrics.increment_executor_errors = AsyncMock(return_value=None)
    metrics.increment_critical_errors = AsyncMock(return_value=None)

    engine = DecisionAndRiskEngine(trading_dao, bankroll, _Cfg())

    worker = TradingWorker(
        _Cfg(),
        mock_db_core,
        engine,
        executor,
        registry,
        bankroll,
        trade_logger,
        price_oracle=None,
        metrics=metrics,
    )
    worker.db = trading_dao
    worker.processor.db = trading_dao
    worker.reconciliation_handler.db = trading_dao

    processed = await worker._process_batch()
    assert processed == 1

    executor.buy.assert_not_awaited()
    bankroll.reserve_capital_atomic.assert_not_awaited()

    metrics.increment_sniffer_errors.assert_awaited()
    metrics.increment_sniffer_blocked.assert_awaited()
    trading_dao.update_security_result.assert_awaited_once()
    trading_dao.mark_prediction_blocked.assert_awaited_once()
    trading_dao.clear_claims_and_mark_failed.assert_awaited_once()

    security_kwargs = trading_dao.update_security_result.await_args.kwargs
    assert security_kwargs["pool_address"] == "pool_sec_err"
    assert security_kwargs["security_check_status"] == "blocked"
    assert security_kwargs["security_check_result"]["status"] == "error"
    assert security_kwargs["security_check_result"]["message"] == "rpc error"

    blocked_args = trading_dao.mark_prediction_blocked.await_args.args
    assert blocked_args[1] == "pool_sec_err"
    assert blocked_args[2] == "security_check_error"


@pytest.mark.asyncio
async def test_security_checker_exception_metric_failure_still_blocks_trade(
    mock_db_core: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sniffer metric outage must not override fail-closed security blocking."""

    class _ExplodingChecker:
        async def check_token_safety(self, *, token_mint: str, pool_address: str):
            raise RuntimeError("rpc error")

    def _return_exploding_checker(
        _self: Any, _cfg: Any, _db: Any, _executor: Any
    ) -> Any:
        return _ExplodingChecker()

    monkeypatch.setattr(
        TradingWorker, "_initialize_security_checker", _return_exploding_checker
    )

    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_and_lock_unprocessed_predictions = AsyncMock(
        return_value=[
            {
                "pool_address": "pool_sec_err_metric",
                "main_token_address": "token_xyz",
                "ts_utc": datetime.now(timezone.utc),
                "buy_prediction_set": [1],
                "buy_probability": 0.9,
                "entry_liquidity_usd": Decimal("5000"),
                "quote_mint": "USDC",
            }
        ]
    )
    trading_dao.get_pool_liquidity_age_seconds = AsyncMock(return_value=None)
    trading_dao.mark_predictions_skipped = AsyncMock(return_value=None)
    trading_dao.get_recent_positions_for_pool = AsyncMock(return_value=[])
    trading_dao.get_latest_liquidity_with_timestamp = AsyncMock(
        return_value={
            "liquidity_usd": Decimal("5000"),
            "timestamp": datetime.now(timezone.utc),
        }
    )
    trading_dao.update_security_result = AsyncMock(return_value=None)
    trading_dao.mark_prediction_blocked = AsyncMock(return_value=None)
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)
    trading_dao.clear_claims_and_mark_processed = AsyncMock(return_value=None)

    bankroll = MagicMock()
    bankroll.get_available_capital = AsyncMock(return_value=Decimal("1000"))
    bankroll.reserve_capital_atomic = AsyncMock()

    executor = MagicMock()
    executor.buy = AsyncMock()

    registry = create_autospec(OpenPositionRegistry, instance=True, spec_set=True)
    trade_logger = create_autospec(ExecutedTradesLogger, instance=True, spec_set=True)

    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
    metrics.increment_sniffer_checks = AsyncMock(return_value=None)
    metrics.increment_sniffer_errors = AsyncMock(
        side_effect=RuntimeError("metric down")
    )
    metrics.increment_sniffer_blocked = AsyncMock(return_value=None)
    metrics.increment_executor_errors = AsyncMock(return_value=None)
    metrics.increment_critical_errors = AsyncMock(return_value=None)

    engine = DecisionAndRiskEngine(trading_dao, bankroll, _Cfg())

    worker = TradingWorker(
        _Cfg(),
        mock_db_core,
        engine,
        executor,
        registry,
        bankroll,
        trade_logger,
        price_oracle=None,
        metrics=metrics,
    )
    worker.db = trading_dao
    worker.processor.db = trading_dao
    worker.reconciliation_handler.db = trading_dao

    processed = await worker._process_batch()
    assert processed == 1

    executor.buy.assert_not_awaited()
    bankroll.reserve_capital_atomic.assert_not_awaited()
    metrics.increment_sniffer_errors.assert_awaited_once()
    metrics.increment_sniffer_blocked.assert_awaited_once()
    metrics.increment_critical_errors.assert_not_awaited()
    trading_dao.update_security_result.assert_awaited_once()
    trading_dao.mark_prediction_blocked.assert_awaited_once()
    trading_dao.clear_claims_and_mark_failed.assert_awaited_once()


@pytest.mark.asyncio
async def test_security_safe_metric_failure_still_reconciles_without_block(
    mock_db_core: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sniffer-check metric outage must not turn a safe result into a block."""

    class _SafeChecker:
        async def check_token_safety(self, *, token_mint: str, pool_address: str):
            return type(
                "_SafetyResult",
                (),
                {
                    "safe": True,
                    "checked_at": datetime.now(timezone.utc),
                    "block_reasons": [],
                    "flags": type(
                        "_Flags",
                        (),
                        {
                            "has_mint_authority": False,
                            "has_freeze_authority": False,
                            "is_token_2022": False,
                            "has_transfer_hook": False,
                            "no_observed_sells": False,
                            "sell_count_30m": 2,
                            "mint_info_unavailable": False,
                        },
                    )(),
                },
            )()

    def _return_safe_checker(_self: Any, _cfg: Any, _db: Any, _executor: Any) -> Any:
        return _SafeChecker()

    monkeypatch.setattr(
        TradingWorker, "_initialize_security_checker", _return_safe_checker
    )
    monkeypatch.setattr(_Cfg, "TRADING_DRY_RUN", True, raising=False)

    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_and_lock_unprocessed_predictions = AsyncMock(
        return_value=[
            {
                "pool_address": "pool_sec_safe_metric",
                "main_token_address": "token_xyz",
                "ts_utc": datetime.now(timezone.utc),
                "buy_prediction_set": [1],
                "buy_probability": 0.9,
                "entry_liquidity_usd": Decimal("5000"),
                "quote_mint": "USDC",
            }
        ]
    )
    trading_dao.get_pool_liquidity_age_seconds = AsyncMock(return_value=None)
    trading_dao.mark_predictions_skipped = AsyncMock(return_value=None)
    trading_dao.get_recent_positions_for_pool = AsyncMock(return_value=[])
    trading_dao.get_latest_liquidity_with_timestamp = AsyncMock(
        return_value={
            "liquidity_usd": Decimal("5000"),
            "timestamp": datetime.now(timezone.utc),
        }
    )
    trading_dao.update_security_result = AsyncMock(return_value=None)
    trading_dao.mark_prediction_blocked = AsyncMock(return_value=None)
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)
    trading_dao.clear_claims_and_mark_processed = AsyncMock(return_value=None)

    bankroll = MagicMock()
    bankroll.get_available_capital = AsyncMock(return_value=Decimal("1000"))
    bankroll.reserve_capital_atomic = AsyncMock()

    executor = MagicMock()
    executor.buy = AsyncMock()

    registry = create_autospec(OpenPositionRegistry, instance=True, spec_set=True)
    trade_logger = create_autospec(ExecutedTradesLogger, instance=True, spec_set=True)

    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
    metrics.increment_sniffer_checks = AsyncMock(
        side_effect=RuntimeError("metric down")
    )
    metrics.increment_sniffer_errors = AsyncMock(return_value=None)
    metrics.increment_sniffer_blocked = AsyncMock(return_value=None)
    metrics.increment_executor_errors = AsyncMock(return_value=None)
    metrics.increment_critical_errors = AsyncMock(return_value=None)

    engine = DecisionAndRiskEngine(trading_dao, bankroll, _Cfg())

    worker = TradingWorker(
        _Cfg(),
        mock_db_core,
        engine,
        executor,
        registry,
        bankroll,
        trade_logger,
        price_oracle=None,
        metrics=metrics,
    )
    worker.db = trading_dao
    worker.processor.db = trading_dao
    worker.reconciliation_handler.db = trading_dao

    processed = await worker._process_batch()
    assert processed == 1

    executor.buy.assert_not_awaited()
    bankroll.reserve_capital_atomic.assert_not_awaited()
    metrics.increment_sniffer_checks.assert_awaited_once()
    metrics.increment_sniffer_errors.assert_not_awaited()
    metrics.increment_sniffer_blocked.assert_not_awaited()
    metrics.increment_critical_errors.assert_not_awaited()
    trading_dao.update_security_result.assert_awaited_once()
    trading_dao.mark_prediction_blocked.assert_not_awaited()
    trading_dao.clear_claims_and_mark_failed.assert_awaited_once()

    security_kwargs = trading_dao.update_security_result.await_args.kwargs
    assert security_kwargs["pool_address"] == "pool_sec_safe_metric"
    assert security_kwargs["security_check_status"] == "completed"
    assert security_kwargs["security_check_result"]["safe"] is True


@pytest.mark.asyncio
async def test_security_block_metric_failure_still_reconciles_as_blocked(
    mock_db_core: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sniffer-blocked metric outage must not override blocked reconciliation."""

    class _BlockingChecker:
        async def check_token_safety(self, *, token_mint: str, pool_address: str):
            return type(
                "_SafetyResult",
                (),
                {
                    "safe": False,
                    "checked_at": datetime.now(timezone.utc),
                    "block_reasons": ["freeze_authority"],
                    "flags": type(
                        "_Flags",
                        (),
                        {
                            "has_mint_authority": False,
                            "has_freeze_authority": True,
                            "is_token_2022": False,
                            "has_transfer_hook": False,
                            "no_observed_sells": False,
                            "sell_count_30m": 1,
                            "mint_info_unavailable": False,
                        },
                    )(),
                },
            )()

    def _return_blocking_checker(
        _self: Any, _cfg: Any, _db: Any, _executor: Any
    ) -> Any:
        return _BlockingChecker()

    monkeypatch.setattr(
        TradingWorker, "_initialize_security_checker", _return_blocking_checker
    )

    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_and_lock_unprocessed_predictions = AsyncMock(
        return_value=[
            {
                "pool_address": "pool_sec_block_metric",
                "main_token_address": "token_xyz",
                "ts_utc": datetime.now(timezone.utc),
                "buy_prediction_set": [1],
                "buy_probability": 0.9,
                "entry_liquidity_usd": Decimal("5000"),
                "quote_mint": "USDC",
            }
        ]
    )
    trading_dao.get_pool_liquidity_age_seconds = AsyncMock(return_value=None)
    trading_dao.mark_predictions_skipped = AsyncMock(return_value=None)
    trading_dao.get_recent_positions_for_pool = AsyncMock(return_value=[])
    trading_dao.get_latest_liquidity_with_timestamp = AsyncMock(
        return_value={
            "liquidity_usd": Decimal("5000"),
            "timestamp": datetime.now(timezone.utc),
        }
    )
    trading_dao.update_security_result = AsyncMock(return_value=None)
    trading_dao.mark_prediction_blocked = AsyncMock(return_value=None)
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)
    trading_dao.clear_claims_and_mark_processed = AsyncMock(return_value=None)

    bankroll = MagicMock()
    bankroll.get_available_capital = AsyncMock(return_value=Decimal("1000"))
    bankroll.reserve_capital_atomic = AsyncMock()

    executor = MagicMock()
    executor.buy = AsyncMock()

    registry = create_autospec(OpenPositionRegistry, instance=True, spec_set=True)
    trade_logger = create_autospec(ExecutedTradesLogger, instance=True, spec_set=True)

    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
    metrics.increment_sniffer_checks = AsyncMock(return_value=None)
    metrics.increment_sniffer_errors = AsyncMock(return_value=None)
    metrics.increment_sniffer_blocked = AsyncMock(
        side_effect=RuntimeError("metric down")
    )
    metrics.increment_executor_errors = AsyncMock(return_value=None)
    metrics.increment_critical_errors = AsyncMock(return_value=None)

    engine = DecisionAndRiskEngine(trading_dao, bankroll, _Cfg())

    worker = TradingWorker(
        _Cfg(),
        mock_db_core,
        engine,
        executor,
        registry,
        bankroll,
        trade_logger,
        price_oracle=None,
        metrics=metrics,
    )
    worker.db = trading_dao
    worker.processor.db = trading_dao
    worker.reconciliation_handler.db = trading_dao

    processed = await worker._process_batch()
    assert processed == 1

    executor.buy.assert_not_awaited()
    bankroll.reserve_capital_atomic.assert_not_awaited()
    metrics.increment_sniffer_blocked.assert_awaited_once()
    metrics.increment_critical_errors.assert_not_awaited()
    trading_dao.update_security_result.assert_awaited_once()
    trading_dao.mark_prediction_blocked.assert_awaited_once()
    trading_dao.clear_claims_and_mark_failed.assert_awaited_once()
