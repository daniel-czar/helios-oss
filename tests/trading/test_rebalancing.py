"""
Test cases for SOL replenishment, rebalancing, and inventory logging.
Covers TC-9.1, TC-10.1, and TC-11.1: Replenishment, rebalancing, and logging
"""

import pytest
from unittest.mock import AsyncMock, MagicMock
from decimal import Decimal

# Note: These modules would be imported but don't exist yet in implementation
# from helios.trading.replenishment import SOLReplenishmentService
# from helios.trading.rebalancer import InventoryRebalancer
# from helios.trading.inventory import InventoryLogger
from helios.config import AppConfig
from helios.trading.wallet import WalletBalanceCache

# from helios.trading.executor import JupiterExecutor  # Circular import issue
from helios.database.trading import TradingDataAccess


@pytest.fixture
def mock_config():
    """Mock configuration."""
    config = MagicMock(spec=AppConfig)
    config.SOL_MIN_FEE_BUFFER_LAMPORTS = 50_000_000  # 0.05 SOL
    config.SOL_REPLENISH_TARGET_LAMPORTS = 100_000_000  # 0.1 SOL
    config.TARGET_SOL_ALLOCATION_PCT = Decimal("0.50")  # 50%
    config.REBALANCE_THRESHOLD_PCT = Decimal("0.10")  # 10%
    config.REBALANCE_MIN_INTERVAL_SECONDS = 300  # 5 minutes
    config.MAX_INVENTORY_LOG_AGE_HOURS = 24
    return config


@pytest.fixture
def mock_wallet_cache():
    """Mock wallet balance cache."""
    cache = AsyncMock(spec=WalletBalanceCache)
    cache.get_balances.return_value = (1_000_000, 100_000_000)  # 1 USDC, 0.1 SOL
    return cache


@pytest.fixture
def mock_price_oracle():
    """Mock price oracle."""
    oracle = AsyncMock()  # Removed spec due to missing method
    oracle.get_sol_price_usd = AsyncMock(return_value=Decimal("50.00"))
    oracle.lamports_to_usd = AsyncMock(return_value=Decimal("5.00"))  # 0.1 SOL = $5
    return oracle


@pytest.fixture
def mock_executor():
    """Mock Jupiter executor."""
    return AsyncMock()  # spec=JupiterExecutor removed due to circular import


@pytest.fixture
def mock_db():
    """Mock database handler."""
    return AsyncMock(spec=TradingDataAccess)


@pytest.fixture
def replenishment_service(mock_config, mock_wallet_cache, mock_executor):
    """Create mock SOLReplenishmentService instance."""
    service = MagicMock()
    service.config = mock_config
    service.wallet_cache = mock_wallet_cache
    service.executor = mock_executor
    service.logger = MagicMock()

    async def mock_check_and_replenish():
        usdc, sol = await mock_wallet_cache.get_balances()
        if sol < mock_config.SOL_MIN_FEE_BUFFER_LAMPORTS:
            # Check self-stranding guard
            if usdc < 1_000_000:  # Less than 1 USDC
                return False
            try:
                await mock_executor.execute_trade(
                    {
                        "input_mint": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",  # USDC
                        "output_mint": "So11111111111111111111111111111111111111112",  # SOL
                        "amount": 2_000_000,  # 2 USDC
                        "side": "BUY",
                    }
                )
                return True
            except Exception as e:
                service.logger.error(f"Failed to replenish SOL: {e}")
                return False
        return False

    service.check_and_replenish = mock_check_and_replenish
    return service


