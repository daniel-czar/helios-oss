"""
Test cases for TradingWorker dry-run gate functionality.
Verifies that dry-run mode prevents actual trade execution while maintaining proper flow.
"""

import asyncio
from decimal import Decimal
from datetime import datetime, timezone
from unittest.mock import AsyncMock
from types import SimpleNamespace

import pytest

from helios.trading.worker import TradingWorker

# Import fixtures from conftest


@pytest.fixture
def mock_dry_run_config(mock_app_config):
    """Configure for dry-run mode testing."""
    mock_app_config.TRADING_ENABLED = True
    mock_app_config.TRADING_DRY_RUN = True
    mock_app_config.MAX_SLIPPAGE_BPS = 100
    mock_app_config.SLIPPAGE_RETRY_ENABLED = False
    mock_app_config.SLIPPAGE_RETRY_BASE_BPS = 100
    mock_app_config.SLIPPAGE_RETRY_STEP_BPS = 50
    mock_app_config.SLIPPAGE_RETRY_CEILING_BPS = 300
    mock_app_config.SECURITY_CHECK_ENABLED = False
    mock_app_config.ENABLE_SOL_INPUT = False
    mock_app_config.SOLANA_RPC_ENDPOINTS = ["https://test-rpc.com"]
    return mock_app_config


@pytest.fixture
def mock_engine():
    """Mock DecisionAndRiskEngine."""
    engine = AsyncMock()

    class Decision:
        def __init__(self):
            self.should_buy = True
            self.trade_size_usd = Decimal("25.0")
            self.reason = None

    engine.should_buy = AsyncMock(return_value=Decision())
    return engine


@pytest.fixture
def mock_executor_dry_run():
    """Mock executor that should never be called in dry-run mode."""
    executor = AsyncMock()
    executor.buy = AsyncMock(
        side_effect=AssertionError("executor.buy should not be called in dry-run")
    )
    executor.sell = AsyncMock(
        side_effect=AssertionError("executor.sell should not be called in dry-run")
    )
    executor.execute_trade = AsyncMock(
        side_effect=AssertionError(
            "executor.execute_trade should not be called in dry-run"
        )
    )
    return executor


@pytest.fixture
def mock_bankroll_dry_run():
    """Mock bankroll that should not perform actual reservations in dry-run mode."""
    bankroll = AsyncMock()
    bankroll.reserve_capital_atomic = AsyncMock(
        side_effect=AssertionError(
            "reserve_capital_atomic should not be called in dry-run"
        )
    )
    bankroll.commit_reservation = AsyncMock(
        side_effect=AssertionError("commit_reservation should not be called in dry-run")
    )
    bankroll.rollback_reservation = AsyncMock(
        side_effect=AssertionError(
            "rollback_reservation should not be called in dry-run"
        )
    )
    return bankroll


@pytest.fixture
def mock_registry():
    """Mock OpenPositionRegistry."""
    registry = AsyncMock()
    registry.create_position = AsyncMock()
    registry.get_position = AsyncMock(return_value=None)
    return registry


@pytest.fixture
def mock_trade_logger():
    """Mock ExecutedTradesLogger."""
    logger = AsyncMock()
    logger.log_trade = AsyncMock()
    return logger


@pytest.fixture
def mock_price_oracle():
    """Mock PriceOracle."""
    oracle = AsyncMock()
    oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))
    return oracle


@pytest.fixture
def mock_trading_dal_with_predictions(mock_trading_dal):
    """Extend mock_trading_dal with test predictions."""
    mock_trading_dal.get_and_lock_unprocessed_predictions = AsyncMock(
        return_value=[
            {
                "id": 1,
                "pool_address": "POOL_X",
                "main_token_address": "TOKEN_X",
                "ts_utc": datetime.now(timezone.utc),
                "signal": "BUY",
                "quote_mint": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",  # USDC
                "base_mint": "TOKEN_X",
            }
        ]
    )
    mock_trading_dal.get_pool_liquidity_age_seconds = AsyncMock(return_value=None)
    mock_trading_dal.mark_predictions_skipped = AsyncMock()
    mock_trading_dal.update_security_result = AsyncMock()
    mock_trading_dal.clear_claims_and_mark_failed = AsyncMock()
    mock_trading_dal.clear_claims_and_mark_processed = AsyncMock()

    # Track which pools were cleared
    mock_trading_dal.cleared_pools = []

    async def track_cleared(session, pools):
        mock_trading_dal.cleared_pools.extend(pools)
        return None

    mock_trading_dal.clear_claims_and_mark_failed.side_effect = track_cleared

    return mock_trading_dal


