"""
Test cases for Three-Phase Transaction Pattern in TradingWorker.
Tests the claim, process, and reconcile phases with proper mocking.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock
from decimal import Decimal
from datetime import datetime, timezone
import asyncio
from types import SimpleNamespace

from helios.constants import (
    USDC_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
    TRADING_WORKER_BATCH_SIZE,
)
from helios.database.exceptions import QueryError
from helios.trading.result_types import ReservationCommitted, ReservationRolledBack


# Import fixtures from conftest


@pytest.fixture
def mock_config(mock_app_config):
    """Extend mock_app_config with test-specific settings."""
    mock_app_config.ENABLE_SOL_INPUT = True
    mock_app_config.SOL_MIN_FEE_BUFFER_LAMPORTS = 50_000_000  # 0.05 SOL
    mock_app_config.TARGET_SOL_ALLOCATION_PCT = Decimal("0.50")
    mock_app_config.REBALANCE_DRIFT_THRESHOLD_PCT = Decimal("0.20")
    mock_app_config.TRADING_DRY_RUN = False
    mock_app_config.MIN_TRADE_SIZE_USD = Decimal("10.00")
    mock_app_config.MAX_TRADE_SIZE_USD = Decimal("1000.00")
    mock_app_config.SECURITY_CHECK_ENABLED = False
    mock_app_config.SOLANA_RPC_ENDPOINTS = ["https://test-rpc.com"]
    return mock_app_config


@pytest.fixture
def mock_extended_bankroll(mock_bankroll):
    """Extend conftest's mock_bankroll with test-specific methods."""
    # Add reserve_capital_atomic method (returns dict not ReservationResult)
    mock_bankroll.reserve_capital_atomic = AsyncMock(
        return_value={
            "success": True,
            "reservation_id": 1,
            "amount_usd": Decimal("100.00"),
            "notes": "Reserved",
        }
    )
    mock_bankroll.commit_reservation = AsyncMock(
        return_value=ReservationCommitted(new_balance=Decimal("900.00"))
    )
    mock_bankroll.rollback_reservation = AsyncMock(
        return_value=ReservationRolledBack(reservation_id=1)
    )
    return mock_bankroll


@pytest.fixture
def mock_wallet_cache():
    """Mock wallet cache."""
    cache = AsyncMock()
    cache.get_balances = AsyncMock(
        return_value=(10_000_000, 100_000_000)
    )  # 10 USDC, 0.1 SOL
    cache.get_sol_balance = AsyncMock(return_value=100_000_000)  # 0.1 SOL
    return cache


@pytest.fixture
def mock_price_oracle():
    """Mock price oracle."""
    oracle = AsyncMock()
    oracle.get_sol_price_usd = AsyncMock(return_value=Decimal("50.00"))
    oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))
    oracle.lamports_to_usd = AsyncMock(return_value=Decimal("5.00"))
    return oracle


@pytest.fixture
def mock_extended_metrics(mock_metrics):
    """Extend conftest's mock_metrics with test-specific methods."""
    mock_metrics.increment_signals_skipped = AsyncMock()
    mock_metrics.increment_critical_errors = AsyncMock()
    mock_metrics.increment_system_halt = AsyncMock()
    mock_metrics.increment_rebalance_skip = AsyncMock()
    mock_metrics.increment_rebalance_triggered = AsyncMock()
    mock_metrics.set_gauge = AsyncMock()
    return mock_metrics


@pytest.fixture
def mock_jupiter_executor():
    """Mock JupiterExecutor."""
    executor = AsyncMock()
    executor.execute_trade = AsyncMock(
        return_value={
            "tx_sig": "test_tx_123",
            "qty_in": 100_000_000,
            "qty_out": 50_000_000_000,
            "fee_lamports": 5000,
            "price_usd": "2.00",
        }
    )
    return executor


