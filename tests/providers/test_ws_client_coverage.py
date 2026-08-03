import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from helios.providers.ws_client import WsClient


class _DummyConn:
    def __init__(self):
        self.closed = False
        self._sent = []
        self._iter_exc = None

    def set_iter_exception(self, exc):
        self._iter_exc = exc

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._iter_exc is not None:
            exc = self._iter_exc
            self._iter_exc = None
            raise exc
        raise StopAsyncIteration

    async def ping(self):  # noqa: D401
        fut = asyncio.get_running_loop().create_future()
        fut.set_result(True)
        return fut

    async def send(self, data):  # noqa: D401
        self._sent.append(data)

    async def close(self):  # noqa: D401
        self.closed = True


class _RecordedCounter:
    def __init__(self) -> None:
        self.count = 0

    def inc(self) -> None:
        self.count += 1


class _RecordedLabeledCounter:
    def __init__(self) -> None:
        self.calls: list[dict[str, str]] = []

    def labels(self, **labels: str):
        parent = self

        class _BoundCounter:
            def inc(self_inner) -> None:
                parent.calls.append(dict(labels))

        return _BoundCounter()


class _RecordedGauge:
    def __init__(self) -> None:
        self.values: list[float] = []

    def set(self, value: float) -> None:
        self.values.append(value)


class _RecordedHistogram:
    def __init__(self) -> None:
        self.observations: list[float] = []

    def observe(self, value: float) -> None:
        self.observations.append(value)


class _WsMetricsRecorder:
    def __init__(self) -> None:
        self.c_connects_total = _RecordedCounter()
        self.c_disconnects_total = _RecordedLabeledCounter()
        self.c_messages_received_total = _RecordedCounter()
        self.c_callback_errors_total = _RecordedLabeledCounter()
        self.c_reconnect_attempts_total = _RecordedLabeledCounter()
        self.c_reconnect_successes_total = _RecordedCounter()
        self.c_reconnect_failures_total = _RecordedLabeledCounter()
        self.h_reconnect_duration_seconds = _RecordedHistogram()
        self.g_connection_active = _RecordedGauge()
        self.state_transitions: list[str] = []

    def set_state(self, state: str) -> None:
        self.state_transitions.append(state)


@pytest.mark.asyncio
async def test_connect_and_close_without_background_loops(monkeypatch):
    conn = _DummyConn()
    monkeypatch.setattr("websockets.connect", AsyncMock(return_value=conn))
    # Avoid spinning real loops by stubbing internal methods
    with (
        patch.object(WsClient, "_recv_loop", new=AsyncMock(return_value=None)),
        patch.object(WsClient, "_heartbeat_loop", new=AsyncMock(return_value=None)),
    ):
        called = {"connected": False}

        def on_connected():
            called["connected"] = True
            raise RuntimeError("ignore")

        metrics = _WsMetricsRecorder()
        ws = WsClient("wss://x", on_connected=on_connected, metrics=metrics)
        await ws.connect()
        await ws.connect()
        assert ws._conn is conn
        await ws.close()
        assert conn.closed is True
        assert called["connected"] is True
        assert metrics.c_connects_total.count == 1
        assert metrics.c_disconnects_total.calls == [{"reason": "client_close"}]
        assert metrics.g_connection_active.values == [1, 0]
        assert metrics.state_transitions == ["connected", "disconnected"]


@pytest.mark.asyncio
async def test_request_and_response_path(monkeypatch):
    conn = _DummyConn()
    monkeypatch.setattr("websockets.connect", AsyncMock(return_value=conn))
    ws = WsClient("wss://x")

    async def _send_and_complete(payload):
        # Complete the future immediately
        fut = ws._pending[payload["id"]]
        fut.set_result({"ok": True})

    ws._send = _send_and_complete  # type: ignore

    out = await ws._request("getHealth", [])
    assert out == {"ok": True}


@pytest.mark.asyncio
async def test_request_send_failure_cleans_pending_and_forces_reconnect():
    ws = WsClient("wss://x")
    ws._conn = _DummyConn()
    ws._send = AsyncMock(side_effect=RuntimeError("send failed"))  # type: ignore[method-assign]
    ws._force_reconnect = AsyncMock(return_value=None)  # type: ignore[method-assign]

    with pytest.raises(RuntimeError, match="send failed"):
        await ws._request("logsSubscribe", [])

    assert ws._pending == {}
    ws._force_reconnect.assert_awaited_once_with("request_send_failed")


@pytest.mark.asyncio
async def test_request_timeout_cleans_pending_and_forces_reconnect():
    ws = WsClient("wss://x", request_timeout=0.01)
    ws._conn = _DummyConn()
    ws._send = AsyncMock(return_value=None)  # type: ignore[method-assign]
    ws._force_reconnect = AsyncMock(return_value=None)  # type: ignore[method-assign]

    with pytest.raises(asyncio.TimeoutError):
        await ws._request("logsSubscribe", [])

    assert ws._pending == {}
    ws._force_reconnect.assert_awaited_once_with("request_timeout")


@pytest.mark.asyncio
async def test_request_cancelled_during_send_cleans_pending_without_reconnect():
    ws = WsClient("wss://x")
    ws._conn = _DummyConn()
    started = asyncio.Event()
    release = asyncio.Event()

    async def blocking_send(_payload):
        started.set()
        await release.wait()

    ws._send = blocking_send  # type: ignore[method-assign]
    ws._force_reconnect = AsyncMock(return_value=None)  # type: ignore[method-assign]

    task = asyncio.create_task(ws._request("logsSubscribe", []))
    await started.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert ws._pending == {}
    ws._force_reconnect.assert_not_awaited()


