"""Tests for ``helios.providers.pool_log_mux``."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import pytest

from helios.providers.pool_log_mux import (
    _LogKey,
    PoolLogMux,
    PoolLogMuxShardCapacityError,
)
from helios.providers.ws_client import NotificationCallback


@dataclass
class _Gauge:
    value: float = 0.0

    def set(self, value: float) -> None:
        self.value = float(value)


@dataclass
class _Counter:
    count: int = 0

    def inc(self, value: int = 1) -> None:
        self.count += int(value)


@dataclass
class _Histogram:
    observed: list[float] = field(default_factory=list)

    def observe(self, value: float) -> None:
        self.observed.append(float(value))


@dataclass(frozen=True)
class _LabeledValue:
    label: str
    value: float


@dataclass
class _LabeledGaugeChild:
    label: str
    calls: list[_LabeledValue]

    def set(self, value: float) -> None:
        self.calls.append(_LabeledValue(self.label, float(value)))


@dataclass
class _LabeledGauge:
    calls: list[_LabeledValue] = field(default_factory=list)

    def labels(self, *, shard: str) -> _LabeledGaugeChild:
        return _LabeledGaugeChild(shard, self.calls)


@dataclass
class _LabeledCounterChild:
    label: str
    calls: list[_LabeledValue]

    def inc(self, value: int = 1) -> None:
        self.calls.append(_LabeledValue(self.label, float(value)))


@dataclass
class _LabeledCounter:
    calls: list[_LabeledValue] = field(default_factory=list)

    def labels(self, *, shard: str) -> _LabeledCounterChild:
        return _LabeledCounterChild(shard, self.calls)


@dataclass
class _FakeMetrics:
    g_mux_logical_subscriptions_active: _Gauge = field(default_factory=_Gauge)
    g_mux_physical_log_subscriptions_active: _Gauge = field(default_factory=_Gauge)
    g_mux_shards_configured: _Gauge = field(default_factory=_Gauge)
    g_mux_shard_physical_log_subscriptions_active: _LabeledGauge = field(
        default_factory=_LabeledGauge
    )
    c_mux_shard_capacity_rejections_total: _LabeledCounter = field(
        default_factory=_LabeledCounter
    )
    c_mux_callback_errors_total: _Counter = field(default_factory=_Counter)
    h_mux_fanout_subscribers: _Histogram = field(default_factory=_Histogram)


@dataclass
class _FakeUnderlyingClient:
    next_id: int = 0
    connect_calls: int = 0
    close_calls: int = 0
    log_subscribe_calls: list[tuple[list[str], str]] = field(default_factory=list)
    program_subscribe_calls: list[tuple[str, list[dict[str, Any]], str, str]] = field(
        default_factory=list
    )
    unsubscribe_calls: list[int] = field(default_factory=list)
    log_callbacks: dict[int, NotificationCallback] = field(default_factory=dict)
    program_callbacks: dict[int, NotificationCallback] = field(default_factory=dict)
    stale_log_ids: dict[int, int] = field(default_factory=dict)
    pre_return_log_notification: dict[str, Any] | None = None
    close_started: asyncio.Event | None = None
    close_waiter: asyncio.Event | None = None

    async def connect(self) -> None:
        self.connect_calls += 1

    async def close(self) -> None:
        self.close_calls += 1
        if self.close_started is not None:
            self.close_started.set()
        if self.close_waiter is not None:
            await self.close_waiter.wait()

    async def subscribe_logs(
        self,
        *,
        mentions: list[str],
        commitment: str = "confirmed",
        on_log: NotificationCallback,
    ) -> int:
        self.next_id += 1
        self.log_subscribe_calls.append((mentions, commitment))
        self.log_callbacks[self.next_id] = on_log
        if self.pre_return_log_notification is not None:
            result = on_log(self.pre_return_log_notification)
            if asyncio.iscoroutine(result):
                await result
        return self.next_id

    async def subscribe_program(
        self,
        program_id: str,
        *,
        filters: list[dict[str, Any]],
        commitment: str = "confirmed",
        encoding: str = "base64",
        on_update: NotificationCallback,
    ) -> int:
        self.next_id += 1
        self.program_subscribe_calls.append((program_id, filters, commitment, encoding))
        self.program_callbacks[self.next_id] = on_update
        return self.next_id

    async def unsubscribe(self, sub_id: int) -> None:
        self.unsubscribe_calls.append(self.stale_log_ids.get(sub_id, sub_id))

    async def emit_log(self, sub_id: int, notification: dict[str, Any]) -> None:
        callback = self.log_callbacks[sub_id]
        result = callback(notification)
        if asyncio.iscoroutine(result):
            await result

    def rotate_log_subscription(self, old_id: int, new_id: int) -> None:
        self.log_callbacks[new_id] = self.log_callbacks.pop(old_id)
        self.stale_log_ids[old_id] = new_id


@pytest.mark.asyncio
async def test_subscribe_logs_shares_physical_subscription_for_same_key() -> None:
    underlying = _FakeUnderlyingClient()
    mux = PoolLogMux(underlying)

    first = await mux.subscribe_logs(mentions=["POOL"], on_log=lambda _n: None)
    second = await mux.subscribe_logs(mentions=["POOL"], on_log=lambda _n: None)

    assert first != second
    assert underlying.log_subscribe_calls == [(["POOL"], "confirmed")]


@pytest.mark.asyncio
async def test_subscribe_logs_separates_commitment_levels() -> None:
    underlying = _FakeUnderlyingClient()
    mux = PoolLogMux(underlying)

    await mux.subscribe_logs(
        mentions=["POOL"], commitment="confirmed", on_log=lambda _n: None
    )
    await mux.subscribe_logs(
        mentions=["POOL"], commitment="finalized", on_log=lambda _n: None
    )

    assert underlying.log_subscribe_calls == [
        (["POOL"], "confirmed"),
        (["POOL"], "finalized"),
    ]


@pytest.mark.asyncio
async def test_log_notification_fans_out_and_isolates_failures() -> None:
    underlying = _FakeUnderlyingClient()
    mux = PoolLogMux(underlying)
    received: list[str] = []
    async_done = asyncio.Event()

    def _sync_callback(_notification: dict[str, Any]) -> None:
        received.append("sync")

    async def _async_callback(_notification: dict[str, Any]) -> None:
        received.append("async")
        async_done.set()

    def _failing_callback(_notification: dict[str, Any]) -> None:
        raise RuntimeError("boom")

    await mux.subscribe_logs(mentions=["POOL"], on_log=_sync_callback)
    await mux.subscribe_logs(mentions=["POOL"], on_log=_async_callback)
    await mux.subscribe_logs(mentions=["POOL"], on_log=_failing_callback)

    await underlying.emit_log(
        1,
        {
            "value": {
                "signature": "sig-1",
                "logs": ["ray_log: swap"],
            }
        },
    )

    await asyncio.wait_for(async_done.wait(), timeout=1.0)
    assert received.count("sync") == 1
    assert received.count("async") == 1


@pytest.mark.asyncio
async def test_unsubscribe_only_releases_physical_subscription_on_last_logical() -> (
    None
):
    underlying = _FakeUnderlyingClient()
    mux = PoolLogMux(underlying)

    first = await mux.subscribe_logs(mentions=["POOL"], on_log=lambda _n: None)
    second = await mux.subscribe_logs(mentions=["POOL"], on_log=lambda _n: None)

    await mux.unsubscribe(first)
    assert underlying.unsubscribe_calls == []

    await mux.unsubscribe(second)
    assert underlying.unsubscribe_calls == [1]


@pytest.mark.asyncio
async def test_subscribe_program_is_passthrough_and_uses_logical_id() -> None:
    underlying = _FakeUnderlyingClient()
    mux = PoolLogMux(underlying)

    logical_id = await mux.subscribe_program(
        "Program111",
        filters=[{"memcmp": {"offset": 0, "bytes": "abc"}}],
        commitment="finalized",
        encoding="jsonParsed",
        on_update=lambda _n: None,
    )

    assert logical_id == 1
    assert underlying.program_subscribe_calls == [
        (
            "Program111",
            [{"memcmp": {"offset": 0, "bytes": "abc"}}],
            "finalized",
            "jsonParsed",
        )
    ]

    await mux.unsubscribe(logical_id)
    assert underlying.unsubscribe_calls == [1]


@pytest.mark.asyncio
async def test_connect_and_close_delegate_to_underlying_client() -> None:
    underlying = _FakeUnderlyingClient()
    mux = PoolLogMux(underlying)

    await mux.connect()
    await mux.close()

    assert underlying.connect_calls == 1
    assert underlying.close_calls == 1


@pytest.mark.asyncio
async def test_from_shards_routes_pools_deterministically_by_pool_id() -> None:
    shard_zero = _FakeUnderlyingClient()
    shard_one = _FakeUnderlyingClient()
    mux = PoolLogMux.from_shards([shard_zero, shard_one], physical_log_cap_per_shard=2)

    await mux.subscribe_logs(mentions=["POOL_A"], on_log=lambda _n: None)
    await mux.subscribe_logs(mentions=["POOL_B"], on_log=lambda _n: None)

    assert shard_zero.log_subscribe_calls == [(["POOL_A"], "confirmed")]
    assert shard_one.log_subscribe_calls == [(["POOL_B"], "confirmed")]


@pytest.mark.asyncio
async def test_from_shards_co_locates_commitments_for_same_pool() -> None:
    shard_zero = _FakeUnderlyingClient()
    shard_one = _FakeUnderlyingClient()
    mux = PoolLogMux.from_shards([shard_zero, shard_one], physical_log_cap_per_shard=3)

    await mux.subscribe_logs(
        mentions=["POOL_A"], commitment="confirmed", on_log=lambda _n: None
    )
    await mux.subscribe_logs(
        mentions=["POOL_A"], commitment="finalized", on_log=lambda _n: None
    )

    assert shard_zero.log_subscribe_calls == [
        (["POOL_A"], "confirmed"),
        (["POOL_A"], "finalized"),
    ]
    assert shard_one.log_subscribe_calls == []


@pytest.mark.asyncio
async def test_from_shards_shares_same_key_within_single_shard() -> None:
    shard_zero = _FakeUnderlyingClient()
    shard_one = _FakeUnderlyingClient()
    mux = PoolLogMux.from_shards([shard_zero, shard_one], physical_log_cap_per_shard=2)

    first = await mux.subscribe_logs(mentions=["POOL_A"], on_log=lambda _n: None)
    second = await mux.subscribe_logs(mentions=["POOL_A"], on_log=lambda _n: None)

    assert first != second
    assert shard_zero.log_subscribe_calls == [(["POOL_A"], "confirmed")]
    assert shard_one.log_subscribe_calls == []


@pytest.mark.asyncio
async def test_from_shards_capacity_rejection_rolls_back_state() -> None:
    shard = _FakeUnderlyingClient()
    metrics = _FakeMetrics()
    mux = PoolLogMux.from_shards(
        [shard],
        physical_log_cap_per_shard=1,
        metrics=metrics,
    )

    first = await mux.subscribe_logs(mentions=["POOL_A"], on_log=lambda _n: None)

    with pytest.raises(PoolLogMuxShardCapacityError, match="capacity exhausted"):
        await mux.subscribe_logs(mentions=["POOL_F"], on_log=lambda _n: None)

    assert mux._shard_physical_counts == [1]
    assert set(mux._logical_log_subscriptions) == {first}
    assert set(mux._physical_log_subscriptions) == {
        _LogKey(pool_id="POOL_A", commitment="confirmed")
    }
    assert shard.log_subscribe_calls == [(["POOL_A"], "confirmed")]
    assert [
        _LabeledValue("0", 1.0)
    ] == metrics.c_mux_shard_capacity_rejections_total.calls


@pytest.mark.asyncio
async def test_from_shards_program_passthrough_uses_program_client() -> None:
    shard_zero = _FakeUnderlyingClient()
    shard_one = _FakeUnderlyingClient()
    program_client = _FakeUnderlyingClient()
    mux = PoolLogMux.from_shards(
        [shard_zero, shard_one],
        physical_log_cap_per_shard=2,
        program_client=program_client,
    )

    logical_id = await mux.subscribe_program(
        "Program111",
        filters=[{"dataSize": 128}],
        on_update=lambda _n: None,
    )

    assert program_client.program_subscribe_calls == [
        ("Program111", [{"dataSize": 128}], "confirmed", "base64")
    ]
    assert shard_zero.program_subscribe_calls == []
    assert shard_one.program_subscribe_calls == []

    await mux.unsubscribe(logical_id)
    assert program_client.unsubscribe_calls == [1]


@pytest.mark.asyncio
async def test_from_shards_connect_and_close_cover_unique_clients_once() -> None:
    shard_zero = _FakeUnderlyingClient()
    shard_one = _FakeUnderlyingClient()
    mux = PoolLogMux.from_shards(
        [shard_zero, shard_one],
        physical_log_cap_per_shard=2,
        program_client=shard_zero,
    )

    await mux.subscribe_logs(mentions=["POOL_A"], on_log=lambda _n: None)
    program_logical_id = await mux.subscribe_program(
        "Program111",
        filters=[],
        on_update=lambda _n: None,
    )

    await mux.connect()
    await mux.close()

    assert shard_zero.connect_calls == 1
    assert shard_one.connect_calls == 1
    assert shard_zero.close_calls == 1
    assert shard_one.close_calls == 1
    assert sorted(shard_zero.unsubscribe_calls) == [1, program_logical_id]
    assert shard_one.unsubscribe_calls == []


@pytest.mark.asyncio
async def test_from_shards_rotated_physical_subscription_still_fans_out() -> None:
    shard_zero = _FakeUnderlyingClient()
    shard_one = _FakeUnderlyingClient()
    mux = PoolLogMux.from_shards([shard_zero, shard_one], physical_log_cap_per_shard=2)
    received: list[str] = []

    logical_id = await mux.subscribe_logs(
        mentions=["POOL_B"],
        on_log=lambda notification: received.append(notification["value"]["signature"]),
    )
    shard_one.rotate_log_subscription(1, 101)

    await shard_one.emit_log(101, {"value": {"signature": "sig-rotated"}})
    await mux.unsubscribe(logical_id)

    assert received == ["sig-rotated"]
    assert shard_one.unsubscribe_calls == [101]
    assert shard_zero.unsubscribe_calls == []


@pytest.mark.asyncio
async def test_invalid_multi_mention_subscribe_logs_raises_without_underlying_call() -> (
    None
):
    underlying = _FakeUnderlyingClient()
    mux = PoolLogMux(underlying)

    with pytest.raises(ValueError, match="one mention"):
        await mux.subscribe_logs(
            mentions=["POOL_A", "POOL_B"],
            on_log=lambda _n: None,
        )

    assert underlying.log_subscribe_calls == []


@pytest.mark.asyncio
async def test_unsubscribe_unknown_logical_id_is_noop() -> None:
    underlying = _FakeUnderlyingClient()
    mux = PoolLogMux(underlying)

    await mux.unsubscribe(999)

    assert underlying.unsubscribe_calls == []


@pytest.mark.asyncio
async def test_metrics_track_active_counts_and_callback_failures() -> None:
    underlying = _FakeUnderlyingClient()
    metrics = _FakeMetrics()
    mux = PoolLogMux(underlying, metrics=metrics)

    def _failing_callback(_notification: dict[str, Any]) -> None:
        raise RuntimeError("boom")

    await mux.subscribe_logs(mentions=["POOL"], on_log=lambda _n: None)
    await mux.subscribe_logs(mentions=["POOL"], on_log=_failing_callback)
    program_id = await mux.subscribe_program(
        "Program111",
        filters=[],
        on_update=lambda _n: None,
    )

    assert metrics.g_mux_logical_subscriptions_active.value == 3.0
    assert metrics.g_mux_physical_log_subscriptions_active.value == 1.0

    await underlying.emit_log(1, {"value": {"signature": "sig-1"}})

    assert metrics.h_mux_fanout_subscribers.observed == [2.0]
    assert metrics.c_mux_callback_errors_total.count == 1

    await mux.unsubscribe(program_id)
    assert metrics.g_mux_logical_subscriptions_active.value == 2.0

    await mux.unsubscribe(1)
    await mux.unsubscribe(2)
    assert metrics.g_mux_logical_subscriptions_active.value == 0.0
    assert metrics.g_mux_physical_log_subscriptions_active.value == 0.0


@pytest.mark.asyncio
async def test_close_clears_state_and_resubscribe_reopens_physical_stream() -> None:
    underlying = _FakeUnderlyingClient()
    mux = PoolLogMux(underlying)

    await mux.subscribe_logs(mentions=["POOL"], on_log=lambda _n: None)
    await mux.close()
    await mux.subscribe_logs(mentions=["POOL"], on_log=lambda _n: None)

    assert underlying.log_subscribe_calls == [
        (["POOL"], "confirmed"),
        (["POOL"], "confirmed"),
    ]
    assert underlying.unsubscribe_calls == [1]
    assert underlying.close_calls == 1


@pytest.mark.asyncio
async def test_subscribe_logs_does_not_drop_pre_return_notification() -> None:
    underlying = _FakeUnderlyingClient(
        pre_return_log_notification={"value": {"signature": "sig-early"}}
    )
    mux = PoolLogMux(underlying)
    received: list[str] = []

    await mux.subscribe_logs(
        mentions=["POOL"],
        on_log=lambda notification: received.append(notification["value"]["signature"]),
    )

    assert received == ["sig-early"]


@pytest.mark.asyncio
async def test_from_shards_subscribe_logs_does_not_drop_pre_return_notification() -> (
    None
):
    shard_zero = _FakeUnderlyingClient(
        pre_return_log_notification={"value": {"signature": "sig-early-sharded"}}
    )
    shard_one = _FakeUnderlyingClient()
    mux = PoolLogMux.from_shards([shard_zero, shard_one], physical_log_cap_per_shard=2)
    received: list[str] = []

    await mux.subscribe_logs(
        mentions=["POOL_A"],
        on_log=lambda notification: received.append(notification["value"]["signature"]),
    )

    assert received == ["sig-early-sharded"]


@pytest.mark.asyncio
async def test_stale_physical_callback_does_not_fan_out_to_new_entry() -> None:
    underlying = _FakeUnderlyingClient()
    mux = PoolLogMux(underlying)
    received: list[str] = []

    first_id = await mux.subscribe_logs(mentions=["POOL"], on_log=lambda _n: None)
    stale_callback = underlying.log_callbacks[1]
    await mux.unsubscribe(first_id)

    await mux.subscribe_logs(
        mentions=["POOL"],
        on_log=lambda notification: received.append(notification["value"]["signature"]),
    )

    stale_callback({"value": {"signature": "stale"}})
    assert received == []

    await underlying.emit_log(2, {"value": {"signature": "fresh"}})
    assert received == ["fresh"]


@pytest.mark.asyncio
async def test_rotated_physical_subscription_still_fans_out_and_unsubscribes() -> None:
    underlying = _FakeUnderlyingClient()
    mux = PoolLogMux(underlying)
    received: list[str] = []

    logical_id = await mux.subscribe_logs(
        mentions=["POOL"],
        on_log=lambda notification: received.append(notification["value"]["signature"]),
    )
    underlying.rotate_log_subscription(1, 101)

    await underlying.emit_log(101, {"value": {"signature": "sig-rotated"}})
    await mux.unsubscribe(logical_id)

    assert received == ["sig-rotated"]
    assert underlying.unsubscribe_calls == [101]


@pytest.mark.asyncio
async def test_close_cancels_in_flight_callback_tasks() -> None:
    underlying = _FakeUnderlyingClient()
    mux = PoolLogMux(underlying)
    cancelled = asyncio.Event()

    async def _slow_callback(_notification: dict[str, Any]) -> None:
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    await mux.subscribe_logs(mentions=["POOL"], on_log=_slow_callback)
    await underlying.emit_log(1, {"value": {"signature": "sig-1"}})
    await asyncio.sleep(0)

    await mux.close()

    await asyncio.wait_for(cancelled.wait(), timeout=1.0)


@pytest.mark.asyncio
async def test_subscribe_logs_rejected_while_close_in_progress() -> None:
    close_started = asyncio.Event()
    allow_close = asyncio.Event()
    underlying = _FakeUnderlyingClient(
        close_started=close_started,
        close_waiter=allow_close,
    )
    mux = PoolLogMux(underlying)

    close_task = asyncio.create_task(mux.close())
    await asyncio.wait_for(close_started.wait(), timeout=1.0)

    with pytest.raises(RuntimeError, match="closing"):
        await mux.subscribe_logs(mentions=["POOL"], on_log=lambda _n: None)

    allow_close.set()
    await close_task