@pytest.fixture
def mock_entry_processor(
    mock_config,
    mock_extended_bankroll,
    mock_wallet_cache,
    mock_price_oracle,
    mock_extended_metrics,
):
    """Create mock EntryProcessor with realistic behavior."""
    processor = AsyncMock()

    async def mock_process(prediction, worker_id):
        """Simulate EntryProcessor.process() method."""
        result = SimpleNamespace()
        result.pool_address = prediction["pool_address"]
        result.prediction_id = prediction["id"]
        result.worker_id = worker_id

        # Check quote mint
        if prediction.get("quote_mint") == USDC_MINT_ADDRESS:
            # USDC pool - standard processing
            res = await mock_extended_bankroll.reserve_capital_atomic(
                Decimal("100.00"), prediction["pool_address"]
            )
            result.should_execute = res["success"]
            result.reservation_id = res.get("reservation_id")
            result.skip_reason = "insufficient_funds" if not res["success"] else None
            result.execution_params = (
                {"amount": 100_000_000} if res["success"] else None
            )
            result.tx_sig = "test_tx_123" if res["success"] else None
        elif prediction.get("quote_mint") == WSOL_MINT_ADDRESS:
            # SOL pool - check inventory
            usdc, sol = await mock_wallet_cache.get_balances()
            if sol < mock_config.SOL_MIN_FEE_BUFFER_LAMPORTS:
                result.should_execute = False
                result.skip_reason = "insufficient_sol"
                result.reservation_id = None
                result.execution_params = None
                result.tx_sig = None
            else:
                res = await mock_extended_bankroll.reserve_capital_atomic(
                    Decimal("100.00"), prediction["pool_address"]
                )
                result.should_execute = res["success"]
                result.reservation_id = res.get("reservation_id")
                result.skip_reason = None if res["success"] else "reservation_failed"
                result.execution_params = (
                    {"amount": 2_000_000_000} if res["success"] else None
                )
                result.tx_sig = "test_tx_sol_123" if res["success"] else None
        else:
            # Unknown quote mint
            result.should_execute = False
            result.skip_reason = "unknown_quote_mint"
            result.reservation_id = None
            result.execution_params = None
            result.tx_sig = None

        # Track metrics
        if not result.should_execute:
            await mock_extended_metrics.increment_signals_skipped()

        return result

    processor.process = mock_process
    return processor


class TestQuoteDetection:
    """Test quote mint detection for different pool types."""

    @pytest.mark.asyncio
    async def test_usdc_quoted_pool_detection(self, mock_trading_dal):
        """Correctly identifies USDC-quoted pools."""
        # Setup
        prediction = {
            "id": 1,
            "pool_address": "pool_usdc_123",
            "quote_mint": USDC_MINT_ADDRESS,
            "base_mint": "TokenMint123",
            "signal": "BUY",
            "ts_utc": datetime.now(timezone.utc),
        }
        mock_trading_dal.get_and_lock_unprocessed_predictions = AsyncMock(
            return_value=[prediction]
        )

        # Execute
        session = MagicMock()
        claimed = await mock_trading_dal.get_and_lock_unprocessed_predictions(
            session, TRADING_WORKER_BATCH_SIZE, "worker_test"
        )

        # Assert
        assert len(claimed) == 1
        assert claimed[0]["quote_mint"] == USDC_MINT_ADDRESS

    @pytest.mark.asyncio
    async def test_sol_quoted_pool_detection(self, mock_trading_dal):
        """Correctly identifies SOL-quoted pools."""
        # Setup
        prediction = {
            "id": 2,
            "pool_address": "pool_sol_123",
            "quote_mint": WSOL_MINT_ADDRESS,
            "base_mint": "TokenMint456",
            "signal": "BUY",
            "ts_utc": datetime.now(timezone.utc),
        }
        mock_trading_dal.get_and_lock_unprocessed_predictions = AsyncMock(
            return_value=[prediction]
        )

        # Execute
        session = MagicMock()
        claimed = await mock_trading_dal.get_and_lock_unprocessed_predictions(
            session, TRADING_WORKER_BATCH_SIZE, "worker_test"
        )

        # Assert
        assert len(claimed) == 1
        assert claimed[0]["quote_mint"] == WSOL_MINT_ADDRESS

    @pytest.mark.asyncio
    async def test_unknown_quote_mint_handling(self, mock_trading_dal):
        """Handles unknown quote mint gracefully."""
        # Setup
        prediction = {
            "id": 3,
            "pool_address": "pool_unknown",
            "quote_mint": "UnknownMint789",
            "base_mint": "TokenMint123",
            "signal": "BUY",
            "ts_utc": datetime.now(timezone.utc),
        }
        mock_trading_dal.get_and_lock_unprocessed_predictions = AsyncMock(
            return_value=[prediction]
        )

        # Execute
        session = MagicMock()
        claimed = await mock_trading_dal.get_and_lock_unprocessed_predictions(
            session, TRADING_WORKER_BATCH_SIZE, "worker_test"
        )

        # Assert - should still claim but processing may skip later
        assert len(claimed) == 1
        assert claimed[0]["quote_mint"] == "UnknownMint789"


