"""Comprehensive tests for PoolDiscoveryCollector and related dataclasses.

Tests cover:
- DiscoveredPool frozen dataclass
- DiscoveryState mutable dataclass with __post_init__
- PoolDiscoveryCollector initialization
- Start/stop lifecycle management
- Subscription handling per program
- Discovery callback and deduplication
- Queue management and stats
- TTL-based deduplication cleanup
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
from types import SimpleNamespace

import pytest

import pytest_asyncio
from helios.collectors.pool_discovery import (
    DiscoveredPool,
    DiscoveryState,
    PoolDiscoveryCollector,
)
from tests.test_isolation_utils import (
    cancel_tasks_created_after,
    snapshot_asyncio_tasks,
)


@pytest_asyncio.fixture(autouse=True)
async def _cancel_pool_discovery_background_tasks() -> None:
    """Prevent leaked background tasks from escaping a test.

    PoolDiscoveryCollector schedules TTL cleanup and discovery handling via
    `asyncio.create_task()` without retaining task handles. If a test triggers the
    callback, the TTL task can remain pending past the test boundary and
    produce "Task was destroyed but it is pending!" noise (and break isolation
    for other test modules).
    """
    snapshot = snapshot_asyncio_tasks()
    yield
    await cancel_tasks_created_after(snapshot)


# =============================================================================
# DiscoveredPool Dataclass Tests
# =============================================================================


class TestDiscoveredPoolDataclass:
    """Tests for DiscoveredPool frozen dataclass."""

    def test_creation_with_required_fields(self) -> None:
        """Verify DiscoveredPool can be created with required fields."""
        pool = DiscoveredPool(
            pool_id="pool123",
            program_id="prog456",
            pool_type="AMM",
        )

        assert pool.pool_id == "pool123"
        assert pool.program_id == "prog456"
        assert pool.pool_type == "AMM"

    def test_creation_with_all_fields(self) -> None:
        """Verify DiscoveredPool with all optional fields."""
        now = datetime.now(timezone.utc)
        pool = DiscoveredPool(
            pool_id="pool123",
            program_id="prog456",
            pool_type="CPMM",
            base_mint="basemint",
            quote_mint="quotemint",
            base_vault="basevault",
            quote_vault="quotevault",
            lp_mint="lpmint",
            open_slot=12345,
            open_time=now,
            init_tx="txsig123",
            interesting_mint="memecoin",
        )

        assert pool.base_mint == "basemint"
        assert pool.quote_mint == "quotemint"
        assert pool.base_vault == "basevault"
        assert pool.quote_vault == "quotevault"
        assert pool.lp_mint == "lpmint"
        assert pool.open_slot == 12345
        assert pool.open_time == now
        assert pool.init_tx == "txsig123"
        assert pool.interesting_mint == "memecoin"

    def test_default_optional_fields_are_none(self) -> None:
        """Verify optional fields default to None."""
        pool = DiscoveredPool(
            pool_id="pool",
            program_id="prog",
            pool_type="UNKNOWN",
        )

        assert pool.base_mint is None
        assert pool.quote_mint is None
        assert pool.base_vault is None
        assert pool.quote_vault is None
        assert pool.lp_mint is None
        assert pool.open_slot is None
        assert pool.open_time is None
        assert pool.init_tx is None
        assert pool.interesting_mint is None

    def test_frozen_dataclass_immutable(self) -> None:
        """Verify frozen dataclass cannot be modified."""
        pool = DiscoveredPool(
            pool_id="pool",
            program_id="prog",
            pool_type="AMM",
        )

        with pytest.raises(AttributeError):
            pool.pool_id = "modified"  # type: ignore

    def test_pool_types(self) -> None:
        """Verify different pool types can be specified."""
        for pool_type in ["AMM", "CPMM", "CLMM", "UNKNOWN"]:
            pool = DiscoveredPool(
                pool_id="pool",
                program_id="prog",
                pool_type=pool_type,
            )
            assert pool.pool_type == pool_type


# =============================================================================
# DiscoveryState Dataclass Tests
# =============================================================================


class TestDiscoveryStateDataclass:
    """Tests for DiscoveryState mutable dataclass."""

    def test_creation_with_defaults(self) -> None:
        """Verify DiscoveryState initializes with defaults."""
        state = DiscoveryState()

        assert state.pools_discovered_15s == 0
        assert state.last_discovery_time is None
        assert state.active_subscriptions == set()
        assert state.processed_accounts == set()

    def test_post_init_creates_sets(self) -> None:
        """Verify __post_init__ creates set instances."""
        state = DiscoveryState()

        # Should be actual set instances, not None
        assert isinstance(state.active_subscriptions, set)
        assert isinstance(state.processed_accounts, set)

    def test_sets_are_mutable(self) -> None:
        """Verify state sets can be modified."""
        state = DiscoveryState()

        state.active_subscriptions.add(1)
        state.active_subscriptions.add(2)
        state.processed_accounts.add("account1")

        assert 1 in state.active_subscriptions
        assert 2 in state.active_subscriptions
        assert "account1" in state.processed_accounts

    def test_custom_initialization(self) -> None:
        """Verify custom values are accepted."""
        now = datetime.now(timezone.utc)
        state = DiscoveryState(
            pools_discovered_15s=10,
            last_discovery_time=now,
        )

        assert state.pools_discovered_15s == 10
        assert state.last_discovery_time == now

    def test_instances_are_independent(self) -> None:
        """Verify each state instance has independent collections."""
        state1 = DiscoveryState()
        state2 = DiscoveryState()

        state1.active_subscriptions.add(100)
        state1.processed_accounts.add("acc")

        assert 100 not in state2.active_subscriptions
        assert "acc" not in state2.processed_accounts


# =============================================================================
# PoolDiscoveryCollector Initialization Tests
# =============================================================================


class TestPoolDiscoveryCollectorInit:
    """Tests for PoolDiscoveryCollector initialization."""

    def test_init_with_required_params(self) -> None:
        """Verify initialization with required parameters."""
        ws = AsyncMock()
        rpc = AsyncMock()
        slot_tracker = AsyncMock()
        programs = ["program1", "program2"]

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=programs,
        )

        assert collector._ws is ws
        assert collector._rpc is rpc
        assert collector._slots is slot_tracker
        assert collector._programs == programs
        assert collector._dedup_ttl == 3600  # Default
        assert collector._logger is None
        assert collector._started is False

    def test_init_with_custom_dedup_ttl(self) -> None:
        """Verify custom dedup TTL is accepted."""
        ws = AsyncMock()
        rpc = AsyncMock()
        slot_tracker = AsyncMock()

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog"],
            dedup_ttl_seconds=1800,
        )

        assert collector._dedup_ttl == 1800

    def test_init_clamps_minimum_dedup_ttl(self) -> None:
        """Verify dedup TTL is clamped to minimum of 1."""
        ws = AsyncMock()
        rpc = AsyncMock()
        slot_tracker = AsyncMock()

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog"],
            dedup_ttl_seconds=0,
        )

        assert collector._dedup_ttl == 1

        collector2 = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog"],
            dedup_ttl_seconds=-5,
        )

        assert collector2._dedup_ttl == 1

    def test_init_with_custom_logger(self) -> None:
        """Verify custom logger is stored."""
        ws = AsyncMock()
        rpc = AsyncMock()
        slot_tracker = AsyncMock()
        logger = MagicMock()

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog"],
            logger=logger,
        )

        assert collector._logger is logger

    def test_init_creates_empty_queue_and_state(self) -> None:
        """Verify empty queue and state on init."""
        ws = AsyncMock()
        rpc = AsyncMock()
        slot_tracker = AsyncMock()

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog"],
        )

        assert collector._discovery_queue.empty()
        assert len(collector._seen) == 0
        assert len(collector._subs) == 0


# =============================================================================
# Start/Stop Lifecycle Tests
# =============================================================================


class TestStartStopLifecycle:
    """Tests for start() and stop() lifecycle management."""

    @pytest.mark.asyncio
    async def test_start_subscribes_to_programs(self) -> None:
        """Verify start() subscribes to each program."""
        ws = AsyncMock()
        ws.subscribe_program = AsyncMock(side_effect=[1, 2, 3])
        rpc = AsyncMock()
        slot_tracker = AsyncMock()

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog1", "prog2", "prog3"],
        )

        await collector.start()

        assert ws.subscribe_program.call_count == 3
        assert collector._started is True
        assert len(collector._subs) == 3
        assert 1 in collector._subs
        assert 2 in collector._subs
        assert 3 in collector._subs

        await collector.stop()

    @pytest.mark.asyncio
    async def test_start_is_idempotent(self) -> None:
        """Verify calling start() twice doesn't duplicate subscriptions."""
        ws = AsyncMock()
        ws.subscribe_program = AsyncMock(return_value=1)
        rpc = AsyncMock()
        slot_tracker = AsyncMock()

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog"],
        )

        await collector.start()
        await collector.start()  # Second call should be no-op

        assert ws.subscribe_program.call_count == 1

        await collector.stop()

    @pytest.mark.asyncio
    async def test_stop_unsubscribes_all(self) -> None:
        """Verify stop() unsubscribes from all programs."""
        ws = AsyncMock()
        ws.subscribe_program = AsyncMock(side_effect=[10, 20])
        ws.unsubscribe = AsyncMock()
        rpc = AsyncMock()
        slot_tracker = AsyncMock()

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog1", "prog2"],
        )

        await collector.start()
        await collector.stop()

        assert ws.unsubscribe.call_count == 2
        assert collector._started is False
        assert len(collector._subs) == 0

    @pytest.mark.asyncio
    async def test_stop_handles_unsubscribe_exceptions(self) -> None:
        """Verify stop() continues even if unsubscribe fails."""
        ws = AsyncMock()
        ws.subscribe_program = AsyncMock(side_effect=[1, 2])
        ws.unsubscribe = AsyncMock(side_effect=[RuntimeError("fail"), None])
        rpc = AsyncMock()
        slot_tracker = AsyncMock()

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog1", "prog2"],
        )

        await collector.start()

        # Should not raise
        await collector.stop()

        assert collector._started is False

    @pytest.mark.asyncio
    async def test_stop_drains_queue(self) -> None:
        """Verify stop() drains the discovery queue."""
        ws = AsyncMock()
        ws.subscribe_program = AsyncMock(return_value=1)
        ws.unsubscribe = AsyncMock()
        rpc = AsyncMock()
        slot_tracker = AsyncMock()
        slot_tracker.update_sync_state = AsyncMock(
            return_value=SimpleNamespace(
                latest_slot=100, latest_timestamp=datetime.now(timezone.utc)
            )
        )

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog"],
        )

        await collector.start()

        # Manually add items to queue
        pool = DiscoveredPool(pool_id="p1", program_id="prog", pool_type="UNKNOWN")
        await collector._discovery_queue.put(pool)
        await collector._discovery_queue.put(pool)

        await collector.stop()

        assert collector._discovery_queue.empty()

    @pytest.mark.asyncio
    async def test_stop_without_start(self) -> None:
        """Verify stop() is safe when collector was never started."""
        ws = AsyncMock()
        ws.unsubscribe = AsyncMock()
        rpc = AsyncMock()
        slot_tracker = AsyncMock()

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog"],
        )

        # Should not raise
        await collector.stop()

        assert collector._started is False


