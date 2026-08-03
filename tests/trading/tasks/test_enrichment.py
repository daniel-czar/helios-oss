"""
Comprehensive test suite for PositionEnrichmentTask.

Tests the background task that enriches open positions with exit targets
from predictions_outbox.
"""

import asyncio
from decimal import Decimal
from unittest.mock import AsyncMock, Mock, patch

import pytest

from helios.constants import (
    ENRICHMENT_TASK_BATCH_SIZE,
    EXIT_BUCKET_TO_TARGET_MULTIPLE_MAP,
)
from helios.trading.tasks.enrichment import PositionEnrichmentTask

# Import fixtures from conftest


@pytest.fixture
def mock_registry():
    """Mock OpenPositionRegistry for enrichment tests."""
    registry = AsyncMock()
    registry.enrich_position = AsyncMock(return_value=True)
    registry.get_position = AsyncMock(return_value=None)
    return registry


@pytest.fixture
def mock_enrichment_metrics(mock_metrics):
    """Extend mock_metrics with enrichment-specific methods."""
    mock_metrics.increment_critical_errors = AsyncMock()
    mock_metrics.increment_positions_enriched = AsyncMock()
    return mock_metrics


@pytest.fixture
def mock_positions_needing_enrichment():
    """Mock positions that need enrichment."""
    return [
        {"id": 1, "pool_address": "pool_A"},
        {"id": 2, "pool_address": "pool_B"},
        {"id": 3, "pool_address": "pool_C"},
    ]


@pytest.fixture
def mock_predictions_with_exit():
    """Mock predictions with exit buckets."""
    return {
        "pool_A": {"exit_bucket": 1},  # Maps to 1.5x target
        "pool_B": {"exit_bucket": 2},  # Maps to 2.0x target
        "pool_C": None,  # No exit prediction yet
    }


@pytest.fixture
def enrichment_task(
    mock_app_config, mock_db_core, mock_registry, mock_enrichment_metrics
):
    """Create PositionEnrichmentTask instance."""
    shutdown_event = asyncio.Event()
    task = PositionEnrichmentTask(
        config=mock_app_config,
        db_core=mock_db_core,
        registry=mock_registry,
        metrics=mock_enrichment_metrics,
        shutdown_event=shutdown_event,
    )
    return task


class TestPositionEnrichmentTaskInit:
    """Test PositionEnrichmentTask initialization."""

    def test_init_with_defaults(
        self, mock_app_config, mock_db_core, mock_registry, mock_enrichment_metrics
    ):
        """Test initialization with default values."""
        task = PositionEnrichmentTask(
            config=mock_app_config,
            db_core=mock_db_core,
            registry=mock_registry,
            metrics=mock_enrichment_metrics,
        )

        assert task.config == mock_app_config
        assert task.db_core == mock_db_core
        assert task.registry == mock_registry
        assert task.metrics == mock_enrichment_metrics
        assert task.shutdown_event is not None
        assert task.running is False

    def test_init_with_shutdown_event(
        self, mock_app_config, mock_db_core, mock_registry, mock_enrichment_metrics
    ):
        """Test initialization with custom shutdown event."""
        custom_event = asyncio.Event()
        task = PositionEnrichmentTask(
            config=mock_app_config,
            db_core=mock_db_core,
            registry=mock_registry,
            metrics=mock_enrichment_metrics,
            shutdown_event=custom_event,
        )

        assert task.shutdown_event == custom_event