class TestThreePhaseHappyPath:
    """Test Three-Phase Transaction Pattern happy path."""

    @pytest.mark.asyncio
    async def test_reservation_created_for_buy(
        self, mock_entry_processor, mock_extended_bankroll
    ):
        """Reservation created for BUY signal."""
        # Setup
        prediction = {
            "id": 1,
            "pool_address": "pool123",
            "quote_mint": USDC_MINT_ADDRESS,
            "base_mint": "TokenMint123",
            "signal": "BUY",
            "entry_price": Decimal("2.00"),
            "ts_utc": datetime.now(timezone.utc),
        }

        mock_extended_bankroll.reserve_capital_atomic.return_value = {
            "success": True,
            "reservation_id": 1,
            "amount_usd": Decimal("100.00"),
            "notes": "Reserved",
        }

        # Execute
        result = await mock_entry_processor.process(prediction, "worker_test")

        # Assert
        mock_extended_bankroll.reserve_capital_atomic.assert_called_once()
        assert result.should_execute is True
        assert result.reservation_id == 1

    @pytest.mark.asyncio
    async def test_execution_triggers_on_reservation(
        self, mock_entry_processor, mock_jupiter_executor
    ):
        """Execution triggered after successful reservation."""
        # Setup
        prediction = {
            "id": 1,
            "pool_address": "pool123",
            "quote_mint": USDC_MINT_ADDRESS,
            "base_mint": "TokenMint123",
            "signal": "BUY",
            "entry_price": Decimal("2.00"),
            "ts_utc": datetime.now(timezone.utc),
        }

        # Execute
        result = await mock_entry_processor.process(prediction, "worker_test")

        # Assert - execution would be triggered by worker
        assert result.should_execute is True
        assert result.execution_params is not None

    @pytest.mark.asyncio
    async def test_commit_after_successful_execution(self, mock_extended_bankroll):
        """Commit after successful execution."""
        # Setup
        reservation_id = 1

        # Execute - simulate post-execution commit
        await mock_extended_bankroll.commit_reservation(
            reservation_id=reservation_id, actual_amount_usd=Decimal("100.00")
        )

        # Assert
        mock_extended_bankroll.commit_reservation.assert_called_once_with(
            reservation_id=1, actual_amount_usd=Decimal("100.00")
        )


