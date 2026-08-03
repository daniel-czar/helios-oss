"""PoolLogMux: logical-vs-physical websocket subscription sharing.

This module preserves the ``WsSubscriptionClient`` surface while collapsing
duplicate per-pool ``logsSubscribe`` calls that share the same
``(pool_id, commitment)`` stream. In sharded mode, physical log subscriptions
are deterministically distributed across multiple websocket clients by
``pool_id`` while logical fan-out stays mux-local.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from helios.providers.ws_client import NotificationCallback, WsSubscriptionClient

if TYPE_CHECKING:
    from helios.monitoring.metrics_ws import WebSocketMetrics


logger = logging.getLogger(__name__)

Commitment = Literal["processed", "confirmed", "finalized"]


class PoolLogMuxShardCapacityError(RuntimeError):
    """Raised when a new physical log key would exceed shard capacity."""


@dataclass(frozen=True, slots=True)
class _LogKey:
    """Stable key for one physical logs subscription."""

    pool_id: str
    commitment: Commitment


@dataclass(slots=True)
class _LogicalLogSubscription:
    """Track a logical log subscriber against a physical key."""

    key: _LogKey


@dataclass(slots=True)
class _PhysicalLogSubscription:
    """Track one physical logs subscription and its logical subscribers."""

    shard_index: int
    physical_id: int | None = None
    logical_callbacks: dict[int, NotificationCallback] = field(default_factory=dict)


@dataclass(slots=True)
class _PassthroughSubscription:
    """Track a passthrough subscription by logical and physical ids."""

    physical_id: int
    client: WsSubscriptionClient


class PoolLogMux:
    """Share physical websocket subscriptions across logical consumers.

    Phase 1 behavior remains the default:
      - ``subscribe_logs`` multiplexes only single-mention pool subscriptions
        keyed by ``(pool_id, commitment)``.
      - ``subscribe_program`` remains a 1:1 passthrough while still returning
        mux-owned logical ids.

    Phase 2 adds an explicit sharded construction path via ``from_shards()``,
    which deterministically assigns physical log keys to shard clients by
    ``pool_id`` while preserving the same caller-facing contract.

    Args:
        underlying: Concrete websocket subscription client to wrap.
        metrics: Optional low-cardinality mux observability sink.
        logger_override: Optional logger for tests or embedding.
    """

    def __init__(
        self,
        underlying: WsSubscriptionClient,
        *,
        metrics: WebSocketMetrics | None = None,
        logger_override: logging.Logger | None = None,
    ) -> None:
        self._metrics = metrics
        self._logger = logger_override or logger
        self._lock = asyncio.Lock()
        self._next_logical_id: int = 0
        self._logical_log_subscriptions: dict[int, _LogicalLogSubscription] = {}
        self._physical_log_subscriptions: dict[_LogKey, _PhysicalLogSubscription] = {}
        self._passthrough_subscriptions: dict[int, _PassthroughSubscription] = {}
        self._callback_tasks: set[asyncio.Task[None]] = set()
        self._is_closing: bool = False
        self._log_clients: tuple[WsSubscriptionClient, ...] = (underlying,)
        self._program_client: WsSubscriptionClient = underlying
        self._physical_log_cap_per_shard: int | None = None
        self._shard_physical_counts: list[int] = [0]
        self._update_active_subscription_metrics()

    @classmethod
    def from_shards(
        cls,
        log_clients: Sequence[WsSubscriptionClient],
        *,
        physical_log_cap_per_shard: int,
        program_client: WsSubscriptionClient | None = None,
        metrics: WebSocketMetrics | None = None,
        logger_override: logging.Logger | None = None,
    ) -> PoolLogMux:
        """Construct a mux that shards physical log subscriptions by pool id.

        Args:
            log_clients: Shard websocket clients used for physical log keys.
            physical_log_cap_per_shard: Maximum active physical log keys per shard.
            program_client: Optional client used for passthrough program subs.
            metrics: Optional low-cardinality mux observability sink.
            logger_override: Optional logger for tests or embedding.

        Returns:
            PoolLogMux: Configured sharded mux instance.

        Raises:
            ValueError: If no shard clients are provided or cap is invalid.
        """

        shard_clients = tuple(log_clients)
        if not shard_clients:
            raise ValueError("PoolLogMux sharded mode requires at least one log client")
        if physical_log_cap_per_shard < 1:
            raise ValueError("physical_log_cap_per_shard must be >= 1")

        mux = cls(
            shard_clients[0],
            metrics=metrics,
            logger_override=logger_override,
        )
        mux._log_clients = shard_clients
        mux._program_client = program_client or shard_clients[0]
        mux._physical_log_cap_per_shard = physical_log_cap_per_shard
        mux._shard_physical_counts = [0 for _ in shard_clients]
        mux._update_active_subscription_metrics()
        return mux

    def _metrics_call(self, callback: Callable[[WebSocketMetrics], None]) -> None:
        """Run a metrics update without altering mux control flow."""

        if self._metrics is None:
            return
        try:
            callback(self._metrics)
        except Exception:
            pass

    def _update_active_subscription_metrics(self) -> None:
        logical_active = len(self._logical_log_subscriptions) + len(
            self._passthrough_subscriptions
        )
        physical_active = len(self._physical_log_subscriptions)
        self._metrics_call(
            lambda metrics: metrics.g_mux_logical_subscriptions_active.set(
                logical_active
            )
        )
        self._metrics_call(
            lambda metrics: metrics.g_mux_physical_log_subscriptions_active.set(
                physical_active
            )
        )
        self._metrics_call(
            lambda metrics: metrics.g_mux_shards_configured.set(len(self._log_clients))
        )
        for shard_index, count in enumerate(self._shard_physical_counts):
            self._set_shard_physical_metric(shard_index, float(count))

    def _record_shard_capacity_rejection(self, shard_index: int) -> None:
        shard = str(shard_index)

        def _record(metrics: WebSocketMetrics) -> None:
            metrics.c_mux_shard_capacity_rejections_total.labels(shard=shard).inc()

        self._metrics_call(_record)

    def _set_shard_physical_metric(self, shard_index: int, count: float) -> None:
        shard = str(shard_index)

        def _set(metrics: WebSocketMetrics) -> None:
            metrics.g_mux_shard_physical_log_subscriptions_active.labels(
                shard=shard
            ).set(count)

        self._metrics_call(_set)

    async def connect(self) -> None:
        """Connect all owned websocket clients.

        Raises:
            RuntimeError: If ``close()`` is already in progress.
        """

        async with self._lock:
            self._raise_if_closing_locked()
            clients = self._unique_clients_in_lifecycle_order()
            for client in clients:
                await client.connect()

    async def close(self) -> None:
        """Clear mux-local state, cancel fan-out tasks, and close owned clients."""

        async with self._lock:
            if self._is_closing:
                return
            self._is_closing = True
            physical_unsubscribes: list[tuple[WsSubscriptionClient, int]] = []
            for entry in self._physical_log_subscriptions.values():
                if entry.physical_id is None:
                    continue
                physical_unsubscribes.append(
                    (self._client_for_shard_index(entry.shard_index), entry.physical_id)
                )
            physical_unsubscribes.extend(
                (entry.client, entry.physical_id)
                for entry in self._passthrough_subscriptions.values()
            )
            lifecycle_clients = self._unique_clients_in_lifecycle_order()
            callback_tasks = tuple(self._callback_tasks)
            self._logical_log_subscriptions.clear()
            self._physical_log_subscriptions.clear()
            self._passthrough_subscriptions.clear()
            self._callback_tasks.clear()
            self._shard_physical_counts = [0 for _ in self._log_clients]
            self._update_active_subscription_metrics()

        try:
            for task in callback_tasks:
                task.cancel()
            if callback_tasks:
                await asyncio.gather(*callback_tasks, return_exceptions=True)

            for client, physical_id in self._dedupe_unsubscribes(physical_unsubscribes):
                try:
                    await client.unsubscribe(physical_id)
                except Exception as exc:  # pragma: no cover - defensive parity
                    self._log_best_effort(
                        "warning",
                        "PoolLogMux close unsubscribe failed error=%s",
                        exc.__class__.__name__,
                    )

            for client in lifecycle_clients:
                await client.close()
        finally:
            async with self._lock:
                self._is_closing = False

    async def subscribe_logs(
        self,
        *,
        mentions: list[str],
        commitment: Commitment = "confirmed",
        on_log: NotificationCallback,
    ) -> int:
        """Register a logical log subscription and share the physical stream.

        Args:
            mentions: Single pool address mention used to scope the stream.
            commitment: Solana websocket commitment level.
            on_log: Consumer callback for matching notifications.

        Returns:
            int: Mux-owned logical subscription id.

        Raises:
            ValueError: If ``mentions`` does not contain exactly one address.
            RuntimeError: If ``close()`` is already in progress.
            PoolLogMuxShardCapacityError: If shard capacity is exhausted for a new key.
            Exception: Propagates underlying subscribe failures.
        """

        if len(mentions) != 1:
            raise ValueError(
                "PoolLogMux Phase 1 only supports subscribe_logs with one mention"
            )

        key = _LogKey(pool_id=mentions[0], commitment=commitment)
        async with self._lock:
            self._raise_if_closing_locked()
            logical_id = self._allocate_logical_id()
            physical_entry = self._physical_log_subscriptions.get(key)
            if physical_entry is None:
                shard_index = self._assign_shard(key.pool_id)
                if (
                    self._physical_log_cap_per_shard is not None
                    and self._shard_physical_counts[shard_index]
                    >= self._physical_log_cap_per_shard
                ):
                    self._record_shard_capacity_rejection(shard_index)
                    raise PoolLogMuxShardCapacityError(
                        "PoolLogMux shard capacity exhausted"
                    )

                physical_entry = _PhysicalLogSubscription(
                    shard_index=shard_index,
                    logical_callbacks={logical_id: on_log},
                )
                self._physical_log_subscriptions[key] = physical_entry
                self._logical_log_subscriptions[logical_id] = _LogicalLogSubscription(
                    key=key
                )
                physical_callback = self._make_physical_log_callback(
                    key, physical_entry
                )
                shard_client = self._client_for_shard_index(shard_index)
                try:
                    physical_id = await shard_client.subscribe_logs(
                        mentions=[key.pool_id],
                        commitment=commitment,
                        on_log=physical_callback,
                    )
                except Exception:
                    self._logical_log_subscriptions.pop(logical_id, None)
                    current_entry = self._physical_log_subscriptions.get(key)
                    if current_entry is physical_entry:
                        self._physical_log_subscriptions.pop(key, None)
                    raise

                physical_entry.physical_id = physical_id
                self._shard_physical_counts[shard_index] += 1
            else:
                physical_entry.logical_callbacks[logical_id] = on_log
                self._logical_log_subscriptions[logical_id] = _LogicalLogSubscription(
                    key=key
                )

            self._update_active_subscription_metrics()
            return logical_id

    async def subscribe_program(
        self,
        program_id: str,
        *,
        filters: list[dict[str, Any]],
        commitment: Commitment = "confirmed",
        encoding: Literal["base64", "jsonParsed"] = "base64",
        on_update: NotificationCallback,
    ) -> int:
        """Register a passthrough program subscription with a logical id.

        Args:
            program_id: Program public key to subscribe against.
            filters: Program subscription filters.
            commitment: Solana websocket commitment level.
            encoding: Program account encoding.
            on_update: Consumer callback.

        Returns:
            int: Mux-owned logical subscription id.

        Raises:
            RuntimeError: If ``close()`` is already in progress.
            Exception: Propagates underlying subscribe failures.
        """

        async with self._lock:
            self._raise_if_closing_locked()
            logical_id = self._allocate_logical_id()
            physical_id = await self._program_client.subscribe_program(
                program_id,
                filters=filters,
                commitment=commitment,
                encoding=encoding,
                on_update=on_update,
            )
            self._passthrough_subscriptions[logical_id] = _PassthroughSubscription(
                physical_id=physical_id,
                client=self._program_client,
            )
            self._update_active_subscription_metrics()
            return logical_id

    async def unsubscribe(self, sub_id: int) -> None:
        """Remove a logical subscription and clean up any physical subscription.

        Args:
            sub_id: Mux-owned logical subscription id.
        """

        passthrough_client: WsSubscriptionClient | None = None
        physical_id: int | None = None
        async with self._lock:
            passthrough = self._passthrough_subscriptions.pop(sub_id, None)
            if passthrough is not None:
                passthrough_client = passthrough.client
                physical_id = passthrough.physical_id
                self._update_active_subscription_metrics()
            else:
                logical = self._logical_log_subscriptions.pop(sub_id, None)
                if logical is None:
                    return

                physical_entry = self._physical_log_subscriptions.get(logical.key)
                if physical_entry is None:
                    return

                physical_entry.logical_callbacks.pop(sub_id, None)
                if not physical_entry.logical_callbacks:
                    physical_id = physical_entry.physical_id
                    self._physical_log_subscriptions.pop(logical.key, None)
                    shard_index = physical_entry.shard_index
                    self._shard_physical_counts[shard_index] = max(
                        0, self._shard_physical_counts[shard_index] - 1
                    )
                    passthrough_client = self._client_for_shard_index(shard_index)
                self._update_active_subscription_metrics()

        if passthrough_client is None or physical_id is None:
            return

        try:
            await passthrough_client.unsubscribe(physical_id)
        except Exception as exc:  # pragma: no cover - defensive parity
            self._log_best_effort(
                "warning",
                "PoolLogMux unsubscribe failed error=%s",
                exc.__class__.__name__,
            )

    def _allocate_logical_id(self) -> int:
        self._next_logical_id += 1
        return self._next_logical_id

    def _assign_shard(self, pool_id: str) -> int:
        digest = hashlib.sha256(pool_id.encode("utf-8")).digest()
        return int.from_bytes(digest[:8], "big") % len(self._log_clients)

    def _client_for_shard_index(self, shard_index: int) -> WsSubscriptionClient:
        return self._log_clients[shard_index]

    def _unique_clients_in_lifecycle_order(self) -> tuple[WsSubscriptionClient, ...]:
        ordered = (*self._log_clients, self._program_client)
        unique_clients: list[WsSubscriptionClient] = []
        seen_ids: set[int] = set()
        for client in ordered:
            client_id = id(client)
            if client_id in seen_ids:
                continue
            seen_ids.add(client_id)
            unique_clients.append(client)
        return tuple(unique_clients)

    def _dedupe_unsubscribes(
        self,
        client_subscription_pairs: Sequence[tuple[WsSubscriptionClient, int]],
    ) -> tuple[tuple[WsSubscriptionClient, int], ...]:
        deduped: list[tuple[WsSubscriptionClient, int]] = []
        seen_keys: set[tuple[int, int]] = set()
        for client, sub_id in client_subscription_pairs:
            key = (id(client), sub_id)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            deduped.append((client, sub_id))
        return tuple(deduped)

    def _make_physical_log_callback(
        self,
        key: _LogKey,
        entry: _PhysicalLogSubscription,
    ) -> NotificationCallback:
        def _callback(notification: dict[str, Any]) -> None:
            current_entry = self._physical_log_subscriptions.get(key)
            if current_entry is not entry:
                return

            callbacks = tuple(entry.logical_callbacks.items())
            self._metrics_call(
                lambda metrics: metrics.h_mux_fanout_subscribers.observe(len(callbacks))
            )
            for logical_id, logical_callback in callbacks:
                try:
                    result = logical_callback(notification)
                except Exception as exc:
                    self._metrics_call(
                        lambda metrics: metrics.c_mux_callback_errors_total.inc()
                    )
                    self._log_best_effort(
                        "warning",
                        "PoolLogMux callback failed logical_id=%s error=%s",
                        logical_id,
                        exc.__class__.__name__,
                    )
                    continue

                if inspect.isawaitable(result):
                    task = asyncio.create_task(
                        self._run_async_callback(
                            logical_id=logical_id, callback_result=result
                        )
                    )
                    self._callback_tasks.add(task)
                    task.add_done_callback(self._callback_tasks.discard)

        return _callback

    async def _run_async_callback(
        self,
        *,
        logical_id: int,
        callback_result: Awaitable[None],
    ) -> None:
        try:
            await callback_result
        except Exception as exc:  # pragma: no cover - exercised via callback path
            self._metrics_call(
                lambda metrics: metrics.c_mux_callback_errors_total.inc()
            )
            self._log_best_effort(
                "warning",
                "PoolLogMux async callback failed logical_id=%s error=%s",
                logical_id,
                exc.__class__.__name__,
            )

    def _raise_if_closing_locked(self) -> None:
        if self._is_closing:
            raise RuntimeError(
                "PoolLogMux is closing; new subscriptions are not accepted"
            )

    def _log_best_effort(self, method_name: str, message: str, *args: Any) -> None:
        try:
            method = getattr(self._logger, method_name)
            method(message, *args)
        except Exception:
            pass
