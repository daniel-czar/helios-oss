from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, cast

import pytest

import helios.providers.shared_get_transaction_service as service_module
from helios.providers.rpc_client import RpcClient
from helios.providers.shared_get_transaction_service import (
    SharedGetTransactionCacheEntry,
    SharedGetTransactionService,
)


CallHandler = Callable[[str, list[Any]], Awaitable[Any]]


class FakeRpcClient:
    def __init__(
        self,
        *,
        responses: list[object] | None = None,
        handler: CallHandler | None = None,
    ) -> None:
        self.calls: list[tuple[str, list[Any]]] = []
        self._responses = deque(responses or [])
        self._handler = handler

    async def call(self, method: str, params: Any) -> Any:
        assert isinstance(params, list)
        self.calls.append((method, params))
        if self._handler is not None:
            return await self._handler(method, params)
        if not self._responses:
            raise AssertionError("unexpected rpc.call")
        response = self._responses.popleft()
        if isinstance(response, Exception):
            raise response
        return response


class _DummyCounter:
    def __init__(self) -> None:
        self.count = 0

    def inc(self, value: int = 1) -> None:
        self.count += int(value)


class _DummyGauge:
    def __init__(self) -> None:
        self.value: float | None = None

    def set(self, value: float) -> None:
        self.value = float(value)


@dataclass
class DummySharedGetTransactionMetrics:
    c_cache_hits_total: _DummyCounter
    c_coalesced_waits_total: _DummyCounter
    c_network_misses_total: _DummyCounter
    c_fallback_retries_total: _DummyCounter
    c_errors_total: _DummyCounter
    g_inflight_requests_active: _DummyGauge
    g_cache_entries_active: _DummyGauge


class _ObservingCache(OrderedDict[str, SharedGetTransactionCacheEntry]):
    def __init__(self, on_setitem: Callable[[], None]) -> None:
        super().__init__()
        self._on_setitem = on_setitem

    def __setitem__(self, key: str, value: SharedGetTransactionCacheEntry) -> None:
        self._on_setitem()
        super().__setitem__(key, value)


def _make_metrics() -> DummySharedGetTransactionMetrics:
    return DummySharedGetTransactionMetrics(
        c_cache_hits_total=_DummyCounter(),
        c_coalesced_waits_total=_DummyCounter(),
        c_network_misses_total=_DummyCounter(),
        c_fallback_retries_total=_DummyCounter(),
        c_errors_total=_DummyCounter(),
        g_inflight_requests_active=_DummyGauge(),
        g_cache_entries_active=_DummyGauge(),
    )


@pytest.mark.asyncio
async def test_fetch_coalesces_concurrent_duplicate_calls() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    metrics = _make_metrics()

    async def handler(method: str, params: list[Any]) -> Any:
        assert method == "getTransaction"
        started.set()
        await release.wait()
        return {"signature": params[0], "slot": 1}

    rpc = FakeRpcClient(handler=handler)
    service = SharedGetTransactionService(
        cast(RpcClient, rpc),
        concurrency_limit=4,
        success_ttl_seconds=2,
        cache_max_entries=16,
        metrics=cast(Any, metrics),
    )

    task_one = asyncio.create_task(service.fetch("sig-1"))
    await started.wait()
    task_two = asyncio.create_task(service.fetch("sig-1"))
    await asyncio.sleep(0)
    release.set()

    result_one, result_two = await asyncio.gather(task_one, task_two)

    assert result_one == result_two == {"signature": "sig-1", "slot": 1}
    assert len(rpc.calls) == 1
    assert metrics.c_network_misses_total.count == 1
    assert metrics.c_coalesced_waits_total.count == 1


@pytest.mark.asyncio
async def test_fetch_many_preserves_order_and_duplicate_positions() -> None:
    async def handler(method: str, params: list[Any]) -> Any:
        assert method == "getTransaction"
        return {"signature": params[0]}

    rpc = FakeRpcClient(handler=handler)
    service = SharedGetTransactionService(
        cast(RpcClient, rpc),
        concurrency_limit=3,
        success_ttl_seconds=2,
        cache_max_entries=16,
    )

    results = await service.fetch_many(["sig-b", "sig-a", "sig-b", "sig-c"])

    assert [
        result["signature"] if result is not None else None for result in results
    ] == [
        "sig-b",
        "sig-a",
        "sig-b",
        "sig-c",
    ]
    assert sorted(call[1][0] for call in rpc.calls) == ["sig-a", "sig-b", "sig-c"]


@pytest.mark.asyncio
async def test_fetch_reuses_success_cache_until_ttl_expiry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    metrics = _make_metrics()
    clock = {"value": 100.0}

    def _now() -> float:
        return clock["value"]

    monkeypatch.setattr(service_module.time, "monotonic", _now)

    async def handler(method: str, params: list[Any]) -> Any:
        assert method == "getTransaction"
        return {"signature": params[0], "call_index": len(rpc.calls)}

    rpc = FakeRpcClient(handler=handler)
    service = SharedGetTransactionService(
        cast(RpcClient, rpc),
        concurrency_limit=2,
        success_ttl_seconds=2,
        cache_max_entries=16,
        metrics=cast(Any, metrics),
    )

    first = await service.fetch("sig-cache")
    clock["value"] = 101.0
    second = await service.fetch("sig-cache")
    clock["value"] = 103.1
    third = await service.fetch("sig-cache")

    assert first == second == {"signature": "sig-cache", "call_index": 1}
    assert third == {"signature": "sig-cache", "call_index": 2}
    assert len(rpc.calls) == 2
    assert metrics.c_cache_hits_total.count == 1
    assert metrics.c_network_misses_total.count == 2
    assert metrics.g_cache_entries_active.value == 1.0