class TestPositionEnrichmentBatchProcessing:
    """Test batch processing of positions needing enrichment."""

    @pytest.mark.asyncio
    async def test_process_batch_with_enrichable_positions(
        self,
        enrichment_task,
        mock_db_core,
        mock_registry,
        mock_positions_needing_enrichment,
        mock_predictions_with_exit,
    ):
        """Test processing positions that can be enriched with exit targets."""
        # Setup mock database responses
        mock_db_core._execute_query_async = AsyncMock()

        # First call returns positions needing enrichment
        mock_db_core._execute_query_async.side_effect = [
            # Positions query
            mock_positions_needing_enrichment,
            # Prediction for pool_A
            {"exit_bucket": 1},
            # Prediction for pool_B
            {"exit_bucket": 2},
            # Prediction for pool_C (no exit yet)
            None,
        ]

        # Execute batch processing
        await enrichment_task._process_batch()

        # Verify database queries
        assert (
            mock_db_core._execute_query_async.call_count == 4
        )  # 1 for positions, 3 for predictions

        # Verify positions were enriched
        assert mock_registry.enrich_position.call_count == 2  # Only pool_A and pool_B

        # Check enrichment calls with correct target multiples
        calls = mock_registry.enrich_position.call_args_list

        # First position (pool_A with exit_bucket=1)
        assert calls[0][0][0] == 1  # position_id
        assert calls[0][0][1]["exit_bucket"] == 1
        assert calls[0][0][1]["target_multiple"] == Decimal(
            str(EXIT_BUCKET_TO_TARGET_MULTIPLE_MAP.get("1"))
        )

        # Second position (pool_B with exit_bucket=2)
        assert calls[1][0][0] == 2  # position_id
        assert calls[1][0][1]["exit_bucket"] == 2
        assert calls[1][0][1]["target_multiple"] == Decimal(
            str(EXIT_BUCKET_TO_TARGET_MULTIPLE_MAP.get("2"))
        )

    @pytest.mark.asyncio
    async def test_process_batch_with_no_positions(self, enrichment_task, mock_db_core):
        """Test processing when no positions need enrichment."""
        # Setup mock to return empty list
        mock_db_core._execute_query_async = AsyncMock(return_value=[])

        # Execute batch processing
        await enrichment_task._process_batch()

        # Verify only one query was made (for positions)
        mock_db_core._execute_query_async.assert_called_once()

    @pytest.mark.asyncio
    async def test_process_batch_with_no_exit_predictions(
        self,
        enrichment_task,
        mock_db_core,
        mock_registry,
        mock_positions_needing_enrichment,
    ):
        """Test processing when no exit predictions are available."""
        # Setup mock database responses
        mock_db_core._execute_query_async = AsyncMock()
        mock_db_core._execute_query_async.side_effect = [
            # Positions query
            mock_positions_needing_enrichment,
            # All predictions return None (no exit buckets)
            None,
            None,
            None,
        ]

        # Execute batch processing
        await enrichment_task._process_batch()

        # Verify no enrichments were made
        mock_registry.enrich_position.assert_not_called()

    @pytest.mark.asyncio
    async def test_process_batch_respects_batch_size(
        self, enrichment_task, mock_db_core
    ):
        """Test that batch processing respects ENRICHMENT_TASK_BATCH_SIZE."""
        # Setup mock
        mock_db_core._execute_query_async = AsyncMock(return_value=[])

        # Execute batch processing
        await enrichment_task._process_batch()

        # Verify the query included the batch size limit
        query_call = mock_db_core._execute_query_async.call_args[0][0]
        assert f"LIMIT {ENRICHMENT_TASK_BATCH_SIZE}" in query_call

    @pytest.mark.asyncio
    async def test_process_batch_handles_invalid_exit_bucket(
        self, enrichment_task, mock_db_core, mock_registry
    ):
        """Test handling of exit_bucket values not in the mapping."""
        # Setup mock database responses
        mock_db_core._execute_query_async = AsyncMock()
        mock_db_core._execute_query_async.side_effect = [
            # One position
            [{"id": 1, "pool_address": "pool_X"}],
            # Prediction with invalid exit_bucket
            {"exit_bucket": 999},  # Not in EXIT_BUCKET_TO_TARGET_MULTIPLE_MAP
        ]

        # Execute batch processing
        await enrichment_task._process_batch()

        # Verify no enrichment was made for invalid bucket
        mock_registry.enrich_position.assert_not_called()

    @pytest.mark.asyncio
    async def test_process_batch_uses_transaction(self, enrichment_task, mock_db_core):
        """Test that batch processing uses database transaction."""
        # Setup mock
        mock_db_core._execute_query_async = AsyncMock(return_value=[])

        # Execute batch processing
        await enrichment_task._process_batch()

        # Verify transaction was used
        mock_db_core.transaction_session.assert_called_once()

    @pytest.mark.asyncio
    async def test_process_batch_continues_after_single_position_enrich_failure(
        self,
        enrichment_task,
        mock_db_core,
        mock_registry,
    ):
        """One broken enrichment should not prevent later positions from being enriched."""
        mock_db_core._execute_query_async = AsyncMock()
        mock_db_core._execute_query_async.side_effect = [
            [
                {"id": 1, "pool_address": "pool_poison"},
                {"id": 2, "pool_address": "pool_safe"},
            ],
            {"exit_bucket": 1},
            {"exit_bucket": 2},
        ]

        mock_registry.enrich_position = AsyncMock(
            side_effect=[RuntimeError("db write failed"), True]
        )

        await enrichment_task._process_batch()

        assert mock_registry.enrich_position.await_count == 2
        second_call = mock_registry.enrich_position.await_args_list[1]
        assert second_call.args[0] == 2
        assert second_call.args[1]["exit_bucket"] == 2
        assert second_call.args[1]["target_multiple"] == Decimal(
            str(EXIT_BUCKET_TO_TARGET_MULTIPLE_MAP.get("2"))
        )

    @pytest.mark.asyncio
    async def test_process_batch_false_result_logger_failure_is_best_effort(
        self, enrichment_task, mock_db_core, mock_registry
    ):
        """A broken warning/error logger must not stop later enrichments."""
        mock_db_core._execute_query_async = AsyncMock()
        mock_db_core._execute_query_async.side_effect = [
            [
                {"id": 1, "pool_address": "pool_warn"},
                {"id": 2, "pool_address": "pool_safe"},
            ],
            {"exit_bucket": 1},
            {"exit_bucket": 2},
        ]
        mock_registry.enrich_position = AsyncMock(side_effect=[False, True])
        enrichment_task.logger.warning = Mock(side_effect=RuntimeError("warn log down"))
        enrichment_task.logger.error = Mock(side_effect=RuntimeError("error log down"))

        await enrichment_task._process_batch()

        assert mock_registry.enrich_position.await_count == 2
        second_call = mock_registry.enrich_position.await_args_list[1]
        assert second_call.args[0] == 2

    @pytest.mark.asyncio
    async def test_process_batch_exception_logger_failure_is_best_effort(
        self, enrichment_task, mock_db_core, mock_registry
    ):
        """A broken error logger must not stop later enrichments after an exception."""
        mock_db_core._execute_query_async = AsyncMock()
        mock_db_core._execute_query_async.side_effect = [
            [
                {"id": 1, "pool_address": "pool_boom"},
                {"id": 2, "pool_address": "pool_safe"},
            ],
            {"exit_bucket": 1},
            {"exit_bucket": 2},
        ]
        mock_registry.enrich_position = AsyncMock(
            side_effect=[RuntimeError("db write failed"), True]
        )
        enrichment_task.logger.error = Mock(side_effect=RuntimeError("error log down"))

        await enrichment_task._process_batch()

        assert mock_registry.enrich_position.await_count == 2
        second_call = mock_registry.enrich_position.await_args_list[1]
        assert second_call.args[0] == 2


