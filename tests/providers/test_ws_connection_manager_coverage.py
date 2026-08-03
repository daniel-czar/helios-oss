import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from helios.providers.ws_connection_manager import (
    WebSocketConnectionManager,
    _SubEntry,
    _normalize_params_key,
)


class _Metrics:
    def __init__(self):
        self._labels_calls = []
        self._connect_count = 0
        self._disconnect_reasons = []
        self.c_duplicate_subscribe_total = SimpleNamespace(
            labels=lambda reason: SimpleNamespace(
                inc=lambda: self._labels_calls.append(reason)
            )
        )
        self.c_subscriptions_restored_total = SimpleNamespace(inc=lambda: None)
        self.c_subscription_restoration_failures_total = SimpleNamespace(
            inc=lambda: None
        )
        self.c_proactive_reconnects_total = SimpleNamespace(inc=lambda: None)
        self.c_proactive_reconnect_failures_total = SimpleNamespace(inc=lambda: None)
        self.g_subscriptions_active = SimpleNamespace(
            set=lambda v: setattr(self, "_subs_active", v)
        )
        self.g_connection_active = SimpleNamespace(
            set=lambda v: setattr(self, "_conn_active", v)
        )
        self.g_connection_age_seconds = SimpleNamespace(
            set=lambda v: setattr(self, "_age", v)
        )
        self.set_state = lambda s: setattr(self, "_state", s)
        self.c_connects_total = SimpleNamespace(
            inc=lambda: setattr(self, "_connect_count", self._connect_count + 1)
        )
        self.c_disconnects_total = SimpleNamespace(
            labels=lambda reason: SimpleNamespace(
                inc=lambda: self._disconnect_reasons.append(reason)
            )
        )


class _FakeClient:
    def __init__(self):
        self.calls = []
        self.subscribe_raw_logs = AsyncMock(return_value=1)
        self.subscribe_raw_program = AsyncMock(return_value=2)
        self._request = AsyncMock(return_value=1)
        self.connect = AsyncMock(return_value=None)
        self.close = AsyncMock(return_value=None)


def test_normalize_params_key_stability():
    a = _normalize_params_key("m", {"b": 1, "a": 2})
    b = _normalize_params_key("m", {"a": 2, "b": 1})
    assert a == b and a.startswith("m|")

    # Unhashable / unserializable params fall back
    class X: ...

    key = _normalize_params_key("m", {"x": X()})
    assert key.endswith("<unhashable>")


@pytest.mark.asyncio
async def test_subscribe_and_unsubscribe_and_metrics(monkeypatch):
    metrics = _Metrics()
    cfg = SimpleNamespace(WS_HEARTBEAT_INTERVAL=1, WS_HEARTBEAT_TIMEOUT=1)
    mgr = WebSocketConnectionManager(url="wss://x", config=cfg, metrics=metrics)
    # Inject fake client
    fc = _FakeClient()
    mgr._client = fc  # type: ignore

    sid_l = await mgr.subscribe_logs(mentions=["A"], on_log=lambda x: None)
    sid_p = await mgr.subscribe_program("P", filters=[], on_update=lambda x: None)
    assert sid_l in mgr._subs_by_id and sid_p in mgr._subs_by_id
    # Duplicate subscribe triggers metric label path
    await mgr.subscribe_logs(mentions=["A"], on_log=lambda x: None)
    assert metrics._subs_active >= 2

    # Unsubscribe current id
    await mgr.unsubscribe(sid_l)
    # Unsubscribe with stale id resolution
    entry = mgr._subs_by_id[sid_p]
    old = entry.current_id
    entry.previous_ids.add(old)
    entry.current_id = old + 100
    await mgr.unsubscribe(old)
    # Registry cleaned up
    assert entry.stable_uuid not in mgr._subs


