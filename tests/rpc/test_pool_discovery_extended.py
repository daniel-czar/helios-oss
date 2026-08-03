import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from helios.collectors.pool_discovery import PoolDiscoveryCollector


class _FakeWS:
    def __init__(self):
        self.subs = []
        self.unsubs = []
        self.callbacks = {}

    async def subscribe_program(
        self, program_id, *, filters, commitment, encoding, on_update
    ):  # noqa: D401
        self.subs.append((program_id, filters, commitment, encoding))
        self.callbacks[program_id] = on_update
        return len(self.subs)

    async def unsubscribe(self, sub_id):  # noqa: D401
        self.unsubs.append(sub_id)

    def trigger(self, program_id, notification):
        cb = self.callbacks.get(program_id)
        if cb:
            cb(notification)


class _FakeSlots:
    async def update_sync_state(self):
        return SimpleNamespace(
            latest_slot=123, latest_timestamp=datetime(2024, 1, 1, tzinfo=timezone.utc)
        )


@pytest.mark.asyncio
async def test_start_stop_and_stats():
    ws = _FakeWS()
    rpc = object()
    slots = _FakeSlots()
    coll = PoolDiscoveryCollector(ws, rpc, slots, ["P1", "P2"], dedup_ttl_seconds=1)
    await coll.start()
    st = coll.get_stats()
    assert st["subscriptions"] == 2
    await coll.stop()
    assert ws.unsubs and len(ws.unsubs) == 2


@pytest.mark.asyncio
async def test_dedup_ttl_allows_reenqueue_after_ttl():
    ws = _FakeWS()
    rpc = object()
    slots = _FakeSlots()
    coll = PoolDiscoveryCollector(ws, rpc, slots, ["P1"], dedup_ttl_seconds=1)
    coll._dedup_ttl = 0.01  # override clamp for test speed
    await coll.start()
    # Trigger two identical notifications rapidly
    ws.trigger("P1", {"value": {"pubkey": "poolA"}})
    ws.trigger("P1", {"value": {"pubkey": "poolA"}})
    await asyncio.sleep(0)
    items = await coll.get_discoveries()
    assert len(items) == 1
    # After TTL, same pool should enqueue again
    await asyncio.sleep(0.02)
    ws.trigger("P1", {"value": {"pubkey": "poolA"}})
    await asyncio.sleep(0)
    items2 = await coll.get_discoveries()
    assert len(items2) == 1
    await coll.stop()