@pytest.mark.asyncio
async def test_pending_request_abandoned_by_reconnect_does_not_timeout_fresh_socket():
    ws = WsClient("wss://x", request_timeout=60.0)
    ws._conn = _DummyConn()
    sent = asyncio.Event()

    async def fake_send(_payload):
        sent.set()

    ws._send = fake_send  # type: ignore[method-assign]
    ws._reconnect = AsyncMock(return_value=None)  # type: ignore[method-assign]

    request_task = asyncio.create_task(ws._request("logsSubscribe", []))
    await sent.wait()

    with patch("asyncio.sleep", new=AsyncMock(return_value=None)):
        reconnect_task = ws._schedule_reconnect("recv_loop_error")
        assert reconnect_task is not None
        await reconnect_task

    with pytest.raises(RuntimeError, match="abandoned during reconnect"):
        await request_task

    assert ws._pending == {}
    ws._reconnect.assert_awaited_once()


@pytest.mark.asyncio
async def test_request_rpc_error_does_not_force_transport_reconnect():
    ws = WsClient("wss://x")
    ws._conn = _DummyConn()
    ws._force_reconnect = AsyncMock(return_value=None)  # type: ignore[method-assign]

    async def _send_and_fail(payload):
        fut = ws._pending[payload["id"]]
        fut.set_exception(RuntimeError("provider rejected subscription"))

    ws._send = _send_and_fail  # type: ignore[method-assign]

    with pytest.raises(RuntimeError, match="provider rejected subscription"):
        await ws._request("logsSubscribe", [])

    assert ws._pending == {}
    ws._force_reconnect.assert_not_awaited()


@pytest.mark.asyncio
async def test_recv_loop_error_response_sets_exception():
    ws = WsClient("wss://x")
    # Prepare pending future
    fut = asyncio.get_event_loop().create_future()
    ws._pending[5] = fut

    class _Conn(_DummyConn):
        def __init__(self):
            super().__init__()
            self._msgs = [json.dumps({"id": 5, "error": {"message": "x"}})]

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self._msgs:
                raise StopAsyncIteration
            return self._msgs.pop(0)

    ws._conn = _Conn()
    ws._closing = True
    await ws._recv_loop()
    assert fut.done() and isinstance(fut.exception(), RuntimeError)


@pytest.mark.asyncio
async def test_recv_loop_ignores_non_notification_and_missing_subscription():
    ws = WsClient("wss://x")

    class _Conn(_DummyConn):
        def __init__(self):
            super().__init__()
            self._msgs = [
                json.dumps({"method": "notice", "params": {}}),
                json.dumps({"params": {"subscription": None}}),
            ]

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self._msgs:
                raise StopAsyncIteration
            return self._msgs.pop(0)

    ws._conn = _Conn()
    ws._closing = True
    await ws._recv_loop()


@pytest.mark.asyncio
async def test_recv_loop_counts_messages_and_async_callback_errors() -> None:
    ws = WsClient("wss://x")
    metrics = _WsMetricsRecorder()
    ws._metrics = metrics

    async def bad_cb(_payload):
        raise RuntimeError("boom")

    ws._subs[1] = ("logs", bad_cb)

    class _Conn(_DummyConn):
        def __init__(self):
            super().__init__()
            self._msgs = [
                json.dumps({"id": 5, "result": {"ok": True}}),
                json.dumps({"params": {"subscription": 1, "result": {"slot": 7}}}),
                json.dumps({"method": "notice", "params": {}}),
            ]

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self._msgs:
                raise StopAsyncIteration
            return self._msgs.pop(0)

    fut = asyncio.get_event_loop().create_future()
    ws._pending[5] = fut
    ws._conn = _Conn()
    ws._closing = True

    await ws._recv_loop()
    if ws._callback_tasks:
        await asyncio.gather(*tuple(ws._callback_tasks), return_exceptions=True)

    assert fut.done() and fut.result() == {"ok": True}
    assert metrics.c_messages_received_total.count == 3
    assert metrics.c_callback_errors_total.calls == [
        {"source": "subscription_callback"}
    ]
    assert ws._callback_tasks == set()


@pytest.mark.asyncio
async def test_subscribe_and_unsubscribe(monkeypatch):
    ws = WsClient("wss://x")
    # Patch request to return increasing ids
    ids = [11, 12]
    calls = []

    async def fake_request(method, params):
        calls.append((method, params))
        return ids.pop(0)

    ws._request = fake_request  # type: ignore

    # Subscribe program and logs
    got = []
    sid_p = await ws.subscribe_program(
        "P",
        filters=[],
        commitment="confirmed",
        encoding="base64",
        on_update=lambda x: got.append(x),
    )
    sid_l = await ws.subscribe_logs(mentions=["X"], on_log=lambda x: got.append(x))
    assert isinstance(sid_p, int) and isinstance(sid_l, int)
    assert sid_p in ws._subs and sid_l in ws._subs
    assert calls == [
        (
            "programSubscribe",
            ["P", {"encoding": "base64", "commitment": "confirmed", "filters": []}],
        ),
        (
            "logsSubscribe",
            [{"mentions": ["X"]}, {"commitment": "confirmed"}],
        ),
    ]

    # Unsubscribe removes entries and calls request
    called = {"method": None}

    async def fake_req_unsub(method, params):
        called["method"] = method
        return 1

    ws._request = fake_req_unsub  # type: ignore
    await ws.unsubscribe(sid_p)
    assert called["method"] == "programUnsubscribe"
    # Unsubscribe non-existent is no-op
    await ws.unsubscribe(9999)