@pytest.mark.asyncio
async def test_program_duplicate_and_restore_failures(monkeypatch):
    metrics = _Metrics()
    cfg = SimpleNamespace(WS_HEARTBEAT_INTERVAL=1, WS_HEARTBEAT_TIMEOUT=1)
    mgr = WebSocketConnectionManager(url="wss://x", config=cfg, metrics=metrics)
    fc = _FakeClient()
    mgr._client = fc  # type: ignore
    # First subscribe
    await mgr.subscribe_program("P", filters=[], on_update=lambda x: None)
    # Duplicate subscribe (same params) should touch duplicate counter
    await mgr.subscribe_program("P", filters=[], on_update=lambda x: None)
    # Force restoration failure
    mgr._client.subscribe_raw_program = AsyncMock(side_effect=RuntimeError("fail"))  # type: ignore
    await mgr._restore_subscriptions()

    # Fatal wrapper calls provided callback
    called = {"fatal": False}
    mgr._on_fatal = lambda: called.__setitem__("fatal", True)
    mgr._on_fatal_wrapper()
    assert called["fatal"] is True

    # Proactive reconnect failure increments metric
    from unittest.mock import patch

    with patch(
        "helios.providers.ws_connection_manager.WsClient", return_value=_FakeClient()
    ):
        # Force connect failure inside handoff
        class _BadClient(_FakeClient):
            def __init__(self):
                super().__init__()
                self.connect = AsyncMock(side_effect=RuntimeError("x"))

    with patch(
        "helios.providers.ws_connection_manager.WsClient", return_value=_BadClient()
    ):
        await mgr._graceful_handoff()


@pytest.mark.asyncio
async def test_subscribe_metrics_exceptions_and_on_connected_exceptions():
    # Metrics that throw in label/set paths
    class _BadMetrics(_Metrics):
        def __init__(self):
            super().__init__()

            class _Bad:
                def labels(self_inner, reason):
                    raise RuntimeError("label fail")

            self.c_duplicate_subscribe_total = _Bad()

            class _G:
                def set(self_inner, v):
                    raise RuntimeError("set fail")

            self.g_subscriptions_active = _G()

            class _Conn:
                def inc(self_inner):
                    raise RuntimeError("inc fail")

            self.c_connects_total = _Conn()

            def set_state(_s):
                raise RuntimeError("state fail")

            self.set_state = set_state

    metrics = _BadMetrics()
    cfg = SimpleNamespace(WS_HEARTBEAT_INTERVAL=1, WS_HEARTBEAT_TIMEOUT=1)
    mgr = WebSocketConnectionManager(url="wss://x", config=cfg, metrics=metrics)
    fc = _FakeClient()
    mgr._client = fc  # type: ignore
    # Prime one logs entry for duplicate path
    await mgr.subscribe_logs(mentions=["A"], on_log=lambda x: None)
    await mgr.subscribe_logs(
        mentions=["A"], on_log=lambda x: None
    )  # triggers duplicate metric exception path
    # Program duplicate exception path
    await mgr.subscribe_program("P", filters=[], on_update=lambda x: None)
    await mgr.subscribe_program("P", filters=[], on_update=lambda x: None)
    # on_connected metrics exception path
    mgr._on_connected()


@pytest.mark.asyncio
async def test_restore_metrics_exceptions_and_fatal_wrapper_exception():
    class _BadMetrics(_Metrics):
        def __init__(self):
            super().__init__()

            class _Inc:
                def inc(self_inner):
                    raise RuntimeError("inc fail")

            self.c_subscriptions_restored_total = _Inc()
            self.c_subscription_restoration_failures_total = _Inc()

    metrics = _BadMetrics()
    cfg = SimpleNamespace()
    mgr = WebSocketConnectionManager(url="wss://x", config=cfg, metrics=metrics)
    fc = _FakeClient()
    mgr._client = fc  # type: ignore
    # Seed both kinds and force one fail
    e1 = type(
        "E",
        (),
        {
            "method": "logsSubscribe",
            "params": {"mentions": ["A"], "commitment": "confirmed"},
            "callback": lambda x: None,
            "stable_uuid": "u1",
            "current_id": 1,
            "previous_ids": set(),
        },
    )()
    e2 = type(
        "E",
        (),
        {
            "method": "programSubscribe",
            "params": {
                "program_id": "P",
                "encoding": "base64",
                "commitment": "confirmed",
                "filters": [],
            },
            "callback": lambda x: None,
            "stable_uuid": "u2",
            "current_id": 2,
            "previous_ids": set(),
        },
    )()
    mgr._subs_by_id[1] = e1
    mgr._subs_by_id[2] = e2
    mgr._client.subscribe_raw_program = AsyncMock(side_effect=RuntimeError("fail"))  # type: ignore
    await mgr._restore_subscriptions()
    # Fatal wrapper exception is swallowed
    mgr._on_fatal = lambda: (_ for _ in ()).throw(RuntimeError("fatal fail"))
    mgr._on_fatal_wrapper()


