import asyncio

import pytest

from helios.collectors.tx_counter import TransactionCounter


class _FakeWS:
    def __init__(self):
        self.subs = {}
        self.unsubs = []
        self._next = 1

    async def subscribe_logs(self, *, mentions, commitment, on_log):  # noqa: D401
        sid = self._next
        self._next += 1
        self.subs[sid] = (mentions, commitment, on_log)
        return sid

    async def unsubscribe(self, sid):  # noqa: D401
        self.unsubs.append(sid)


@pytest.mark.asyncio
async def test_rotation_emits_buckets_with_counts(monkeypatch):
    ws = _FakeWS()
    txc = TransactionCounter(ws, interval_seconds=1)
    await txc.start()
    await txc.add_pool("poolX")
    # Feed a log to increment
    (_, _, cb) = list(ws.subs.values())[0]
    cb({"value": {"signature": "sig-1"}})

    # Make rotation happen quickly by patching boundary computation
    first = True

    def fast_boundary(self, dt):  # noqa: D401
        nonlocal first
        if first:
            first = False
            return 0.01
        return 0.2

    monkeypatch.setattr(TransactionCounter, "_seconds_until_boundary", fast_boundary)
    # Wait for a bit to allow rotation to run once
    await asyncio.sleep(0.05)
    buckets = await txc.get_completed_buckets()
    assert buckets and buckets[0].pool_id == "poolX" and buckets[0].tx_count >= 1
    await txc.stop()


@pytest.mark.asyncio
async def test_remove_pool_finalizes_bucket_and_unsubscribes():
    ws = _FakeWS()
    txc = TransactionCounter(ws, interval_seconds=1)
    await txc.start()
    await txc.add_pool("poolY")
    # one log
    (_, _, cb) = list(ws.subs.values())[0]
    cb({"value": {"signature": "sig-2"}})
    await txc.remove_pool("poolY")
    buckets = await txc.get_completed_buckets()
    assert buckets and buckets[0].pool_id == "poolY" and buckets[0].tx_count >= 1
    assert ws.unsubs  # unsubscribe called
    await txc.stop()