@pytest.mark.asyncio
async def test_send_triggers_connect_when_closed(monkeypatch):
    conn = _DummyConn()
    conn.closed = True
    ws = WsClient("wss://x")
    ws._conn = conn
    ws.connect = AsyncMock(side_effect=lambda: setattr(ws, "_conn", _DummyConn()))  # type: ignore
    await ws._send({"x": 1})
    assert isinstance(ws._conn, _DummyConn)


@pytest.mark.asyncio
async def test_heartbeat_triggers_force_reconnect(monkeypatch):
    ws = WsClient("wss://x", ping_interval=0.01, heartbeat_timeout=0.01)
    ws._conn = _DummyConn()
    # Metrics safe no-op
    ws._metrics = None
    reasons = []

    async def fake_force(reason):
        reasons.append(reason)
        raise asyncio.CancelledError()

    ws._force_reconnect = fake_force  # type: ignore
    # Force message age to exceed timeout to hit first branch
    ws._last_msg_ts = 0.0
    await ws._heartbeat_loop()
    assert reasons  # heartbeat_timeout triggered and forced reconnect


@pytest.mark.asyncio
async def test_heartbeat_pong_timeout(monkeypatch):
    ws = WsClient("wss://x", ping_interval=0.01, heartbeat_timeout=0.01)
    # Recent message, but ping will time out
    ws._last_msg_ts = asyncio.get_event_loop().time()

    class _Conn(_DummyConn):
        async def ping(self_inner):
            fut = asyncio.get_running_loop().create_future()
            # Do not resolve, to trigger timeout
            return fut

    ws._conn = _Conn()
    ws._metrics = None
    ws._force_reconnect = AsyncMock(return_value=None)  # type: ignore
    # Patch wait_for to immediately raise TimeoutError
    with patch("asyncio.wait_for", new=AsyncMock(side_effect=asyncio.TimeoutError())):
        await ws._heartbeat_loop()


@pytest.mark.asyncio
async def test_heartbeat_ping_failed(monkeypatch):
    ws = WsClient("wss://x", ping_interval=0.01, heartbeat_timeout=0.01)
    ws._last_msg_ts = asyncio.get_event_loop().time()

    class _Conn(_DummyConn):
        async def ping(self_inner):
            raise RuntimeError("no ping")

    ws._conn = _Conn()
    ws._metrics = None
    ws._force_reconnect = AsyncMock(return_value=None)  # type: ignore
    await ws._heartbeat_loop()


@pytest.mark.asyncio
async def test_heartbeat_ping_success_then_cancel(monkeypatch):
    ws = WsClient("wss://x", ping_interval=0.01, heartbeat_timeout=0.5)
    ws._last_msg_ts = asyncio.get_event_loop().time()  # fresh

    class _Conn(_DummyConn):
        async def ping(self_inner):
            f = asyncio.get_running_loop().create_future()
            f.set_result(True)
            return f

    ws._conn = _Conn()

    class _Metrics:
        def __init__(self):
            self.g_time_since_last_pong_seconds = type(
                "G", (), {"set": lambda self, v: None}
            )()

    ws._metrics = _Metrics()

    # Sleep side effect: first normal, second cancels loop
    async def sleep_side_effect(_):
        if not hasattr(sleep_side_effect, "n"):
            sleep_side_effect.n = 0
        sleep_side_effect.n += 1
        if sleep_side_effect.n >= 2:
            raise asyncio.CancelledError()
        return None

    with (
        patch("asyncio.sleep", new=AsyncMock(side_effect=sleep_side_effect)),
        patch("asyncio.wait_for", new=AsyncMock(return_value=None)),
    ):
        await ws._heartbeat_loop()


@pytest.mark.asyncio
async def test_heartbeat_updates_pong_age_gauge_before_ping():
    """The pong metric reports age, then resets to zero after a successful pong."""
    ws = WsClient("wss://x", ping_interval=0.01, heartbeat_timeout=0.5)
    loop = asyncio.get_event_loop()
    ws._last_msg_ts = loop.time()
    ws._last_pong_ts = loop.time() - 0.25
    ws._conn = _DummyConn()

    class _Metrics:
        def __init__(self) -> None:
            self.g_time_since_last_message_seconds = _RecordedGauge()
            self.g_time_since_last_pong_seconds = _RecordedGauge()

    metrics = _Metrics()
    ws._metrics = metrics

    async def sleep_side_effect(_seconds):
        if not hasattr(sleep_side_effect, "n"):
            sleep_side_effect.n = 0
        sleep_side_effect.n += 1
        if sleep_side_effect.n >= 2:
            raise asyncio.CancelledError()

    with patch("asyncio.sleep", new=AsyncMock(side_effect=sleep_side_effect)):
        await ws._heartbeat_loop()

    assert len(metrics.g_time_since_last_pong_seconds.values) >= 2
    assert metrics.g_time_since_last_pong_seconds.values[0] > 0
    assert metrics.g_time_since_last_pong_seconds.values[-1] == 0.0