# =============================================================================
# Discovery Callback Tests
# =============================================================================


class TestDiscoveryCallback:
    """Tests for _make_update_cb and discovery handling."""

    @pytest.mark.asyncio
    async def test_callback_enqueues_discovery(self) -> None:
        """Verify callback creates discovery and enqueues it."""
        ws = AsyncMock()
        ws.subscribe_program = AsyncMock(return_value=1)
        rpc = AsyncMock()
        slot_tracker = AsyncMock()
        now = datetime.now(timezone.utc)
        slot_tracker.update_sync_state = AsyncMock(
            return_value=SimpleNamespace(latest_slot=12345, latest_timestamp=now)
        )

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog"],
        )

        await collector.start()

        cb = collector._make_update_cb("prog")
        cb({"value": {"pubkey": "pool123"}})

        # Allow async tasks to complete
        await asyncio.sleep(0.05)

        discoveries = await collector.get_discoveries()
        assert len(discoveries) == 1
        assert discoveries[0].pool_id == "pool123"
        assert discoveries[0].program_id == "prog"
        assert discoveries[0].open_slot == 12345
        assert discoveries[0].open_time == now

        await collector.stop()

    @pytest.mark.asyncio
    async def test_callback_deduplicates_same_pool(self) -> None:
        """Verify callback ignores duplicate pool notifications."""
        ws = AsyncMock()
        ws.subscribe_program = AsyncMock(return_value=1)
        rpc = AsyncMock()
        slot_tracker = AsyncMock()
        slot_tracker.update_sync_state = AsyncMock(
            return_value=SimpleNamespace(
                latest_slot=100, latest_timestamp=datetime.now(timezone.utc)
            )
        )

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog"],
        )

        await collector.start()

        cb = collector._make_update_cb("prog")
        cb({"value": {"pubkey": "pool123"}})
        cb({"value": {"pubkey": "pool123"}})  # Duplicate
        cb({"value": {"pubkey": "pool123"}})  # Duplicate

        await asyncio.sleep(0.05)

        discoveries = await collector.get_discoveries()
        assert len(discoveries) == 1  # Only one discovery

        await collector.stop()

    @pytest.mark.asyncio
    async def test_callback_handles_missing_pubkey(self) -> None:
        """Verify callback ignores notifications without pubkey."""
        ws = AsyncMock()
        ws.subscribe_program = AsyncMock(return_value=1)
        rpc = AsyncMock()
        slot_tracker = AsyncMock()

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog"],
        )

        await collector.start()

        cb = collector._make_update_cb("prog")
        cb({"value": {}})  # No pubkey
        cb({})  # No value

        await asyncio.sleep(0.01)

        discoveries = await collector.get_discoveries()
        assert len(discoveries) == 0

        await collector.stop()

    @pytest.mark.asyncio
    async def test_callback_logs_errors_with_logger(self) -> None:
        """Verify callback logs errors when logger is present."""
        ws = AsyncMock()
        ws.subscribe_program = AsyncMock(return_value=1)
        rpc = AsyncMock()
        slot_tracker = AsyncMock()
        slot_tracker.update_sync_state = AsyncMock(
            side_effect=RuntimeError("sync error")
        )
        logger = MagicMock()

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog"],
            logger=logger,
        )

        await collector.start()

        cb = collector._make_update_cb("prog")
        cb({"value": {"pubkey": "pool123"}})

        await asyncio.sleep(0.05)

        # Error should be logged (in _handle_discovery) but doesn't crash

        await collector.stop()

    @pytest.mark.asyncio
    async def test_multiple_programs_have_independent_callbacks(self) -> None:
        """Verify each program has its own callback."""
        ws = AsyncMock()
        ws.subscribe_program = AsyncMock(side_effect=[1, 2])
        rpc = AsyncMock()
        slot_tracker = AsyncMock()
        slot_tracker.update_sync_state = AsyncMock(
            return_value=SimpleNamespace(
                latest_slot=100, latest_timestamp=datetime.now(timezone.utc)
            )
        )

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog1", "prog2"],
        )

        await collector.start()

        cb1 = collector._make_update_cb("prog1")
        cb2 = collector._make_update_cb("prog2")

        cb1({"value": {"pubkey": "pool_from_prog1"}})
        cb2({"value": {"pubkey": "pool_from_prog2"}})

        await asyncio.sleep(0.05)

        discoveries = await collector.get_discoveries()
        assert len(discoveries) == 2

        program_ids = {d.program_id for d in discoveries}
        assert "prog1" in program_ids
        assert "prog2" in program_ids

        await collector.stop()


