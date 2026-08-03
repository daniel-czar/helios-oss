# helios/providers/ws_client.py
"""Minimal JSON-RPC WebSocket client for Solana subscriptions.

Manages persistent WebSocket connections for real-time Solana events,
providing programSubscribe and logsSubscribe helpers with callback routing.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import random
from collections.abc import Awaitable, Callable
from typing import Any, Dict, Literal, Optional, Protocol, Tuple, runtime_checkable

import websockets
from websockets.protocol import State

NotificationCallback = Callable[[Dict[str, Any]], None | Awaitable[None]]
ConnectionHook = Callable[[], None | Awaitable[None]]


@runtime_checkable
class WsSubscriptionClient(Protocol):
    """Common subscription surface shared by WsClient and the reconnecting wrapper."""

    async def connect(self) -> None: ...

    async def close(self) -> None: ...

    async def subscribe_logs(
        self,
        *,
        mentions: list[str],
        commitment: Literal["processed", "confirmed", "finalized"] = "confirmed",
        on_log: NotificationCallback,
    ) -> int: ...

    async def subscribe_program(
        self,
        program_id: str,
        *,
        filters: list[dict[str, Any]],
        commitment: Literal["processed", "confirmed", "finalized"] = "confirmed",
        encoding: Literal["base64", "jsonParsed"] = "base64",
        on_update: NotificationCallback,
    ) -> int: ...

    async def unsubscribe(self, sub_id: int) -> None: ...


class WsClient:
    """Minimal JSON‑RPC WebSocket client for Solana subscriptions.

    Responsibilities:
      • Manage a persistent WS connection (e.g., wss://api.helius.xyz/?api-key=...).
      • Provide `programSubscribe` and `logsSubscribe` helpers with callbacks.
      • Route incoming notifications to the correct subscription handlers.

    Notes for devs moving from Solscan:
      • This is the push path — updates arrive as they happen (low latency).
      • Each subscribe returns a numeric `subscription id` used in notifications.

    Dependencies:
      websockets  (pip install websockets)
    """

    def __init__(
        self,
        url: str,
        *,
        ping_interval: float = 20.0,
        heartbeat_timeout: float = 60.0,
        request_timeout: float = 15.0,
        reconnect_backoff: Tuple[float, float] = (1.0, 30.0),
        jitter_factor: float = 0.2,
        max_reconnect_attempts: Optional[int] = None,
        user_agent: str = "helios-ws/0.2",
        metrics: Optional[Any] = None,
        on_connected: Optional[ConnectionHook] = None,
        on_reconnected: Optional[ConnectionHook] = None,
        on_fatal_disconnect: Optional[Callable[[], None]] = None,
    ) -> None:
        self.url = url
        self._ping_interval = ping_interval
        self._heartbeat_timeout = heartbeat_timeout
        self._request_timeout = request_timeout
        self._backoff_min, self._backoff_max = reconnect_backoff
        self._ua = user_agent

        self._conn: Optional[websockets.WebSocketClientProtocol] = None
        self._id: int = 0
        self._pending: Dict[int, asyncio.Future] = {}
        self._subs: Dict[int, Tuple[str, NotificationCallback]] = (
            {}
        )  # sub_id -> (kind, cb)
        self._recv_task: Optional[asyncio.Task] = None
        self._heartbeat_task: Optional[asyncio.Task] = None
        self._reconnect_task: Optional[asyncio.Task[None]] = None
        self._lock = asyncio.Lock()
        self._max_reconnect_attempts: Optional[int] = (
            max_reconnect_attempts
            if max_reconnect_attempts and max_reconnect_attempts > 0
            else None
        )
        self._reconnect_attempts: int = 0
        self._reconnect_generation: int = 0
        self._jitter_factor: float = float(jitter_factor)
        self._logger = logging.getLogger(__name__)
        self._closing: bool = False
        # Diagnostics counters
        self._callback_error_count: int = 0
        self._callback_tasks: set[asyncio.Task[None]] = set()
        # Liveness tracking
        loop = asyncio.get_event_loop()
        now = loop.time()
        self._last_msg_ts: float = now
        self._last_pong_ts: float = now
        self._force_reason: Optional[str] = None
        self._metrics = metrics
        # Hooks
        self._on_connected = on_connected
        self._on_reconnected = on_reconnected
        # Fatal handling
        self._on_fatal_disconnect = on_fatal_disconnect
        self._reconnect_exhausted: bool = False

    async def _invoke_hook(
        self,
        hook: Optional[ConnectionHook],
        *,
        swallow_exceptions: bool = True,
    ) -> None:
        """Run an optional sync/async hook without leaking callback typing outward."""

        if hook is None:
            return
        try:
            result = hook()
            if inspect.isawaitable(result):
                await result
        except Exception:
            if not swallow_exceptions:
                raise
            pass

    def _metrics_call(self, callback: Callable[[Any], None]) -> None:
        """Run a metrics update without letting observability alter control flow."""
        if self._metrics is None:
            return
        try:
            callback(self._metrics)
        except Exception:
            pass

    def _record_disconnect(self, reason: str) -> None:
        """Record one websocket disconnect reason and mark the socket inactive."""
        self._metrics_call(
            lambda metrics: metrics.c_disconnects_total.labels(reason=reason).inc()
        )
        self._metrics_call(lambda metrics: metrics.g_connection_active.set(0))

    def _record_callback_error(self, sub_id: int, exc: Exception) -> None:
        """Track callback failures without letting bad consumers kill the receive loop."""
        self._callback_error_count += 1
        self._metrics_call(
            lambda metrics: metrics.c_callback_errors_total.labels(
                source="subscription_callback"
            ).inc()
        )
        if self._logger and (self._callback_error_count % 100 == 0):
            try:
                self._logger.warning(
                    "WS_CALLBACK_ERROR sub_id=%s count=%s error=%s: %s",
                    sub_id,
                    self._callback_error_count,
                    exc.__class__.__name__,
                    exc,
                )
            except Exception:
                pass

    async def _run_callback_result(
        self,
        *,
        sub_id: int,
        callback_result: Awaitable[None],
    ) -> None:
        """Await a subscription callback result and turn failures into metrics."""
        try:
            await callback_result
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._record_callback_error(sub_id, exc)

    def _is_connection_open(self) -> bool:
        """Return whether the current websocket connection is open."""

        if self._conn is None:
            return False

        state: Any = getattr(self._conn, "state", None)
        if state is not None:
            return bool(state == State.OPEN)

        closed: Any = getattr(self._conn, "closed", None)
        if isinstance(closed, bool):
            return not closed

        return True

    def _is_connection_closed(self) -> bool:
        """Return whether the current websocket connection is fully closed."""

        if self._conn is None:
            return True

        state: Any = getattr(self._conn, "state", None)
        if state is not None:
            return bool(state == State.CLOSED)

        closed: Any = getattr(self._conn, "closed", None)
        if isinstance(closed, bool):
            return closed

        return False

    def _get_connect_kwargs(self) -> dict[str, object]:
        """Return compatible websocket connect kwargs for the configured user agent.

        ``websockets.connect`` has renamed header parameters across releases.
        Detect the available keyword at runtime so Helios can preserve its user
        agent without pinning a single library signature into the client.
        """

        try:
            params = inspect.signature(websockets.connect).parameters
        except (TypeError, ValueError):
            return {"user_agent_header": self._ua}

        if "user_agent_header" in params:
            return {"user_agent_header": self._ua}
        if "additional_headers" in params:
            return {"additional_headers": {"User-Agent": self._ua}}
        if "extra_headers" in params:
            return {"extra_headers": {"User-Agent": self._ua}}
        return {}

    async def connect(
        self,
        *,
        reset_reconnect_attempts: bool = True,
        record_connected_metrics: bool = True,
        invoke_connected_hook: bool = True,
    ) -> None:
        """Establish the WS connection and start the receive loop."""

        async with self._lock:
            if self._is_connection_open():
                return
            self._closing = False
            if self._conn is not None and not self._is_connection_closed():
                await self._close_current_connection_best_effort()
                if self._conn is not None and not self._is_connection_closed():
                    self._conn = None
            self._conn = await websockets.connect(
                self.url, **self._get_connect_kwargs()
            )
            now = asyncio.get_event_loop().time()
            self._last_msg_ts = now
            self._last_pong_ts = now
            self._recv_task = asyncio.create_task(self._recv_loop())
            # Start heartbeat task
            if self._ping_interval and (
                self._heartbeat_task is None or self._heartbeat_task.done()
            ):
                self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())
            if reset_reconnect_attempts:
                self._reconnect_attempts = 0
            self._metrics_call(lambda metrics: metrics.c_connects_total.inc())
            if record_connected_metrics:
                self._metrics_call(lambda metrics: metrics.g_connection_active.set(1))
                self._metrics_call(lambda metrics: metrics.set_state("connected"))
            if invoke_connected_hook:
                await self._invoke_hook(self._on_connected)

    async def close(self) -> None:
        self._closing = True
        self._fail_pending_requests("client_close")
        should_record_client_close = self._is_connection_open()
        callback_tasks = tuple(self._callback_tasks)
        self._callback_tasks.clear()
        for task in callback_tasks:
            task.cancel()
        if callback_tasks:
            await asyncio.gather(*callback_tasks, return_exceptions=True)
        if self._recv_task:
            self._recv_task.cancel()
            self._recv_task = None
        if self._heartbeat_task:
            self._heartbeat_task.cancel()
            self._heartbeat_task = None
        if self._reconnect_task:
            self._reconnect_task.cancel()
            self._reconnect_task = None
        if self._conn is not None and not self._is_connection_closed():
            await self._close_current_connection_best_effort()
            if self._conn is not None and not self._is_connection_closed():
                self._conn = None
        if should_record_client_close:
            self._record_disconnect("client_close")
        self._metrics_call(lambda metrics: metrics.set_state("disconnected"))

    async def _send(self, payload: Dict[str, Any]) -> None:
        if not self._is_connection_open():
            await self.connect()
        assert self._conn is not None
        await self._conn.send(json.dumps(payload))

    async def _request(self, method: str, params: Any) -> Any:
        """Send a JSON‑RPC request and wait for its response."""

        await self.connect()
        self._id += 1
        pid = self._id
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[pid] = fut
        req = {"jsonrpc": "2.0", "id": pid, "method": method, "params": params}
        try:
            try:
                await self._send(req)
            except asyncio.CancelledError:
                raise
            except Exception:
                self._pending.pop(pid, None)
                if self._conn is not None and not self._closing:
                    await self._force_reconnect("request_send_failed")
                raise
            try:
                return await asyncio.wait_for(fut, timeout=self._request_timeout)
            except asyncio.TimeoutError:
                if self._conn is not None and not self._closing:
                    await self._force_reconnect("request_timeout")
                raise
        finally:
            self._pending.pop(pid, None)

    def _fail_pending_requests(self, reason: str) -> None:
        """Fail in-flight JSON-RPC requests that belonged to a dead socket."""

        pending = tuple(self._pending.items())
        self._pending.clear()
        for _pid, fut in pending:
            if not fut.done():
                fut.set_exception(
                    RuntimeError(
                        f"WebSocket request abandoned during reconnect: {reason}"
                    )
                )

    async def _recv_loop(self) -> None:
        assert self._conn is not None
        disconnect_reason: Optional[str] = None
        try:
            async for msg in self._conn:
                # Liveness: update last-message timestamp
                try:
                    self._last_msg_ts = asyncio.get_event_loop().time()
                except Exception:
                    pass
                self._metrics_call(
                    lambda metrics: metrics.c_messages_received_total.inc()
                )
                data = json.loads(msg)
                # 1) Direct response to a request
                if "id" in data and ("result" in data or "error" in data):
                    fut = self._pending.get(data["id"])
                    if fut and not fut.done():
                        if "error" in data:
                            fut.set_exception(RuntimeError(str(data["error"])))
                        else:
                            fut.set_result(data["result"])
                    continue
                # 2) Subscription notification
                params = data.get("params")
                if not params:
                    continue
                sub_id = params.get("subscription")
                if sub_id is None:
                    continue
                item = self._subs.get(int(sub_id))
                if item:
                    _, cb = item
                    try:
                        result = cb(params.get("result", {}))
                        if inspect.isawaitable(result):
                            task = asyncio.create_task(
                                self._run_callback_result(
                                    sub_id=int(sub_id),
                                    callback_result=result,
                                )
                            )
                            self._callback_tasks.add(task)
                            task.add_done_callback(self._callback_tasks.discard)
                    except Exception as e:
                        self._record_callback_error(int(sub_id), e)
        except asyncio.CancelledError:
            return
        except Exception:
            disconnect_reason = self._force_reason or "recv_loop_error"
        else:
            if self._closing:
                return
            disconnect_reason = self._force_reason or "recv_loop_ended"
        finally:
            if disconnect_reason is not None:
                self._force_reason = None

        if disconnect_reason is not None:
            reconnect_task = self._schedule_reconnect(disconnect_reason)
            if reconnect_task is not None:
                await asyncio.shield(reconnect_task)

    # -----------------------------
    # Public subscription helpers
    # -----------------------------
    async def subscribe_program(
        self,
        program_id: str,
        *,
        filters: list[dict],
        commitment: Literal["processed", "confirmed", "finalized"] = "confirmed",
        encoding: Literal["base64", "jsonParsed"] = "base64",
        on_update: NotificationCallback,
    ) -> int:
        """programSubscribe with filters (e.g., memcmp on mint at offset 0).

        Args:
            program_id: Program to watch (e.g., Token program).
            filters: RPC‑side filters (server does filtering).
            commitment: WS commitment; 'confirmed' recommended for speed.
            encoding: Payload encoding; 'base64' is compact and fast.
            on_update: Callback invoked with the account notification payload.
        Returns:
            Subscription id (int). Keep it if you plan to unsubscribe later.
        """
        cfg = {"encoding": encoding, "commitment": commitment, "filters": filters}
        sub_id = await self._subscribe_raw_program(program_id, cfg, on_update)
        return int(sub_id)

    async def subscribe_logs(
        self,
        *,
        mentions: list[str],
        commitment: Literal["processed", "confirmed", "finalized"] = "confirmed",
        on_log: NotificationCallback,
    ) -> int:
        """logsSubscribe with 'mentions' filter to count signatures.

        Args:
            mentions: List of pubkeys to filter logs by (e.g., [program_id, pool_address]).
            commitment: WS commitment; 'confirmed' recommended for speed.
            on_log: Callback invoked with the log notification payload.
        Returns:
            Subscription id (int).
        """
        cfg = {"mentions": mentions, "commitment": commitment}
        sub_id = await self._subscribe_raw_logs(cfg, on_log)
        return int(sub_id)

    async def unsubscribe(self, sub_id: int) -> None:
        """Best‑effort unsubscribe. This does not close the WS."""

        kind_cb = self._subs.pop(sub_id, None)
        if not kind_cb:
            return
        kind, _ = kind_cb
        method = "programUnsubscribe" if kind == "program" else "logsUnsubscribe"
        try:
            await self._request(method, [sub_id])
        except Exception:
            # Ignore in scaffold; log in production
            pass
        # No desired-subscriptions list; manager performs restoration.

    # -----------------------------
    # Internals: subscribe helpers, ping, reconnect
    # -----------------------------
    async def _subscribe_raw_program(
        self, program_id: str, cfg: Dict[str, Any], on_update: NotificationCallback
    ) -> int:
        sub_id = await self._request("programSubscribe", [program_id, cfg])
        self._subs[int(sub_id)] = ("program", on_update)
        return int(sub_id)

    async def _subscribe_raw_logs(
        self, cfg: Dict[str, Any], on_log: NotificationCallback
    ) -> int:
        mentions: list[str] = list(cfg.get("mentions") or [])
        filter_params: Dict[str, Any] = {"mentions": mentions}
        subscription_params: list[Dict[str, Any]] = [filter_params]
        commitment: Optional[str] = cfg.get("commitment")
        if commitment:
            subscription_params.append({"commitment": commitment})
        sub_id = await self._request("logsSubscribe", subscription_params)
        self._subs[int(sub_id)] = ("logs", on_log)
        return int(sub_id)

    # Public internal APIs for manager to replay subscriptions
    async def subscribe_raw_program(
        self, program_id: str, cfg: Dict[str, Any], on_update: NotificationCallback
    ) -> int:
        return await self._subscribe_raw_program(program_id, cfg, on_update)

    async def subscribe_raw_logs(
        self, cfg: Dict[str, Any], on_log: NotificationCallback
    ) -> int:
        return await self._subscribe_raw_logs(cfg, on_log)

    async def _heartbeat_loop(self) -> None:
        try:
            loop = asyncio.get_event_loop()
            while True:
                await asyncio.sleep(self._ping_interval)
                now = loop.time()
                # Primary check: last message age
                msg_age = max(0.0, now - self._last_msg_ts)
                self._metrics_call(
                    lambda metrics: metrics.g_time_since_last_message_seconds.set(
                        msg_age
                    )
                )
                if msg_age > self._heartbeat_timeout:
                    try:
                        if self._logger:
                            self._logger.error(
                                f"WS heartbeat: no messages for {msg_age:.1f}s"
                            )
                        if self._metrics:
                            self._metrics.c_heartbeat_failures_total.inc()
                    except Exception:
                        pass
                    await self._force_reconnect("heartbeat_timeout")
                    return
                # Secondary: ping/pong check
                try:
                    if self._is_connection_open():
                        assert self._conn is not None
                        pong_age = max(0.0, now - self._last_pong_ts)
                        self._metrics_call(
                            lambda metrics: metrics.g_time_since_last_pong_seconds.set(
                                pong_age
                            )
                        )
                        pong_waiter = await self._conn.ping()
                        await asyncio.wait_for(
                            pong_waiter, timeout=self._heartbeat_timeout
                        )
                        self._last_pong_ts = loop.time()
                        self._metrics_call(
                            lambda metrics: metrics.g_time_since_last_pong_seconds.set(
                                0.0
                            )
                        )
                except asyncio.TimeoutError:
                    try:
                        if self._logger:
                            self._logger.error("WS heartbeat: pong timeout")
                        if self._metrics:
                            self._metrics.c_heartbeat_failures_total.inc()
                    except Exception:
                        pass
                    await self._force_reconnect("pong_timeout")
                    return
                except Exception as e:
                    try:
                        if self._logger:
                            self._logger.error(f"WS heartbeat: ping failed: {e}")
                        if self._metrics:
                            self._metrics.c_heartbeat_failures_total.inc()
                    except Exception:
                        pass
                    await self._force_reconnect("ping_failed")
                    return
        except asyncio.CancelledError:
            return
        except Exception as e:
            try:
                if self._logger:
                    self._logger.critical(f"WS heartbeat crashed: {e}")
                if self._metrics:
                    self._metrics.c_heartbeat_crashes_total.inc()
            except Exception:
                pass
            await self._force_reconnect("heartbeat_crash")

    def _schedule_reconnect(self, reason: str) -> Optional[asyncio.Task[None]]:
        """Start or reuse the reconnect loop for a forced/stale socket."""

        if self._closing:
            return None
        self._fail_pending_requests(reason)
        if self._reconnect_task is not None and not self._reconnect_task.done():
            return self._reconnect_task
        self._reconnect_generation += 1
        self._reconnect_task = asyncio.create_task(self._run_reconnect_loop(reason))
        return self._reconnect_task

    async def _run_reconnect_loop(self, disconnect_reason: str) -> None:
        if self._force_reason == disconnect_reason:
            self._force_reason = None
        reconnect_started_at = asyncio.get_event_loop().time()
        self._record_disconnect(disconnect_reason)
        self._metrics_call(lambda metrics: metrics.set_state("reconnecting"))
        try:
            # Backoff and attempt reconnect with jitter; bounded when configured.
            while not self._closing:
                try:
                    self._reconnect_attempts += 1
                    attempt = self._reconnect_attempts
                    self._metrics_call(
                        lambda metrics: metrics.c_reconnect_attempts_total.labels(
                            attempt_number=str(attempt)
                        ).inc()
                    )

                    base = self._backoff_min * (2 ** (attempt - 1))
                    delay = min(base, self._backoff_max)
                    jf = self._jitter_factor if self._jitter_factor >= 0.0 else 0.0
                    jf = min(jf, 1.0)
                    jitter = random.uniform(1 - jf, 1 + jf)
                    total = delay * jitter
                    await asyncio.sleep(total)
                    await self._reconnect()
                    await self._invoke_hook(
                        self._on_reconnected,
                        swallow_exceptions=False,
                    )
                    # Success means the socket is connected and subscriptions restored.
                    self._reconnect_attempts = 0
                    self._metrics_call(
                        lambda metrics: metrics.c_reconnect_successes_total.inc()
                    )
                    self._metrics_call(
                        lambda metrics: metrics.h_reconnect_duration_seconds.observe(
                            max(
                                0.0,
                                asyncio.get_event_loop().time() - reconnect_started_at,
                            )
                        )
                    )
                    self._metrics_call(
                        lambda metrics: metrics.g_connection_active.set(1)
                    )
                    self._metrics_call(lambda metrics: metrics.set_state("connected"))
                    break
                except Exception:
                    # Decide to continue or give up if capped
                    self._metrics_call(
                        lambda metrics: metrics.c_reconnect_failures_total.labels(
                            reason="error"
                        ).inc()
                    )
                    self._metrics_call(
                        lambda metrics: metrics.set_state("reconnecting")
                    )
                    if (
                        self._max_reconnect_attempts
                        and attempt >= self._max_reconnect_attempts
                    ):
                        try:
                            if self._logger:
                                self._logger.critical(
                                    f"WS reconnect attempts exceeded max={self._max_reconnect_attempts}; giving up"
                                )
                        except Exception:
                            pass
                        self._reconnect_exhausted = True
                        self._metrics_call(
                            lambda metrics: metrics.set_state("disconnected")
                        )
                        try:
                            if self._on_fatal_disconnect is not None:
                                self._on_fatal_disconnect()
                        except Exception:
                            pass
                        return
        finally:
            current_task = asyncio.current_task()
            if current_task is not None and current_task is self._reconnect_task:
                self._reconnect_task = None

    async def _close_current_connection_best_effort(self) -> None:
        timeout = max(1.0, min(float(self._heartbeat_timeout), 5.0))
        try:
            if self._conn is not None and not self._is_connection_closed():
                await asyncio.wait_for(self._conn.close(), timeout=timeout)
        except Exception:
            pass

    async def _reconnect(self) -> None:
        # Best-effort close with a bounded wait so stale sockets cannot block recovery.
        await self._close_current_connection_best_effort()
        if self._conn is not None and not self._is_connection_closed():
            self._conn = None
        # Establish new connection
        await self.connect(
            reset_reconnect_attempts=False,
            record_connected_metrics=False,
            invoke_connected_hook=False,
        )
        # Metrics/logging handled by hooks/manager

    async def _force_reconnect(self, reason: str) -> None:
        self._force_reason = reason
        self._fail_pending_requests(reason)
        start_reconnect_generation = self._reconnect_generation
        existing_reconnect_task = self._reconnect_task
        current_task = asyncio.current_task()
        if current_task is not None and current_task is self._heartbeat_task:
            self._heartbeat_task = None
        await self._close_current_connection_best_effort()
        recv_task = self._recv_task
        if (
            recv_task is not None
            and recv_task is not current_task
            and not recv_task.done()
        ):
            recv_task.cancel()
        if (
            existing_reconnect_task is not None
            or self._reconnect_generation != start_reconnect_generation
        ):
            return
        self._schedule_reconnect(reason)

    @property
    def reconnect_exhausted(self) -> bool:
        return self._reconnect_exhausted