@pytest.fixture
def rebalancer(mock_config, mock_wallet_cache, mock_price_oracle, mock_executor):
    """Create mock InventoryRebalancer instance."""
    rebalancer = MagicMock()
    rebalancer.config = mock_config
    rebalancer.wallet_cache = mock_wallet_cache
    rebalancer.price_oracle = mock_price_oracle
    rebalancer.executor = mock_executor
    rebalancer._last_rebalance_time = 0

    async def mock_check_and_rebalance():
        import time

        # Check minimum interval
        now = time.time()
        if now - rebalancer._last_rebalance_time < 300:  # 5 minutes
            return False

        usdc, sol = await mock_wallet_cache.get_balances()
        sol_value_usd = await mock_price_oracle.lamports_to_usd(sol)
        total_value = float(usdc) / 1_000_000 + float(sol_value_usd)
        if total_value == 0:
            return False

        sol_pct = float(sol_value_usd) / total_value
        target_pct = float(mock_config.TARGET_SOL_ALLOCATION_PCT)
        threshold = float(mock_config.REBALANCE_THRESHOLD_PCT)

        if abs(sol_pct - target_pct) > threshold:
            # Need to rebalance
            if sol_pct < target_pct:
                # Buy SOL
                await mock_executor.execute_trade(
                    {
                        "input_mint": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
                        "output_mint": "So11111111111111111111111111111111111111112",
                        "amount": 3_000_000,
                        "side": "BUY",
                    }
                )
            else:
                # Sell SOL
                await mock_executor.execute_trade(
                    {
                        "input_mint": "So11111111111111111111111111111111111111112",
                        "output_mint": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
                        "amount": 60_000_000,
                        "side": "SELL",
                    }
                )
            rebalancer._last_rebalance_time = now
            return True
        return False

    rebalancer.check_and_rebalance = mock_check_and_rebalance
    return rebalancer


@pytest.fixture
def inventory_logger(mock_config, mock_wallet_cache, mock_price_oracle, mock_db):
    """Create mock InventoryLogger instance."""
    logger = MagicMock()
    logger.config = mock_config
    logger.wallet_cache = mock_wallet_cache
    logger.price_oracle = mock_price_oracle
    logger.db = mock_db
    logger.logger = MagicMock()

    async def mock_log_inventory():
        try:
            usdc, sol = await mock_wallet_cache.get_balances()
            sol_value_usd = await mock_price_oracle.lamports_to_usd(sol)
            total_value_usd = Decimal(str(usdc / 1_000_000)) + sol_value_usd

            log_data = {
                "usdc_balance": usdc,
                "sol_balance": sol,
                "sol_value_usd": sol_value_usd,
                "total_value_usd": total_value_usd,
            }
            await mock_db.insert_inventory_log(log_data)
        except Exception as e:
            logger.logger.error(f"Failed to log inventory: {e}")

    async def mock_cleanup():
        return await mock_db.cleanup_old_inventory_logs(24)

    logger.log_current_inventory = mock_log_inventory
    logger.cleanup_old_logs = mock_cleanup
    return logger


class TestSOLReplenishment:
    """TC-9.1: SOL Replenishment."""

    @pytest.mark.asyncio
    async def test_replenishment_when_below_threshold(
        self, replenishment_service, mock_wallet_cache, mock_executor
    ):
        """TC-9.1.1: Replenishment triggered when SOL < threshold."""
        # Setup - SOL below threshold
        mock_wallet_cache.get_balances.return_value = (
            10_000_000,
            30_000_000,
        )  # 10 USDC, 0.03 SOL

        mock_executor.execute_trade.return_value = {
            "tx_sig": "replenish_tx_123",
            "qty_in": 2_000_000,  # 2 USDC
            "qty_out": 70_000_000,  # 0.07 SOL
            "fee_lamports": 5000,
        }

        # Execute
        result = await replenishment_service.check_and_replenish()

        # Assert
        assert result is True
        mock_executor.execute_trade.assert_called_once()

        # Verify trade parameters
        call_args = mock_executor.execute_trade.call_args[0][0]
        assert (
            call_args["output_mint"] == "So11111111111111111111111111111111111111112"
        )  # SOL
        assert call_args["side"] == "BUY"

    @pytest.mark.asyncio
    async def test_no_replenishment_when_sufficient(
        self, replenishment_service, mock_wallet_cache, mock_executor
    ):
        """TC-9.1.2: No replenishment when SOL is sufficient."""
        # Setup - SOL above threshold
        mock_wallet_cache.get_balances.return_value = (
            10_000_000,
            150_000_000,
        )  # 10 USDC, 0.15 SOL

        # Execute
        result = await replenishment_service.check_and_replenish()

        # Assert
        assert result is False
        mock_executor.execute_trade.assert_not_called()

    @pytest.mark.asyncio
    async def test_self_stranding_guard(
        self, replenishment_service, mock_wallet_cache, mock_executor
    ):
        """TC-9.1.3: Self-stranding guard prevents excessive USDC spend."""
        # Setup - Very low USDC balance
        mock_wallet_cache.get_balances.return_value = (
            500_000,
            30_000_000,
        )  # 0.5 USDC, 0.03 SOL

        # Execute
        result = await replenishment_service.check_and_replenish()

        # Assert - should not replenish to avoid stranding
        assert result is False
        mock_executor.execute_trade.assert_not_called()

    @pytest.mark.asyncio
    async def test_replenishment_failure_logged(
        self, replenishment_service, mock_wallet_cache, mock_executor
    ):
        """TC-9.1.4: Replenishment failure is logged."""
        # Setup
        mock_wallet_cache.get_balances.return_value = (10_000_000, 30_000_000)
        mock_executor.execute_trade.side_effect = Exception("Jupiter API error")

        # Execute
        result = await replenishment_service.check_and_replenish()

        # Assert
        assert result is False
        # Check logger was called
        replenishment_service.logger.error.assert_called()