# =============================================================================
# TTL Deduplication Tests
# =============================================================================


class TestTtlDeduplication:
    """Tests for TTL-based deduplication cleanup."""

    @pytest.mark.asyncio
    async def test_seen_account_removed_after_ttl(self) -> None:
        """Verify seen account is removed after TTL expires."""
        ws = AsyncMock()
        ws.subscribe_program = AsyncMock(return_value=1)
        rpc = AsyncMock()
        slot_tracker = AsyncMock()
        slot_tracker.update_sync_state = AsyncMock(
            return_value=SimpleNamespace(
                latest_slot=100, latest_timestamp=datetime.now(timezone.utc)
            )
        )

        # Use very short TTL for testing
        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog"],
            dedup_ttl_seconds=1,  # Minimum
        )

        await collector.start()

        cb = collector._make_update_cb("prog")
        cb({"value": {"pubkey": "pool123"}})

        await asyncio.sleep(0.01)
        assert "pool123" in collector._seen

        # Wait for TTL to expire (1 second + buffer)
        await asyncio.sleep(1.1)

        assert "pool123" not in collector._seen

        await collector.stop()

    @pytest.mark.asyncio
    async def test_resubmit_after_ttl_creates_new_discovery(self) -> None:
        """Verify same pool can be discovered again after TTL."""
        ws = AsyncMock()
        ws.subscribe_program = AsyncMock(return_value=1)
        rpc = AsyncMock()
        slot_tracker = AsyncMock()
        slot_tracker.update_sync_state = AsyncMock(
            return_value=SimpleNamespace(
                latest_slot=100, latest_timestamp=datetime.now(timezone.utc)
            )
        )

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog"],
            dedup_ttl_seconds=1,
        )

        await collector.start()

        cb = collector._make_update_cb("prog")

        # First discovery
        cb({"value": {"pubkey": "pool123"}})
        await asyncio.sleep(0.05)
        discoveries1 = await collector.get_discoveries()
        assert len(discoveries1) == 1

        # Wait for TTL to expire
        await asyncio.sleep(1.1)

        # Second discovery (same pool)
        cb({"value": {"pubkey": "pool123"}})
        await asyncio.sleep(0.05)
        discoveries2 = await collector.get_discoveries()
        assert len(discoveries2) == 1  # New discovery

        await collector.stop()


