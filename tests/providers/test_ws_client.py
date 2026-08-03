import asyncio
import json
from types import SimpleNamespace

import pytest

import helios.providers.ws_client as ws_mod
from helios.providers.ws_client import WsClient


class FakeWebSocket:
    def __init__(self):
        self._messages: asyncio.Queue[str] = asyncio.Queue()
        self.sent: list[str] = []
        self._closed = False
        self.close_calls = 0

    # Async iteration interface
    def __aiter__(self):
        return self

    async def __anext__(self):
        msg = await self._messages.get()
        if msg == "__RAISE__":
            raise RuntimeError("recv error")
        return msg

    async def send(self, data: str):
        self.sent.append(data)

    def feed(self, data: dict):
        self._messages.put_nowait(json.dumps(data))

    async def ping(self):
        fut = asyncio.get_event_loop().create_future()
        fut.set_result(None)
        return fut

    async def close(self):
        self._closed = True
        self.close_calls += 1

    @property
    def closed(self) -> bool:
        return self._closed


@pytest.mark.asyncio
async def test_ws_client_request_response_roundtrip(monkeypatch):
    fake = FakeWebSocket()

    async def _connect(url, extra_headers=None):  # noqa: ARG001
        return fake

    monkeypatch.setattr(ws_mod, "websockets", SimpleNamespace(connect=_connect))
    c = WsClient("ws://localhost", ping_interval=0)  # disable heartbeat
    await c.connect()

    async def do_req():
        return await c._request("getVersion", [])

    task = asyncio.create_task(do_req())
    # Read last sent, capture id and reply
    await asyncio.sleep(0)  # allow send to occur
    assert fake.sent
    req = json.loads(fake.sent[-1])
    fake.feed({"jsonrpc": "2.0", "id": req["id"], "result": {"version": 1}})
    out = await task
    assert out == {"version": 1}
    await c.close()


@pytest.mark.asyncio
async def test_ws_client_subscribe_and_notification_routing(monkeypatch):
    fake = FakeWebSocket()

    async def _connect(url, extra_headers=None):  # noqa: ARG001
        return fake

    monkeypatch.setattr(ws_mod, "websockets", SimpleNamespace(connect=_connect))
    c = WsClient("ws://x", ping_interval=0)
    await c.connect()

    received = {}

    async def do_sub():
        return await c.subscribe_logs(
            mentions=["A"], on_log=lambda x: received.update(x)
        )

    t = asyncio.create_task(do_sub())
    await asyncio.sleep(0)
    req = json.loads(fake.sent[-1])
    # Respond with subscription id 42
    fake.feed({"jsonrpc": "2.0", "id": req["id"], "result": 42})
    sub_id = await t
    assert sub_id == 42
    # Now feed a notification
    fake.feed(
        {
            "method": "logsNotification",
            "params": {"subscription": 42, "result": {"a": 1}},
        }
    )
    await asyncio.sleep(0)
    assert received == {"a": 1}
    await c.close()


@pytest.mark.asyncio
async def test_ws_client_reconnect_on_recv_error(monkeypatch):
    calls = {"connects": 0}
    fake_first = FakeWebSocket()
    fake_second = FakeWebSocket()

    async def _connect(url, extra_headers=None):  # noqa: ARG001
        calls["connects"] += 1
        return fake_first if calls["connects"] == 1 else fake_second

    monkeypatch.setattr(ws_mod, "websockets", SimpleNamespace(connect=_connect))
    monkeypatch.setattr(ws_mod, "random", SimpleNamespace(uniform=lambda a, b: 1.0))
    c = WsClient("ws://y", ping_interval=0, reconnect_backoff=(0.01, 0.02))
    await c.connect()
    # Trigger recv error
    fake_first._messages.put_nowait("__RAISE__")
    # Give loop time to handle and reconnect
    await asyncio.sleep(0.05)
    assert calls["connects"] >= 2
    await c.close()


@pytest.mark.asyncio
async def test_ws_client_heartbeat_forces_reconnect_on_stall(monkeypatch):
    fake = FakeWebSocket()

    async def _connect(url, extra_headers=None):  # noqa: ARG001
        return fake

    monkeypatch.setattr(ws_mod, "websockets", SimpleNamespace(connect=_connect))

    class _Metrics:
        def __getattr__(self, name):  # provide no-op counters/gauges
            return SimpleNamespace(
                inc=lambda *a, **k: None,
                set=lambda *a, **k: None,
                labels=lambda *a, **k: SimpleNamespace(inc=lambda *a, **k: None),
            )

    c = WsClient(
        "ws://z", ping_interval=0.02, heartbeat_timeout=0.02, metrics=_Metrics()
    )
    await c.connect()

    # Make ping never resolve to trigger timeout
    async def slow_ping():
        # return a future that never completes
        return asyncio.get_event_loop().create_future()

    fake.ping = slow_ping  # type: ignore[method-assign]
    await asyncio.sleep(0.06)
    # Heartbeat should attempt to close the connection
    assert fake.close_calls >= 1
    await c.close()