class TestPositionEnrichmentTaskRunLoop:
    """Test the main run loop of PositionEnrichmentTask."""

    @pytest.mark.asyncio
    async def test_run_processes_batches_periodically(
        self, enrichment_task, mock_db_core
    ):
        """Test that run loop processes batches periodically."""
        # Setup mock
        mock_db_core._execute_query_async = AsyncMock(return_value=[])

        # Run task for a limited time
        async def run_and_stop():
            # Let it run for 2 iterations then stop
            await asyncio.sleep(0.1)
            enrichment_task.stop()
            enrichment_task.shutdown_event.set()

        # Run task with auto-stop
        run_task = asyncio.create_task(enrichment_task.run())
        stop_task = asyncio.create_task(run_and_stop())

        await asyncio.gather(run_task, stop_task)

        # Verify _process_batch was called
        assert mock_db_core._execute_query_async.called

    @pytest.mark.asyncio
    async def test_run_handles_errors_gracefully(
        self, enrichment_task, mock_db_core, mock_enrichment_metrics
    ):
        """Test that run loop handles errors and continues."""
        # Setup mock to raise error once, then succeed
        mock_db_core._execute_query_async = AsyncMock()
        mock_db_core._execute_query_async.side_effect = [
            Exception("Database error"),
            [],  # Success on second attempt
        ]

        # Run task for a limited time
        async def run_and_stop():
            await asyncio.sleep(6)  # Wait for error + recovery sleep
            enrichment_task.stop()
            enrichment_task.shutdown_event.set()

        # Run task with auto-stop
        with patch("asyncio.sleep", new=AsyncMock()):  # Speed up test
            run_task = asyncio.create_task(enrichment_task.run())
            stop_task = asyncio.create_task(run_and_stop())

            await asyncio.gather(run_task, stop_task)

        # Verify error was tracked
        mock_enrichment_metrics.increment_critical_errors.assert_called_with(
            "enrichment_error"
        )

    @pytest.mark.asyncio
    async def test_run_metric_failure_is_best_effort(
        self, enrichment_task, mock_db_core, mock_enrichment_metrics
    ):
        """Metric failures must not crash the enrichment loop before backoff."""
        mock_db_core._execute_query_async = AsyncMock(side_effect=RuntimeError("boom"))
        mock_enrichment_metrics.increment_critical_errors = AsyncMock(
            side_effect=RuntimeError("metric down")
        )

        async def _sleep_and_stop(_: float) -> None:
            enrichment_task.stop()
            enrichment_task.shutdown_event.set()

        with patch(
            "asyncio.sleep", new=AsyncMock(side_effect=_sleep_and_stop)
        ) as sleep_mock:
            await asyncio.wait_for(enrichment_task.run(), timeout=1.0)

        mock_enrichment_metrics.increment_critical_errors.assert_awaited_once_with(
            "enrichment_error"
        )
        sleep_mock.assert_awaited()

    @pytest.mark.asyncio
    async def test_run_error_logger_failure_is_best_effort(
        self, enrichment_task, mock_db_core, mock_enrichment_metrics
    ):
        """A broken error logger must not bypass metric increment or backoff."""
        mock_db_core._execute_query_async = AsyncMock(side_effect=RuntimeError("boom"))
        enrichment_task.logger.error = Mock(side_effect=RuntimeError("error log down"))

        async def _sleep_and_stop(_: float) -> None:
            enrichment_task.stop()
            enrichment_task.shutdown_event.set()

        with patch(
            "asyncio.sleep", new=AsyncMock(side_effect=_sleep_and_stop)
        ) as sleep_mock:
            await asyncio.wait_for(enrichment_task.run(), timeout=1.0)

        mock_enrichment_metrics.increment_critical_errors.assert_awaited_once_with(
            "enrichment_error"
        )
        sleep_mock.assert_awaited()

    @pytest.mark.asyncio
    async def test_run_respects_shutdown_event(self, enrichment_task, mock_db_core):
        """Test that run loop stops when shutdown event is set."""
        # Setup mock to avoid errors
        mock_db_core._execute_query_async = AsyncMock(return_value=[])

        # Set shutdown event immediately
        enrichment_task.shutdown_event.set()

        # Run should exit quickly
        await enrichment_task.run()

        # Verify task stopped
        assert enrichment_task.shutdown_event.is_set()

    @pytest.mark.asyncio
    async def test_run_uses_interruptible_sleep(self, enrichment_task, mock_db_core):
        """Test that sleep can be interrupted by shutdown event."""
        # Setup mock
        mock_db_core._execute_query_async = AsyncMock(return_value=[])

        # Start the task
        run_task = asyncio.create_task(enrichment_task.run())

        # Let it process one batch
        await asyncio.sleep(0.1)

        # Signal shutdown during sleep
        enrichment_task.shutdown_event.set()

        # Task should exit quickly (not wait full ENRICHMENT_TASK_SLEEP_SECONDS)
        await asyncio.wait_for(run_task, timeout=1.0)

        # Verify shutdown event is set (task exited due to shutdown)
        assert enrichment_task.shutdown_event.is_set()