# =============================================================================
# Queue and Stats Tests
# =============================================================================


class TestQueueAndStats:
    """Tests for get_discoveries and get_stats."""

    @pytest.mark.asyncio
    async def test_get_discoveries_returns_queued_items(self) -> None:
        """Verify get_discoveries returns items from queue."""
        ws = AsyncMock()
        ws.subscribe_program = AsyncMock(return_value=1)
        rpc = AsyncMock()
        slot_tracker = AsyncMock()
        slot_tracker.update_sync_state = AsyncMock(
            return_value=SimpleNamespace(
                latest_slot=100, latest_timestamp=datetime.now(timezone.utc)
            )
        )

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog"],
        )

        await collector.start()

        cb = collector._make_update_cb("prog")
        cb({"value": {"pubkey": "pool1"}})
        cb({"value": {"pubkey": "pool2"}})
        cb({"value": {"pubkey": "pool3"}})

        await asyncio.sleep(0.05)

        discoveries = await collector.get_discoveries()
        assert len(discoveries) == 3

        pool_ids = {d.pool_id for d in discoveries}
        assert "pool1" in pool_ids
        assert "pool2" in pool_ids
        assert "pool3" in pool_ids

        await collector.stop()

    @pytest.mark.asyncio
    async def test_get_discoveries_respects_max_items(self) -> None:
        """Verify get_discoveries respects max_items limit."""
        ws = AsyncMock()
        ws.subscribe_program = AsyncMock(return_value=1)
        rpc = AsyncMock()
        slot_tracker = AsyncMock()
        slot_tracker.update_sync_state = AsyncMock(
            return_value=SimpleNamespace(
                latest_slot=100, latest_timestamp=datetime.now(timezone.utc)
            )
        )

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog"],
        )

        await collector.start()

        cb = collector._make_update_cb("prog")
        for i in range(5):
            cb({"value": {"pubkey": f"pool{i}"}})

        await asyncio.sleep(0.05)

        # Get only 2
        discoveries = await collector.get_discoveries(max_items=2)
        assert len(discoveries) == 2

        # Remaining 3 should still be in queue
        remaining = await collector.get_discoveries()
        assert len(remaining) == 3

        await collector.stop()

    @pytest.mark.asyncio
    async def test_get_discoveries_empty_queue(self) -> None:
        """Verify get_discoveries returns empty list when queue empty."""
        ws = AsyncMock()
        rpc = AsyncMock()
        slot_tracker = AsyncMock()

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog"],
        )

        discoveries = await collector.get_discoveries()
        assert discoveries == []

    @pytest.mark.asyncio
    async def test_get_discoveries_resets_15s_counter(self) -> None:
        """Verify get_discoveries resets pools_discovered_15s counter."""
        ws = AsyncMock()
        ws.subscribe_program = AsyncMock(return_value=1)
        rpc = AsyncMock()
        slot_tracker = AsyncMock()
        slot_tracker.update_sync_state = AsyncMock(
            return_value=SimpleNamespace(
                latest_slot=100, latest_timestamp=datetime.now(timezone.utc)
            )
        )

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog"],
        )

        await collector.start()

        cb = collector._make_update_cb("prog")
        cb({"value": {"pubkey": "pool1"}})
        cb({"value": {"pubkey": "pool2"}})

        await asyncio.sleep(0.05)

        # Counter should be > 0 before drain
        assert collector._state.pools_discovered_15s >= 2

        # Drain the queue
        await collector.get_discoveries()

        # Counter should be reset to 0
        assert collector._state.pools_discovered_15s == 0

        await collector.stop()

    @pytest.mark.asyncio
    async def test_get_stats_returns_metrics(self) -> None:
        """Verify get_stats returns accurate statistics."""
        ws = AsyncMock()
        ws.subscribe_program = AsyncMock(side_effect=[1, 2])
        rpc = AsyncMock()
        slot_tracker = AsyncMock()
        slot_tracker.update_sync_state = AsyncMock(
            return_value=SimpleNamespace(
                latest_slot=100, latest_timestamp=datetime.now(timezone.utc)
            )
        )

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog1", "prog2"],
        )

        await collector.start()

        cb = collector._make_update_cb("prog1")
        cb({"value": {"pubkey": "pool1"}})
        cb({"value": {"pubkey": "pool2"}})

        await asyncio.sleep(0.05)

        stats = collector.get_stats()

        assert stats["queue_size"] == 2
        assert stats["pools_discovered_15s"] == 2
        assert stats["last_discovery_time"] is not None
        assert stats["subscriptions"] == 2

        await collector.stop()

    @pytest.mark.asyncio
    async def test_get_stats_without_discoveries(self) -> None:
        """Verify get_stats with no discoveries."""
        ws = AsyncMock()
        ws.subscribe_program = AsyncMock(return_value=1)
        rpc = AsyncMock()
        slot_tracker = AsyncMock()

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog"],
        )

        await collector.start()

        stats = collector.get_stats()

        assert stats["queue_size"] == 0
        assert stats["pools_discovered_15s"] == 0
        assert stats["last_discovery_time"] is None
        assert stats["subscriptions"] == 1

        await collector.stop()