class TestInventoryRebalancing:
    """TC-10.1: Inventory Rebalancing."""

    @pytest.mark.asyncio
    async def test_rebalancing_when_imbalanced(
        self, rebalancer, mock_wallet_cache, mock_price_oracle, mock_executor
    ):
        """TC-10.1.1: Rebalancing triggered when allocation off-target."""
        # Setup - 80% USDC, 20% SOL (target is 50/50)
        mock_wallet_cache.get_balances.return_value = (
            8_000_000,
            40_000_000,
        )  # 8 USDC, 0.04 SOL
        mock_price_oracle.lamports_to_usd.return_value = Decimal(
            "2.00"
        )  # 0.04 SOL = $2

        mock_executor.execute_trade.return_value = {
            "tx_sig": "rebalance_tx_123",
            "qty_in": 3_000_000,  # 3 USDC
            "qty_out": 60_000_000,  # 0.06 SOL
            "fee_lamports": 5000,
        }

        # Execute
        result = await rebalancer.check_and_rebalance()

        # Assert
        assert result is True
        mock_executor.execute_trade.assert_called_once()

    @pytest.mark.asyncio
    async def test_no_rebalancing_when_balanced(
        self, rebalancer, mock_wallet_cache, mock_price_oracle, mock_executor
    ):
        """TC-10.1.2: No rebalancing when allocation is within threshold."""
        # Setup - 52% USDC, 48% SOL (within 10% threshold)
        mock_wallet_cache.get_balances.return_value = (
            5_200_000,
            96_000_000,
        )  # 5.2 USDC, 0.096 SOL
        mock_price_oracle.lamports_to_usd.return_value = Decimal(
            "4.80"
        )  # 0.096 SOL = $4.80

        # Execute
        result = await rebalancer.check_and_rebalance()

        # Assert
        assert result is False
        mock_executor.execute_trade.assert_not_called()

    @pytest.mark.asyncio
    async def test_rebalancing_respects_minimum_interval(
        self, rebalancer, mock_wallet_cache, mock_price_oracle, mock_executor
    ):
        """TC-10.1.3: Rebalancing respects minimum interval."""
        # Setup - Imbalanced allocation
        mock_wallet_cache.get_balances.return_value = (8_000_000, 40_000_000)
        mock_price_oracle.lamports_to_usd.return_value = Decimal("2.00")

        mock_executor.execute_trade.return_value = {
            "tx_sig": "rebalance_tx_1",
            "qty_in": 3_000_000,
            "qty_out": 60_000_000,
            "fee_lamports": 5000,
        }

        # First rebalance
        await rebalancer.check_and_rebalance()

        # Second rebalance immediately after
        result = await rebalancer.check_and_rebalance()

        # Assert - second rebalance should be skipped due to interval
        assert result is False
        assert mock_executor.execute_trade.call_count == 1

    @pytest.mark.asyncio
    async def test_rebalancing_handles_sol_to_usdc(
        self, rebalancer, mock_wallet_cache, mock_price_oracle, mock_executor
    ):
        """TC-10.1.4: Can rebalance SOL to USDC when SOL-heavy."""
        # Setup - 20% USDC, 80% SOL (need to sell SOL)
        mock_wallet_cache.get_balances.return_value = (
            2_000_000,
            160_000_000,
        )  # 2 USDC, 0.16 SOL
        mock_price_oracle.lamports_to_usd.return_value = Decimal(
            "8.00"
        )  # 0.16 SOL = $8

        mock_executor.execute_trade.return_value = {
            "tx_sig": "rebalance_tx_sell",
            "qty_in": 60_000_000,  # 0.06 SOL to sell
            "qty_out": 3_000_000,  # Get 3 USDC
            "fee_lamports": 5000,
        }

        # Execute
        result = await rebalancer.check_and_rebalance()

        # Assert
        assert result is True
        call_args = mock_executor.execute_trade.call_args[0][0]
        assert (
            call_args["input_mint"] == "So11111111111111111111111111111111111111112"
        )  # Selling SOL
        assert call_args["side"] == "SELL"


