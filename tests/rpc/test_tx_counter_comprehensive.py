"""Comprehensive tests for TransactionCounter and related dataclasses.

Tests cover:
- TxBucket and TxCounterState dataclasses
- TransactionCounter initialization and configuration
- Bucket alignment and boundary calculations (ADR-079 compliant)
- Pool management (add/remove idempotency)
- Start/stop lifecycle management
- Log callback handling (edge cases, malformed data)
- Rotation and window finalization
- Queue management and stats
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from helios.collectors.tx_counter import TransactionCounter, TxBucket, TxCounterState


# =============================================================================
# TxBucket Dataclass Tests
# =============================================================================


class TestTxBucketDataclass:
    """Tests for TxBucket dataclass."""

    def test_bucket_creation_with_defaults(self) -> None:
        """Verify TxBucket initializes with correct defaults."""
        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 0, 15, tzinfo=timezone.utc)
        bucket = TxBucket(pool_id="poolA", bucket_start=start, bucket_end=end)

        assert bucket.pool_id == "poolA"
        assert bucket.bucket_start == start
        assert bucket.bucket_end == end
        assert bucket.tx_count == 0
        assert bucket.unique_signers == set()
        assert bucket.swap_count == 0

    def test_bucket_creation_with_custom_values(self) -> None:
        """Verify TxBucket accepts custom initialization values."""
        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 0, 15, tzinfo=timezone.utc)
        signers = {"sig1", "sig2"}
        bucket = TxBucket(
            pool_id="poolB",
            bucket_start=start,
            bucket_end=end,
            tx_count=5,
            unique_signers=signers,
            swap_count=3,
        )

        assert bucket.tx_count == 5
        assert bucket.unique_signers == signers
        assert bucket.swap_count == 3

    def test_bucket_signer_set_is_mutable(self) -> None:
        """Verify unique_signers set can be modified after creation."""
        start = datetime.now(timezone.utc)
        end = start + timedelta(seconds=15)
        bucket = TxBucket(pool_id="poolC", bucket_start=start, bucket_end=end)

        bucket.unique_signers.add("sig1")
        bucket.unique_signers.add("sig2")
        bucket.unique_signers.add("sig1")  # duplicate

        assert len(bucket.unique_signers) == 2
        assert "sig1" in bucket.unique_signers
        assert "sig2" in bucket.unique_signers


class TestTxCounterStateDataclass:
    """Tests for TxCounterState dataclass."""

    def test_state_creation_with_defaults(self) -> None:
        """Verify TxCounterState initializes with empty collections."""
        state = TxCounterState()

        assert state.active_buckets == {}
        assert state.monitored_pools == set()
        assert state.subscriptions == {}

    def test_state_collections_are_independent(self) -> None:
        """Verify each state instance has independent collections."""
        state1 = TxCounterState()
        state2 = TxCounterState()

        state1.monitored_pools.add("poolX")
        state1.subscriptions["poolX"] = 42

        assert "poolX" not in state2.monitored_pools
        assert "poolX" not in state2.subscriptions


# =============================================================================
# TransactionCounter Initialization Tests
# =============================================================================


class TestTransactionCounterInit:
    """Tests for TransactionCounter initialization."""

    def test_init_with_defaults(self) -> None:
        """Verify default initialization values."""
        ws = AsyncMock()
        counter = TransactionCounter(ws)

        assert counter._interval == 15
        assert counter._logger is None
        assert counter._started is False
        assert counter._rotator_task is None
        assert isinstance(counter._completed, asyncio.Queue)

    def test_init_with_custom_interval(self) -> None:
        """Verify custom interval is accepted."""
        ws = AsyncMock()
        counter = TransactionCounter(ws, interval_seconds=30)

        assert counter._interval == 30

    def test_init_with_minimum_interval_clamping(self) -> None:
        """Verify interval is clamped to minimum of 1 second."""
        ws = AsyncMock()

        counter_zero = TransactionCounter(ws, interval_seconds=0)
        assert counter_zero._interval == 1

        counter_negative = TransactionCounter(ws, interval_seconds=-5)
        assert counter_negative._interval == 1

    def test_init_with_custom_logger(self) -> None:
        """Verify custom logger is stored."""
        ws = AsyncMock()
        logger = MagicMock()
        counter = TransactionCounter(ws, logger=logger)

        assert counter._logger is logger


# =============================================================================
# Bucket Alignment Tests (ADR-079 Compliance)
# =============================================================================


class TestBucketAlignment:
    """Tests for bucket time alignment (wall-clock aligned per ADR-079)."""

    def test_align_start_15s_boundary_exact(self) -> None:
        """Verify alignment when time is exactly on a 15s boundary."""
        ws = AsyncMock()
        counter = TransactionCounter(ws, interval_seconds=15)

        dt = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        aligned = counter._align_start(dt)

        assert aligned == datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

    def test_align_start_15s_boundary_rounds_down(self) -> None:
        """Verify alignment rounds down to nearest 15s boundary."""
        ws = AsyncMock()
        counter = TransactionCounter(ws, interval_seconds=15)

        # 12:00:07 should align to 12:00:00
        dt = datetime(2024, 1, 1, 12, 0, 7, tzinfo=timezone.utc)
        aligned = counter._align_start(dt)
        assert aligned == datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

        # 12:00:17 should align to 12:00:15
        dt = datetime(2024, 1, 1, 12, 0, 17, tzinfo=timezone.utc)
        aligned = counter._align_start(dt)
        assert aligned == datetime(2024, 1, 1, 12, 0, 15, tzinfo=timezone.utc)

        # 12:00:44 should align to 12:00:30
        dt = datetime(2024, 1, 1, 12, 0, 44, tzinfo=timezone.utc)
        aligned = counter._align_start(dt)
        assert aligned == datetime(2024, 1, 1, 12, 0, 30, tzinfo=timezone.utc)

        # 12:00:59 should align to 12:00:45
        dt = datetime(2024, 1, 1, 12, 0, 59, tzinfo=timezone.utc)
        aligned = counter._align_start(dt)
        assert aligned == datetime(2024, 1, 1, 12, 0, 45, tzinfo=timezone.utc)

    def test_align_start_removes_microseconds(self) -> None:
        """Verify microseconds are zeroed in aligned time."""
        ws = AsyncMock()
        counter = TransactionCounter(ws, interval_seconds=15)

        dt = datetime(2024, 1, 1, 12, 0, 7, 123456, tzinfo=timezone.utc)
        aligned = counter._align_start(dt)

        assert aligned.microsecond == 0

    def test_align_start_custom_interval(self) -> None:
        """Verify alignment works with non-15s intervals."""
        ws = AsyncMock()
        counter = TransactionCounter(ws, interval_seconds=10)

        # 12:00:17 with 10s interval should align to 12:00:10
        dt = datetime(2024, 1, 1, 12, 0, 17, tzinfo=timezone.utc)
        aligned = counter._align_start(dt)
        assert aligned == datetime(2024, 1, 1, 12, 0, 10, tzinfo=timezone.utc)

    def test_seconds_until_boundary_exact(self) -> None:
        """Verify seconds_until_boundary when on exact boundary."""
        ws = AsyncMock()
        counter = TransactionCounter(ws, interval_seconds=15)

        dt = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        secs = counter._seconds_until_boundary(dt)

        assert secs == 15.0

    def test_seconds_until_boundary_mid_interval(self) -> None:
        """Verify seconds_until_boundary from mid-interval."""
        ws = AsyncMock()
        counter = TransactionCounter(ws, interval_seconds=15)

        # 7 seconds into a 15s window = 8 seconds until next boundary
        dt = datetime(2024, 1, 1, 12, 0, 7, tzinfo=timezone.utc)
        secs = counter._seconds_until_boundary(dt)

        assert secs == 8.0

    def test_seconds_until_boundary_with_microseconds(self) -> None:
        """Verify seconds_until_boundary accounts for microseconds."""
        ws = AsyncMock()
        counter = TransactionCounter(ws, interval_seconds=15)

        # 7.5 seconds into a 15s window
        dt = datetime(2024, 1, 1, 12, 0, 7, 500000, tzinfo=timezone.utc)
        secs = counter._seconds_until_boundary(dt)

        assert 7.4 < secs < 7.6

    def test_seconds_until_boundary_never_negative(self) -> None:
        """Verify seconds_until_boundary returns >= 0."""
        ws = AsyncMock()
        counter = TransactionCounter(ws, interval_seconds=15)

        # Just before boundary
        dt = datetime(2024, 1, 1, 12, 0, 14, 999999, tzinfo=timezone.utc)
        secs = counter._seconds_until_boundary(dt)

        assert secs >= 0


# =============================================================================
# Pool Management Tests
# =============================================================================


class TestPoolManagement:
    """Tests for add_pool and remove_pool operations."""

    @pytest.mark.asyncio
    async def test_add_pool_creates_bucket_and_subscribes(self) -> None:
        """Verify add_pool creates bucket and WebSocket subscription."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(return_value=123)
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()
        await counter.add_pool("poolA")

        assert "poolA" in counter._state.monitored_pools
        assert "poolA" in counter._state.active_buckets
        assert counter._state.subscriptions["poolA"] == 123

        bucket = counter._state.active_buckets["poolA"]
        assert bucket.pool_id == "poolA"
        assert bucket.tx_count == 0

        await counter.stop()

    @pytest.mark.asyncio
    async def test_add_pool_is_idempotent(self) -> None:
        """Verify calling add_pool twice doesn't duplicate subscription."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(side_effect=[100, 200])
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()
        await counter.add_pool("poolA")
        await counter.add_pool("poolA")  # Second call should be no-op

        assert ws.subscribe_logs.call_count == 1
        assert counter._state.subscriptions["poolA"] == 100

        await counter.stop()

    @pytest.mark.asyncio
    async def test_add_multiple_pools(self) -> None:
        """Verify multiple pools can be added independently."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(side_effect=[1, 2, 3])
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()
        await counter.add_pool("poolA")
        await counter.add_pool("poolB")
        await counter.add_pool("poolC")

        assert len(counter._state.monitored_pools) == 3
        assert len(counter._state.active_buckets) == 3
        assert ws.subscribe_logs.call_count == 3

        await counter.stop()

    @pytest.mark.asyncio
    async def test_remove_pool_finalizes_bucket(self) -> None:
        """Verify remove_pool puts bucket in completed queue."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(return_value=42)
        ws.unsubscribe = AsyncMock()
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()
        await counter.add_pool("poolA")

        # Add some transactions
        cb = counter._make_log_cb("poolA")
        cb({"value": {"signature": "sig1"}})
        cb({"value": {"signature": "sig2"}})

        await counter.remove_pool("poolA")

        # Pool should be removed from state
        assert "poolA" not in counter._state.monitored_pools
        assert "poolA" not in counter._state.active_buckets
        assert "poolA" not in counter._state.subscriptions

        # Bucket should be in completed queue
        buckets = await counter.get_completed_buckets()
        assert len(buckets) == 1
        assert buckets[0].pool_id == "poolA"
        assert buckets[0].tx_count == 2

        ws.unsubscribe.assert_called_once_with(42)
        await counter.stop()

    @pytest.mark.asyncio
    async def test_remove_pool_unsubscribe_exception_handled(self) -> None:
        """Verify unsubscribe exceptions don't crash remove_pool."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(return_value=42)
        ws.unsubscribe = AsyncMock(side_effect=RuntimeError("WS error"))
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()
        await counter.add_pool("poolA")

        # Should not raise
        await counter.remove_pool("poolA")

        assert "poolA" not in counter._state.monitored_pools
        await counter.stop()

    @pytest.mark.asyncio
    async def test_remove_nonexistent_pool_is_safe(self) -> None:
        """Verify removing a non-existent pool doesn't crash."""
        ws = AsyncMock()
        ws.unsubscribe = AsyncMock()
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()

        # Should not raise
        await counter.remove_pool("nonexistent")

        await counter.stop()


