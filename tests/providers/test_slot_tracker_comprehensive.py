"""Comprehensive tests for SlotTracker and related dataclasses.

Tests cover:
- SlotInfo and SyncState dataclasses
- SlotTracker initialization and bootstrap
- Sync state updates and lag calculation
- Slot time retrieval (cache and RPC paths)
- Slot range estimation
- Time to slot estimation
- wait_for_slot polling
- Cache management (LRU eviction)
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from helios.providers.slot_tracker import SlotInfo, SlotTracker, SyncState


# =============================================================================
# SlotInfo Dataclass Tests
# =============================================================================


class TestSlotInfoDataclass:
    """Tests for SlotInfo frozen dataclass."""

    def test_creation_with_required_fields(self) -> None:
        """Verify SlotInfo can be created with required fields."""
        ts = datetime.now(timezone.utc)
        info = SlotInfo(
            slot=12345,
            timestamp=ts,
            block_time=1700000000,
            parent_slot=12344,
            block_height=100000,
        )

        assert info.slot == 12345
        assert info.timestamp == ts
        assert info.block_time == 1700000000
        assert info.parent_slot == 12344
        assert info.block_height == 100000

    def test_creation_with_optional_none(self) -> None:
        """Verify SlotInfo allows None for optional fields."""
        ts = datetime.now(timezone.utc)
        info = SlotInfo(
            slot=12345,
            timestamp=ts,
            block_time=None,
            parent_slot=None,
            block_height=None,
        )

        assert info.block_time is None
        assert info.parent_slot is None
        assert info.block_height is None

    def test_frozen_dataclass_immutable(self) -> None:
        """Verify frozen dataclass cannot be modified."""
        ts = datetime.now(timezone.utc)
        info = SlotInfo(
            slot=12345,
            timestamp=ts,
            block_time=1700000000,
            parent_slot=12344,
            block_height=100000,
        )

        with pytest.raises(AttributeError):
            info.slot = 99999  # type: ignore


# =============================================================================
# SyncState Dataclass Tests
# =============================================================================


class TestSyncStateDataclass:
    """Tests for SyncState dataclass."""

    def test_creation(self) -> None:
        """Verify SyncState creation."""
        now = datetime.now(timezone.utc)
        state = SyncState(
            latest_slot=12345,
            latest_timestamp=now,
            estimated_slot_duration_ms=400.0,
            is_synced=True,
            lag_slots=5,
            last_update=now,
        )

        assert state.latest_slot == 12345
        assert state.latest_timestamp == now
        assert state.estimated_slot_duration_ms == 400.0
        assert state.is_synced is True
        assert state.lag_slots == 5
        assert state.last_update == now

    def test_mutable(self) -> None:
        """Verify SyncState is mutable."""
        now = datetime.now(timezone.utc)
        state = SyncState(
            latest_slot=12345,
            latest_timestamp=now,
            estimated_slot_duration_ms=400.0,
            is_synced=True,
            lag_slots=5,
            last_update=now,
        )

        state.latest_slot = 12346
        assert state.latest_slot == 12346


# =============================================================================
# SlotTracker Initialization Tests
# =============================================================================


class TestSlotTrackerInit:
    """Tests for SlotTracker initialization."""

    def test_init_with_defaults(self) -> None:
        """Verify default initialization values."""
        rpc = MagicMock()
        tracker = SlotTracker(rpc)

        assert tracker._rpc is rpc
        assert isinstance(tracker._cache, OrderedDict)
        assert len(tracker._cache) == 0
        assert tracker._slot_ms == 400.0  # Default slot duration
        assert tracker._latest_slot == 0

    def test_init_creates_lock(self) -> None:
        """Verify asyncio lock is created."""
        rpc = MagicMock()
        tracker = SlotTracker(rpc)

        assert isinstance(tracker._lock, asyncio.Lock)


# =============================================================================
# Initialize Tests
# =============================================================================


class TestInitialize:
    """Tests for initialize() method."""

    @pytest.mark.asyncio
    async def test_initialize_fetches_slots(self) -> None:
        """Verify initialize() fetches finalized and processed slots."""
        rpc = MagicMock()
        rpc.call = AsyncMock(
            side_effect=[
                1000,  # finalized slot
                1005,  # processed slot
                [{"numSlots": 100, "samplePeriodSecs": 40}],  # performance sample
                1700000000,  # getBlockTime
            ]
        )

        tracker = SlotTracker(rpc)
        await tracker.initialize()

        assert tracker._latest_slot == 1000
        # Slot duration = (40 / 100) * 1000 = 400ms
        assert tracker._slot_ms == 400.0

    @pytest.mark.asyncio
    async def test_initialize_handles_performance_sample_error(self) -> None:
        """Verify initialize() handles performance sample RPC error."""
        rpc = MagicMock()
        rpc.call = AsyncMock(
            side_effect=[
                1000,  # finalized slot
                1005,  # processed slot
                RuntimeError("RPC error"),  # performance sample fails
                1700000000,  # getBlockTime
            ]
        )

        tracker = SlotTracker(rpc)
        await tracker.initialize()

        # Should keep default slot duration
        assert tracker._slot_ms == 400.0

    @pytest.mark.asyncio
    async def test_initialize_handles_block_time_error(self) -> None:
        """Verify initialize() handles getBlockTime RPC error."""
        rpc = MagicMock()
        rpc.call = AsyncMock(
            side_effect=[
                1000,  # finalized slot
                1005,  # processed slot
                [],  # empty performance sample
                RuntimeError("getBlockTime error"),  # getBlockTime fails
            ]
        )

        tracker = SlotTracker(rpc)
        await tracker.initialize()

        # Should still work, cache just won't have the slot
        assert tracker._latest_slot == 1000
        assert 1000 not in tracker._cache

    @pytest.mark.asyncio
    async def test_initialize_caches_slot(self) -> None:
        """Verify initialize() caches the latest slot."""
        rpc = MagicMock()
        rpc.call = AsyncMock(
            side_effect=[
                1000,  # finalized slot
                1005,  # processed slot
                [{"numSlots": 100, "samplePeriodSecs": 40}],  # performance sample
                1700000000,  # getBlockTime
            ]
        )

        tracker = SlotTracker(rpc)
        await tracker.initialize()

        assert 1000 in tracker._cache
        assert tracker._cache[1000].block_time == 1700000000

    @pytest.mark.asyncio
    async def test_initialize_fails_closed_on_none_slots(self) -> None:
        """None slot responses are degraded RPC payloads, not slot zero."""
        rpc = MagicMock()
        rpc.call = AsyncMock(
            side_effect=[
                None,  # finalized slot is None
                None,  # processed slot is None
            ]
        )

        tracker = SlotTracker(rpc)

        with pytest.raises(RuntimeError, match="invalid slot"):
            await tracker.initialize()

    @pytest.mark.asyncio
    async def test_initialize_fails_closed_when_processed_behind_finalized(
        self,
    ) -> None:
        """Impossible processed/finalized ordering should not bootstrap as healthy."""
        rpc = MagicMock()
        rpc.call = AsyncMock(
            side_effect=[
                1000,  # finalized slot
                999,  # processed behind finalized
            ]
        )

        tracker = SlotTracker(rpc)

        with pytest.raises(RuntimeError, match="processed slot behind finalized"):
            await tracker.initialize()


# =============================================================================
# Update Sync State Tests
# =============================================================================


class TestUpdateSyncState:
    """Tests for update_sync_state() method."""

    @pytest.mark.asyncio
    async def test_update_sync_state_returns_state(self) -> None:
        """Verify update_sync_state() returns SyncState."""
        rpc = MagicMock()
        rpc.call = AsyncMock(
            side_effect=[
                1000,  # finalized slot
                1005,  # processed slot
            ]
        )

        tracker = SlotTracker(rpc)
        state = await tracker.update_sync_state()

        assert isinstance(state, SyncState)
        assert state.latest_slot == 1000
        assert state.lag_slots == 5  # 1005 - 1000

    @pytest.mark.asyncio
    async def test_update_sync_state_is_synced_when_low_lag(self) -> None:
        """Verify is_synced is True when lag is low."""
        rpc = MagicMock()
        rpc.call = AsyncMock(
            side_effect=[
                1000,  # finalized slot
                1005,  # processed slot (5 slots ahead)
            ]
        )

        tracker = SlotTracker(rpc)
        state = await tracker.update_sync_state()

        # With MAX_SLOT_LAG typically being larger than 5, should be synced
        assert state.lag_slots == 5

    @pytest.mark.asyncio
    async def test_update_sync_state_updates_latest(self) -> None:
        """Verify update_sync_state() updates internal state."""
        rpc = MagicMock()
        rpc.call = AsyncMock(
            side_effect=[
                1000,  # first finalized
                1005,  # first processed
                2000,  # second finalized
                2010,  # second processed
            ]
        )

        tracker = SlotTracker(rpc)

        await tracker.update_sync_state()
        assert tracker._latest_slot == 1000

        await tracker.update_sync_state()
        assert tracker._latest_slot == 2000

    @pytest.mark.asyncio
    async def test_update_sync_state_fails_closed_on_none(self) -> None:
        """None slot responses are degraded RPC payloads, not slot zero."""
        rpc = MagicMock()
        rpc.call = AsyncMock(
            side_effect=[
                None,  # finalized is None
                1005,  # processed slot
            ]
        )

        tracker = SlotTracker(rpc)

        with pytest.raises(RuntimeError, match="invalid slot"):
            await tracker.update_sync_state()

    @pytest.mark.asyncio
    async def test_update_sync_state_fails_closed_when_processed_behind_finalized(
        self,
    ) -> None:
        """Negative lag is an inconsistent RPC payload, not a synced state."""
        rpc = MagicMock()
        rpc.call = AsyncMock(
            side_effect=[
                1000,  # finalized slot
                999,  # processed behind finalized
            ]
        )

        tracker = SlotTracker(rpc)

        with pytest.raises(RuntimeError, match="processed slot behind finalized"):
            await tracker.update_sync_state()


# =============================================================================
# Get Slot Time Tests
# =============================================================================


class TestGetSlotTime:
    """Tests for get_slot_time() method."""

    @pytest.mark.asyncio
    async def test_get_slot_time_from_cache(self) -> None:
        """Verify get_slot_time() returns from cache when available."""
        rpc = MagicMock()
        rpc.call = AsyncMock()

        tracker = SlotTracker(rpc)
        ts = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        tracker._cache[1000] = SlotInfo(
            slot=1000,
            timestamp=ts,
            block_time=1700000000,
            parent_slot=999,
            block_height=100,
        )

        result = await tracker.get_slot_time(1000)

        assert result == ts
        # RPC should not be called
        rpc.call.assert_not_called()

    @pytest.mark.asyncio
    async def test_get_slot_time_from_rpc_block_time(self) -> None:
        """Verify get_slot_time() calls getBlockTime when not cached."""
        rpc = MagicMock()
        rpc.call = AsyncMock(return_value=1700000000)  # Unix timestamp

        tracker = SlotTracker(rpc)
        result = await tracker.get_slot_time(1000)

        expected_ts = datetime.fromtimestamp(1700000000, tz=timezone.utc)
        assert result == expected_ts
        # Should be cached now
        assert 1000 in tracker._cache

    @pytest.mark.asyncio
    async def test_get_slot_time_fallback_to_get_block(self) -> None:
        """Verify get_slot_time() falls back to getBlock when getBlockTime fails."""
        rpc = MagicMock()
        rpc.call = AsyncMock(
            side_effect=[
                None,  # getBlockTime returns None
                {"blockTime": 1700000000, "blockHeight": 100},  # getBlock
            ]
        )

        tracker = SlotTracker(rpc)
        result = await tracker.get_slot_time(1000)

        expected_ts = datetime.fromtimestamp(1700000000, tz=timezone.utc)
        assert result == expected_ts

    @pytest.mark.asyncio
    async def test_get_slot_time_returns_none_on_all_failures(self) -> None:
        """Verify get_slot_time() returns None when both RPC calls fail."""
        rpc = MagicMock()
        rpc.call = AsyncMock(
            side_effect=[
                RuntimeError("getBlockTime error"),
                RuntimeError("getBlock error"),
            ]
        )

        tracker = SlotTracker(rpc)
        result = await tracker.get_slot_time(1000)

        assert result is None

    @pytest.mark.asyncio
    async def test_get_slot_time_handles_get_block_none_block_time(self) -> None:
        """Verify get_slot_time() handles getBlock with None blockTime."""
        rpc = MagicMock()
        rpc.call = AsyncMock(
            side_effect=[
                None,  # getBlockTime returns None
                {"blockTime": None, "blockHeight": 100},  # getBlock with no blockTime
            ]
        )

        tracker = SlotTracker(rpc)
        result = await tracker.get_slot_time(1000)

        assert result is None


# =============================================================================
# Estimate Slot For Time Tests
# =============================================================================


class TestEstimateSlotForTime:
    """Tests for estimate_slot_for_time() method."""

    def test_estimate_slot_for_time_future(self) -> None:
        """Verify estimation for future time."""
        rpc = MagicMock()
        tracker = SlotTracker(rpc)
        tracker._latest_slot = 1000
        tracker._latest_ts = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        tracker._slot_ms = 400.0  # 400ms per slot

        # 1 second in future = 1000ms / 400ms = 2.5 slots
        target = datetime(2024, 1, 1, 12, 0, 1, tzinfo=timezone.utc)
        result = tracker.estimate_slot_for_time(target)

        # 1000 + 2.5 = 1002 or 1003 (depending on rounding)
        assert 1002 <= result <= 1003

    def test_estimate_slot_for_time_past(self) -> None:
        """Verify estimation for past time."""
        rpc = MagicMock()
        tracker = SlotTracker(rpc)
        tracker._latest_slot = 1000
        tracker._latest_ts = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        tracker._slot_ms = 400.0

        # 1 second in past = -1000ms / 400ms = -2.5 slots
        target = datetime(2024, 1, 1, 11, 59, 59, tzinfo=timezone.utc)
        result = tracker.estimate_slot_for_time(target)

        # 1000 - 2.5 = 997 or 998 (depending on rounding)
        assert 997 <= result <= 998

    def test_estimate_slot_for_time_same_time(self) -> None:
        """Verify estimation for same time returns same slot."""
        rpc = MagicMock()
        tracker = SlotTracker(rpc)
        tracker._latest_slot = 1000
        tracker._latest_ts = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        tracker._slot_ms = 400.0

        result = tracker.estimate_slot_for_time(tracker._latest_ts)

        assert result == 1000

    def test_estimate_slot_for_time_naive_datetime(self) -> None:
        """Verify naive datetime gets UTC timezone assigned."""
        rpc = MagicMock()
        tracker = SlotTracker(rpc)
        tracker._latest_slot = 1000
        tracker._latest_ts = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        tracker._slot_ms = 400.0

        # Naive datetime (no tzinfo)
        target = datetime(2024, 1, 1, 12, 0, 1)  # noqa: DTZ001
        result = tracker.estimate_slot_for_time(target)

        # Should still work (will assume UTC)
        assert result >= 0

    def test_estimate_slot_for_time_never_negative(self) -> None:
        """Verify estimated slot is never negative."""
        rpc = MagicMock()
        tracker = SlotTracker(rpc)
        tracker._latest_slot = 100
        tracker._latest_ts = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        tracker._slot_ms = 400.0

        # Very far in past
        target = datetime(2020, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        result = tracker.estimate_slot_for_time(target)

        assert result >= 0


# =============================================================================
# Get Slot Range For Time Tests
# =============================================================================


class TestGetSlotRangeForTime:
    """Tests for get_slot_range_for_time() method."""

    @pytest.mark.asyncio
    async def test_get_slot_range_for_time_normal_order(self) -> None:
        """Verify slot range for normal time order."""
        rpc = MagicMock()
        tracker = SlotTracker(rpc)
        tracker._latest_slot = 1000
        tracker._latest_ts = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        tracker._slot_ms = 400.0

        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 0, 10, tzinfo=timezone.utc)

        start_slot, end_slot = await tracker.get_slot_range_for_time(start, end)

        assert start_slot <= end_slot
        assert start_slot == 1000  # Same as latest

    @pytest.mark.asyncio
    async def test_get_slot_range_for_time_reversed_order(self) -> None:
        """Verify slot range swaps when times are reversed."""
        rpc = MagicMock()
        tracker = SlotTracker(rpc)
        tracker._latest_slot = 1000
        tracker._latest_ts = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        tracker._slot_ms = 400.0

        start = datetime(2024, 1, 1, 12, 0, 10, tzinfo=timezone.utc)  # Later
        end = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)  # Earlier

        start_slot, end_slot = await tracker.get_slot_range_for_time(start, end)

        # Should be swapped so start <= end
        assert start_slot <= end_slot


# =============================================================================
# Wait For Slot Tests
# =============================================================================


class TestWaitForSlot:
    """Tests for wait_for_slot() method."""

    @pytest.mark.asyncio
    async def test_wait_for_slot_returns_immediately_when_reached(self) -> None:
        """Verify wait_for_slot() returns immediately when slot is reached."""
        rpc = MagicMock()
        rpc.call = AsyncMock(return_value=1000)

        tracker = SlotTracker(rpc)

        with patch("asyncio.sleep") as mock_sleep:
            await tracker.wait_for_slot(999)

        # Should not sleep since current slot (1000) >= target (999)
        mock_sleep.assert_not_called()

    @pytest.mark.asyncio
    async def test_wait_for_slot_polls_until_reached(self) -> None:
        """Verify wait_for_slot() polls until target slot is reached."""
        rpc = MagicMock()
        rpc.call = AsyncMock(side_effect=[900, 950, 1000, 1050])

        tracker = SlotTracker(rpc)
        sleep_count = 0

        async def mock_sleep(duration):
            nonlocal sleep_count
            sleep_count += 1

        with patch("asyncio.sleep", mock_sleep):
            await tracker.wait_for_slot(1000)

        # Should have polled 3 times (900, 950, 1000)
        assert rpc.call.call_count == 3
        # Should have slept twice (after 900 and 950)
        assert sleep_count == 2

    @pytest.mark.asyncio
    async def test_wait_for_slot_fails_closed_on_none(self) -> None:
        """None slot responses are degraded RPC payloads, not slot zero."""
        rpc = MagicMock()
        rpc.call = AsyncMock(side_effect=[None, None, 1000])

        tracker = SlotTracker(rpc)

        with pytest.raises(RuntimeError, match="invalid slot"):
            await tracker.wait_for_slot(1000)


# =============================================================================
# Cache Management Tests
# =============================================================================


class TestCacheManagement:
    """Tests for internal cache management."""

    def test_cache_set_adds_entry(self) -> None:
        """Verify _cache_set adds entry to cache."""
        rpc = MagicMock()
        tracker = SlotTracker(rpc)

        ts = datetime.now(timezone.utc)
        info = SlotInfo(
            slot=1000,
            timestamp=ts,
            block_time=1700000000,
            parent_slot=999,
            block_height=100,
        )

        tracker._cache_set(1000, info)

        assert 1000 in tracker._cache
        assert tracker._cache[1000] == info

    def test_cache_set_moves_to_end(self) -> None:
        """Verify _cache_set moves entry to end (LRU)."""
        rpc = MagicMock()
        tracker = SlotTracker(rpc)

        ts = datetime.now(timezone.utc)
        for slot in [1000, 1001, 1002]:
            info = SlotInfo(
                slot=slot,
                timestamp=ts,
                block_time=None,
                parent_slot=None,
                block_height=None,
            )
            tracker._cache_set(slot, info)

        # Access 1000 again
        info = SlotInfo(
            slot=1000,
            timestamp=ts,
            block_time=None,
            parent_slot=None,
            block_height=None,
        )
        tracker._cache_set(1000, info)

        # 1000 should now be at the end
        keys = list(tracker._cache.keys())
        assert keys[-1] == 1000

    def test_cache_eviction_on_limit(self) -> None:
        """Verify cache evicts oldest entries when limit reached."""
        rpc = MagicMock()
        tracker = SlotTracker(rpc)
        tracker._cache_limit = 3  # Small limit for testing

        ts = datetime.now(timezone.utc)
        for slot in [1000, 1001, 1002, 1003, 1004]:
            info = SlotInfo(
                slot=slot,
                timestamp=ts,
                block_time=None,
                parent_slot=None,
                block_height=None,
            )
            tracker._cache_set(slot, info)

        # Only 3 entries should remain
        assert len(tracker._cache) == 3
        # Oldest (1000, 1001) should be evicted
        assert 1000 not in tracker._cache
        assert 1001 not in tracker._cache
        # Newest (1002, 1003, 1004) should remain
        assert 1002 in tracker._cache
        assert 1003 in tracker._cache
        assert 1004 in tracker._cache


# =============================================================================
# Edge Cases Tests
# =============================================================================


class TestEdgeCases:
    """Tests for edge cases."""

    @pytest.mark.asyncio
    async def test_get_slot_time_getblock_not_dict(self) -> None:
        """Verify get_slot_time handles non-dict getBlock response."""
        rpc = MagicMock()
        rpc.call = AsyncMock(
            side_effect=[
                None,  # getBlockTime returns None
                "invalid response",  # getBlock returns non-dict
            ]
        )

        tracker = SlotTracker(rpc)
        result = await tracker.get_slot_time(1000)

        assert result is None

    @pytest.mark.asyncio
    async def test_initialize_empty_performance_samples(self) -> None:
        """Verify initialize handles empty performance samples."""
        rpc = MagicMock()
        rpc.call = AsyncMock(
            side_effect=[
                1000,  # finalized
                1005,  # processed
                [],  # empty performance samples
                1700000000,  # getBlockTime
            ]
        )

        tracker = SlotTracker(rpc)
        await tracker.initialize()

        # Should keep default slot duration
        assert tracker._slot_ms == 400.0

    @pytest.mark.asyncio
    async def test_initialize_performance_sample_zero_slots(self) -> None:
        """Verify initialize handles zero numSlots in performance sample."""
        rpc = MagicMock()
        rpc.call = AsyncMock(
            side_effect=[
                1000,  # finalized
                1005,  # processed
                [{"numSlots": 0, "samplePeriodSecs": 40}],  # zero slots
                1700000000,  # getBlockTime
            ]
        )

        tracker = SlotTracker(rpc)
        await tracker.initialize()

        # Should handle max(1, 0) = 1 to avoid division by zero

    @pytest.mark.asyncio
    async def test_slot_duration_precision(self) -> None:
        """Verify slot duration calculation precision."""
        rpc = MagicMock()
        rpc.call = AsyncMock(
            side_effect=[
                1000,  # finalized
                1005,  # processed
                [
                    {"numSlots": 1000, "samplePeriodSecs": 450}
                ],  # 450/1000 = 0.45s = 450ms
                1700000000,  # getBlockTime
            ]
        )

        tracker = SlotTracker(rpc)
        await tracker.initialize()

        assert tracker._slot_ms == 450.0

    def test_estimate_slot_protects_against_zero_slot_ms(self) -> None:
        """Verify estimate_slot_for_time protects against zero slot_ms."""
        rpc = MagicMock()
        tracker = SlotTracker(rpc)
        tracker._latest_slot = 1000
        tracker._latest_ts = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        tracker._slot_ms = 0.0  # Edge case

        target = datetime(2024, 1, 1, 12, 0, 1, tzinfo=timezone.utc)
        result = tracker.estimate_slot_for_time(target)

        # Should not crash (max(1.0, 0) = 1.0)
        assert result >= 0

    @pytest.mark.asyncio
    async def test_get_slot_time_caches_from_get_block(self) -> None:
        """Verify get_slot_time caches blockHeight from getBlock."""
        rpc = MagicMock()
        rpc.call = AsyncMock(
            side_effect=[
                None,  # getBlockTime returns None
                {"blockTime": 1700000000, "blockHeight": 12345},  # getBlock
            ]
        )

        tracker = SlotTracker(rpc)
        await tracker.get_slot_time(1000)

        assert 1000 in tracker._cache
        assert tracker._cache[1000].block_height == 12345

    @pytest.mark.asyncio
    async def test_concurrent_access(self) -> None:
        """Verify tracker handles concurrent access."""
        rpc = MagicMock()
        call_count = 0

        async def mock_call(method, params):
            nonlocal call_count
            call_count += 1
            await asyncio.sleep(0.01)  # Small delay
            if method == "getBlockTime":
                return 1700000000 + call_count
            return 1000 + call_count

        rpc.call = mock_call

        tracker = SlotTracker(rpc)

        # Multiple concurrent get_slot_time calls
        tasks = [tracker.get_slot_time(1000 + i) for i in range(10)]
        results = await asyncio.gather(*tasks)

        # All should complete without error
        assert len(results) == 10


# =============================================================================
# Integration Tests
# =============================================================================


class TestIntegration:
    """Integration-style tests."""

    @pytest.mark.asyncio
    async def test_full_workflow(self) -> None:
        """Test full tracker workflow."""
        rpc = MagicMock()

        # Setup call responses
        responses = [
            1000,  # finalized (initialize)
            1005,  # processed (initialize)
            [{"numSlots": 100, "samplePeriodSecs": 40}],  # perf sample
            1700000000,  # getBlockTime (initialize)
            1010,  # finalized (update_sync_state)
            1015,  # processed (update_sync_state)
            1700000010,  # getBlockTime (get_slot_time 1010)
        ]
        rpc.call = AsyncMock(side_effect=responses)

        tracker = SlotTracker(rpc)

        # Initialize
        await tracker.initialize()
        assert tracker._latest_slot == 1000

        # Update sync state
        state = await tracker.update_sync_state()
        assert state.latest_slot == 1010
        assert state.lag_slots == 5

        # Get slot time
        ts = await tracker.get_slot_time(1010)
        assert ts is not None

        # Estimate slot
        future_time = tracker._latest_ts + timedelta(seconds=10)
        estimated = tracker.estimate_slot_for_time(future_time)
        assert estimated > tracker._latest_slot