class TestPositionEnrichmentTaskLifecycle:
    """Test lifecycle management of PositionEnrichmentTask."""

    def test_stop_sets_running_flag(self, enrichment_task):
        """Test that stop() sets the running flag to False."""
        enrichment_task.running = True
        enrichment_task.stop()
        assert enrichment_task.running is False

    @pytest.mark.asyncio
    async def test_task_logs_startup_and_shutdown(self, enrichment_task, mock_db_core):
        """Test that task logs startup and shutdown messages."""
        # Setup mock
        mock_db_core._execute_query_async = AsyncMock(return_value=[])

        with patch.object(enrichment_task, "logger") as mock_logger:
            # Run and stop quickly
            enrichment_task.shutdown_event.set()
            await enrichment_task.run()

            # Verify logging
            mock_logger.info.assert_any_call("PositionEnrichmentTask started")
            mock_logger.info.assert_any_call(
                "PositionEnrichmentTask shutting down gracefully"
            )

    @pytest.mark.asyncio
    async def test_run_startup_and_shutdown_logger_failure_is_best_effort(
        self, enrichment_task, mock_db_core
    ):
        """Broken startup/shutdown logging must not crash a no-op run."""
        mock_db_core._execute_query_async = AsyncMock(return_value=[])
        enrichment_task.logger.info = Mock(side_effect=RuntimeError("info log down"))
        enrichment_task.shutdown_event.set()

        await enrichment_task.run()