@pytest.mark.asyncio
async def test_heartbeat_timeout_still_fires_when_message_age_metric_fails():
    """Message-age metric failures must not hide stale websocket liveness."""
    ws = WsClient("wss://x", ping_interval=0.01, heartbeat_timeout=0.01)
    ws._last_msg_ts = 0.0
    ws._conn = _DummyConn()

    class _Metrics:
        def __init__(self):
            self.g_time_since_last_message_seconds = type(
                "G",
                (),
                {"set": lambda _s, _v: (_ for _ in ()).throw(RuntimeError("set fail"))},
            )()
            self.c_heartbeat_failures_total = type("C", (), {"inc": lambda _s: None})()

    ws._metrics = _Metrics()
    ws._force_reconnect = AsyncMock(return_value=None)  # type: ignore[assignment]

    async def sleep_side_effect(_delay):
        if not hasattr(sleep_side_effect, "n"):
            sleep_side_effect.n = 0
        sleep_side_effect.n += 1
        if sleep_side_effect.n >= 2:
            raise asyncio.CancelledError()
        return None

    with patch("asyncio.sleep", new=AsyncMock(side_effect=sleep_side_effect)):
        await ws._heartbeat_loop()

    ws._force_reconnect.assert_awaited_once_with("heartbeat_timeout")


@pytest.mark.asyncio
async def test_heartbeat_pong_metric_failure_does_not_force_reconnect():
    """Pong metric failures must not be treated as ping failures."""
    ws = WsClient("wss://x", ping_interval=0.01, heartbeat_timeout=0.5)
    ws._last_msg_ts = asyncio.get_event_loop().time()
    ws._conn = _DummyConn()

    class _Metrics:
        def __init__(self):
            self.g_time_since_last_message_seconds = type(
                "G", (), {"set": lambda _s, _v: None}
            )()
            self.g_time_since_last_pong_seconds = type(
                "G",
                (),
                {"set": lambda _s, _v: (_ for _ in ()).throw(RuntimeError("set fail"))},
            )()
            self.c_heartbeat_failures_total = type("C", (), {"inc": lambda _s: None})()

    ws._metrics = _Metrics()
    ws._force_reconnect = AsyncMock(return_value=None)  # type: ignore[assignment]

    async def sleep_side_effect(_delay):
        if not hasattr(sleep_side_effect, "n"):
            sleep_side_effect.n = 0
        sleep_side_effect.n += 1
        if sleep_side_effect.n >= 2:
            raise asyncio.CancelledError()
        return None

    with (
        patch("asyncio.sleep", new=AsyncMock(side_effect=sleep_side_effect)),
        patch("asyncio.wait_for", new=AsyncMock(return_value=None)),
    ):
        await ws._heartbeat_loop()

    ws._force_reconnect.assert_not_awaited()


@pytest.mark.asyncio
async def test_recv_loop_last_msg_timestamp_exception(monkeypatch):
    ws = WsClient("wss://x")

    class _Conn(_DummyConn):
        def __init__(self):
            super().__init__()
            self._msgs = [json.dumps({"id": 1, "result": {}})]

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self._msgs:
                raise StopAsyncIteration
            return self._msgs.pop(0)

    ws._conn = _Conn()
    ws._closing = True
    # Patch get_event_loop to raise in timestamp update
    loop = asyncio.get_event_loop()
    with patch(
        "helios.providers.ws_client.asyncio.get_event_loop",
        side_effect=RuntimeError("x"),
    ):
        # Create pending future to accept result using original loop
        fut = loop.create_future()
        ws._pending[1] = fut
        await ws._recv_loop()
        assert fut.done()


@pytest.mark.asyncio
async def test_reconnect_success_metrics_exception(monkeypatch):
    ws = WsClient("wss://x")
    conn = _DummyConn()
    conn.set_iter_exception(RuntimeError("boom"))
    ws._conn = conn

    def on_reconnected():
        return None

    ws._on_reconnected = on_reconnected

    class _Metrics:
        def __init__(self):
            class _Bad:
                def inc(self_inner):
                    raise RuntimeError("metric fail")

            self.c_reconnect_successes_total = _Bad()

            def set_state(_s):
                raise RuntimeError("state fail")

            self.set_state = set_state

    ws._metrics = _Metrics()
    ws._reconnect = AsyncMock(return_value=None)  # type: ignore
    with patch("asyncio.sleep", new=AsyncMock(return_value=None)):
        await ws._recv_loop()


@pytest.mark.asyncio
async def test_reconnect_failure_metrics_and_fatal_exceptions(monkeypatch):
    ws = WsClient("wss://x")
    conn = _DummyConn()
    conn.set_iter_exception(RuntimeError("boom"))
    ws._conn = conn

    class _Metrics:
        def __init__(self):
            class _BadLabels:
                def inc(self_inner):
                    raise RuntimeError("inc fail")

            class _Bad:
                def labels(self_inner, reason):
                    raise RuntimeError("label fail")

            self.c_reconnect_failures_total = _Bad()

    ws._metrics = _Metrics()
    ws._max_reconnect_attempts = 1

    def fatal():
        raise RuntimeError("fatal fail")

    ws._on_fatal_disconnect = fatal
    ws._reconnect = AsyncMock(side_effect=RuntimeError("still boom"))  # type: ignore
    with patch("asyncio.sleep", new=AsyncMock(return_value=None)):
        await ws._recv_loop()


