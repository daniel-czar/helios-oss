from datetime import datetime, timezone, timedelta

import pytest

from helios.providers.slot_tracker import SlotTracker


class _FakeRPC:
    def __init__(self):
        self.calls = []
        # Defaults
        self._slots = {
            "finalized": 100,
            "processed": 105,
        }
        self._bt = {
            100: int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp()),
            101: int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp()),
        }
        self._block = {
            200: {
                "blockTime": int(datetime(2024, 1, 2, tzinfo=timezone.utc).timestamp()),
                "blockHeight": 123,
            },
        }

    async def call(self, method, params):
        self.calls.append((method, params))
        if method == "getSlot":
            if params and isinstance(params[0], dict):
                return self._slots.get(params[0].get("commitment"), 0)
            return self._slots["finalized"]
        if method == "getRecentPerformanceSamples":
            return [{"numSlots": 2, "samplePeriodSecs": 1}]
        if method == "getBlockTime":
            slot = params[0]
            return self._bt.get(slot)
        if method == "getBlock":
            slot = params[0]
            return self._block.get(slot, {})
        return None


@pytest.mark.asyncio
async def test_initialize_derives_slot_ms_and_prewarm_cache():
    rpc = _FakeRPC()
    t = SlotTracker(rpc)
    await t.initialize()
    # derived slot_ms = 500.0 → reflected via update_sync_state.estimated_slot_duration_ms
    s = await t.update_sync_state()
    assert abs(s.estimated_slot_duration_ms - 500.0) < 1e-6


@pytest.mark.asyncio
async def test_update_sync_state_sync_flag_changes_with_lag():
    rpc = _FakeRPC()
    t = SlotTracker(rpc)
    await t.initialize()
    # lag = processed - finalized = 5 → is_synced True with MAX_SLOT_LAG=100
    s = await t.update_sync_state()
    assert s.is_synced and s.lag_slots == 5
    # Increase lag beyond threshold
    rpc._slots["processed"] = rpc._slots["finalized"] + 1000
    s2 = await t.update_sync_state()
    assert not s2.is_synced and s2.lag_slots >= 1000


@pytest.mark.asyncio
async def test_get_slot_time_cache_then_fallback_to_getBlock():
    rpc = _FakeRPC()
    t = SlotTracker(rpc)
    await t.initialize()
    # Miss in cache, getBlockTime returns None → fallback to getBlock
    rpc._bt.pop(200, None)
    ts = await t.get_slot_time(200)
    assert isinstance(ts, datetime)
    # Second call comes from cache; no extra RPC getBlock call
    before = len([c for c in rpc.calls if c[0] == "getBlock"])
    _ = await t.get_slot_time(200)
    after = len([c for c in rpc.calls if c[0] == "getBlock"])
    assert after == before


def test_estimate_slot_for_time_monotonic_and_tz():
    rpc = _FakeRPC()
    t = SlotTracker(rpc)
    # set internal state
    base = datetime(2024, 1, 1, tzinfo=timezone.utc)
    t._latest_slot = 1000
    t._latest_ts = base
    t._slot_ms = 500.0
    earlier = base - timedelta(seconds=1)
    later = base + timedelta(seconds=1)
    s1 = t.estimate_slot_for_time(earlier)
    s2 = t.estimate_slot_for_time(later)
    assert s1 < t._latest_slot < s2
    # naive datetime accepted (assumes UTC)
    s3 = t.estimate_slot_for_time(datetime(2024, 1, 1, 0, 0, 2))
    assert isinstance(s3, int)


@pytest.mark.asyncio
async def test_wait_for_slot_loops_until_reached(monkeypatch):
    rpc = _FakeRPC()
    # simulate processed slot increasing
    seq = [90, 95, 100]

    async def fake_call(method, params):
        if method == "getSlot":
            return seq.pop(0)
        return None

    rpc.call = fake_call  # type: ignore
    t = SlotTracker(rpc)

    # make sleep instant
    async def fast_sleep(_):
        return None

    monkeypatch.setattr("helios.providers.slot_tracker.asyncio.sleep", fast_sleep)
    await t.wait_for_slot(100)
    assert not seq  # all consumed


@pytest.mark.asyncio
async def test_cache_eviction_triggers_refetch():
    rpc = _FakeRPC()
    t = SlotTracker(rpc)
    await t.initialize()
    # Artificially smaller cache
    t._cache_limit = 3  # type: ignore[attr-defined]
    # Ensure getBlockTime returns values for distinct slots
    for sl in [201, 202, 203]:
        rpc._bt[sl] = rpc._bt[100]
        await t.get_slot_time(sl)
    # Next insert should evict the oldest (201)
    rpc._bt[204] = rpc._bt[100]
    await t.get_slot_time(204)
    # Request 201 again should trigger another getBlockTime call (refetch)
    before = len([c for c in rpc.calls if c[0] == "getBlockTime" and c[1][0] == 201])
    await t.get_slot_time(201)
    after = len([c for c in rpc.calls if c[0] == "getBlockTime" and c[1][0] == 201])
    assert after == before + 1
