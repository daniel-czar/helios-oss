from types import SimpleNamespace

import pytest

import helios.providers.ws_connection_manager as mgr_mod
from helios.providers.ws_connection_manager import WebSocketConnectionManager


class FakeWsClient:
    def __init__(self, *args, **kwargs):  # noqa: ARG002
        self._id = 0
        self.calls: list[tuple[str, tuple, dict]] = []
        self._closed = False
        self.kwargs = dict(kwargs)

    async def connect(self):
        self.calls.append(("connect", tuple(), {}))

    async def close(self):
        self.calls.append(("close", tuple(), {}))
        self._closed = True

    async def subscribe_raw_logs(self, params, cb):  # noqa: ARG002
        self._id += 1
        self.calls.append(("sub_logs", (params,), {}))
        return self._id

    async def subscribe_raw_program(self, program_id, params, cb):  # noqa: ARG002
        self._id += 1
        self.calls.append(("sub_prog", (program_id, params), {}))
        return self._id

    async def _request(self, method, params):
        self.calls.append(("request", (method, params), {}))
        return True


class _Cfg(SimpleNamespace):
    WS_HEARTBEAT_INTERVAL: float = 0.01
    WS_HEARTBEAT_TIMEOUT: float = 0.02
    WS_RECONNECT_BASE_DELAY: float = 0.01
    WS_RECONNECT_MAX_DELAY: float = 0.02
    WS_RECONNECT_JITTER_FACTOR: float = 0.0


@pytest.mark.asyncio
async def test_manager_subscribe_and_restore(monkeypatch):
    fake = FakeWsClient()
    monkeypatch.setattr(mgr_mod, "WsClient", lambda *a, **k: fake)

    m = WebSocketConnectionManager(url="ws://x", config=_Cfg())
    await m.connect()
    sid = await m.subscribe_logs(mentions=["A"], on_log=lambda x: None)
    assert sid == 1

    # Simulate reconnect hook
    await m._on_reconnected()
    # Should have attempted to resubscribe
    assert any(c[0] in ("sub_logs", "sub_prog") for c in fake.calls)
    await m.close()


@pytest.mark.asyncio
async def test_manager_unsubscribe_with_stale_id(monkeypatch):
    fake = FakeWsClient()
    monkeypatch.setattr(mgr_mod, "WsClient", lambda *a, **k: fake)
    m = WebSocketConnectionManager(url="ws://x", config=_Cfg())
    await m.connect()
    sid = await m.subscribe_logs(mentions=["B"], on_log=lambda x: None)
    # Simulate id rollover: previous id becomes stale, current id increments
    entry = m._subs_by_id.pop(sid)
    entry.previous_ids.add(sid)
    entry.current_id = sid + 1
    m._subs_by_id[entry.current_id] = entry
    # Unsubscribe using stale id should still issue request
    await m.unsubscribe(sid)
    assert any(
        c[0] == "request"
        and c[1][0] in ("logsUnsubscribe", "programUnsubscribe")
        and c[1][1] == [sid + 1]
        for c in fake.calls
    )
    await m.close()


@pytest.mark.asyncio
async def test_manager_graceful_handoff_swaps_clients(monkeypatch):
    # First client already attached via ctor; _graceful_handoff creates a new one and swaps
    first = FakeWsClient()
    second = FakeWsClient()
    created = {"count": 0}

    def _mk(*a, **k):  # noqa: ARG001
        created["count"] += 1
        client = first if created["count"] == 1 else second
        client.kwargs = dict(k)
        return client

    monkeypatch.setattr(mgr_mod, "WsClient", _mk)
    m = WebSocketConnectionManager(url="ws://x", config=_Cfg())
    await m.connect()
    # Seed with a subscription
    sid = await m.subscribe_logs(mentions=["C"], on_log=lambda x: None)
    assert sid == 1

    await m._graceful_handoff()
    # After handoff, second client should be active and first closed
    assert second.calls  # connects & resubscribes
    assert second.kwargs["on_connected"] == m._on_connected
    assert second.kwargs["on_reconnected"] == m._on_reconnected
    assert second.kwargs["on_fatal_disconnect"] == m._on_fatal_wrapper
    assert first._closed is True
    await m.close()