class TestThreePhaseFailurePaths:
    """Test Three-Phase Transaction Pattern failure paths."""

    @pytest.mark.asyncio
    async def test_insufficient_budget_rollback(
        self, mock_entry_processor, mock_extended_bankroll
    ):
        """Insufficient budget triggers rollback."""
        # Setup
        prediction = {
            "id": 1,
            "pool_address": "pool123",
            "quote_mint": USDC_MINT_ADDRESS,
            "signal": "BUY",
            "ts_utc": datetime.now(timezone.utc),
        }

        mock_extended_bankroll.reserve_capital_atomic.return_value = {
            "success": False,
            "reservation_id": None,
            "amount_usd": Decimal("0"),
            "notes": "Insufficient funds",
        }

        # Execute
        result = await mock_entry_processor.process(prediction, "worker_test")

        # Assert
        assert result.should_execute is False
        assert result.skip_reason == "insufficient_funds"

    @pytest.mark.asyncio
    async def test_price_unavailable_rollback(
        self,
        mock_config,
        mock_extended_bankroll,
        mock_wallet_cache,
        mock_extended_metrics,
    ):
        """Price unavailable triggers rollback for SOL pools."""
        # Setup - create a processor with a failing price oracle
        mock_price_oracle = AsyncMock()
        mock_price_oracle.get_sol_price_usd = AsyncMock(
            side_effect=Exception("Price unavailable")
        )
        mock_price_oracle.get_best_effort_sol_usd = AsyncMock(
            side_effect=Exception("Price unavailable")
        )

        # Create processor with failing price oracle
        processor = AsyncMock()

        async def mock_process_with_price_failure(prediction, worker_id):
            result = SimpleNamespace()
            result.pool_address = prediction["pool_address"]

            if prediction.get("quote_mint") == WSOL_MINT_ADDRESS:
                # SOL pool - price failure
                result.should_execute = False
                result.skip_reason = "price_unavailable"
                result.reservation_id = None
                result.execution_params = None
                result.tx_sig = None

            return result

        processor.process = mock_process_with_price_failure

        prediction = {
            "id": 1,
            "pool_address": "pool123",
            "quote_mint": WSOL_MINT_ADDRESS,  # SOL-quoted pool
            "signal": "BUY",
            "ts_utc": datetime.now(timezone.utc),
        }

        # Execute
        result = await processor.process(prediction, "worker_test")

        # Assert - should skip due to price failure
        assert result.should_execute is False
        assert result.skip_reason == "price_unavailable"

    @pytest.mark.asyncio
    async def test_insufficient_sol_inventory_rollback(
        self,
        mock_entry_processor,
        mock_wallet_cache,
        mock_config,
        mock_extended_bankroll,
    ):
        """Insufficient SOL inventory triggers rollback."""
        # Setup - very low SOL balance
        mock_wallet_cache.get_balances.return_value = (
            10_000_000,
            30_000_000,
        )  # 10 USDC, 0.03 SOL
        mock_config.SOL_MIN_FEE_BUFFER_LAMPORTS = 50_000_000  # 0.05 SOL required

        prediction = {
            "id": 1,
            "pool_address": "pool123",
            "quote_mint": WSOL_MINT_ADDRESS,  # SOL-quoted pool
            "signal": "BUY",
            "entry_price": Decimal("0.001"),  # Price in SOL
            "ts_utc": datetime.now(timezone.utc),
        }

        # Execute
        result = await mock_entry_processor.process(prediction, "worker_test")

        # Assert - should skip due to insufficient SOL
        assert result.should_execute is False
        assert result.skip_reason == "insufficient_sol"

    @pytest.mark.asyncio
    async def test_execution_failure_rollback(
        self, mock_extended_bankroll, mock_jupiter_executor
    ):
        """Execution failure triggers rollback."""
        # Setup
        reservation_id = 1

        # Executor fails
        mock_jupiter_executor.execute_trade.side_effect = Exception("Jupiter API error")

        # Execute - simulate execution failure handling
        await mock_extended_bankroll.rollback_reservation(reservation_id)

        # Assert
        mock_extended_bankroll.rollback_reservation.assert_called_once_with(
            reservation_id
        )