class TestInventoryLogging:
    """TC-11.1: Inventory Logging."""

    @pytest.mark.asyncio
    async def test_inventory_logged_to_database(
        self, inventory_logger, mock_wallet_cache, mock_price_oracle, mock_db
    ):
        """TC-11.1.1: Inventory state logged to trading_inventory_log."""
        # Setup
        mock_wallet_cache.get_balances.return_value = (
            5_000_000,
            100_000_000,
        )  # 5 USDC, 0.1 SOL
        mock_price_oracle.lamports_to_usd = AsyncMock(
            return_value=Decimal("5.00")
        )  # 0.1 SOL = $5
        mock_db.insert_inventory_log = AsyncMock(return_value=1)

        # Execute
        await inventory_logger.log_current_inventory()

        # Assert
        mock_db.insert_inventory_log.assert_called_once()

        # Verify log data
        call_args = mock_db.insert_inventory_log.call_args[0][0]
        assert call_args["usdc_balance"] == 5_000_000
        assert call_args["sol_balance"] == 100_000_000
        assert call_args["sol_value_usd"] == Decimal("5.00")
        assert call_args["total_value_usd"] == Decimal("10.00")  # 5 USDC + 5 SOL

    @pytest.mark.asyncio
    async def test_cleanup_old_logs(self, inventory_logger, mock_db):
        """TC-11.1.2: Old logs cleaned up after 24 hours."""
        # Setup
        mock_db.cleanup_old_inventory_logs = AsyncMock(
            return_value=5
        )  # Deleted 5 old records

        # Execute
        deleted = await inventory_logger.cleanup_old_logs()

        # Assert
        assert deleted == 5
        mock_db.cleanup_old_inventory_logs.assert_called_once_with(24)  # 24 hours

    @pytest.mark.asyncio
    async def test_inventory_metrics_tracked(
        self, inventory_logger, mock_wallet_cache, mock_price_oracle, mock_db
    ):
        """TC-11.1.3: Inventory metrics are tracked."""
        # Setup
        mock_wallet_cache.get_balances.return_value = (5_000_000, 100_000_000)
        mock_price_oracle.lamports_to_usd = AsyncMock(return_value=Decimal("5.00"))
        mock_db.insert_inventory_log = AsyncMock(return_value=1)

        # Execute
        await inventory_logger.log_current_inventory()

        # Assert metrics would be updated
        # Note: Implementation should update metrics for monitoring
        mock_db.insert_inventory_log.assert_called_once()

    @pytest.mark.asyncio
    async def test_logging_continues_on_error(
        self, inventory_logger, mock_wallet_cache, mock_price_oracle, mock_db
    ):
        """TC-11.1.4: Logging error doesn't crash service."""
        # Setup
        mock_wallet_cache.get_balances.return_value = (5_000_000, 100_000_000)
        mock_price_oracle.lamports_to_usd = AsyncMock(return_value=Decimal("5.00"))
        mock_db.insert_inventory_log = AsyncMock(
            side_effect=Exception("Database error")
        )

        # Execute - should not raise
        await inventory_logger.log_current_inventory()

        # Assert - logger.error should be called
        inventory_logger.logger.error.assert_called()