@pytest.mark.asyncio
async def test_recv_loop_reconnect_exhaustion(monkeypatch):
    # Simulate recv loop exception and capped reconnect attempts
    ws = WsClient("wss://x")
    conn = _DummyConn()
    conn.set_iter_exception(RuntimeError("boom"))
    ws._conn = conn
    ws._max_reconnect_attempts = 1
    # Patch reconnect to raise again, and sleep to no-op
    ws._reconnect = AsyncMock(side_effect=RuntimeError("fail again"))  # type: ignore
    with patch("asyncio.sleep", new=AsyncMock(return_value=None)):
        # Run a single pass; should mark exhausted and return
        await ws._recv_loop()
    assert ws.reconnect_exhausted is True


@pytest.mark.asyncio
async def test_recv_loop_reconnect_metrics_are_recorded(monkeypatch):
    ws = WsClient("wss://x")
    conn = _DummyConn()
    conn.set_iter_exception(RuntimeError("boom"))
    ws._conn = conn
    ws._metrics = _WsMetricsRecorder()
    ws._reconnect = AsyncMock(return_value=None)  # type: ignore[assignment]

    with patch("asyncio.sleep", new=AsyncMock(return_value=None)):
        await ws._recv_loop()

    metrics = ws._metrics
    assert metrics.c_disconnects_total.calls == [{"reason": "recv_loop_error"}]
    assert metrics.g_connection_active.values == [0, 1]
    assert metrics.c_reconnect_attempts_total.calls == [{"attempt_number": "1"}]
    assert metrics.c_reconnect_successes_total.count == 1
    assert len(metrics.h_reconnect_duration_seconds.observations) == 1
    assert metrics.h_reconnect_duration_seconds.observations[0] >= 0.0
    assert metrics.state_transitions == ["reconnecting", "connected"]


@pytest.mark.asyncio
async def test_recv_loop_normal_end_triggers_reconnect() -> None:
    """A clean websocket iterator end is still a disconnect unless the client is closing."""
    ws = WsClient("wss://x")
    ws._conn = _DummyConn()
    ws._metrics = _WsMetricsRecorder()
    ws._reconnect = AsyncMock(return_value=None)  # type: ignore[assignment]

    with patch("asyncio.sleep", new=AsyncMock(return_value=None)):
        await ws._recv_loop()

    ws._reconnect.assert_awaited_once()
    assert ws._metrics.c_disconnects_total.calls == [{"reason": "recv_loop_ended"}]


@pytest.mark.asyncio
async def test_connect_resets_liveness_timestamps_and_starts_replacement_heartbeat(
    monkeypatch,
) -> None:
    """Reconnects start fresh liveness state and replace heartbeat task cleared by force."""
    ws = WsClient("wss://x", ping_interval=1, heartbeat_timeout=5)
    first_conn = _DummyConn()
    second_conn = _DummyConn()
    connects = [first_conn, second_conn]

    async def _connect(_url: str, **_kwargs: object) -> _DummyConn:
        return connects.pop(0)

    monkeypatch.setattr("websockets.connect", _connect)
    with patch.object(WsClient, "_recv_loop", new=AsyncMock(return_value=None)):
        await ws.connect()
        first_heartbeat = ws._heartbeat_task
        assert first_heartbeat is not None
        first_heartbeat.cancel()
        await asyncio.gather(first_heartbeat, return_exceptions=True)
        ws._last_msg_ts = 0.0
        ws._last_pong_ts = 0.0
        ws._heartbeat_task = None
        await ws._reconnect()

    assert ws._last_msg_ts > 0
    assert ws._last_pong_ts > 0
    assert ws._heartbeat_task is not None
    assert ws._heartbeat_task is not first_heartbeat
    await ws.close()


@pytest.mark.asyncio
async def test_recv_loop_notification_and_callback_error_logging(monkeypatch):
    ws = WsClient("wss://x")
    ws._callback_error_count = 99
    called = {"count": 0}

    def bad_cb(_):
        called["count"] += 1
        raise RuntimeError("boom")

    ws._subs[1] = ("logs", bad_cb)

    # Connection yields one notification and then ends
    class _Conn(_DummyConn):
        def __init__(self):
            super().__init__()
            self._msgs = [json.dumps({"params": {"subscription": 1, "result": {}}})]

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self._msgs:
                raise StopAsyncIteration
            return self._msgs.pop(0)

    ws._conn = _Conn()
    ws._closing = True
    await ws._recv_loop()
    assert called["count"] == 1


@pytest.mark.asyncio
async def test_reconnect_success_with_on_reconnected_coroutine(monkeypatch):
    ws = WsClient("wss://x")
    # conn that raises to enter reconnect loop
    conn = _DummyConn()
    conn.set_iter_exception(RuntimeError("boom"))
    ws._conn = conn

    async def on_reconnected():
        return None

    ws._on_reconnected = on_reconnected
    ws._reconnect = AsyncMock(return_value=None)  # type: ignore
    with patch("asyncio.sleep", new=AsyncMock(return_value=None)):
        await ws._recv_loop()


