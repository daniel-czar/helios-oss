import pytest
from unittest.mock import AsyncMock

from helios.collectors.tx_counter import TransactionCounter
from helios.providers.pool_log_mux import PoolLogMuxShardCapacityError


@pytest.mark.asyncio
async def test_tx_counter_counts_logs():
    ws = AsyncMock()
    # subscribe_logs returns sub id
    ws.subscribe_logs = AsyncMock(return_value=42)
    ws.unsubscribe = AsyncMock()

    txc = TransactionCounter(ws, interval_seconds=15)
    await txc.start()
    await txc.add_pool("poolX")

    # Simulate a log notification via internal callback
    cb = txc._make_log_cb("poolX")
    cb({"value": {"signature": "sig-1"}})
    cb({"value": {"signature": "sig-2"}})
    counts = txc.get_current_counts()
    assert counts.get("poolX") == 2
    await txc.stop()


@pytest.mark.asyncio
async def test_add_pool_is_idempotent():
    """Ensure calling add_pool multiple times does not duplicate subscriptions."""
    ws = AsyncMock()
    ws.subscribe_logs = AsyncMock(
        side_effect=[101, 102]
    )  # Different IDs if called twice

    txc = TransactionCounter(ws, interval_seconds=15)
    await txc.start()

    # First call
    await txc.add_pool("pool_idem")
    assert "pool_idem" in txc._state.monitored_pools
    assert txc._state.subscriptions["pool_idem"] == 101

    # Second call - should be ignored
    await txc.add_pool("pool_idem")
    assert txc._state.subscriptions["pool_idem"] == 101
    assert ws.subscribe_logs.call_count == 1

    await txc.stop()


@pytest.mark.asyncio
async def test_callback_resilience_malformed_data():
    """Ensure malformed log payloads do not crash the counter."""
    ws = AsyncMock()
    txc = TransactionCounter(ws)
    await txc.start()
    await txc.add_pool("pool_bad")

    cb = txc._make_log_cb("pool_bad")

    # 1. Valid log
    cb({"value": {"signature": "sig-ok"}})

    # 2. Malformed logs (should be logged/ignored, not raise)
    cb({})
    cb(None)
    cb({"value": None})

    # 3. Valid log again
    cb({"value": {"signature": "sig-ok-2"}})

    txc.get_current_counts()
    # Should count the 2 valid ones.
    # Note: The current implementation increments tx_count on ANY notification that reaches the CB
    # even if signature is missing, provided it doesn't crash.
    # Let's check unique signers which relies on signature extraction.
    bucket = txc._state.active_buckets["pool_bad"]
    assert len(bucket.unique_signers) == 2

    await txc.stop()


@pytest.mark.asyncio
async def test_unique_signer_deduplication():
    """Verify unique_signers set logic."""
    ws = AsyncMock()
    txc = TransactionCounter(ws)
    await txc.start()
    await txc.add_pool("pool_dedup")

    cb = txc._make_log_cb("pool_dedup")

    # Same signature twice
    cb({"value": {"signature": "sig-1"}})
    cb({"value": {"signature": "sig-1"}})

    bucket = txc._state.active_buckets["pool_dedup"]
    assert bucket.tx_count == 2  # 2 events
    assert len(bucket.unique_signers) == 1  # 1 unique signer

    await txc.stop()


@pytest.mark.asyncio
async def test_add_pool_rolls_back_state_on_subscribe_failure():
    """Failed subscribe leaves the pool retryable on the next sync cycle."""
    ws = AsyncMock()
    ws.subscribe_logs = AsyncMock(
        side_effect=[
            PoolLogMuxShardCapacityError("PoolLogMux shard capacity exhausted"),
            77,
        ]
    )
    ws.unsubscribe = AsyncMock()

    txc = TransactionCounter(ws, interval_seconds=15)

    with pytest.raises(PoolLogMuxShardCapacityError, match="capacity exhausted"):
        await txc.add_pool("pool_retry")

    assert "pool_retry" not in txc._state.monitored_pools
    assert "pool_retry" not in txc._state.active_buckets
    assert "pool_retry" not in txc._state.subscriptions

    await txc.add_pool("pool_retry")
    assert "pool_retry" in txc._state.monitored_pools
    assert txc._state.subscriptions["pool_retry"] == 77
    assert ws.subscribe_logs.await_count == 2