class TestPositionEnrichmentIntegration:
    """Integration tests for PositionEnrichmentTask with realistic scenarios."""

    @pytest.mark.asyncio
    async def test_enrichment_with_realistic_exit_buckets(
        self, enrichment_task, mock_db_core, mock_registry
    ):
        """Test enrichment with realistic exit bucket values from constants."""
        # Setup positions and predictions
        positions = [
            {"id": 1, "pool_address": "pool_bucket_0"},
            {"id": 2, "pool_address": "pool_bucket_1"},
            {"id": 3, "pool_address": "pool_bucket_2"},
        ]

        mock_db_core._execute_query_async = AsyncMock()
        mock_db_core._execute_query_async.side_effect = [
            positions,
            {"exit_bucket": 0},  # Low confidence = 20x moonshot
            {"exit_bucket": 1},  # Medium confidence = 4x
            {"exit_bucket": 2},  # High confidence = 8x
        ]

        # Execute batch processing
        await enrichment_task._process_batch()

        # Verify all positions were enriched with correct multiples
        assert mock_registry.enrich_position.call_count == 3

        # Verify each enrichment used the correct mapping
        for i, call in enumerate(mock_registry.enrich_position.call_args_list):
            bucket = i  # 0, 1, 2
            expected_multiple = EXIT_BUCKET_TO_TARGET_MULTIPLE_MAP.get(str(bucket))

            assert call[0][1]["exit_bucket"] == bucket
            assert call[0][1]["target_multiple"] == Decimal(str(expected_multiple))

    @pytest.mark.asyncio
    async def test_concurrent_enrichment_safety(
        self, mock_app_config, mock_db_core, mock_registry, mock_enrichment_metrics
    ):
        """Test that multiple enrichment tasks can run safely."""
        # Create multiple tasks
        tasks = []
        for _ in range(3):
            task = PositionEnrichmentTask(
                config=mock_app_config,
                db_core=mock_db_core,
                registry=mock_registry,
                metrics=mock_enrichment_metrics,
            )
            tasks.append(task)

        # Setup mock to return different positions for each call
        mock_db_core._execute_query_async = AsyncMock()
        mock_db_core._execute_query_async.side_effect = [
            [{"id": 1, "pool_address": "pool_1"}],
            {"exit_bucket": 0},  # Valid bucket
            [{"id": 2, "pool_address": "pool_2"}],
            {"exit_bucket": 1},  # Valid bucket
            [{"id": 3, "pool_address": "pool_3"}],
            {"exit_bucket": 2},  # Valid bucket
        ]

        # Process batches concurrently
        await asyncio.gather(*[task._process_batch() for task in tasks])

        # Verify all enrichments were made
        assert mock_registry.enrich_position.call_count == 3