@pytest.mark.asyncio
async def test_unsubscribe_nonexistent_returns(monkeypatch):
    metrics = _Metrics()
    cfg = SimpleNamespace()
    mgr = WebSocketConnectionManager(url="wss://x", config=cfg, metrics=metrics)
    # No entries; should simply return
    await mgr.unsubscribe(1234)


@pytest.mark.asyncio
async def test_restore_program_success(monkeypatch):
    metrics = _Metrics()
    cfg = SimpleNamespace()
    mgr = WebSocketConnectionManager(url="wss://x", config=cfg, metrics=metrics)
    fc = _FakeClient()
    fc.subscribe_raw_program = AsyncMock(return_value=55)
    mgr._client = fc  # type: ignore
    # Seed a program entry
    entry_id = 11
    entry = type(
        "E",
        (),
        {
            "method": "programSubscribe",
            "params": {
                "program_id": "P",
                "encoding": "base64",
                "commitment": "confirmed",
                "filters": [],
            },
            "callback": lambda x: None,
            "stable_uuid": "u",
            "current_id": entry_id,
            "previous_ids": set(),
        },
    )()
    mgr._subs_by_id[entry_id] = entry
    await mgr._restore_subscriptions()
    # New id present and old one stored
    assert any(
        55 == sid or entry_id in e.previous_ids for sid, e in mgr._subs_by_id.items()
    )


@pytest.mark.asyncio
async def test_on_reconnected_restore_failure_raises_and_marks_fatal():
    """Transport reconnect must not look successful after restore failure."""
    called = {"fatal": False}
    metrics = _Metrics()
    mgr = WebSocketConnectionManager(
        url="wss://x",
        config=SimpleNamespace(),
        metrics=metrics,
        on_fatal_disconnect=lambda: called.__setitem__("fatal", True),
    )
    fc = _FakeClient()
    fc.subscribe_raw_logs = AsyncMock(side_effect=RuntimeError("restore down"))
    mgr._client = fc  # type: ignore[assignment]
    entry = _SubEntry(
        method="logsSubscribe",
        params={"mentions": ["A"], "commitment": "confirmed"},
        callback=lambda _x: None,
        current_id=1,
    )
    mgr._subs_by_id = {1: entry}

    with pytest.raises(RuntimeError, match="subscription restoration failed"):
        await mgr._on_reconnected()

    assert called["fatal"] is True
    assert metrics._state == "disconnected"


@pytest.mark.asyncio
async def test_restore_subscriptions_preserves_entries_on_numeric_id_collision():
    mgr = WebSocketConnectionManager(url="wss://x", config=SimpleNamespace())
    fc = _FakeClient()
    fc.subscribe_raw_logs = AsyncMock(side_effect=[2, 3])
    mgr._client = fc  # type: ignore[assignment]
    first = _SubEntry(
        method="logsSubscribe",
        params={"mentions": ["A"], "commitment": "confirmed"},
        callback=lambda _x: None,
        current_id=1,
    )
    second = _SubEntry(
        method="logsSubscribe",
        params={"mentions": ["B"], "commitment": "confirmed"},
        callback=lambda _x: None,
        current_id=2,
    )
    mgr._subs_by_id = {1: first, 2: second}

    result = await mgr._restore_subscriptions()

    assert result.failed == 0
    assert set(mgr._subs_by_id) == {2, 3}
    assert mgr._subs_by_id[2] is first
    assert mgr._subs_by_id[3] is second