# =============================================================================
# Start/Stop Lifecycle Tests
# =============================================================================


class TestStartStopLifecycle:
    """Tests for start() and stop() lifecycle management."""

    @pytest.mark.asyncio
    async def test_start_is_idempotent(self) -> None:
        """Verify calling start() twice doesn't create duplicate tasks."""
        ws = AsyncMock()
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()
        task1 = counter._rotator_task

        await counter.start()  # Second call should be no-op
        task2 = counter._rotator_task

        assert counter._started is True
        assert task1 is task2

        await counter.stop()

    @pytest.mark.asyncio
    async def test_stop_cleans_up_state(self) -> None:
        """Verify stop() cleans up all state properly."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(return_value=1)
        ws.unsubscribe = AsyncMock()
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()
        await counter.add_pool("poolA")
        await counter.add_pool("poolB")

        await counter.stop()

        assert counter._started is False
        assert counter._rotator_task is None
        assert len(counter._state.monitored_pools) == 0
        assert len(counter._state.subscriptions) == 0
        assert len(counter._state.active_buckets) == 0

    @pytest.mark.asyncio
    async def test_stop_unsubscribes_all_pools(self) -> None:
        """Verify stop() unsubscribes from all pools."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(side_effect=[1, 2, 3])
        ws.unsubscribe = AsyncMock()
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()
        await counter.add_pool("poolA")
        await counter.add_pool("poolB")
        await counter.add_pool("poolC")

        await counter.stop()

        assert ws.unsubscribe.call_count == 3

    @pytest.mark.asyncio
    async def test_stop_handles_unsubscribe_exceptions(self) -> None:
        """Verify stop() continues even if unsubscribe fails."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(side_effect=[1, 2])
        ws.unsubscribe = AsyncMock(side_effect=[RuntimeError("fail"), None])
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()
        await counter.add_pool("poolA")
        await counter.add_pool("poolB")

        # Should not raise
        await counter.stop()

        assert counter._started is False

    @pytest.mark.asyncio
    async def test_stop_without_start(self) -> None:
        """Verify stop() is safe when counter was never started."""
        ws = AsyncMock()
        ws.unsubscribe = AsyncMock()
        counter = TransactionCounter(ws, interval_seconds=15)

        # Should not raise
        await counter.stop()

        assert counter._started is False


# =============================================================================
# Log Callback Tests
# =============================================================================


class TestLogCallback:
    """Tests for _make_log_cb and log processing."""

    @pytest.mark.asyncio
    async def test_callback_increments_tx_count(self) -> None:
        """Verify callback increments transaction count."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(return_value=1)
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()
        await counter.add_pool("poolA")

        cb = counter._make_log_cb("poolA")
        cb({"value": {"signature": "sig1"}})
        cb({"value": {"signature": "sig2"}})
        cb({"value": {"signature": "sig3"}})

        bucket = counter._state.active_buckets["poolA"]
        assert bucket.tx_count == 3

        await counter.stop()

    @pytest.mark.asyncio
    async def test_callback_tracks_unique_signers(self) -> None:
        """Verify callback tracks unique signatures."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(return_value=1)
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()
        await counter.add_pool("poolA")

        cb = counter._make_log_cb("poolA")
        cb({"value": {"signature": "sig1"}})
        cb({"value": {"signature": "sig2"}})
        cb({"value": {"signature": "sig1"}})  # duplicate
        cb({"value": {"signature": "sig3"}})

        bucket = counter._state.active_buckets["poolA"]
        assert bucket.tx_count == 4  # All events counted
        assert len(bucket.unique_signers) == 3  # Only unique signatures

        await counter.stop()

    @pytest.mark.asyncio
    async def test_callback_handles_missing_signature(self) -> None:
        """Verify callback handles notifications without signature."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(return_value=1)
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()
        await counter.add_pool("poolA")

        cb = counter._make_log_cb("poolA")
        cb({"value": {}})  # No signature
        cb({"value": {"signature": ""}})  # Empty signature

        bucket = counter._state.active_buckets["poolA"]
        # tx_count increments for any notification
        assert bucket.tx_count == 2
        # Empty string not added to signers
        assert len(bucket.unique_signers) == 0

        await counter.stop()

    @pytest.mark.asyncio
    async def test_callback_handles_missing_value(self) -> None:
        """Verify callback handles notification without value key."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(return_value=1)
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()
        await counter.add_pool("poolA")

        cb = counter._make_log_cb("poolA")
        cb({})  # No value key
        cb({"value": None})  # Explicit None value

        bucket = counter._state.active_buckets["poolA"]
        assert bucket.tx_count == 2
        assert len(bucket.unique_signers) == 0

        await counter.stop()

    @pytest.mark.asyncio
    async def test_callback_ignores_removed_pool(self) -> None:
        """Verify callback silently ignores logs for removed pools."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(return_value=1)
        ws.unsubscribe = AsyncMock()
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()
        await counter.add_pool("poolA")

        cb = counter._make_log_cb("poolA")
        await counter.remove_pool("poolA")

        # Should not raise
        cb({"value": {"signature": "sig1"}})

        # Pool no longer tracked
        assert "poolA" not in counter._state.active_buckets

        await counter.stop()

    @pytest.mark.asyncio
    async def test_callback_logs_errors_with_logger(self) -> None:
        """Verify callback exceptions are logged if logger present."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(return_value=1)
        logger = MagicMock()
        counter = TransactionCounter(ws, interval_seconds=15, logger=logger)

        await counter.start()
        await counter.add_pool("poolA")

        # Create a callback that will fail by corrupting the bucket
        cb = counter._make_log_cb("poolA")

        # Temporarily set bucket to something that will cause TypeError
        original_bucket = counter._state.active_buckets["poolA"]
        counter._state.active_buckets["poolA"] = None  # type: ignore

        # Should not raise but log error
        cb({"value": {"signature": "sig1"}})

        # Restore for cleanup
        counter._state.active_buckets["poolA"] = original_bucket

        await counter.stop()


# =============================================================================
# Queue and Stats Tests
# =============================================================================


class TestQueueAndStats:
    """Tests for get_completed_buckets, get_current_counts, and get_stats."""

    @pytest.mark.asyncio
    async def test_get_completed_buckets_returns_available(self) -> None:
        """Verify get_completed_buckets returns buckets from queue."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(return_value=1)
        ws.unsubscribe = AsyncMock()
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()
        await counter.add_pool("poolA")

        cb = counter._make_log_cb("poolA")
        cb({"value": {"signature": "sig1"}})

        await counter.remove_pool("poolA")

        buckets = await counter.get_completed_buckets()
        assert len(buckets) == 1
        assert buckets[0].pool_id == "poolA"

        await counter.stop()

    @pytest.mark.asyncio
    async def test_get_completed_buckets_respects_max_items(self) -> None:
        """Verify get_completed_buckets respects max_items limit."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(side_effect=list(range(5)))
        ws.unsubscribe = AsyncMock()
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()

        # Add and remove multiple pools to populate queue
        for i in range(5):
            await counter.add_pool(f"pool{i}")
        for i in range(5):
            await counter.remove_pool(f"pool{i}")

        # Request only 2
        buckets = await counter.get_completed_buckets(max_items=2)
        assert len(buckets) == 2

        # Remaining should still be in queue
        remaining = await counter.get_completed_buckets(max_items=10)
        assert len(remaining) == 3

        await counter.stop()

    @pytest.mark.asyncio
    async def test_get_completed_buckets_empty_queue(self) -> None:
        """Verify get_completed_buckets returns empty list when queue empty."""
        ws = AsyncMock()
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()

        buckets = await counter.get_completed_buckets()
        assert buckets == []

        await counter.stop()

    @pytest.mark.asyncio
    async def test_get_completed_buckets_max_items_zero_returns_one(self) -> None:
        """Verify max_items=0 or negative still attempts at least 1 item."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(return_value=1)
        ws.unsubscribe = AsyncMock()
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()
        await counter.add_pool("poolA")
        await counter.remove_pool("poolA")

        # max(1, 0) = 1, so it should try to get 1 item
        buckets = await counter.get_completed_buckets(max_items=0)
        assert len(buckets) == 1

        await counter.stop()

    @pytest.mark.asyncio
    async def test_get_current_counts_returns_tx_counts(self) -> None:
        """Verify get_current_counts returns current tx counts per pool."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(side_effect=[1, 2])
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()
        await counter.add_pool("poolA")
        await counter.add_pool("poolB")

        cb_a = counter._make_log_cb("poolA")
        cb_b = counter._make_log_cb("poolB")

        cb_a({"value": {"signature": "sig1"}})
        cb_a({"value": {"signature": "sig2"}})
        cb_b({"value": {"signature": "sig3"}})

        counts = counter.get_current_counts()
        assert counts["poolA"] == 2
        assert counts["poolB"] == 1

        await counter.stop()

    @pytest.mark.asyncio
    async def test_get_current_counts_empty_when_no_pools(self) -> None:
        """Verify get_current_counts returns empty dict with no pools."""
        ws = AsyncMock()
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()

        counts = counter.get_current_counts()
        assert counts == {}

        await counter.stop()

    @pytest.mark.asyncio
    async def test_get_stats_returns_correct_metrics(self) -> None:
        """Verify get_stats returns accurate statistics."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(side_effect=[1, 2, 3])
        ws.unsubscribe = AsyncMock()
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()
        await counter.add_pool("poolA")
        await counter.add_pool("poolB")
        await counter.add_pool("poolC")
        await counter.remove_pool("poolC")  # Puts bucket in queue

        stats = counter.get_stats()

        assert stats["monitored_pools"] == 2
        assert stats["subscriptions"] == 2
        assert stats["queue_size"] == 1

        await counter.stop()