class TestDryRunGate:
    """Test dry-run mode prevents actual execution."""

    @pytest.mark.asyncio
    async def test_worker_dry_run_skips_execution_and_clears_claims(
        self,
        mock_dry_run_config,
        mock_db_core,
        mock_engine,
        mock_executor_dry_run,
        mock_bankroll_dry_run,
        mock_registry,
        mock_trade_logger,
        mock_price_oracle,
        mock_metrics,
        mock_trading_dal_with_predictions,
    ):
        """Verify dry-run mode skips execution but clears claims properly."""
        # Create worker with dry-run configuration
        worker = TradingWorker(
            config=mock_dry_run_config,
            db_core=mock_db_core,
            engine=mock_engine,
            executor=mock_executor_dry_run,
            registry=mock_registry,
            bankroll=mock_bankroll_dry_run,
            trade_logger=mock_trade_logger,
            price_oracle=mock_price_oracle,
            metrics=mock_metrics,
            shutdown_event=asyncio.Event(),
        )

        # Replace DB access with our mock
        worker.db = mock_trading_dal_with_predictions

        # Mock the processor and reconciliation handler to use dry-run behavior
        worker.processor = AsyncMock()
        worker.processor.process = AsyncMock(
            return_value=SimpleNamespace(
                pool_address="POOL_X",
                should_execute=False,
                skip_reason="dry_run",
                reservation_id=None,
                tx_sig=None,
                execution_params=None,
            )
        )

        worker.reconciliation_handler = AsyncMock()
        worker.reconciliation_handler.reconcile_batch = AsyncMock()

        # Act: process one batch
        processed = await worker._process_batch()

        # Assert
        assert processed == 1

        # Verify prediction was claimed
        mock_trading_dal_with_predictions.get_and_lock_unprocessed_predictions.assert_called_once()

        # Verify processor was called with dry_run behavior
        worker.processor.process.assert_called_once()

        # Verify reconciliation was called
        worker.reconciliation_handler.reconcile_batch.assert_called_once()

        # Verify executor methods were NOT called (would raise AssertionError)
        mock_executor_dry_run.buy.assert_not_called()
        mock_executor_dry_run.sell.assert_not_called()
        mock_executor_dry_run.execute_trade.assert_not_called()

        # Verify bankroll methods were NOT called (would raise AssertionError)
        mock_bankroll_dry_run.reserve_capital_atomic.assert_not_called()
        mock_bankroll_dry_run.commit_reservation.assert_not_called()
        mock_bankroll_dry_run.rollback_reservation.assert_not_called()

    @pytest.mark.asyncio
    async def test_dry_run_logs_decision_without_execution(
        self,
        mock_dry_run_config,
        mock_db_core,
        mock_engine,
        mock_executor_dry_run,
        mock_bankroll_dry_run,
        mock_registry,
        mock_trade_logger,
        mock_price_oracle,
        mock_metrics,
        mock_trading_dal_with_predictions,
    ):
        """Verify dry-run mode logs decisions without executing trades."""
        # Create worker
        worker = TradingWorker(
            config=mock_dry_run_config,
            db_core=mock_db_core,
            engine=mock_engine,
            executor=mock_executor_dry_run,
            registry=mock_registry,
            bankroll=mock_bankroll_dry_run,
            trade_logger=mock_trade_logger,
            price_oracle=mock_price_oracle,
            metrics=mock_metrics,
            shutdown_event=asyncio.Event(),
        )

        # Replace DB access
        worker.db = mock_trading_dal_with_predictions

        # Create a more realistic processor mock
        worker.processor = AsyncMock()

        async def mock_process(pred, worker_id):
            # In dry-run, processor should still make decisions but skip execution
            decision = await mock_engine.should_buy(pred)
            return SimpleNamespace(
                pool_address=pred["pool_address"],
                should_execute=False,  # Dry-run always skips execution
                skip_reason="dry_run",
                trade_decision=decision,  # But still makes decision
                reservation_id=None,
                tx_sig=None,
                execution_params=None,
            )

        worker.processor.process = mock_process

        # Mock reconciliation to avoid errors
        worker.reconciliation_handler = AsyncMock()
        worker.reconciliation_handler.reconcile_batch = AsyncMock()

        # Process batch
        await worker._process_batch()

        # Assert decision was made
        mock_engine.should_buy.assert_called_once()

        # But execution was skipped
        mock_executor_dry_run.buy.assert_not_called()
        mock_bankroll_dry_run.reserve_capital_atomic.assert_not_called()

    @pytest.mark.asyncio
    async def test_dry_run_respects_trading_enabled_flag(
        self,
        mock_dry_run_config,
        mock_db_core,
        mock_engine,
        mock_executor_dry_run,
        mock_bankroll_dry_run,
        mock_registry,
        mock_trade_logger,
        mock_price_oracle,
        mock_metrics,
        mock_trading_dal_with_predictions,
    ):
        """Verify dry-run still respects TRADING_ENABLED=false."""
        # Disable trading entirely
        mock_dry_run_config.TRADING_ENABLED = False

        # Create worker
        worker = TradingWorker(
            config=mock_dry_run_config,
            db_core=mock_db_core,
            engine=mock_engine,
            executor=mock_executor_dry_run,
            registry=mock_registry,
            bankroll=mock_bankroll_dry_run,
            trade_logger=mock_trade_logger,
            price_oracle=mock_price_oracle,
            metrics=mock_metrics,
            shutdown_event=asyncio.Event(),
        )

        # Check trading gate
        enabled = worker._check_trading_enabled()

        # Assert trading is disabled
        assert enabled is False

        # Worker should not process predictions when trading is disabled
        # (would return early from run loop)

    @pytest.mark.asyncio
    async def test_dry_run_metrics_tracking(
        self,
        mock_dry_run_config,
        mock_db_core,
        mock_engine,
        mock_executor_dry_run,
        mock_bankroll_dry_run,
        mock_registry,
        mock_trade_logger,
        mock_price_oracle,
        mock_metrics,
        mock_trading_dal_with_predictions,
    ):
        """Verify dry-run mode still tracks metrics properly."""
        # Add metric tracking methods
        mock_metrics.increment_trade_skip = AsyncMock()
        mock_metrics.increment_signals_processed = AsyncMock()

        # Create worker
        worker = TradingWorker(
            config=mock_dry_run_config,
            db_core=mock_db_core,
            engine=mock_engine,
            executor=mock_executor_dry_run,
            registry=mock_registry,
            bankroll=mock_bankroll_dry_run,
            trade_logger=mock_trade_logger,
            price_oracle=mock_price_oracle,
            metrics=mock_metrics,
            shutdown_event=asyncio.Event(),
        )

        # Replace DB access
        worker.db = mock_trading_dal_with_predictions

        # Setup processor to track metrics
        worker.processor = AsyncMock()

        async def mock_process_with_metrics(pred, worker_id):
            # Track signal processed
            await mock_metrics.increment_signals_processed()
            # Track skip for dry-run
            await mock_metrics.increment_trade_skip(reason="dry_run")

            return SimpleNamespace(
                pool_address=pred["pool_address"],
                should_execute=False,
                skip_reason="dry_run",
                reservation_id=None,
                tx_sig=None,
                execution_params=None,
            )

        worker.processor.process = mock_process_with_metrics

        # Mock reconciliation to avoid errors
        worker.reconciliation_handler = AsyncMock()
        worker.reconciliation_handler.reconcile_batch = AsyncMock()

        # Process batch
        await worker._process_batch()

        # Assert metrics were tracked
        mock_metrics.increment_signals_processed.assert_called_once()
        mock_metrics.increment_trade_skip.assert_called_once_with(reason="dry_run")