@pytest.mark.asyncio
async def test_graceful_handoff_preserves_entries_on_numeric_id_collision():
    mgr = WebSocketConnectionManager(url="wss://x", config=SimpleNamespace())
    old_client = _FakeClient()
    new_client = _FakeClient()
    new_client.subscribe_raw_logs = AsyncMock(side_effect=[2, 3])
    mgr._client = old_client  # type: ignore[assignment]
    first = _SubEntry(
        method="logsSubscribe",
        params={"mentions": ["A"], "commitment": "confirmed"},
        callback=lambda _x: None,
        current_id=1,
    )
    second = _SubEntry(
        method="logsSubscribe",
        params={"mentions": ["B"], "commitment": "confirmed"},
        callback=lambda _x: None,
        current_id=2,
    )
    mgr._subs_by_id = {1: first, 2: second}

    with patch(
        "helios.providers.ws_connection_manager.WsClient",
        return_value=new_client,
    ):
        await mgr._graceful_handoff()

    assert mgr._client is new_client
    assert set(mgr._subs_by_id) == {2, 3}
    assert mgr._subs_by_id[2] is first
    assert mgr._subs_by_id[3] is second


@pytest.mark.asyncio
async def test_proactive_reconnect_loop_triggers_handoff(monkeypatch):
    metrics = _Metrics()
    now = __import__("time").time()
    cfg = SimpleNamespace(
        WS_MAX_CONNECTION_AGE=1,
        WS_PROACTIVE_RECONNECT_HOUR=__import__("datetime")
        .datetime.now(__import__("datetime").timezone.utc)
        .hour,
    )
    mgr = WebSocketConnectionManager(url="wss://x", config=cfg, metrics=metrics)
    mgr._connection_started_at = now - 5

    # Make graceful handoff raise to stop inner try; then make sleep raise CancelledError to exit loop
    async def handoff():
        raise RuntimeError("stop inner")

    mgr._graceful_handoff = handoff  # type: ignore

    async def sleep_side_effect(_):
        # first call returns quickly, second cancels loop
        if not hasattr(sleep_side_effect, "n"):
            sleep_side_effect.n = 0
        sleep_side_effect.n += 1
        if sleep_side_effect.n >= 2:
            raise asyncio.CancelledError()
        return None

    with patch("asyncio.sleep", new=AsyncMock(side_effect=sleep_side_effect)):
        await mgr._proactive_reconnect_loop()


@pytest.mark.asyncio
async def test_manager_connect_close_starts_and_stops_task(monkeypatch):
    metrics = _Metrics()
    cfg = SimpleNamespace(WS_HEARTBEAT_INTERVAL=1, WS_HEARTBEAT_TIMEOUT=1)
    mgr = WebSocketConnectionManager(url="wss://x", config=cfg, metrics=metrics)
    mgr._client = _FakeClient()  # type: ignore
    await mgr.connect()
    assert mgr._proactive_task is not None
    await mgr.close()
    assert mgr._proactive_task is None or mgr._proactive_task.done()


@pytest.mark.asyncio
async def test_manager_connect_failure_resets_state_to_disconnected():
    metrics = _Metrics()
    cfg = SimpleNamespace(WS_HEARTBEAT_INTERVAL=1, WS_HEARTBEAT_TIMEOUT=1)
    mgr = WebSocketConnectionManager(url="wss://x", config=cfg, metrics=metrics)
    fc = _FakeClient()
    fc.connect = AsyncMock(side_effect=RuntimeError("connect failed"))
    mgr._client = fc  # type: ignore

    with pytest.raises(RuntimeError, match="connect failed"):
        await mgr.connect()

    assert metrics._state == "disconnected"
    assert mgr._proactive_task is None


@pytest.mark.asyncio
async def test_connect_close_and_reconnected_metric_failures_are_best_effort():
    class _BadMetrics(_Metrics):
        def __init__(self):
            super().__init__()

            def _raise_state(_state):
                raise RuntimeError("state fail")

            def _raise_set(_value):
                raise RuntimeError("set fail")

            def _raise_inc():
                raise RuntimeError("inc fail")

            self.set_state = _raise_state
            self.g_connection_active = SimpleNamespace(set=_raise_set)
            self.c_connects_total = SimpleNamespace(inc=_raise_inc)

    metrics = _BadMetrics()
    cfg = SimpleNamespace(WS_HEARTBEAT_INTERVAL=1, WS_HEARTBEAT_TIMEOUT=1)
    mgr = WebSocketConnectionManager(url="wss://x", config=cfg, metrics=metrics)
    fc = _FakeClient()
    mgr._client = fc  # type: ignore
    mgr._proactive_reconnect_loop = AsyncMock(return_value=None)  # type: ignore[assignment]
    mgr._restore_subscriptions = AsyncMock(
        return_value=SimpleNamespace(attempted=0, restored=0, failed=0)
    )  # type: ignore[assignment]

    await mgr.connect()
    await mgr._on_reconnected()
    await mgr.close()

    fc.connect.assert_awaited_once()
    fc.close.assert_awaited_once()
    mgr._restore_subscriptions.assert_awaited_once()