@pytest.mark.asyncio
async def test_reconnect_success_noncoroutine_on_reconnected_with_metrics(monkeypatch):
    ws = WsClient("wss://x")
    conn = _DummyConn()
    conn.set_iter_exception(RuntimeError("boom"))
    ws._conn = conn
    called = {"count": 0}

    def on_reconnected():
        called["count"] += 1

    ws._on_reconnected = on_reconnected

    class _Metrics:
        def __init__(self):
            self.c_reconnect_successes_total = type(
                "M", (), {"inc": lambda self: None}
            )()
            self.set_state = lambda s: None

    ws._metrics = _Metrics()
    ws._reconnect = AsyncMock(return_value=None)  # type: ignore
    with patch("asyncio.sleep", new=AsyncMock(return_value=None)):
        await ws._recv_loop()
    assert called["count"] == 1


@pytest.mark.asyncio
async def test_reconnect_failure_with_metrics_and_fatal(monkeypatch):
    ws = WsClient("wss://x")
    conn = _DummyConn()
    conn.set_iter_exception(RuntimeError("boom"))
    ws._conn = conn

    class _Metrics:
        def __init__(self):
            self.fail = []
            self.c_reconnect_failures_total = type(
                "M",
                (),
                {
                    "labels": lambda self, reason: type(
                        "L", (), {"inc": lambda self: None}
                    )()
                },
            )()

    ws._metrics = _Metrics()
    ws._max_reconnect_attempts = 1
    fatal = {"called": False}
    ws._on_fatal_disconnect = lambda: fatal.__setitem__("called", True)
    ws._reconnect = AsyncMock(side_effect=RuntimeError("still boom"))  # type: ignore
    with patch("asyncio.sleep", new=AsyncMock(return_value=None)):
        await ws._recv_loop()
    assert ws.reconnect_exhausted is True and fatal["called"] is True


@pytest.mark.asyncio
async def test_reconnect_failure_critical_logging_exceptions_are_swallowed(monkeypatch):
    ws = WsClient("wss://x")
    conn = _DummyConn()
    conn.set_iter_exception(RuntimeError("boom"))
    ws._conn = conn
    ws._logger = MagicMock()
    ws._logger.critical.side_effect = RuntimeError("log fail")
    ws._max_reconnect_attempts = 1
    fatal = {"called": False}
    ws._on_fatal_disconnect = lambda: fatal.__setitem__("called", True)
    ws._reconnect = AsyncMock(side_effect=RuntimeError("still boom"))  # type: ignore

    with patch("asyncio.sleep", new=AsyncMock(return_value=None)):
        await ws._recv_loop()

    assert ws.reconnect_exhausted is True and fatal["called"] is True


@pytest.mark.asyncio
async def test_recv_loop_callback_warning_logging_exceptions_are_swallowed():
    """Logger failures during callback-error throttled logging must not crash the receive loop."""
    ws = WsClient("wss://x")
    ws._callback_error_count = 99
    ws._logger = MagicMock()
    ws._logger.warning.side_effect = RuntimeError("logger broken")

    def bad_cb(_payload):
        raise RuntimeError("boom")

    ws._subs[1] = ("logs", bad_cb)

    class _Conn(_DummyConn):
        def __init__(self):
            super().__init__()
            self._msgs = [json.dumps({"params": {"subscription": 1, "result": {}}})]

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self._msgs:
                raise StopAsyncIteration
            return self._msgs.pop(0)

    ws._conn = _Conn()
    ws._closing = True
    await ws._recv_loop()
    assert ws._callback_error_count == 100


@pytest.mark.asyncio
async def test_subscribe_raw_wrappers_delegate_to_internal_subscribe_helpers():
    """Manager-facing subscribe_raw_* helpers delegate to the same low-level subscription code."""
    ws = WsClient("wss://x")
    ids = [123, 456]

    async def fake_request(method, params):
        assert method in ("programSubscribe", "logsSubscribe")
        return ids.pop(0)

    ws._request = fake_request  # type: ignore[assignment]

    sid_prog = await ws.subscribe_raw_program(
        "P", {"encoding": "base64"}, on_update=lambda _x: None
    )
    sid_logs = await ws.subscribe_raw_logs({"mentions": ["A"]}, on_log=lambda _x: None)

    assert sid_prog == 123
    assert sid_logs == 456
    assert sid_prog in ws._subs and sid_logs in ws._subs


@pytest.mark.asyncio
async def test_unsubscribe_request_failure_is_swallowed():
    """Unsubscribe is best-effort: request errors are swallowed and subscription entry removed."""
    ws = WsClient("wss://x")
    ws._subs[9] = ("program", lambda _x: None)
    ws._request = AsyncMock(side_effect=RuntimeError("fail"))  # type: ignore[assignment]

    await ws.unsubscribe(9)
    assert 9 not in ws._subs


@pytest.mark.asyncio
async def test_reconnect_and_force_reconnect_swallow_close_errors():
    """Reconnect helpers treat connection close as best-effort and must still proceed."""
    ws = WsClient("wss://x")

    conn = MagicMock()
    conn.closed = False
    conn.close = AsyncMock(side_effect=RuntimeError("close fail"))
    ws._conn = conn

    ws.connect = AsyncMock(return_value=None)  # type: ignore[assignment]
    await ws._reconnect()
    ws.connect.assert_awaited_once()

    ws._run_reconnect_loop = AsyncMock(return_value=None)  # type: ignore[method-assign]
    await ws._force_reconnect("reason")
    assert ws._reconnect_task is not None
    await ws._reconnect_task
    ws._run_reconnect_loop.assert_awaited_once_with("reason")


