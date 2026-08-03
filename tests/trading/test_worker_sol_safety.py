"""
Safety guard tests for TradingWorker SOL fee buffer.

Verifies:
- _check_fee_buffer halts (returns False) when SOL balance is below the
  configured critical buffer and increments the appropriate metric.
- _check_fee_buffer halts on wallet errors and records a system_halt metric.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from helios.trading.wallet import FreshSolBalanceUnavailableError
from helios.trading.worker import TradingWorker

# Import fixtures from conftest


@pytest.fixture
def mock_sol_safety_config(mock_app_config):
    """Configure for SOL safety testing."""
    mock_app_config.ENABLE_SOL_INPUT = True
    mock_app_config.SOL_MIN_FEE_BUFFER_LAMPORTS = 50_000_000  # 0.05 SOL

    # Default settings for worker initialization
    mock_app_config.SECURITY_CHECK_ENABLED = False
    mock_app_config.SOLANA_RPC_ENDPOINTS = ["https://test-rpc.com"]
    mock_app_config.SLIPPAGE_RETRY_ENABLED = False
    mock_app_config.SLIPPAGE_RETRY_MAX_ATTEMPTS = 0
    mock_app_config.SLIPPAGE_RETRY_STEP_BPS = 50
    mock_app_config.SLIPPAGE_RETRY_CEILING_BPS = 300
    mock_app_config.MAX_SLIPPAGE_BPS = 100
    mock_app_config.TRADING_WORKER_BATCH_SIZE = 1
    mock_app_config.TRADING_WORKER_SLEEP_EMPTY_BATCH = 0
    mock_app_config.TRADING_WORKER_SLEEP_AFTER_BATCH = 0
    mock_app_config.TRADING_WORKER_ERROR_SLEEP_SECONDS = 0
    mock_app_config.TRADING_REAPER_RUN_INTERVAL_SECONDS = 300

    return mock_app_config


@pytest.fixture
def mock_engine():
    """Mock DecisionAndRiskEngine."""
    engine = MagicMock()
    engine.should_buy = AsyncMock()
    return engine


@pytest.fixture
def mock_executor():
    """Mock JupiterExecutor."""
    executor = MagicMock()
    executor.buy = AsyncMock()
    executor.execute_trade = AsyncMock()
    return executor


@pytest.fixture
def mock_trade_logger():
    """Mock ExecutedTradesLogger."""
    logger = MagicMock()
    logger.log_trade = AsyncMock()
    return logger


@pytest.fixture
def mock_price_oracle():
    """Mock PriceOracle."""
    oracle = MagicMock()
    oracle.get_best_effort_sol_usd = AsyncMock()
    return oracle


@pytest.fixture
def mock_wallet_cache_below_buffer():
    """Mock wallet cache with SOL balance below critical buffer."""
    wallet = AsyncMock()
    wallet.get_sol_balance = AsyncMock(
        return_value=49_000_000
    )  # 0.049 SOL (below 0.05 threshold)
    wallet.get_fresh_sol_balance = AsyncMock(
        return_value=49_000_000
    )  # 0.049 SOL (below 0.05 threshold)
    wallet.get_balances = AsyncMock(
        return_value=(10_000_000, 49_000_000)
    )  # (USDC, SOL)
    wallet.get_fresh_balances = AsyncMock(
        return_value=(10_000_000, 49_000_000)
    )  # (USDC, SOL)
    return wallet


@pytest.fixture
def mock_wallet_cache_with_error():
    """Mock wallet cache that raises error on balance check."""
    wallet = AsyncMock()
    wallet.get_sol_balance = AsyncMock(side_effect=RuntimeError("wallet error"))
    wallet.get_fresh_sol_balance = AsyncMock(side_effect=RuntimeError("wallet error"))
    wallet.get_balances = AsyncMock(side_effect=RuntimeError("wallet error"))
    wallet.get_fresh_balances = AsyncMock(side_effect=RuntimeError("wallet error"))
    return wallet


@pytest.fixture
def mock_sol_metrics(mock_metrics):
    """Extend mock_metrics with SOL safety specific methods."""
    mock_metrics.increment_system_halt = AsyncMock()
    return mock_metrics


def create_worker_with_mocked_components(
    config,
    db_core,
    engine,
    executor,
    registry,
    bankroll,
    trade_logger,
    price_oracle,
    metrics,
    wallet_cache=None,
):
    """Helper to create TradingWorker with heavy components mocked."""
    # Patch heavy collaborators that are not needed for SOL safety tests
    with (
        patch("helios.trading.worker.SafetyGatekeeper"),
        patch("helios.trading.worker.TradeExecutionHandler"),
        patch("helios.trading.worker.TradeScreener"),
        patch("helios.trading.worker.EntryProcessor"),
        patch("helios.trading.worker.RecoveryManager"),
        patch("helios.trading.worker.ReconciliationHandler"),
    ):

        worker = TradingWorker(
            config=config,
            db_core=db_core,
            engine=engine,
            executor=executor,
            registry=registry,
            bankroll=bankroll,
            trade_logger=trade_logger,
            price_oracle=price_oracle,
            metrics=metrics,
            shutdown_event=asyncio.Event(),
            wallet_cache=wallet_cache,
        )

    return worker


class TestSOLSafetyGuards:
    """Test SOL fee buffer safety mechanisms."""

    @pytest.mark.asyncio
    async def test_check_fee_buffer_halts_on_breach(
        self,
        mock_sol_safety_config,
        mock_db_core,
        mock_engine,
        mock_executor,
        mock_registry,
        mock_bankroll,
        mock_trade_logger,
        mock_price_oracle,
        mock_sol_metrics,
        mock_wallet_cache_below_buffer,
    ):
        """When SOL balance is below buffer, fee buffer check should halt and emit metric."""
        # Create worker with wallet below critical buffer
        worker = create_worker_with_mocked_components(
            config=mock_sol_safety_config,
            db_core=mock_db_core,
            engine=mock_engine,
            executor=mock_executor,
            registry=mock_registry,
            bankroll=mock_bankroll,
            trade_logger=mock_trade_logger,
            price_oracle=mock_price_oracle,
            metrics=mock_sol_metrics,
            wallet_cache=mock_wallet_cache_below_buffer,
        )

        # Check fee buffer
        ok = await worker._check_fee_buffer()

        # Assert
        assert ok is False
        mock_wallet_cache_below_buffer.get_fresh_sol_balance.assert_called_once()
        mock_sol_metrics.increment_system_halt.assert_awaited_with(
            reason="FEE_BUFFER_BREACH"
        )

    @pytest.mark.asyncio
    async def test_check_fee_buffer_halts_on_wallet_error(
        self,
        mock_sol_safety_config,
        mock_db_core,
        mock_engine,
        mock_executor,
        mock_registry,
        mock_bankroll,
        mock_trade_logger,
        mock_price_oracle,
        mock_sol_metrics,
        mock_wallet_cache_with_error,
    ):
        """Wallet errors during fee buffer check should halt trading and emit metric."""
        # Create worker with erroring wallet
        worker = create_worker_with_mocked_components(
            config=mock_sol_safety_config,
            db_core=mock_db_core,
            engine=mock_engine,
            executor=mock_executor,
            registry=mock_registry,
            bankroll=mock_bankroll,
            trade_logger=mock_trade_logger,
            price_oracle=mock_price_oracle,
            metrics=mock_sol_metrics,
            wallet_cache=mock_wallet_cache_with_error,
        )

        # Check fee buffer
        ok = await worker._check_fee_buffer()

        # Assert
        assert ok is False
        mock_wallet_cache_with_error.get_fresh_sol_balance.assert_called_once()
        mock_sol_metrics.increment_system_halt.assert_awaited_with(
            reason="FEE_BUFFER_CHECK_ERROR"
        )

    @pytest.mark.asyncio
    async def test_check_fee_buffer_halts_on_typed_fresh_balance_error(
        self,
        mock_sol_safety_config,
        mock_db_core,
        mock_engine,
        mock_executor,
        mock_registry,
        mock_bankroll,
        mock_trade_logger,
        mock_price_oracle,
        mock_sol_metrics,
    ):
        """Fresh-balance unavailability should fail closed with the same halt metric."""
        mock_wallet = AsyncMock()
        mock_wallet.get_fresh_sol_balance = AsyncMock(
            side_effect=FreshSolBalanceUnavailableError("fresh SOL balance unavailable")
        )

        worker = create_worker_with_mocked_components(
            config=mock_sol_safety_config,
            db_core=mock_db_core,
            engine=mock_engine,
            executor=mock_executor,
            registry=mock_registry,
            bankroll=mock_bankroll,
            trade_logger=mock_trade_logger,
            price_oracle=mock_price_oracle,
            metrics=mock_sol_metrics,
            wallet_cache=mock_wallet,
        )

        ok = await worker._check_fee_buffer()

        assert ok is False
        mock_wallet.get_fresh_sol_balance.assert_called_once()
        mock_sol_metrics.increment_system_halt.assert_awaited_with(
            reason="FEE_BUFFER_CHECK_ERROR"
        )

    @pytest.mark.asyncio
    async def test_check_fee_buffer_passes_with_sufficient_balance(
        self,
        mock_sol_safety_config,
        mock_db_core,
        mock_engine,
        mock_executor,
        mock_registry,
        mock_bankroll,
        mock_trade_logger,
        mock_price_oracle,
        mock_sol_metrics,
    ):
        """When SOL balance is sufficient, fee buffer check should pass."""
        # Create wallet with sufficient balance
        mock_wallet = AsyncMock()
        mock_wallet.get_fresh_sol_balance = AsyncMock(
            return_value=100_000_000
        )  # 0.1 SOL (above 0.05 threshold)

        # Create worker
        worker = create_worker_with_mocked_components(
            config=mock_sol_safety_config,
            db_core=mock_db_core,
            engine=mock_engine,
            executor=mock_executor,
            registry=mock_registry,
            bankroll=mock_bankroll,
            trade_logger=mock_trade_logger,
            price_oracle=mock_price_oracle,
            metrics=mock_sol_metrics,
            wallet_cache=mock_wallet,
        )

        # Check fee buffer
        ok = await worker._check_fee_buffer()

        # Assert
        assert ok is True
        mock_wallet.get_fresh_sol_balance.assert_called_once()
        mock_sol_metrics.increment_system_halt.assert_not_called()

    @pytest.mark.asyncio
    async def test_check_fee_buffer_bypassed_when_sol_input_disabled(
        self,
        mock_sol_safety_config,
        mock_db_core,
        mock_engine,
        mock_executor,
        mock_registry,
        mock_bankroll,
        mock_trade_logger,
        mock_price_oracle,
        mock_sol_metrics,
    ):
        """When ENABLE_SOL_INPUT is false, fee buffer check should be bypassed."""
        # Disable SOL input
        mock_sol_safety_config.ENABLE_SOL_INPUT = False

        # Create worker without wallet cache
        worker = create_worker_with_mocked_components(
            config=mock_sol_safety_config,
            db_core=mock_db_core,
            engine=mock_engine,
            executor=mock_executor,
            registry=mock_registry,
            bankroll=mock_bankroll,
            trade_logger=mock_trade_logger,
            price_oracle=mock_price_oracle,
            metrics=mock_sol_metrics,
            wallet_cache=None,  # No wallet when SOL input disabled
        )

        # Check fee buffer
        ok = await worker._check_fee_buffer()

        # Assert - should pass without checking wallet
        assert ok is True
        mock_sol_metrics.increment_system_halt.assert_not_called()

    @pytest.mark.asyncio
    async def test_check_fee_buffer_passes_without_wallet_cache(
        self,
        mock_sol_safety_config,
        mock_db_core,
        mock_engine,
        mock_executor,
        mock_registry,
        mock_bankroll,
        mock_trade_logger,
        mock_price_oracle,
        mock_sol_metrics,
    ):
        """When wallet cache is not configured (None), fee buffer check should pass."""
        # Enable SOL input but don't provide wallet cache
        mock_sol_safety_config.ENABLE_SOL_INPUT = True

        # Create worker without wallet cache
        worker = create_worker_with_mocked_components(
            config=mock_sol_safety_config,
            db_core=mock_db_core,
            engine=mock_engine,
            executor=mock_executor,
            registry=mock_registry,
            bankroll=mock_bankroll,
            trade_logger=mock_trade_logger,
            price_oracle=mock_price_oracle,
            metrics=mock_sol_metrics,
            wallet_cache=None,
        )

        # Check fee buffer
        ok = await worker._check_fee_buffer()

        # Assert - should pass when wallet cache not available
        assert ok is True
        mock_sol_metrics.increment_system_halt.assert_not_called()