@pytest.mark.asyncio
async def test_on_connected_and_on_reconnected_metrics():
    metrics = _Metrics()
    cfg = SimpleNamespace()
    mgr = WebSocketConnectionManager(url="wss://x", config=cfg, metrics=metrics)
    mgr._on_connected()
    assert mgr._connection_started_at > 0
    assert metrics._connect_count == 0
    assert not hasattr(metrics, "_state")
    assert metrics._disconnect_reasons == []
    # No subs to restore; should set reconnecting then connected without error
    await mgr._on_reconnected()
    assert metrics._state == "connected"


@pytest.mark.asyncio
async def test_on_reconnected_fails_closed_when_subscription_restore_fails() -> None:
    metrics = _Metrics()
    cfg = SimpleNamespace()
    mgr = WebSocketConnectionManager(url="wss://x", config=cfg, metrics=metrics)
    fatal = {"called": False}
    mgr._on_fatal = lambda: fatal.__setitem__("called", True)
    mgr._restore_subscriptions = AsyncMock(
        return_value=SimpleNamespace(attempted=2, restored=1, failed=1)
    )  # type: ignore[assignment]

    with pytest.raises(RuntimeError, match="subscription restoration failed"):
        await mgr._on_reconnected()

    assert fatal["called"] is True
    assert metrics._state == "disconnected"


@pytest.mark.asyncio
async def test_proactive_reconnect_loop_age_metric_failures_are_best_effort():
    class _BadMetrics(_Metrics):
        def __init__(self):
            super().__init__()

            def _raise_set(_value):
                raise RuntimeError("age fail")

            self.g_connection_age_seconds = SimpleNamespace(set=_raise_set)

    metrics = _BadMetrics()
    cfg = SimpleNamespace(
        WS_MAX_CONNECTION_AGE=1,
        WS_PROACTIVE_RECONNECT_HOUR=__import__("datetime")
        .datetime.now(__import__("datetime").timezone.utc)
        .hour,
    )
    mgr = WebSocketConnectionManager(url="wss://x", config=cfg, metrics=metrics)
    mgr._connection_started_at = __import__("time").time() - 5
    mgr._graceful_handoff = AsyncMock(return_value=None)  # type: ignore[assignment]

    async def sleep_side_effect(_seconds):
        if not hasattr(sleep_side_effect, "n"):
            sleep_side_effect.n = 0
        sleep_side_effect.n += 1
        if sleep_side_effect.n >= 2:
            raise asyncio.CancelledError()
        return None

    with patch("asyncio.sleep", new=AsyncMock(side_effect=sleep_side_effect)):
        await mgr._proactive_reconnect_loop()

    mgr._graceful_handoff.assert_awaited_once()


@pytest.mark.asyncio
async def test_unsubscribe_logs_method(monkeypatch):
    metrics = _Metrics()
    cfg = SimpleNamespace()
    mgr = WebSocketConnectionManager(url="wss://x", config=cfg, metrics=metrics)
    fc = _FakeClient()
    mgr._client = fc  # type: ignore
    # Seed a logs subscription entry manually
    entry_id = 77
    entry = type(
        "E",
        (),
        {
            "method": "logsSubscribe",
            "stable_uuid": "u",
            "current_id": entry_id,
            "previous_ids": set(),
        },
    )()
    mgr._subs_by_id[entry_id] = entry
    mgr._subs[entry.stable_uuid] = entry
    # Unsubscribe should call logsUnsubscribe
    await mgr.unsubscribe(entry_id)
    assert fc._request.await_count == 1