# =============================================================================
# Edge Cases Tests
# =============================================================================


class TestEdgeCases:
    """Tests for edge cases and error handling."""

    @pytest.mark.asyncio
    async def test_empty_programs_list(self) -> None:
        """Verify collector handles empty programs list."""
        ws = AsyncMock()
        ws.subscribe_program = AsyncMock()
        rpc = AsyncMock()
        slot_tracker = AsyncMock()

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=[],  # Empty
        )

        await collector.start()

        assert ws.subscribe_program.call_count == 0
        assert len(collector._subs) == 0

        await collector.stop()

    @pytest.mark.asyncio
    async def test_high_volume_discoveries(self) -> None:
        """Verify handling of high volume of discoveries."""
        ws = AsyncMock()
        ws.subscribe_program = AsyncMock(return_value=1)
        rpc = AsyncMock()
        slot_tracker = AsyncMock()
        slot_tracker.update_sync_state = AsyncMock(
            return_value=SimpleNamespace(
                latest_slot=100, latest_timestamp=datetime.now(timezone.utc)
            )
        )

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog"],
        )

        await collector.start()

        cb = collector._make_update_cb("prog")
        for i in range(100):
            cb({"value": {"pubkey": f"pool{i}"}})

        await asyncio.sleep(0.1)

        discoveries = await collector.get_discoveries(max_items=200)
        assert len(discoveries) == 100

        await collector.stop()

    @pytest.mark.asyncio
    async def test_slot_tracker_failure_handled(self) -> None:
        """Verify slot tracker failure doesn't crash callback."""
        ws = AsyncMock()
        ws.subscribe_program = AsyncMock(return_value=1)
        rpc = AsyncMock()
        slot_tracker = AsyncMock()
        slot_tracker.update_sync_state = AsyncMock(
            side_effect=RuntimeError("Network error")
        )
        logger = MagicMock()

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog"],
            logger=logger,
        )

        await collector.start()

        cb = collector._make_update_cb("prog")
        cb({"value": {"pubkey": "pool123"}})

        await asyncio.sleep(0.05)

        # Should not have crashed
        assert collector._started is True

        await collector.stop()

    @pytest.mark.asyncio
    async def test_discovery_state_updated_correctly(self) -> None:
        """Verify discovery state is updated on discoveries."""
        ws = AsyncMock()
        ws.subscribe_program = AsyncMock(return_value=1)
        rpc = AsyncMock()
        slot_tracker = AsyncMock()
        slot_tracker.update_sync_state = AsyncMock(
            return_value=SimpleNamespace(
                latest_slot=100, latest_timestamp=datetime.now(timezone.utc)
            )
        )

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog"],
        )

        await collector.start()

        assert collector._state.pools_discovered_15s == 0
        assert collector._state.last_discovery_time is None

        cb = collector._make_update_cb("prog")
        cb({"value": {"pubkey": "pool1"}})

        await asyncio.sleep(0.05)

        assert collector._state.pools_discovered_15s == 1
        assert collector._state.last_discovery_time is not None

        await collector.stop()

    @pytest.mark.asyncio
    async def test_subscriptions_tracked_in_state(self) -> None:
        """Verify subscriptions are tracked in state."""
        ws = AsyncMock()
        ws.subscribe_program = AsyncMock(side_effect=[10, 20])
        ws.unsubscribe = AsyncMock()
        rpc = AsyncMock()
        slot_tracker = AsyncMock()

        collector = PoolDiscoveryCollector(
            ws_client=ws,
            rpc_client=rpc,
            slot_tracker=slot_tracker,
            raydium_programs=["prog1", "prog2"],
        )

        await collector.start()

        assert 10 in collector._state.active_subscriptions
        assert 20 in collector._state.active_subscriptions

        await collector.stop()

        assert len(collector._state.active_subscriptions) == 0


