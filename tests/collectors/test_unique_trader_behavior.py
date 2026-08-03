import pytest
import asyncio
import logging
from unittest.mock import MagicMock, AsyncMock, patch
from datetime import datetime, timezone
from types import SimpleNamespace

from helios.collectors.unique_trader_collector import UniqueTraderCollector
from helios.schemas.unique_traders import SYSTEM_ADDRESSES


@pytest.fixture
def mock_deps():
    ws = AsyncMock()
    rpc = MagicMock()
    db = MagicMock()
    config = SimpleNamespace(
        BATCH_SIZE=10,
        EXCLUDE_SYSTEM_ADDRESSES=True,
        PERSIST_TRADER_WINDOWS=True,
        USE_HLL_FOR_24H=False,
        UNIQUE_TRADER_WINDOW_CAP=0,
        MEMORY_THRESHOLD_MB=1000,
        HLL_ERROR_RATE=0.02,
    )
    return ws, rpc, db, config


@pytest.mark.asyncio
async def test_system_address_exclusion(mock_deps):
    """Verify system addresses are filtered out."""
    ws, rpc, db, config = mock_deps
    collector = UniqueTraderCollector(ws, rpc, config, db)

    pool_id = "pool_sys"
    sys_addr = list(SYSTEM_ADDRESSES)[0]
    user_addr = "User111111111111111111111111111111111111111"

    # Mock RayLogParser behavior to pass swap log check
    collector._raylog.extract_from_logs = MagicMock(
        return_value=[MagicMock(log_type=3)]
    )

    # Batch items
    batch = [
        {"signature": "sig_sys", "logs": [], "pool_id": pool_id},
        {"signature": "sig_user", "logs": [], "pool_id": pool_id},
    ]

    # RPC responses: sys fee payer, user fee payer
    rpc.call = AsyncMock(
        side_effect=[
            {
                "transaction": {"message": {"accountKeys": [sys_addr]}},
                "blockTime": 1000,
            },
            {
                "transaction": {"message": {"accountKeys": [user_addr]}},
                "blockTime": 1000,
            },
        ]
    )

    await collector._process_batch(batch)

    counts = collector.get_trader_counts(pool_id)
    assert counts["unique_traders_15s"] == 1  # Only user

    # Verify state
    state = collector.pool_states[pool_id]
    assert user_addr in state.current_15s_window.unique_addresses
    assert sys_addr not in state.current_15s_window.unique_addresses


@pytest.mark.asyncio
async def test_malformed_rpc_response_resilience(mock_deps):
    """Verify collector handles missing fields in RPC response."""
    ws, rpc, db, config = mock_deps
    collector = UniqueTraderCollector(ws, rpc, config, db)

    batch = [{"signature": "sig_bad", "logs": [], "pool_id": "pool_bad"}]

    # Mock parser to pass log check
    collector._raylog.extract_from_logs = MagicMock(
        return_value=[MagicMock(log_type=3)]
    )

    # 1. Response is None
    rpc.call = AsyncMock(return_value=None)
    await collector._process_batch(batch)  # Should not crash

    # 2. Response missing transaction
    rpc.call = AsyncMock(return_value={})
    await collector._process_batch(batch)  # Should not crash

    # 3. Response missing message/accountKeys
    rpc.call = AsyncMock(return_value={"transaction": {}})
    await collector._process_batch(batch)  # Should not crash

    # Verify nothing recorded
    assert "pool_bad" not in collector.pool_states


@pytest.mark.asyncio
async def test_memory_monitor_logs_warning(mock_deps, caplog):
    """Verify memory monitor logic triggers warning on high usage."""
    ws, rpc, db, config = mock_deps
    config.MEMORY_THRESHOLD_MB = 0.000001  # Force low threshold

    logger = logging.getLogger("test_memory")
    collector = UniqueTraderCollector(ws, rpc, config, db, logger=logger)
    collector._started = True

    # Populate some state
    await collector.add_pool("pool_mem")
    state = collector.pool_states["pool_mem"]
    # Add fake entries
    for i in range(100):
        collector._update_15s(state, f"addr{i}", datetime.now(timezone.utc))

    # Run monitor once (mock sleep to exit loop)
    with pytest.raises(asyncio.CancelledError):
        with patch("asyncio.sleep", side_effect=[0, asyncio.CancelledError()]):
            with caplog.at_level(logging.WARNING):
                await collector._monitor_memory()

    # Check logs contain warning message
    assert any("UniqueTraderCollector memory" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_queue_drain_on_stop(mock_deps):
    """Verify queue is drained by the processing loop; stop finalizes cleanly."""
    ws, rpc, db, config = mock_deps
    collector = UniqueTraderCollector(ws, rpc, config, db)

    await collector.start()
    # Insert a malformed item; the loop should handle errors and drop it
    await collector._queue.put({"foo": "bar"})
    # Allow the loop to consume one iteration
    await asyncio.sleep(0.05)

    await collector.stop()
    assert collector._queue.qsize() == 0
