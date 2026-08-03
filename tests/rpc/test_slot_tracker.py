import pytest
from unittest.mock import AsyncMock
from datetime import timedelta

from helios.providers.slot_tracker import SlotTracker


@pytest.mark.asyncio
async def test_slot_tracker_initialize_and_estimate():
    rpc = AsyncMock()
    # getSlot(finalized), getSlot(processed)
    rpc.call.side_effect = [
        1000,  # getSlot finalized
        1005,  # getSlot processed
        [{"numSlots": 100, "samplePeriodSecs": 40}],  # getRecentPerformanceSamples
        1700000000,  # getBlockTime for latest slot
    ]
    st = SlotTracker(rpc)
    await st.initialize()
    # Update sync state
    rpc.call.side_effect = [1002, 1010]  # finalized, processed
    state = await st.update_sync_state()
    assert state.latest_slot == 1002
    assert state.lag_slots == 8

    # Estimate a slightly future slot
    future_t = state.latest_timestamp + timedelta(seconds=1)
    est = st.estimate_slot_for_time(future_t)
    assert isinstance(est, int)