@pytest.mark.asyncio
async def test_restore_and_graceful_handoff(monkeypatch):
    metrics = _Metrics()
    cfg = SimpleNamespace(WS_HEARTBEAT_INTERVAL=1, WS_HEARTBEAT_TIMEOUT=1)
    mgr = WebSocketConnectionManager(url="wss://x", config=cfg, metrics=metrics)
    # Seed one subscription
    fc = _FakeClient()
    mgr._client = fc  # type: ignore
    sid = await mgr.subscribe_logs(mentions=["A"], on_log=lambda x: None)
    # Restore on reconnected
    await mgr._on_reconnected()
    # Ensure mapping updated (previous id stored)
    assert sid in mgr._subs_by_id or any(
        sid in e.previous_ids for e in mgr._subs_by_id.values()
    )

    # Patch WsClient in manager namespace to avoid real net; call handoff directly
    from unittest.mock import patch

    with patch(
        "helios.providers.ws_connection_manager.WsClient", return_value=_FakeClient()
    ):
        await mgr._graceful_handoff()
    # After handoff, connection age reset implicitly via metrics/gauge path; no exceptions


@pytest.mark.asyncio
async def test_unsubscribe_swallows_metrics_and_request_errors(monkeypatch):
    """Unsubscribe is best-effort: metrics/update failures and WS request failures are swallowed."""
    cfg = SimpleNamespace()

    class _BadMetrics(_Metrics):
        def __init__(self):
            super().__init__()
            self.g_subscriptions_active = SimpleNamespace(
                set=lambda _v: (_ for _ in ()).throw(RuntimeError("set fail"))
            )

    mgr = WebSocketConnectionManager(url="wss://x", config=cfg, metrics=_BadMetrics())
    fc = _FakeClient()
    fc._request = AsyncMock(side_effect=RuntimeError("unsub fail"))
    mgr._client = fc  # type: ignore

    sid = await mgr.subscribe_logs(mentions=["A"], on_log=lambda _x: None)
    await mgr.unsubscribe(sid)


@pytest.mark.asyncio
async def test_proactive_reconnect_loop_skips_when_connection_is_young(monkeypatch):
    """When connection age is under max, the proactive reconnect loop continues without handoff."""
    metrics = _Metrics()
    cfg = SimpleNamespace(WS_MAX_CONNECTION_AGE=999999, WS_PROACTIVE_RECONNECT_HOUR=0)
    mgr = WebSocketConnectionManager(url="wss://x", config=cfg, metrics=metrics)
    mgr._connection_started_at = __import__("time").time()
    mgr._graceful_handoff = AsyncMock(return_value=None)  # type: ignore[assignment]

    async def sleep_side_effect(_seconds):
        if not hasattr(sleep_side_effect, "n"):
            sleep_side_effect.n = 0
        sleep_side_effect.n += 1
        if sleep_side_effect.n >= 2:
            raise asyncio.CancelledError()
        return None

    with patch("asyncio.sleep", new=AsyncMock(side_effect=sleep_side_effect)):
        await mgr._proactive_reconnect_loop()

    mgr._graceful_handoff.assert_not_awaited()


@pytest.mark.asyncio
async def test_graceful_handoff_restores_program_subscriptions(monkeypatch):
    """Graceful handoff restores both logs and program subscriptions onto the new client."""
    metrics = _Metrics()
    cfg = SimpleNamespace(WS_HEARTBEAT_INTERVAL=1, WS_HEARTBEAT_TIMEOUT=1)
    mgr = WebSocketConnectionManager(url="wss://x", config=cfg, metrics=metrics)
    old_client = _FakeClient()
    mgr._client = old_client  # type: ignore

    await mgr.subscribe_program("P", filters=[], on_update=lambda _x: None)

    new_client = _FakeClient()
    with patch(
        "helios.providers.ws_connection_manager.WsClient", return_value=new_client
    ):
        await mgr._graceful_handoff()

    assert new_client.subscribe_raw_program.await_count >= 1


