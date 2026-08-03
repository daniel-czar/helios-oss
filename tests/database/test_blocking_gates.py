# tests/database/test_blocking_gates.py

"""
Blocking test gates for database refactoring.
These tests exercise real DB locking/transactions and should only run when
explicitly enabled. By default they are skipped in the full suite to avoid
requiring network/DB connectivity.
"""

import os
import pytest

# Skip module unless explicitly enabled (similar to DB sanity gating)
if os.getenv("RUN_BLOCKING_GATES") != "1":
    pytest.skip(
        "RUN_BLOCKING_GATES!=1; skipping blocking gate tests (require real DB)",
        allow_module_level=True,
    )

import asyncio
from decimal import Decimal
from unittest.mock import Mock
from datetime import datetime, timezone, timedelta
import threading
import time

from helios.database.core import DbCore
from helios.database.pipeline import PipelineDataAccess
from helios.database.trading import TradingDataAccess
from helios.config import AppConfig


@pytest.fixture
def mock_config():
    """Create mock config for testing."""
    config = Mock(spec=AppConfig)
    config.DB_POOL_MIN_CONNECTIONS = 2
    config.DB_POOL_MAX_CONNECTIONS = 5
    config.BATCH_SIZE_TOKEN_TIMESERIES = 500  # Default batch size for bulk inserts
    config.BATCH_SIZE_POOL_TIMESERIES = 500  # Default batch size for bulk inserts
    config.BATCH_SIZE_AUTHORITY_EVENTS = 500  # Default batch size for bulk inserts
    return config


class TestPredictionDequeueLocking:
    """Test: SELECT ... FOR UPDATE SKIP LOCKED prevents duplicate processing."""

    @pytest.mark.asyncio
    async def test_concurrent_dequeue_no_duplicates(self, test_db_url, mock_config):
        """Multiple workers must not process the same prediction."""
        core = DbCore(test_db_url, mock_config)
        trading = TradingDataAccess(core)

        # Mark all existing predictions as processed and clear any claims/skips to isolate our test
        async with core.transaction_session() as session:
            await session.execute(
                """
                UPDATE predictions_outbox 
                SET processed = true,
                    in_flight = false,
                    skipped = false,
                    claimed_by = NULL,
                    claimed_at = NULL
                WHERE processed = false OR in_flight = true OR skipped = true
                """
            )

        # Setup: Insert test predictions
        async with core.transaction_session() as session:
            await session.execute(
                """
                INSERT INTO predictions_outbox (pool_address, main_token_address, buy_probability,
                                               buy_prediction_set, frontier_model_version, feature_hash_t15)
                VALUES
                    ('test_pool1', 'token1', 0.8, ARRAY[1,2], 'v1', 'hash1'),
                    ('test_pool2', 'token2', 0.9, ARRAY[1,2], 'v1', 'hash2'),
                    ('test_pool3', 'token3', 0.7, ARRAY[1,2], 'v1', 'hash3')
                ON CONFLICT (pool_address) DO NOTHING
                """
            )

        # Track which predictions were processed by which worker
        processed = {"worker1": [], "worker2": []}

        async def worker(worker_id: str):
            """Simulate a trading worker."""
            async with core.transaction_session() as session:
                predictions = await trading.get_and_lock_unprocessed_predictions(
                    session, 2, worker_id
                )
                processed[worker_id].extend([p["pool_address"] for p in predictions])
                # Simulate processing time
                await asyncio.sleep(0.1)
                # Mark as processed
                if predictions:
                    pred_ids = [p["id"] for p in predictions]
                    await trading.mark_predictions_processed(session, pred_ids)

        # Run two workers concurrently
        await asyncio.gather(worker("worker1"), worker("worker2"))

        # Verify no duplicates
        all_processed = processed["worker1"] + processed["worker2"]
        assert len(all_processed) == len(
            set(all_processed)
        ), "Duplicate predictions processed!"
        assert len(all_processed) <= 3, "Too many predictions processed"

        # Cleanup
        core.close_pool()

    @pytest.mark.asyncio
    async def test_locked_rows_released_on_commit(self, test_db_url, mock_config):
        """Rows must be released after transaction commits."""
        core = DbCore(test_db_url, mock_config)
        trading = TradingDataAccess(core)

        # Mark all existing predictions as processed and clear any claims/skips to isolate our test
        async with core.transaction_session() as session:
            await session.execute(
                """
                UPDATE predictions_outbox 
                SET processed = true,
                    in_flight = false,
                    skipped = false,
                    claimed_by = NULL,
                    claimed_at = NULL
                WHERE processed = false OR in_flight = true OR skipped = true
                """
            )

        # Setup: Insert test prediction
        async with core.transaction_session() as session:
            await session.execute(
                """
                INSERT INTO predictions_outbox (pool_address, main_token_address, buy_probability,
                                               buy_prediction_set, frontier_model_version, feature_hash_t15,
                                               processed, in_flight, claimed_by, claimed_at)
                VALUES ('test_pool_release', 'token1', 0.8, ARRAY[1,2], 'v1', 'hash1', false, false, NULL, NULL)
                ON CONFLICT (pool_address) DO UPDATE SET 
                    processed = false,
                    in_flight = false, 
                    claimed_by = NULL,
                    claimed_at = NULL,
                    skipped = false
                """
            )

        # Worker 1: Lock and hold
        async with core.transaction_session() as session1:
            preds1 = await trading.get_and_lock_unprocessed_predictions(
                session1, 1, "worker1"
            )
            assert len(preds1) == 1

            # Worker 2 tries while Worker 1 holds lock - should get nothing
            async with core.transaction_session() as session2:
                preds2 = await trading.get_and_lock_unprocessed_predictions(
                    session2, 1, "worker2"
                )
                assert len(preds2) == 0, "Worker 2 got locked row!"

        # After Worker 1 commits, the row is still claimed by worker1 (three-phase pattern)
        # So Worker 3 should also get nothing
        async with core.transaction_session() as session3:
            preds3 = await trading.get_and_lock_unprocessed_predictions(
                session3, 1, "worker3"
            )
            assert len(preds3) == 0, "Row should still be claimed by worker1"

        # Cleanup
        core.close_pool()


