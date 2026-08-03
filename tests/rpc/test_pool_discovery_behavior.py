import asyncio
from unittest.mock import AsyncMock, MagicMock
import pytest

from helios.collectors.pool_discovery import PoolDiscoveryCollector


@pytest.mark.asyncio
async def test_callback_handles_malformed_notifications(caplog):
    """Ensure the callback doesn't crash on bad data."""
    ws = MagicMock()
    rpc = MagicMock()
    slots = MagicMock()

    collector = PoolDiscoveryCollector(ws, rpc, slots, ["PROG_ID"])
    collector._started = True  # callback should only run while started
    cb = collector._make_update_cb("PROG_ID")
    ws.subscribe_program = AsyncMock(return_value=1)
    ws.unsubscribe = AsyncMock(return_value=None)
    await collector.start()

    # 1. None notification
    cb({})
    # 2. Missing value
    cb({"foo": "bar"})
    # 3. Missing pubkey
    cb({"value": {"foo": "bar"}})

    # Should not have queued anything
    assert collector._discovery_queue.empty()

    # 4. Valid
    slots.update_sync_state = AsyncMock(
        return_value=MagicMock(latest_slot=1, latest_timestamp=None)
    )
    cb({"value": {"pubkey": "valid_pool"}})

    # Wait for async task
    await asyncio.sleep(0)
    assert not collector._discovery_queue.empty()
    await collector.stop()
    await collector.stop()


@pytest.mark.asyncio
async def test_deduplication_clears_after_ttl():
    """Verify TTL logic actually removes items from seen set."""
    ws = MagicMock()
    rpc = MagicMock()
    slots = MagicMock()
    slots.update_sync_state = AsyncMock(
        return_value=MagicMock(latest_slot=1, latest_timestamp=None)
    )
    ws.subscribe_program = AsyncMock(return_value=1)
    ws.unsubscribe = AsyncMock(return_value=None)

    # Short TTL; collector clamps to >=1s internally, so override for test determinism
    collector = PoolDiscoveryCollector(ws, rpc, slots, ["PROG_ID"], dedup_ttl_seconds=1)
    collector._dedup_ttl = 0.1  # reduce TTL for test
    collector._started = True  # callback should only run while started
    cb = collector._make_update_cb("PROG_ID")
    await collector.start()

    # First hit
    cb({"value": {"pubkey": "pool_ttl"}})
    await asyncio.sleep(0)
    assert "pool_ttl" in collector._seen

    # Immediate second hit (ignored)
    cb({"value": {"pubkey": "pool_ttl"}})
    await asyncio.sleep(0)
    # Queue size should be 1 (first hit only)
    assert collector._discovery_queue.qsize() == 1

    # Wait for TTL
    await asyncio.sleep(0.15)

    # Third hit (should be accepted)
    cb({"value": {"pubkey": "pool_ttl"}})
    await asyncio.sleep(0)
    assert collector._discovery_queue.qsize() == 2
    await collector.stop()


@pytest.mark.asyncio
async def test_get_discoveries_drains_queue_and_resets_window_counter() -> None:
    """Draining discoveries returns items and resets the 15s counter."""
    ws = MagicMock()
    rpc = MagicMock()
    slots = MagicMock()
    slots.update_sync_state = AsyncMock(
        return_value=MagicMock(latest_slot=7, latest_timestamp=None)
    )
    ws.subscribe_program = AsyncMock(return_value=1)
    ws.unsubscribe = AsyncMock(return_value=None)

    collector = PoolDiscoveryCollector(ws, rpc, slots, ["PROG_ID"])
    await collector.start()
    cb = collector._make_update_cb("PROG_ID")

    cb({"value": {"pubkey": "poolA"}})
    await asyncio.sleep(0)

    assert collector.get_stats()["pools_discovered_15s"] == 1
    out = await collector.get_discoveries(max_items=10)
    assert len(out) == 1
    assert out[0].pool_id == "poolA" and out[0].program_id == "PROG_ID"
    assert collector.get_stats()["pools_discovered_15s"] == 0

    await collector.stop()


@pytest.mark.asyncio
async def test_stop_unsubscribes_and_drains_queue_best_effort() -> None:
    """Stop unsubscribes active subscriptions and drains the queue."""
    ws = MagicMock()
    rpc = MagicMock()
    slots = MagicMock()
    slots.update_sync_state = AsyncMock(
        return_value=MagicMock(latest_slot=1, latest_timestamp=None)
    )
    ws.subscribe_program = AsyncMock(return_value=42)
    ws.unsubscribe = AsyncMock(return_value=None)

    collector = PoolDiscoveryCollector(ws, rpc, slots, ["PROG_ID"])
    await collector.start()
    cb = collector._make_update_cb("PROG_ID")

    cb({"value": {"pubkey": "poolB"}})
    await asyncio.sleep(0)
    assert collector.get_stats()["queue_size"] == 1

    await collector.stop()
    ws.unsubscribe.assert_awaited_once_with(42)
    assert collector.get_stats()["queue_size"] == 0
    await collector.stop()
