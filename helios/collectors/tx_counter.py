# helios/collectors/tx_counter.py
"""Transaction counter for aggregating pool transaction activity.

This module aggregates transaction logs per pool into 15-second buckets,
tracking transaction counts and unique signers.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from typing import Any, Callable, Dict, List, Optional, Set

from helios.providers.ws_client import WsSubscriptionClient


@dataclass
class TxBucket:
    pool_id: str
    bucket_start: datetime
    bucket_end: datetime
    tx_count: int = 0
    unique_signers: Set[str] = field(default_factory=set)
    swap_count: int = 0


@dataclass
class TxCounterState:
    active_buckets: Dict[str, TxBucket] = field(default_factory=dict)
    monitored_pools: Set[str] = field(default_factory=set)
    subscriptions: Dict[str, int] = field(default_factory=dict)  # pool_id -> sub_id


class TransactionCounter:
    """Aggregate transaction logs per pool in 15s buckets.

    Implementation details:
        - Subscribes to logs per pool using mentions=[pool_id].
        - Maintains a rolling bucket per pool aligned on wall-clock 15s windows.
        - Emits completed buckets via an async queue on rotation.
        - 'unique_signers' currently tracks unique signatures due to signer not present in logs payload.
    """

    def __init__(
        self,
        ws_client: WsSubscriptionClient,
        *,
        interval_seconds: int = 15,
        logger: Any = None,
    ) -> None:
        self._ws = ws_client
        self._interval = max(1, int(interval_seconds))
        self._logger = logger

        self._state = TxCounterState()
        self._completed: asyncio.Queue[TxBucket] = asyncio.Queue()
        self._rotator_task: Optional[asyncio.Task] = None
        self._started = False

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        # Start rotation loop aligned to nearest boundary
        self._rotator_task = asyncio.create_task(self._rotate_buckets())

    async def stop(self) -> None:
        if self._rotator_task:
            self._rotator_task.cancel()
            self._rotator_task = None
        # Unsubscribe all pools
        for pool_id, sid in list(self._state.subscriptions.items()):
            try:
                await self._ws.unsubscribe(sid)
            except Exception:
                pass
        self._state.subscriptions.clear()
        self._state.monitored_pools.clear()
        self._state.active_buckets.clear()
        self._started = False

    async def add_pool(self, pool_id: str) -> None:
        if pool_id in self._state.monitored_pools:
            return

        # Initialize state before awaiting subscribe because some WS clients
        # may deliver an immediate notification as part of subscription setup.
        now = datetime.now(timezone.utc)
        start = self._align_start(now)
        end = start + timedelta(seconds=self._interval)
        self._state.active_buckets[pool_id] = TxBucket(
            pool_id=pool_id, bucket_start=start, bucket_end=end
        )
        self._state.monitored_pools.add(pool_id)

        try:
            sub_id = await self._ws.subscribe_logs(
                mentions=[pool_id],
                commitment="confirmed",
                on_log=self._make_log_cb(pool_id),
            )
        except Exception:
            self._state.active_buckets.pop(pool_id, None)
            self._state.monitored_pools.discard(pool_id)
            raise

        self._state.subscriptions[pool_id] = sub_id

    async def remove_pool(self, pool_id: str) -> None:
        sid = self._state.subscriptions.pop(pool_id, None)
        if sid is not None:
            try:
                await self._ws.unsubscribe(sid)
            except Exception:
                pass
        self._state.monitored_pools.discard(pool_id)
        # Finalize current bucket if exists
        b = self._state.active_buckets.pop(pool_id, None)
        if b is not None:
            await self._completed.put(b)

    def _make_log_cb(self, pool_id: str) -> Callable[[Dict[str, Any]], None]:
        def _cb(notification: Dict[str, Any]) -> None:
            try:
                b = self._state.active_buckets.get(pool_id)
                if b is None:
                    return
                # Logs payload
                value = notification.get("value") or {}
                sig = value.get("signature") or ""
                if sig:
                    b.unique_signers.add(sig)
                # Increment tx count on each notification
                b.tx_count += 1
                # Swap detection is protocol-specific; requires parsing logs content
                # Leaving swap_count as 0 unless enhanced parsing is added later
            except Exception as e:
                if self._logger:
                    try:
                        self._logger.error(f"tx_counter log cb error: {e}")
                    except Exception:
                        pass

        return _cb

    async def _rotate_buckets(self) -> None:
        try:
            while True:
                now = datetime.now(timezone.utc)
                # Compute next boundary sleep
                sleep_s = self._seconds_until_boundary(now)
                await asyncio.sleep(max(0.0, sleep_s))

                # Finalize current buckets
                for pool_id, bucket in list(self._state.active_buckets.items()):
                    await self._completed.put(bucket)
                    # Create new bucket window
                    start = bucket.bucket_end
                    end = start + timedelta(seconds=self._interval)
                    self._state.active_buckets[pool_id] = TxBucket(
                        pool_id=pool_id, bucket_start=start, bucket_end=end
                    )
        except asyncio.CancelledError:
            return

    async def get_completed_buckets(self, max_items: int = 100) -> List[TxBucket]:
        items: List[TxBucket] = []
        for _ in range(max(1, max_items)):
            try:
                items.append(self._completed.get_nowait())
                self._completed.task_done()
            except Exception:
                break
        return items

    def get_current_counts(self) -> Dict[str, int]:
        return {pid: b.tx_count for pid, b in self._state.active_buckets.items()}

    def get_stats(self) -> Dict[str, Any]:
        return {
            "monitored_pools": len(self._state.monitored_pools),
            "subscriptions": len(self._state.subscriptions),
            "queue_size": self._completed.qsize(),
        }

    # --------------- utilities ---------------
    def _align_start(self, dt: datetime) -> datetime:
        # Align to nearest lower multiple of interval seconds
        sec = (dt.second // self._interval) * self._interval
        return dt.replace(second=0, microsecond=0) + timedelta(seconds=sec)

    def _seconds_until_boundary(self, dt: datetime) -> float:
        # time until next interval boundary
        sec = (dt.second // self._interval) * self._interval
        start = dt.replace(second=0, microsecond=0) + timedelta(seconds=sec)
        next_boundary = start + timedelta(seconds=self._interval)
        return max(0.0, (next_boundary - dt).total_seconds())