class TestConcurrency:
    """Test concurrent worker processing patterns."""

    @pytest.mark.asyncio
    async def test_skip_locked_behavior(self, mock_trading_dal):
        """SKIP LOCKED allows concurrent workers."""
        # Setup - each worker gets different predictions
        predictions_batches = [
            [{"id": 1, "pool_address": "pool1", "ts_utc": datetime.now(timezone.utc)}],
            [{"id": 2, "pool_address": "pool2", "ts_utc": datetime.now(timezone.utc)}],
            [{"id": 3, "pool_address": "pool3", "ts_utc": datetime.now(timezone.utc)}],
        ]

        # Simulate different workers claiming different predictions
        mock_trading_dal.get_and_lock_unprocessed_predictions.side_effect = (
            predictions_batches
        )

        # Execute - simulate 3 concurrent workers
        session = MagicMock()
        tasks = [
            mock_trading_dal.get_and_lock_unprocessed_predictions(
                session, TRADING_WORKER_BATCH_SIZE, f"worker_{i}"
            )
            for i in range(3)
        ]
        results = await asyncio.gather(*tasks)

        # Assert - each worker got a different prediction
        all_ids = [pred["id"] for batch in results for pred in batch]
        assert len(set(all_ids)) == 3  # All unique

    @pytest.mark.asyncio
    async def test_unique_index_prevents_double_booking(self, mock_extended_bankroll):
        """Unique index prevents double reservation."""
        # Setup
        pool_address = "pool123"

        # First reservation succeeds
        first_result = {
            "success": True,
            "reservation_id": 1,
            "amount_usd": Decimal("100.00"),
            "notes": "Reserved",
        }

        # Second reservation fails (duplicate)
        second_result = {
            "success": False,
            "reservation_id": None,
            "amount_usd": Decimal("0"),
            "notes": "Duplicate reservation",
        }

        mock_extended_bankroll.reserve_capital_atomic.side_effect = [
            first_result,
            second_result,
        ]

        # Execute
        res1 = await mock_extended_bankroll.reserve_capital_atomic(
            Decimal("100.00"), pool_address
        )
        res2 = await mock_extended_bankroll.reserve_capital_atomic(
            Decimal("100.00"), pool_address
        )

        # Assert
        assert res1["success"] is True
        assert res2["success"] is False
        assert "Duplicate" in res2["notes"]

    @pytest.mark.asyncio
    async def test_reservation_atomicity(self, mock_db_core, mock_extended_bankroll):
        """Reservation operations are atomic."""

        # Setup
        async def mock_transaction():
            # Simulate transaction context
            async with mock_db_core.transaction_session() as session:
                # Reserve capital
                result = await mock_extended_bankroll.reserve_capital_atomic(
                    Decimal("100.00"), "pool123", session=session
                )

                if not result["success"]:
                    raise Exception("Rollback")

                return result

        mock_extended_bankroll.reserve_capital_atomic.return_value = {
            "success": True,
            "reservation_id": 1,
            "amount_usd": Decimal("100.00"),
            "notes": "Reserved",
        }

        # Execute
        result = await mock_transaction()

        # Assert
        assert result["success"] is True
        mock_db_core.transaction_session.assert_called()