@pytest.mark.asyncio
async def test_graceful_handoff_failure_metric_exceptions_are_best_effort():
    class _BadMetrics(_Metrics):
        def __init__(self):
            super().__init__()

            def _raise_inc():
                raise RuntimeError("metric fail")

            self.c_proactive_reconnect_failures_total = SimpleNamespace(inc=_raise_inc)

    class _BadClient(_FakeClient):
        def __init__(self):
            super().__init__()
            self.connect = AsyncMock(side_effect=RuntimeError("x"))

    metrics = _BadMetrics()
    cfg = SimpleNamespace(WS_HEARTBEAT_INTERVAL=1, WS_HEARTBEAT_TIMEOUT=1)
    mgr = WebSocketConnectionManager(url="wss://x", config=cfg, metrics=metrics)
    original_client = mgr._client

    with patch(
        "helios.providers.ws_connection_manager.WsClient", return_value=_BadClient()
    ):
        await mgr._graceful_handoff()

    assert mgr._client is original_client


@pytest.mark.asyncio
async def test_graceful_handoff_timeout_on_old_close_is_handled(monkeypatch):
    """Timeout while closing the old client triggers the fallback close path."""
    metrics = _Metrics()
    cfg = SimpleNamespace(WS_HEARTBEAT_INTERVAL=1, WS_HEARTBEAT_TIMEOUT=1)
    mgr = WebSocketConnectionManager(url="wss://x", config=cfg, metrics=metrics)

    old_client = _FakeClient()
    mgr._client = old_client  # type: ignore
    await mgr.subscribe_logs(mentions=["A"], on_log=lambda _x: None)

    new_client = _FakeClient()

    async def _timeout_wait_for(awaitable, timeout):  # noqa: ARG001
        # Close the coroutine to avoid "never awaited" warnings, then simulate timeout.
        try:
            awaitable.close()
        except Exception:
            pass
        raise asyncio.TimeoutError()

    with (
        patch(
            "helios.providers.ws_connection_manager.WsClient", return_value=new_client
        ),
        patch(
            "helios.providers.ws_connection_manager.asyncio.wait_for",
            new=_timeout_wait_for,
        ),
    ):
        await mgr._graceful_handoff()


@pytest.mark.asyncio
async def test_graceful_handoff_success_metric_exceptions_are_best_effort():
    class _BadMetrics(_Metrics):
        def __init__(self):
            super().__init__()

            def _raise_inc():
                raise RuntimeError("metric fail")

            def _raise_set(_value):
                raise RuntimeError("set fail")

            self.c_proactive_reconnects_total = SimpleNamespace(inc=_raise_inc)
            self.g_connection_age_seconds = SimpleNamespace(set=_raise_set)

    metrics = _BadMetrics()
    cfg = SimpleNamespace(WS_HEARTBEAT_INTERVAL=1, WS_HEARTBEAT_TIMEOUT=1)
    mgr = WebSocketConnectionManager(url="wss://x", config=cfg, metrics=metrics)
    old_client = _FakeClient()
    mgr._client = old_client  # type: ignore
    await mgr.subscribe_logs(mentions=["A"], on_log=lambda _x: None)

    new_client = _FakeClient()
    with patch(
        "helios.providers.ws_connection_manager.WsClient", return_value=new_client
    ):
        await mgr._graceful_handoff()

    assert mgr._client is new_client
    old_client.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_graceful_handoff_finishes_with_connected_metrics_after_old_close():
    metrics = _Metrics()
    cfg = SimpleNamespace(WS_HEARTBEAT_INTERVAL=1, WS_HEARTBEAT_TIMEOUT=1)
    mgr = WebSocketConnectionManager(url="wss://x", config=cfg, metrics=metrics)
    old_client = _FakeClient()

    async def close_old_client():
        metrics.g_connection_active.set(0)
        metrics.set_state("disconnected")

    old_client.close = AsyncMock(side_effect=close_old_client)
    mgr._client = old_client  # type: ignore[assignment]
    await mgr.subscribe_logs(mentions=["A"], on_log=lambda _x: None)

    new_client = _FakeClient()

    async def connect_new_client():
        metrics.g_connection_active.set(1)
        metrics.set_state("connected")

    new_client.connect = AsyncMock(side_effect=connect_new_client)
    with patch(
        "helios.providers.ws_connection_manager.WsClient", return_value=new_client
    ):
        await mgr._graceful_handoff()

    assert mgr._client is new_client
    assert metrics._conn_active == 1
    assert metrics._state == "connected"