class TestTradingAtomicity:
    """Test: Bankroll + trade log + position updates are atomic."""

    @pytest.mark.asyncio
    async def test_complete_rollback_on_failure(self, test_db_url, mock_config):
        """All changes must rollback if any step fails."""
        core = DbCore(test_db_url, mock_config)
        trading = TradingDataAccess(core)

        # Setup: Ensure bankroll exists
        async with core.transaction_session() as session:
            await session.execute(
                "INSERT INTO trading_bankroll (id, balance_usd) VALUES (1, 1000) ON CONFLICT (id) DO UPDATE SET balance_usd = 1000"
            )

        initial_balance = await trading.get_bankroll_balance()

        # Attempt transaction that will fail
        try:
            async with core.transaction_session() as session:
                # Step 1: Reserve capital (should work)
                new_balance = await trading.reserve_capital_atomic(
                    Decimal("100"), session
                )
                assert new_balance == Decimal("900")

                # Step 2: Insert trade (should work)
                trade_data = {
                    "position_id": None,
                    "pool_address": "test_pool",
                    "side": "BUY",
                    "tx_sig": "test_sig_atomicity",
                    "qty": Decimal("100"),
                    "price_usd": Decimal("1.0"),
                    "fee_lamports": 5000,
                    "pnl_usd": None,
                    "quote_slippage_bps": 10,
                    "slot": 12345,
                    "block_time": 1234567890,
                }
                trade_id = await trading.insert_executed_trade(session, trade_data)
                assert trade_id is not None

                # Step 3: Force a failure
                await session.execute(
                    "SELECT * FROM non_existent_table"  # This will fail
                )
        except Exception:
            pass  # Expected to fail

        # Verify complete rollback
        final_balance = await trading.get_bankroll_balance()
        assert final_balance == initial_balance, "Bankroll not rolled back!"

        # Verify trade not inserted
        async with core.transaction_session() as session:
            await session.execute(
                "SELECT COUNT(*) as cnt FROM executed_trades WHERE tx_sig = 'test_sig_atomicity'"
            )
            result = await session.fetchone()
            assert result["cnt"] == 0, "Trade not rolled back!"

        # Cleanup
        core.close_pool()

    @pytest.mark.asyncio
    async def test_atomic_settlement(self, test_db_url, mock_config):
        """Settlement must be atomic with trade logging."""
        core = DbCore(test_db_url, mock_config)
        trading = TradingDataAccess(core)

        # Setup bankroll and create a position for the test
        async with core.transaction_session() as session:
            await session.execute(
                "INSERT INTO trading_bankroll (id, balance_usd) VALUES (1, 1000) ON CONFLICT (id) DO UPDATE SET balance_usd = 1000"
            )
            # Delete any existing position with ID=1 first
            await session.execute("DELETE FROM executed_trades WHERE position_id = 1")
            await session.execute("DELETE FROM open_positions WHERE id = 1")
            # Create a position with ID=1 that the trade will reference
            await session.execute(
                """INSERT INTO open_positions (id, pool_address, token_mint_address, tx_sig_entry,
                                              entry_price_usd, entry_qty, status, opened_ts)
                   VALUES (1, 'test_pool', 'test_token', 'test_tx_sig', 1.0, 100, 'OPEN', NOW())"""
            )

        # Perform atomic settlement
        async with core.transaction_session() as session:
            # Simulate profit settlement
            new_balance = await trading.commit_settlement_atomic(Decimal("50"), session)
            assert new_balance == Decimal("1050")

            # Log the sell trade in same transaction
            trade_data = {
                "position_id": 1,
                "pool_address": "test_pool",
                "side": "SELL",
                "tx_sig": "test_sig_settlement",
                "qty": Decimal("100"),
                "price_usd": Decimal("1.5"),
                "fee_lamports": 5000,
                "pnl_usd": Decimal("50"),
                "quote_slippage_bps": 10,
                "slot": 12346,
                "block_time": 1234567891,
            }
            trade_id = await trading.insert_executed_trade(session, trade_data)
            assert trade_id is not None

        # Verify both changes persisted
        final_balance = await trading.get_bankroll_balance()
        assert final_balance == Decimal("1050")

        async with core.transaction_session() as session:
            await session.execute(
                "SELECT pnl_usd FROM executed_trades WHERE tx_sig = 'test_sig_settlement'"
            )
            result = await session.fetchone()
            assert result["pnl_usd"] == Decimal("50")

        # Cleanup
        core.close_pool()


