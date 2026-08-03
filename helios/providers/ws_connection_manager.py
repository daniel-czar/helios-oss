# helios/providers/ws_connection_manager.py
"""WebSocket connection manager with automatic reconnection and subscription restoration.

Provides robust WebSocket connection handling including heartbeat monitoring,
jittered exponential backoff for reconnection, and automatic subscription
restoration after connection loss.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, Set, Tuple

from helios.monitoring.metrics_ws import WebSocketMetrics
from helios.providers.ws_client import NotificationCallback, WsClient


logger = logging.getLogger(__name__)


def _normalize_params_key(method: str, params: Dict[str, Any]) -> str:
    try:
        # Use compact JSON encoding for stable, hashable keys (no spaces)
        return f"{method}|{json.dumps(params, sort_keys=True, separators=(',', ':'))}"
    except Exception:
        return f"{method}|<unhashable>"


@dataclass
class _SubEntry:
    method: str
    params: Dict[str, Any]
    callback: NotificationCallback
    stable_uuid: str = field(default_factory=lambda: str(uuid.uuid4()))
    current_id: Optional[int] = None
    previous_ids: Set[int] = field(default_factory=set)
    normalized_key: str = ""


@dataclass(frozen=True)
class _SubscriptionRestoreResult:
    attempted: int = 0
    restored: int = 0
    failed: int = 0


class WebSocketConnectionManager:
    """Manages WebSocket lifecycle, subscriptions and restoration.

    Public API intentionally mirrors WsClient for backwards compatibility:
      - connect(), close()
      - subscribe_logs(...)->int, subscribe_program(...)->int
      - unsubscribe(int)
    """

    def __init__(
        self,
        *,
        url: str,
        config: Any,
        metrics: Optional[WebSocketMetrics] = None,
        on_fatal_disconnect: Optional[Callable[[], None]] = None,
    ) -> None:
        self._url = url
        self._config = config
        self._metrics = metrics
        self._registry_lock = asyncio.Lock()
        self._subs_by_id: Dict[int, _SubEntry] = {}
        self._subs: Dict[str, _SubEntry] = {}  # stable_uuid -> entry
        self._on_fatal = on_fatal_disconnect

        # Underlying client with optional metrics and hooks
        self._client = WsClient(
            url,
            ping_interval=float(getattr(config, "WS_HEARTBEAT_INTERVAL", 30)),
            heartbeat_timeout=float(getattr(config, "WS_HEARTBEAT_TIMEOUT", 60)),
            request_timeout=15.0,
            reconnect_backoff=(
                float(getattr(config, "WS_RECONNECT_BASE_DELAY", 1.0)),
                float(getattr(config, "WS_RECONNECT_MAX_DELAY", 300.0)),
            ),
            jitter_factor=float(getattr(config, "WS_RECONNECT_JITTER_FACTOR", 0.2)),
            max_reconnect_attempts=int(getattr(config, "WS_MAX_RECONNECT_ATTEMPTS", 8)),
            metrics=metrics,  # optional
            on_connected=self._on_connected,
            on_reconnected=self._on_reconnected,
            on_fatal_disconnect=self._on_fatal_wrapper,
        )
        self._connection_started_at: float = 0.0
        self._proactive_task: Optional[asyncio.Task] = None
        self._subscription_count: int = 0

    def _metrics_call(self, callback: Callable[[WebSocketMetrics], None]) -> None:
        """Run a metrics update without letting observability alter control flow."""

        if self._metrics is None:
            return
        try:
            callback(self._metrics)
        except Exception:
            pass

    def _record_proactive_reconnect_failure_best_effort(self) -> None:
        """Record proactive reconnect failure without altering handoff control flow."""

        self._metrics_call(
            lambda metrics: metrics.c_proactive_reconnect_failures_total.inc()
        )

    async def connect(self) -> None:
        self._metrics_call(lambda metrics: metrics.set_state("connecting"))
        try:
            await self._client.connect()
        except Exception:
            self._metrics_call(lambda metrics: metrics.set_state("disconnected"))
            raise
        self._connection_started_at = time.time()
        # start proactive reconnection loop
        if self._proactive_task is None or self._proactive_task.done():
            self._proactive_task = asyncio.create_task(self._proactive_reconnect_loop())

    async def close(self) -> None:
        if self._proactive_task:
            self._proactive_task.cancel()
            try:
                await self._proactive_task
            except asyncio.CancelledError:
                pass
        await self._client.close()

    # -----------------------------
    # Public subscription helpers
    # -----------------------------
    async def subscribe_logs(
        self,
        *,
        mentions: list[str],
        commitment: str = "confirmed",
        on_log: NotificationCallback,
    ) -> int:
        params = {"mentions": mentions, "commitment": commitment}
        method = "logsSubscribe"
        normalized_key = _normalize_params_key(method, params)
        # Observability-only duplicate detection
        if self._metrics and any(
            e.normalized_key == normalized_key for e in self._subs_by_id.values()
        ):
            try:
                self._metrics.c_duplicate_subscribe_total.labels(
                    reason="params_match"
                ).inc()
            except Exception:
                pass

        sub_id = await self._client.subscribe_raw_logs(params, on_log)
        entry = _SubEntry(
            method=method,
            params=params,
            callback=on_log,
            current_id=sub_id,
            normalized_key=normalized_key,
        )
        async with self._registry_lock:
            self._subs_by_id[sub_id] = entry
            self._subs[entry.stable_uuid] = entry
            self._subscription_count += 1
            if self._metrics:
                try:
                    self._metrics.g_subscriptions_active.set(self._subscription_count)
                except Exception:
                    pass
        return sub_id

    async def subscribe_program(
        self,
        program_id: str,
        *,
        filters: list[dict],
        commitment: str = "confirmed",
        encoding: str = "base64",
        on_update: NotificationCallback,
    ) -> int:
        params = {"encoding": encoding, "commitment": commitment, "filters": filters}
        method = "programSubscribe"
        normalized_key = _normalize_params_key(
            method, {"program_id": program_id, **params}
        )
        if self._metrics and any(
            e.normalized_key == normalized_key for e in self._subs_by_id.values()
        ):
            try:
                self._metrics.c_duplicate_subscribe_total.labels(
                    reason="params_match"
                ).inc()
            except Exception:
                pass

        sub_id = await self._client.subscribe_raw_program(program_id, params, on_update)
        entry = _SubEntry(
            method=method,
            params={"program_id": program_id, **params},
            callback=on_update,
            current_id=sub_id,
            normalized_key=normalized_key,
        )
        async with self._registry_lock:
            self._subs_by_id[sub_id] = entry
            self._subs[entry.stable_uuid] = entry
            self._subscription_count += 1
            if self._metrics:
                try:
                    self._metrics.g_subscriptions_active.set(self._subscription_count)
                except Exception:
                    pass
        return sub_id

    async def unsubscribe(self, numeric_id: int) -> None:
        async with self._registry_lock:
            entry = self._subs_by_id.get(numeric_id)
            # Resolve stale numeric id to current id if needed
            if entry is None:
                # Search stale ids
                for e in self._subs_by_id.values():
                    if numeric_id in e.previous_ids:
                        entry = e
                        numeric_id = e.current_id or numeric_id
                        break
            if entry is None:
                return
            # Remove from registry first to avoid races
            self._subs_by_id.pop(entry.current_id or numeric_id, None)
            self._subs.pop(entry.stable_uuid, None)
            self._subscription_count = max(0, self._subscription_count - 1)
            try:
                if self._metrics:
                    self._metrics.g_subscriptions_active.set(self._subscription_count)
            except Exception:
                pass
        try:
            await self._client._request(
                (
                    "logsUnsubscribe"
                    if entry.method == "logsSubscribe"
                    else "programUnsubscribe"
                ),
                [numeric_id],
            )
        except Exception:
            # Best-effort unsubscribe; ignore errors here
            pass

    # -----------------------------
    # Hooks from WsClient
    # -----------------------------
    def _on_connected(self) -> None:
        self._connection_started_at = time.time()

    async def _restore_subscriptions(self) -> _SubscriptionRestoreResult:
        # Replay subscriptions; independent attempts; retain failures for retry
        async with self._registry_lock:
            items: list[Tuple[int, _SubEntry]] = [
                (sid, e) for sid, e in self._subs_by_id.items()
            ]
        restored = 0
        failed = 0
        restored_entries: list[Tuple[int, int, _SubEntry]] = []
        for old_id, entry in items:
            try:
                if entry.method == "logsSubscribe":
                    new_id = await self._client.subscribe_raw_logs(
                        entry.params, entry.callback
                    )
                else:
                    program_id = entry.params.get("program_id")
                    if not isinstance(program_id, str) or not program_id:
                        raise ValueError("Program subscription missing program_id")
                    new_id = await self._client.subscribe_raw_program(
                        program_id,
                        {k: v for k, v in entry.params.items() if k != "program_id"},
                        entry.callback,
                    )
                if self._metrics:
                    try:
                        self._metrics.c_subscriptions_restored_total.inc()
                    except Exception:
                        pass
                restored += 1
                restored_entries.append((old_id, new_id, entry))
            except Exception:
                if self._metrics:
                    try:
                        self._metrics.c_subscription_restoration_failures_total.inc()
                    except Exception:
                        pass
                # retain for retry on next reconnect
                failed += 1
                continue
        if failed == 0:
            async with self._registry_lock:
                next_subs_by_id = dict(self._subs_by_id)
                for old_id, _new_id, _entry in restored_entries:
                    next_subs_by_id.pop(old_id, None)
                for old_id, new_id, entry in restored_entries:
                    entry.previous_ids.add(old_id)
                    entry.current_id = new_id
                    next_subs_by_id[new_id] = entry
                self._subs_by_id = next_subs_by_id
        return _SubscriptionRestoreResult(
            attempted=len(items), restored=restored, failed=failed
        )

    async def _on_reconnected(self) -> None:
        self._metrics_call(lambda metrics: metrics.set_state("reconnecting"))
        result = await self._restore_subscriptions()
        if result.failed:
            try:
                logger.critical(
                    "WS subscription restoration failed; failing closed attempted=%s restored=%s failed=%s",
                    result.attempted,
                    result.restored,
                    result.failed,
                )
            except Exception:
                pass
            self._metrics_call(lambda metrics: metrics.set_state("disconnected"))
            self._on_fatal_wrapper()
            raise RuntimeError("WS subscription restoration failed")
        self._metrics_call(lambda metrics: metrics.set_state("connected"))
        self._connection_started_at = time.time()

    def _on_fatal_wrapper(self) -> None:
        if self._on_fatal:
            try:
                self._on_fatal()
            except Exception:
                pass

    async def _proactive_reconnect_loop(self) -> None:
        """Check connection age hourly and reconnect if needed (off‑peak)."""
        try:
            while True:
                await asyncio.sleep(3600)
                try:
                    age = max(0.0, time.time() - self._connection_started_at)
                    self._metrics_call(
                        lambda metrics: metrics.g_connection_age_seconds.set(age)
                    )
                    max_age = float(
                        getattr(self._config, "WS_MAX_CONNECTION_AGE", 86400)
                    )
                    target_hour = int(
                        getattr(self._config, "WS_PROACTIVE_RECONNECT_HOUR", 3)
                    )
                    if age <= max_age:
                        continue
                    from datetime import datetime, timezone

                    current_hour = datetime.now(timezone.utc).hour
                    if abs(current_hour - target_hour) <= 1:
                        # trigger proactive reconnect
                        await self._graceful_handoff()
                except Exception:
                    # continue loop on internal errors
                    continue
        except asyncio.CancelledError:
            return
        except Exception:
            return

    async def force_reconnect_handoff(self, *, reason: str) -> bool:
        """Force an immediate handoff and subscription restore for self-healing."""

        return await self._graceful_handoff(reason=reason)

    async def _graceful_handoff(self, *, reason: str = "proactive_age") -> bool:
        """Create a new client, restore subs, and swap; keep old on failure."""
        import gc

        try:
            logger.warning(
                "WS_HANDOFF_START reason=%s subscriptions=%s",
                reason,
                len(self._subs_by_id),
            )
        except Exception:
            pass
        new_client = WsClient(
            self._url,
            ping_interval=float(getattr(self._config, "WS_HEARTBEAT_INTERVAL", 30)),
            heartbeat_timeout=float(getattr(self._config, "WS_HEARTBEAT_TIMEOUT", 60)),
            request_timeout=15.0,
            reconnect_backoff=(
                float(getattr(self._config, "WS_RECONNECT_BASE_DELAY", 1.0)),
                float(getattr(self._config, "WS_RECONNECT_MAX_DELAY", 300.0)),
            ),
            jitter_factor=float(
                getattr(self._config, "WS_RECONNECT_JITTER_FACTOR", 0.2)
            ),
            max_reconnect_attempts=int(
                getattr(self._config, "WS_MAX_RECONNECT_ATTEMPTS", 8)
            ),
            metrics=self._metrics,
            on_connected=self._on_connected,
            on_reconnected=self._on_reconnected,
            on_fatal_disconnect=self._on_fatal_wrapper,
        )
        try:
            await new_client.connect()
        except Exception:
            try:
                logger.error("WS_HANDOFF_CONNECT_FAILED reason=%s", reason)
            except Exception:
                pass
            self._record_proactive_reconnect_failure_best_effort()
            return False
        # Restore on new client (independent attempts) and UPDATE REGISTRY MAPPINGS
        restore_failed = 0
        restored_entries: list[Tuple[int, int, _SubEntry]] = []
        try:
            async with self._registry_lock:
                for old_id, entry in list(self._subs_by_id.items()):
                    try:
                        if entry.method == "logsSubscribe":
                            new_id = await new_client.subscribe_raw_logs(
                                entry.params, entry.callback
                            )
                        else:
                            program_id = entry.params.get("program_id")
                            if not isinstance(program_id, str) or not program_id:
                                raise ValueError(
                                    "Program subscription missing program_id"
                                )
                            new_id = await new_client.subscribe_raw_program(
                                program_id,
                                {
                                    k: v
                                    for k, v in entry.params.items()
                                    if k != "program_id"
                                },
                                entry.callback,
                            )
                        restored_entries.append((old_id, new_id, entry))
                        if self._metrics:
                            try:
                                self._metrics.c_subscriptions_restored_total.inc()
                            except Exception:
                                pass
                    except Exception:
                        if self._metrics:
                            try:
                                self._metrics.c_subscription_restoration_failures_total.inc()
                            except Exception:
                                pass
                        # Keep entry for retry on next reconnect/handoff
                        restore_failed += 1
                        continue
                if restore_failed == 0:
                    next_subs_by_id = dict(self._subs_by_id)
                    for old_id, _new_id, _entry in restored_entries:
                        next_subs_by_id.pop(old_id, None)
                    for old_id, new_id, entry in restored_entries:
                        # Update registry: move mapping old_id -> new_id
                        entry.previous_ids.add(old_id)
                        entry.current_id = new_id
                        next_subs_by_id[new_id] = entry
                        # self._subs (stable_uuid map) already points to entry; no change needed
                    self._subs_by_id = next_subs_by_id
        except Exception:
            try:
                await new_client.close()
            except Exception:
                pass
            try:
                logger.error("WS_HANDOFF_RESTORE_CRASH reason=%s", reason)
            except Exception:
                pass
            self._record_proactive_reconnect_failure_best_effort()
            return False
        if restore_failed:
            try:
                await new_client.close()
            except Exception:
                pass
            try:
                logger.critical(
                    "WS_HANDOFF_RESTORE_FAILED reason=%s restored=%s failed=%s",
                    reason,
                    len(restored_entries),
                    restore_failed,
                )
            except Exception:
                pass
            self._record_proactive_reconnect_failure_best_effort()
            self._on_fatal_wrapper()
            return False
        # Swap clients
        old_client = self._client
        self._client = new_client
        try:
            await asyncio.wait_for(old_client.close(), timeout=5.0)
        except asyncio.TimeoutError:
            pass
        except Exception:
            pass
        self._connection_started_at = time.time()
        gc.collect()
        self._metrics_call(lambda metrics: metrics.g_connection_active.set(1))
        self._metrics_call(lambda metrics: metrics.set_state("connected"))
        self._metrics_call(lambda metrics: metrics.c_proactive_reconnects_total.inc())
        self._metrics_call(lambda metrics: metrics.g_connection_age_seconds.set(0.0))
        try:
            logger.warning(
                "WS_HANDOFF_COMPLETE reason=%s restored=%s",
                reason,
                len(restored_entries),
            )
        except Exception:
            pass
        return True