@pytest.mark.asyncio
async def test_force_reconnect_cancels_stale_recv_loop_and_schedules_recovery():
    """Heartbeat-forced reconnect must not depend on close waking the receive loop."""
    ws = WsClient("wss://x")

    conn = MagicMock()
    conn.closed = False
    conn.close = AsyncMock(side_effect=RuntimeError("close fail"))
    ws._conn = conn
    recv_task = asyncio.create_task(asyncio.sleep(60))
    ws._recv_task = recv_task
    ws._run_reconnect_loop = AsyncMock(return_value=None)  # type: ignore[method-assign]

    await ws._force_reconnect("ping_failed")
    assert recv_task.cancelled() or recv_task.cancelling()
    assert ws._reconnect_task is not None
    await ws._reconnect_task
    ws._run_reconnect_loop.assert_awaited_once_with("ping_failed")
    await asyncio.gather(recv_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_force_reconnect_does_not_cancel_shared_reconnect_task():
    """Cancelling a stale receive task must not cancel the recovery task it awaited."""
    ws = WsClient("wss://x")
    started = asyncio.Event()
    release = asyncio.Event()

    async def fake_reconnect_loop(_reason):
        started.set()
        await release.wait()

    ws._run_reconnect_loop = fake_reconnect_loop  # type: ignore[method-assign]
    ws._conn = _DummyConn()
    recv_task = asyncio.create_task(ws._recv_loop())
    ws._recv_task = recv_task
    await started.wait()

    await ws._force_reconnect("ping_failed")
    assert ws._reconnect_task is not None
    assert not ws._reconnect_task.cancelled()

    release.set()
    await ws._reconnect_task
    await asyncio.gather(recv_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_force_reconnect_does_not_duplicate_completed_reconnect_task():
    """If recv-loop recovery starts during forced close, heartbeat must not start a second one."""
    ws = WsClient("wss://x")
    close_started = asyncio.Event()
    release_close = asyncio.Event()
    reconnect_reasons: list[str] = []

    class _SlowCloseConn(_DummyConn):
        async def close(self):
            close_started.set()
            await release_close.wait()
            self.closed = True

    async def fake_reconnect_loop(reason):
        reconnect_reasons.append(reason)

    ws._conn = _SlowCloseConn()
    ws._run_reconnect_loop = fake_reconnect_loop  # type: ignore[method-assign]
    force_task = asyncio.create_task(ws._force_reconnect("ping_failed"))
    await close_started.wait()
    scheduled = ws._schedule_reconnect("ping_failed")
    assert scheduled is not None
    await scheduled
    release_close.set()
    await force_task

    assert reconnect_reasons == ["ping_failed"]


@pytest.mark.asyncio
async def test_reconnect_replaces_close_failing_open_connection(monkeypatch):
    """A close-failing connection that still reports open must not short-circuit connect."""
    ws = WsClient("wss://x")
    stale_conn = MagicMock()
    stale_conn.closed = False
    stale_conn.close = AsyncMock(side_effect=RuntimeError("close fail"))
    fresh_conn = _DummyConn()
    ws._conn = stale_conn
    connect_mock = AsyncMock(return_value=fresh_conn)
    monkeypatch.setattr("websockets.connect", connect_mock)

    with (
        patch.object(WsClient, "_recv_loop", new=AsyncMock(return_value=None)),
        patch.object(WsClient, "_heartbeat_loop", new=AsyncMock(return_value=None)),
    ):
        await ws._reconnect()

    connect_mock.assert_awaited_once()
    assert ws._conn is fresh_conn


@pytest.mark.asyncio
async def test_reconnect_hook_failure_is_not_reported_as_connected_success():
    """Subscription-restore hook failures must keep reconnect from looking healthy."""
    fatal_called = False

    def on_fatal() -> None:
        nonlocal fatal_called
        fatal_called = True

    ws = WsClient("wss://x", max_reconnect_attempts=1, on_fatal_disconnect=on_fatal)
    metrics = _WsMetricsRecorder()
    ws._metrics = metrics

    def on_reconnected():
        raise RuntimeError("hook fail")

    ws._on_reconnected = on_reconnected
    ws._reconnect = AsyncMock(return_value=None)  # type: ignore[assignment]
    with patch("asyncio.sleep", new=AsyncMock(return_value=None)):
        await ws._run_reconnect_loop("recv_loop_error")

    assert metrics.c_reconnect_successes_total.count == 0
    assert "connected" not in metrics.state_transitions
    assert fatal_called is True


@pytest.mark.asyncio
async def test_real_reconnect_restore_failures_exhaust_attempts(monkeypatch):
    """Real reconnect connects must not reset bounded restore-failure attempts."""
    fatal_called = False

    def on_fatal() -> None:
        nonlocal fatal_called
        fatal_called = True

    ws = WsClient("wss://x", max_reconnect_attempts=2, on_fatal_disconnect=on_fatal)
    metrics = _WsMetricsRecorder()
    ws._metrics = metrics
    connect_mock = AsyncMock(side_effect=[_DummyConn(), _DummyConn()])
    monkeypatch.setattr("websockets.connect", connect_mock)

    def on_reconnected() -> None:
        raise RuntimeError("restore failed")

    ws._on_reconnected = on_reconnected
    with (
        patch("asyncio.sleep", new=AsyncMock(return_value=None)),
        patch.object(WsClient, "_recv_loop", new=AsyncMock(return_value=None)),
        patch.object(WsClient, "_heartbeat_loop", new=AsyncMock(return_value=None)),
    ):
        await ws._run_reconnect_loop("recv_loop_error")

    assert fatal_called is True
    assert metrics.c_reconnect_attempts_total.calls == [
        {"attempt_number": "1"},
        {"attempt_number": "2"},
    ]
    assert metrics.c_reconnect_successes_total.count == 0
    assert "connected" not in metrics.state_transitions
    assert connect_mock.await_count == 2


@pytest.mark.asyncio
async def test_close_uses_bounded_connection_close():
    """Client close should route socket close through the bounded helper."""
    ws = WsClient("wss://x")
    ws._conn = _DummyConn()
    ws._close_current_connection_best_effort = AsyncMock()  # type: ignore[method-assign]

    await ws.close()

    ws._close_current_connection_best_effort.assert_awaited_once()


@pytest.mark.asyncio
async def test_heartbeat_timeout_logs_are_best_effort_even_if_logging_fails():
    """Heartbeat timeout path swallows logging/metrics errors and forces reconnect."""
    ws = WsClient("wss://x", ping_interval=0.01, heartbeat_timeout=0.01)
    ws._last_msg_ts = 0.0
    ws._conn = _DummyConn()

    ws._logger = MagicMock()
    ws._logger.error.side_effect = RuntimeError("log fail")

    class _Metrics:
        def __init__(self):
            self.g_time_since_last_message_seconds = type(
                "G", (), {"set": lambda _s, _v: None}
            )()
            self.c_heartbeat_failures_total = type(
                "C",
                (),
                {"inc": lambda _s: (_ for _ in ()).throw(RuntimeError("inc fail"))},
            )()

    ws._metrics = _Metrics()
    ws._force_reconnect = AsyncMock(return_value=None)  # type: ignore[assignment]
    with patch("asyncio.sleep", new=AsyncMock(return_value=None)):
        await ws._heartbeat_loop()

    ws._force_reconnect.assert_awaited_once_with("heartbeat_timeout")


@pytest.mark.asyncio
async def test_heartbeat_pong_timeout_logs_are_best_effort_even_if_logging_fails():
    """Pong timeout path swallows logging/metrics errors and forces reconnect."""
    ws = WsClient("wss://x", ping_interval=0.01, heartbeat_timeout=0.01)
    ws._last_msg_ts = asyncio.get_event_loop().time()

    class _Conn(_DummyConn):
        async def ping(self_inner):  # noqa: D401
            fut = asyncio.get_running_loop().create_future()
            return fut

    ws._conn = _Conn()
    ws._logger = MagicMock()
    ws._logger.error.side_effect = RuntimeError("log fail")

    class _Metrics:
        def __init__(self):
            self.c_heartbeat_failures_total = type(
                "C",
                (),
                {"inc": lambda _s: (_ for _ in ()).throw(RuntimeError("inc fail"))},
            )()

    ws._metrics = _Metrics()
    ws._force_reconnect = AsyncMock(return_value=None)  # type: ignore[assignment]

    with (
        patch("asyncio.sleep", new=AsyncMock(return_value=None)),
        patch("asyncio.wait_for", new=AsyncMock(side_effect=asyncio.TimeoutError())),
    ):
        await ws._heartbeat_loop()

    ws._force_reconnect.assert_awaited_once_with("pong_timeout")


@pytest.mark.asyncio
async def test_heartbeat_ping_failed_logs_are_best_effort_even_if_logging_fails():
    """Ping failure path swallows logging/metrics errors and forces reconnect."""
    ws = WsClient("wss://x", ping_interval=0.01, heartbeat_timeout=0.01)
    ws._last_msg_ts = asyncio.get_event_loop().time()

    class _Conn(_DummyConn):
        async def ping(self_inner):  # noqa: D401
            raise RuntimeError("no ping")

    ws._conn = _Conn()
    ws._logger = MagicMock()
    ws._logger.error.side_effect = RuntimeError("log fail")

    class _Metrics:
        def __init__(self):
            self.c_heartbeat_failures_total = type(
                "C",
                (),
                {"inc": lambda _s: (_ for _ in ()).throw(RuntimeError("inc fail"))},
            )()

    ws._metrics = _Metrics()
    ws._force_reconnect = AsyncMock(return_value=None)  # type: ignore[assignment]
    with patch("asyncio.sleep", new=AsyncMock(return_value=None)):
        await ws._heartbeat_loop()

    ws._force_reconnect.assert_awaited_once_with("ping_failed")


@pytest.mark.asyncio
async def test_heartbeat_crash_forces_reconnect():
    """Unexpected errors in heartbeat loop trigger a crash reconnect."""
    ws = WsClient("wss://x", ping_interval=0.01, heartbeat_timeout=0.01)
    ws._force_reconnect = AsyncMock(return_value=None)  # type: ignore[assignment]
    ws._logger = MagicMock()
    ws._logger.critical.side_effect = RuntimeError("log fail")

    class _Metrics:
        def __init__(self):
            self.c_heartbeat_crashes_total = type(
                "C",
                (),
                {"inc": lambda _s: (_ for _ in ()).throw(RuntimeError("inc fail"))},
            )()

    ws._metrics = _Metrics()

    with patch(
        "helios.providers.ws_client.asyncio.get_event_loop",
        side_effect=RuntimeError("no loop"),
    ):
        await ws._heartbeat_loop()

    ws._force_reconnect.assert_awaited_once_with("heartbeat_crash")