@pytest.mark.asyncio
async def test_failed_fetch_is_not_cached_and_later_request_retries_network() -> None:
    metrics = _make_metrics()
    rpc = FakeRpcClient(
        responses=[
            RuntimeError("v0 failed"),
            RuntimeError("fallback failed"),
            {"signature": "sig-retry", "slot": 9},
        ]
    )
    service = SharedGetTransactionService(
        cast(RpcClient, rpc),
        concurrency_limit=2,
        success_ttl_seconds=2,
        cache_max_entries=16,
        metrics=cast(Any, metrics),
    )

    first = await service.fetch("sig-retry")

    assert first is None
    assert "sig-retry" not in service._inflight
    assert "sig-retry" not in service._success_cache
    assert metrics.c_fallback_retries_total.count == 1
    assert metrics.c_errors_total.count == 1

    second = await service.fetch("sig-retry")

    assert second == {"signature": "sig-retry", "slot": 9}
    assert len(rpc.calls) == 3


@pytest.mark.asyncio
async def test_fetch_retries_without_explicit_version_limit_on_exception() -> None:
    metrics = _make_metrics()
    rpc = FakeRpcClient(
        responses=[
            RuntimeError("unsupported tx version"),
            {"signature": "sig-fallback", "slot": 17},
        ]
    )
    service = SharedGetTransactionService(
        cast(RpcClient, rpc),
        concurrency_limit=2,
        success_ttl_seconds=2,
        cache_max_entries=16,
        metrics=cast(Any, metrics),
    )

    result = await service.fetch("sig-fallback")

    assert result == {"signature": "sig-fallback", "slot": 17}
    assert len(rpc.calls) == 2
    assert rpc.calls[0][1][1]["maxSupportedTransactionVersion"] == 0
    assert "maxSupportedTransactionVersion" not in rpc.calls[1][1][1]
    assert metrics.c_fallback_retries_total.count == 1
    assert metrics.c_errors_total.count == 0


@pytest.mark.asyncio
async def test_coalesced_waiters_do_not_consume_extra_concurrency_slots() -> None:
    active_requests = 0
    max_active_requests = 0
    shared_started = asyncio.Event()
    shared_release = asyncio.Event()
    other_started = asyncio.Event()

    async def handler(method: str, params: list[Any]) -> Any:
        nonlocal active_requests, max_active_requests
        assert method == "getTransaction"
        active_requests += 1
        max_active_requests = max(max_active_requests, active_requests)
        try:
            if params[0] == "sig-shared":
                shared_started.set()
                await shared_release.wait()
            else:
                other_started.set()
            return {"signature": params[0]}
        finally:
            active_requests -= 1

    rpc = FakeRpcClient(handler=handler)
    service = SharedGetTransactionService(
        cast(RpcClient, rpc),
        concurrency_limit=1,
        success_ttl_seconds=2,
        cache_max_entries=16,
    )

    first = asyncio.create_task(service.fetch("sig-shared"))
    await shared_started.wait()
    second = asyncio.create_task(service.fetch("sig-shared"))
    third = asyncio.create_task(service.fetch("sig-other"))
    await asyncio.sleep(0)

    assert len(rpc.calls) == 1
    assert max_active_requests == 1
    assert not other_started.is_set()

    shared_release.set()
    results = await asyncio.gather(first, second, third)

    assert results == [
        {"signature": "sig-shared"},
        {"signature": "sig-shared"},
        {"signature": "sig-other"},
    ]
    assert len(rpc.calls) == 2
    assert max_active_requests == 1
    assert other_started.is_set()


@pytest.mark.asyncio
async def test_success_cache_is_installed_before_inflight_removal() -> None:
    rpc = FakeRpcClient(responses=[{"signature": "sig-order", "slot": 3}])
    service = SharedGetTransactionService(
        cast(RpcClient, rpc),
        concurrency_limit=1,
        success_ttl_seconds=2,
        cache_max_entries=16,
    )

    def _assert_inflight_present() -> None:
        assert "sig-order" in service._inflight

    service._success_cache = _ObservingCache(_assert_inflight_present)

    result = await service.fetch("sig-order")

    assert result == {"signature": "sig-order", "slot": 3}
    assert "sig-order" not in service._inflight
    assert "sig-order" in service._success_cache


@pytest.mark.asyncio
async def test_ttl_zero_disables_post_completion_cache() -> None:
    rpc = FakeRpcClient(
        responses=[
            {"signature": "sig-no-cache", "slot": 1},
            {"signature": "sig-no-cache", "slot": 2},
        ]
    )
    service = SharedGetTransactionService(
        cast(RpcClient, rpc),
        concurrency_limit=1,
        success_ttl_seconds=0,
        cache_max_entries=16,
    )

    first = await service.fetch("sig-no-cache")
    second = await service.fetch("sig-no-cache")

    assert first == {"signature": "sig-no-cache", "slot": 1}
    assert second == {"signature": "sig-no-cache", "slot": 2}
    assert len(rpc.calls) == 2
    assert not service._success_cache