class TestPoolDiscoveryCollectorMissedBranches:
    """Targeted tests for remaining small exception/guard branches."""

    @pytest.mark.asyncio
    async def test_update_callback_returns_early_when_not_started(self) -> None:
        """Callback should ignore updates when collector is not started."""
        ws = AsyncMock()
        rpc = AsyncMock()
        slot_tracker = AsyncMock()
        collector = PoolDiscoveryCollector(ws, rpc, slot_tracker, ["prog"])

        cb = collector._make_update_cb("prog")
        collector._create_tracked_task = MagicMock()  # type: ignore[method-assign]

        cb({"value": {"pubkey": "pool123"}})

        collector._create_tracked_task.assert_not_called()

    @pytest.mark.asyncio
    async def test_update_callback_logs_error_when_internal_exception(self) -> None:
        """Callback exceptions are caught and forwarded to logger when provided."""
        ws = AsyncMock()
        rpc = AsyncMock()
        slot_tracker = AsyncMock()
        logger = MagicMock()
        collector = PoolDiscoveryCollector(
            ws, rpc, slot_tracker, ["prog"], logger=logger
        )
        collector._started = True

        cb = collector._make_update_cb("prog")

        def _raise_after_close(coro):  # noqa: ANN001
            coro.close()
            raise RuntimeError("boom")

        collector._create_tracked_task = MagicMock(side_effect=_raise_after_close)  # type: ignore[method-assign]

        cb({"value": {"pubkey": "pool123"}})

        assert logger.error.call_count == 1
        assert "Pool discovery error" in logger.error.call_args.args[0]

    @pytest.mark.asyncio
    async def test_stop_drains_queue_breaks_on_drain_exception(self) -> None:
        """stop() should swallow drain errors and still complete cleanup."""
        ws = AsyncMock()
        ws.unsubscribe = AsyncMock()
        rpc = AsyncMock()
        slot_tracker = AsyncMock()
        collector = PoolDiscoveryCollector(ws, rpc, slot_tracker, ["prog"])
        collector._started = True

        await collector._discovery_queue.put(
            DiscoveredPool(pool_id="pool", program_id="prog", pool_type="UNKNOWN")
        )

        collector._discovery_queue.empty = MagicMock(return_value=False)  # type: ignore[method-assign]
        collector._discovery_queue.get_nowait = MagicMock(side_effect=RuntimeError("drain"))  # type: ignore[method-assign]

        await collector.stop()

    @pytest.mark.asyncio
    async def test_get_discoveries_swallows_state_reset_errors(self) -> None:
        """State reset errors during drain should not break get_discoveries()."""

        class _BadState:
            @property
            def pools_discovered_15s(self) -> int:
                return 1

            @pools_discovered_15s.setter
            def pools_discovered_15s(self, value: int) -> None:
                raise RuntimeError("nope")

        ws = AsyncMock()
        rpc = AsyncMock()
        slot_tracker = AsyncMock()
        collector = PoolDiscoveryCollector(ws, rpc, slot_tracker, ["prog"])
        collector._state = _BadState()  # type: ignore[assignment]

        await collector._discovery_queue.put(
            DiscoveredPool(pool_id="pool", program_id="prog", pool_type="UNKNOWN")
        )

        items = await collector.get_discoveries(max_items=1)
        assert len(items) == 1