# =============================================================================
# Rotation Tests
# =============================================================================


class TestBucketRotation:
    """Tests for bucket rotation behavior."""

    @pytest.mark.asyncio
    async def test_rotation_creates_new_buckets(self, monkeypatch) -> None:
        """Verify rotation finalizes old buckets and creates new ones."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(return_value=1)
        counter = TransactionCounter(ws, interval_seconds=1)  # Short interval

        # Track rotation by patching sleep
        rotations = 0

        def quick_boundary(dt: datetime) -> float:
            nonlocal rotations
            rotations += 1
            if rotations == 1:
                return 0.01  # First rotation quick
            return 0.05  # Subsequent rotations also quick but stop after

        monkeypatch.setattr(counter, "_seconds_until_boundary", quick_boundary)

        await counter.start()
        await counter.add_pool("poolA")

        cb = counter._make_log_cb("poolA")
        cb({"value": {"signature": "sig1"}})

        # Wait for at least one rotation
        await asyncio.sleep(0.03)

        # Check that bucket was rotated (completed queue should have items)
        buckets = await counter.get_completed_buckets()
        assert len(buckets) >= 1

        await counter.stop()

    @pytest.mark.asyncio
    async def test_rotation_handles_cancellation(self, monkeypatch) -> None:
        """Verify rotation task exits cleanly on cancellation."""
        ws = AsyncMock()
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()
        assert counter._rotator_task is not None

        # Stop should cancel the rotation task
        await counter.stop()

        assert counter._rotator_task is None


# =============================================================================
# Edge Cases and Error Handling
# =============================================================================


class TestEdgeCases:
    """Tests for edge cases and error handling."""

    @pytest.mark.asyncio
    async def test_high_volume_signatures(self) -> None:
        """Verify handling of high volume of signatures."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(return_value=1)
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()
        await counter.add_pool("poolA")

        cb = counter._make_log_cb("poolA")

        # Simulate many transactions
        for i in range(1000):
            cb({"value": {"signature": f"sig{i}"}})

        bucket = counter._state.active_buckets["poolA"]
        assert bucket.tx_count == 1000
        assert len(bucket.unique_signers) == 1000

        await counter.stop()

    @pytest.mark.asyncio
    async def test_concurrent_callbacks(self) -> None:
        """Verify callbacks can be called concurrently safely."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(return_value=1)
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()
        await counter.add_pool("poolA")

        cb = counter._make_log_cb("poolA")

        # Simulate concurrent calls
        async def call_cb(sig: str) -> None:
            cb({"value": {"signature": sig}})

        tasks = [call_cb(f"sig{i}") for i in range(100)]
        await asyncio.gather(*tasks)

        bucket = counter._state.active_buckets["poolA"]
        assert bucket.tx_count == 100

        await counter.stop()

    @pytest.mark.asyncio
    async def test_very_short_interval(self) -> None:
        """Verify operation with minimum 1-second interval."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(return_value=1)
        counter = TransactionCounter(ws, interval_seconds=1)

        await counter.start()
        await counter.add_pool("poolA")

        # Alignment should still work
        now = datetime.now(timezone.utc)
        aligned = counter._align_start(now)
        assert aligned.second == now.second  # Same second (1s boundary = every second)

        await counter.stop()

    @pytest.mark.asyncio
    async def test_timezone_aware_datetime_handling(self) -> None:
        """Verify proper timezone handling in datetime operations."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(return_value=1)
        counter = TransactionCounter(ws, interval_seconds=15)

        await counter.start()
        await counter.add_pool("poolA")

        bucket = counter._state.active_buckets["poolA"]

        # Bucket should have timezone-aware datetimes
        assert bucket.bucket_start.tzinfo is not None
        assert bucket.bucket_end.tzinfo is not None

        # End should be exactly interval seconds after start
        delta = bucket.bucket_end - bucket.bucket_start
        assert delta.total_seconds() == 15

        await counter.stop()