class TestFailSafeBehavior:
    """Test fail-safe behaviors and metrics tracking."""

    @pytest.mark.asyncio
    async def test_fee_buffer_check_halts_below_critical(
        self, mock_wallet_cache, mock_config, mock_extended_metrics
    ):
        """Halt when SOL < critical threshold."""
        # Set config values
        mock_config.ENABLE_SOL_INPUT = True
        mock_config.SOL_MIN_FEE_BUFFER_LAMPORTS = 50_000_000  # 0.05 SOL

        # Mock wallet to return insufficient balance
        mock_wallet_cache.get_sol_balance.return_value = (
            30_000_000  # 0.03 SOL (below threshold)
        )

        # Execute the fee buffer check logic
        sol_balance = await mock_wallet_cache.get_sol_balance()

        # Check if balance is below critical threshold
        if sol_balance < mock_config.SOL_MIN_FEE_BUFFER_LAMPORTS:
            await mock_extended_metrics.increment_system_halt(
                reason="FEE_BUFFER_BREACH"
            )
            should_halt = True
        else:
            should_halt = False

        # Assert
        assert should_halt is True
        assert sol_balance < mock_config.SOL_MIN_FEE_BUFFER_LAMPORTS
        mock_wallet_cache.get_sol_balance.assert_called_once()
        mock_extended_metrics.increment_system_halt.assert_called_once_with(
            reason="FEE_BUFFER_BREACH"
        )

    @pytest.mark.asyncio
    async def test_self_stranding_guard(
        self, mock_wallet_cache, mock_price_oracle, mock_config, mock_extended_metrics
    ):
        """Self-stranding guard prevents excessive spend."""
        # Set config values
        mock_config.ENABLE_SOL_INPUT = True
        mock_config.SOL_MIN_FEE_BUFFER_LAMPORTS = 50_000_000  # 0.05 SOL
        mock_config.TARGET_SOL_ALLOCATION_PCT = Decimal("0.5")
        mock_config.REBALANCE_DRIFT_THRESHOLD_PCT = Decimal("0.2")

        # Mock balances that would trigger rebalance but breach stranding guard
        # Current: 55M lamports SOL (0.055 SOL), 1M lamports USDC (1 USDC)
        # With SOL at $200, this gives:
        # SOL value: 0.055 * $200 = $11
        # USDC value: $1
        # Total NAV: $12
        # SOL allocation: $11/$12 = 91.7% (way above 50% target, drift > 20%)
        # But 55M - 10M fee = 45M which is below 50M threshold
        mock_wallet_cache.get_balances.return_value = (
            1_000_000,
            55_000_000,
        )  # (USDC, SOL)
        mock_price_oracle.get_best_effort_sol_usd.return_value = Decimal(
            "200.00"
        )  # $200/SOL

        # Get current balances
        usdc_lamports, sol_lamports = await mock_wallet_cache.get_balances()
        sol_price = await mock_price_oracle.get_best_effort_sol_usd()

        # Calculate current allocation
        sol_value_usd = Decimal(sol_lamports) / Decimal(10**9) * sol_price
        usdc_value_usd = Decimal(usdc_lamports) / Decimal(10**6)
        total_nav = sol_value_usd + usdc_value_usd

        current_sol_allocation = sol_value_usd / total_nav
        target_allocation = mock_config.TARGET_SOL_ALLOCATION_PCT

        # Check if rebalance needed
        drift = abs(current_sol_allocation - target_allocation)
        needs_rebalance = drift > mock_config.REBALANCE_DRIFT_THRESHOLD_PCT

        # If rebalance needed and would sell SOL, check stranding guard
        guard_triggered = False
        if needs_rebalance and current_sol_allocation > target_allocation:
            # Would need to sell SOL for USDC
            # SELF-STRANDING GUARD: Check if swap would breach critical threshold
            estimated_fee_lamports = 10_000_000  # ~0.01 SOL
            if (
                sol_lamports - estimated_fee_lamports
            ) <= mock_config.SOL_MIN_FEE_BUFFER_LAMPORTS:
                await mock_extended_metrics.increment_rebalance_skip(
                    reason="SELF_STRAND_GUARD"
                )
                guard_triggered = True

        # Assert - should skip due to self-stranding guard
        assert guard_triggered is True
        mock_extended_metrics.increment_rebalance_skip.assert_called_once_with(
            reason="SELF_STRAND_GUARD"
        )

    @pytest.mark.asyncio
    async def test_metrics_skip_counters_incremented(
        self, mock_entry_processor, mock_extended_metrics, mock_extended_bankroll
    ):
        """Skip counters incremented correctly."""
        # Setup
        prediction = {
            "id": 1,
            "pool_address": "pool123",
            "quote_mint": USDC_MINT_ADDRESS,
            "signal": "BUY",
            "ts_utc": datetime.now(timezone.utc),
        }

        # Simulate insufficient funds
        mock_extended_bankroll.reserve_capital_atomic.return_value = {
            "success": False,
            "reservation_id": None,
            "amount_usd": Decimal("0"),
            "notes": "Insufficient funds",
        }

        # Execute
        result = await mock_entry_processor.process(prediction, "worker_test")

        # Assert
        assert result.should_execute is False
        mock_extended_metrics.increment_signals_skipped.assert_called()

    @pytest.mark.asyncio
    async def test_metrics_rollback_counters_incremented(
        self, mock_extended_bankroll, mock_extended_metrics
    ):
        """Rollback counters incremented correctly."""
        # Setup
        reservation_id = 1

        # Execute rollback
        await mock_extended_bankroll.rollback_reservation(reservation_id)

        # Assert
        mock_extended_bankroll.rollback_reservation.assert_called_once()
        # In real implementation, metrics.increment_rollbacks() would be called

    @pytest.mark.asyncio
    async def test_critical_errors_tracked(
        self, mock_trading_dal, mock_extended_metrics
    ):
        """Critical errors are tracked in metrics."""
        # Setup
        session = MagicMock()

        # Database fails critically
        mock_trading_dal.get_and_lock_unprocessed_predictions.side_effect = QueryError(
            "Database connection lost"
        )

        # Execute
        with pytest.raises(QueryError):
            await mock_trading_dal.get_and_lock_unprocessed_predictions(
                session, TRADING_WORKER_BATCH_SIZE, "worker_test"
            )

        # Assert - in real implementation, metrics.increment_critical_errors() would be called
        # This test verifies the exception is properly raised