class TestPipelineLocking:
    """Test: Pipeline lock enforces single writer."""

    def test_single_pipeline_lock_holder(self, test_db_url, mock_config):
        """Only one pipeline instance can hold the lock."""
        core = DbCore(test_db_url, mock_config)
        pipeline = PipelineDataAccess(core)

        current_time = datetime.now(timezone.utc)

        # First acquirer gets lock
        lock1 = pipeline.acquire_pipeline_lock(
            "runner1", current_time, timeout_seconds=60
        )
        assert lock1 is True

        # Second acquirer fails
        lock2 = pipeline.acquire_pipeline_lock(
            "runner2", current_time, timeout_seconds=60
        )
        assert lock2 is False

        # Release and re-acquire works
        pipeline.release_pipeline_lock("runner1")
        lock3 = pipeline.acquire_pipeline_lock(
            "runner2", current_time, timeout_seconds=60
        )
        assert lock3 is True

        # Cleanup
        pipeline.release_pipeline_lock("runner2")
        core.close_pool()

    def test_lock_timeout_recovery(self, test_db_url, mock_config):
        """Orphaned locks can be overridden after timeout."""
        core = DbCore(test_db_url, mock_config)
        pipeline = PipelineDataAccess(core)

        # Acquire lock in the past
        past_time = datetime.now(timezone.utc) - timedelta(minutes=5)
        lock1 = pipeline.acquire_pipeline_lock(
            "stale_runner", past_time, timeout_seconds=60
        )
        assert lock1 is True

        # New runner can override stale lock
        current_time = datetime.now(timezone.utc)
        lock2 = pipeline.acquire_pipeline_lock(
            "fresh_runner", current_time, timeout_seconds=60
        )
        assert lock2 is True

        # Cleanup
        pipeline.release_pipeline_lock("fresh_runner")
        core.close_pool()

    def test_concurrent_lock_attempts(self, test_db_url, mock_config):
        """Concurrent lock attempts must be serialized."""
        core = DbCore(test_db_url, mock_config)
        pipeline = PipelineDataAccess(core)

        results = []
        current_time = datetime.now(timezone.utc)

        def try_acquire(runner_id):
            """Thread worker to attempt lock acquisition."""
            success = pipeline.acquire_pipeline_lock(
                runner_id, current_time, timeout_seconds=60
            )
            results.append((runner_id, success))
            if success:
                time.sleep(0.1)  # Hold lock briefly
                pipeline.release_pipeline_lock(runner_id)

        # Launch multiple threads
        threads = []
        for i in range(5):
            t = threading.Thread(target=try_acquire, args=(f"runner_{i}",))
            threads.append(t)
            t.start()

        # Wait for all to complete
        for t in threads:
            t.join()

        # Exactly one should succeed
        successes = [r for r in results if r[1] is True]
        assert len(successes) == 1, f"Expected 1 success, got {len(successes)}"

        # Cleanup
        core.close_pool()


class TestConnectionPooling:
    """Test: Only one pool is created."""

    @pytest.mark.skip(reason="DatabaseHandler facade has been removed")
    def test_single_pool_in_facade(self, test_db_url, mock_config):
        """DEPRECATED: Facade must create only one connection pool."""
        # This test is no longer relevant since DatabaseHandler has been removed
        pass

    @pytest.mark.skip(reason="DatabaseHandler facade has been removed")
    def test_metrics_propagation(self, test_db_url, mock_config):
        """DEPRECATED: Metrics should propagate to all services."""
        # This test is no longer relevant since DatabaseHandler has been removed
        pass


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
