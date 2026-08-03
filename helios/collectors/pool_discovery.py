# helios/collectors/pool_discovery.py
"""Pool discovery collector for detecting new liquidity pools via WebSocket.

This module subscribes to Raydium program logs to discover newly created
liquidity pools in real-time via Solana RPC WebSocket connections.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from helios.providers.ws_client import WsSubscriptionClient
from helios.providers.rpc_client import RpcClient
from helios.providers.slot_tracker import SlotTracker


@dataclass(frozen=True)
class DiscoveredPool:
    pool_id: str
    program_id: str
    pool_type: str  # 'AMM' | 'CPMM' | 'CLMM' | 'UNKNOWN'
    base_mint: Optional[str] = None
    quote_mint: Optional[str] = None
    base_vault: Optional[str] = None
    quote_vault: Optional[str] = None
    lp_mint: Optional[str] = None
    open_slot: Optional[int] = None
    open_time: Optional[datetime] = None
    init_tx: Optional[str] = None
    interesting_mint: Optional[str] = None


@dataclass
class DiscoveryState:
    pools_discovered_15s: int = 0
    last_discovery_time: Optional[datetime] = None
    active_subscriptions: Set[int] = None  # type: ignore
    processed_accounts: Set[str] = None  # type: ignore

    def __post_init__(self) -> None:
        if self.active_subscriptions is None:
            self.active_subscriptions = set()
        if self.processed_accounts is None:
            self.processed_accounts = set()


class PoolDiscoveryCollector:
    """Discover Raydium pools via programSubscribe and queue them for processing.

    Notes:
        - Parsing of base/quote mints and vaults is left as a follow-up; the collector
          can emit minimal DiscoveredPool entries with pool_id/program_id and timing.
        - Deduplication is handled via a TTL task to avoid reprocessing bursts.
    """

    def __init__(
        self,
        ws_client: WsSubscriptionClient,
        rpc_client: RpcClient,
        slot_tracker: SlotTracker,
        raydium_programs: List[str],
        *,
        dedup_ttl_seconds: int = 3600,
        logger: Any = None,
    ) -> None:
        self._ws = ws_client
        self._rpc = rpc_client
        self._slots = slot_tracker
        self._programs = list(raydium_programs)
        self._dedup_ttl = max(1, int(dedup_ttl_seconds))
        self._logger = logger

        self._discovery_queue: asyncio.Queue[DiscoveredPool] = asyncio.Queue()
        self._state = DiscoveryState()

        # Track seen accounts with TTL removal
        self._seen: Set[str] = set()
        self._subs: Set[int] = set()
        self._started = False
        self._bg_tasks: set[asyncio.Task[None]] = set()

    def _create_tracked_task(
        self, coro: Coroutine[Any, Any, None]
    ) -> asyncio.Task[None]:
        """Create a background task and track it for cleanup in stop()."""
        task: asyncio.Task[None] = asyncio.create_task(coro)
        self._bg_tasks.add(task)

        def _discard_done_task(done: asyncio.Task[None]) -> None:
            self._bg_tasks.discard(done)

        task.add_done_callback(_discard_done_task)
        return task

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        for program_id in self._programs:
            sub_id = await self._ws.subscribe_program(
                program_id,
                filters=[],
                commitment="confirmed",
                encoding="base64",
                on_update=self._make_update_cb(program_id),
            )
            self._subs.add(sub_id)
            self._state.active_subscriptions.add(sub_id)

    async def stop(self) -> None:
        self._started = False
        tasks = [t for t in self._bg_tasks if not t.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._bg_tasks.clear()

        for sid in list(self._subs):
            try:
                await self._ws.unsubscribe(sid)
            except Exception:
                pass
        self._subs.clear()
        self._state.active_subscriptions.clear()
        # Drain queue best-effort
        while not self._discovery_queue.empty():
            try:
                self._discovery_queue.get_nowait()
                self._discovery_queue.task_done()
            except Exception:
                break

    # ------------------------
    # Callbacks and parsing
    # ------------------------
    def _make_update_cb(self, program_id: str):
        def _cb(notification: Dict[str, Any]) -> None:
            if not self._started:
                return
            try:
                value = notification.get("value", {})
                account_key = value.get("pubkey")
                if not account_key:
                    return
                if account_key in self._seen:
                    return
                self._seen.add(account_key)
                self._create_tracked_task(self._remove_from_seen_after_ttl(account_key))

                # Try to produce a discovery record
                self._create_tracked_task(
                    self._handle_discovery(account_key, program_id)
                )
            except Exception as e:
                if self._logger:
                    try:
                        self._logger.error(f"Pool discovery error: {e}")
                    except Exception:
                        pass

        return _cb

    async def _handle_discovery(self, pool_id: str, program_id: str) -> None:
        # Determine open slot/time via SlotTracker
        sync = await self._slots.update_sync_state()
        open_slot = sync.latest_slot
        open_time = sync.latest_timestamp

        dp = DiscoveredPool(
            pool_id=pool_id,
            program_id=program_id,
            pool_type="UNKNOWN",
            open_slot=open_slot,
            open_time=open_time,
        )
        await self._discovery_queue.put(dp)
        self._state.pools_discovered_15s += 1
        self._state.last_discovery_time = datetime.now(timezone.utc)

    async def _remove_from_seen_after_ttl(self, pool_id: str) -> None:
        await asyncio.sleep(self._dedup_ttl)
        self._seen.discard(pool_id)

    # ------------------------
    # Public API
    # ------------------------
    async def get_discoveries(self, max_items: int = 100) -> List[DiscoveredPool]:
        items: List[DiscoveredPool] = []
        for _ in range(max(1, max_items)):
            try:
                items.append(self._discovery_queue.get_nowait())
                self._discovery_queue.task_done()
            except Exception:
                break
        # Reset 15s counter on drain to approximate per-window metric
        try:
            if items:
                self._state.pools_discovered_15s = 0
        except Exception:
            pass
        return items

    def get_stats(self) -> Dict[str, Any]:
        return {
            "queue_size": self._discovery_queue.qsize(),
            "pools_discovered_15s": self._state.pools_discovered_15s,
            "last_discovery_time": self._state.last_discovery_time,
            "subscriptions": len(self._subs),
        }
