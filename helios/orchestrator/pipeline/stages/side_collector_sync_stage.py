# helios/orchestrator/pipeline/stages/side_collector_sync_stage.py
"""SideCollectorSyncStage: keep WS side collectors subscribed to monitored pools."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional, Set

from helios.collectors.tx_counter import TransactionCounter
from helios.collectors.unique_trader_collector import UniqueTraderCollector
from helios.collectors.volume_collector import VolumeCollector
from helios.config import AppConfig
from helios.orchestrator.pipeline.interfaces import (
    CycleContext,
    PoolRecord,
    Stage,
    StageManifest,
)
from helios.providers.pool_log_mux import PoolLogMuxShardCapacityError


logger = logging.getLogger(__name__)


class SideCollectorSyncStage(Stage):
    """Synchronize side collector pool subscriptions with ctx.pools_monitored."""

    def __init__(
        self,
        config: AppConfig,
        *,
        tx_counter: TransactionCounter,
        volume_collector: Optional[VolumeCollector],
        unique_trader_collector: Optional[UniqueTraderCollector],
    ) -> None:
        self._config = config
        self._tx = tx_counter
        self._volume = volume_collector
        self._traders = unique_trader_collector

        self._sem = asyncio.Semaphore(max(1, config.SIDE_COLLECTOR_SYNC_CONCURRENCY))
        self._add_cap = config.SIDE_COLLECTOR_SYNC_ADD_CAP
        self._remove_cap = config.SIDE_COLLECTOR_SYNC_REMOVE_CAP

        self._tx_pools: Set[str] = set()
        self._volume_pools: Set[str] = set()
        self._trader_pools: Set[str] = set()

    @property
    def name(self) -> str:  # pragma: no cover - trivial accessor
        return "side_collector_sync"

    @property
    def manifest(self) -> StageManifest:  # pragma: no cover - trivial accessor
        return StageManifest(
            name=self.name,
            requires=["pools_monitored"],
            provides=[],
            critical=False,
        )

    async def process(self, ctx: CycleContext) -> CycleContext:
        pools_by_id: Dict[str, PoolRecord] = {}
        for p in ctx.pools_monitored:
            pid = (p.pool_address or "").strip()
            if pid:
                pools_by_id[pid] = p
        target_ids = set(pools_by_id.keys())

        await self._sync_tx(target_ids)
        volume_restart = await self._restart_unhealthy_collector(
            "volume_collector", self._volume
        )
        if volume_restart is True:
            self._volume_pools.clear()
        if volume_restart is not False:
            await self._sync_volume(pools_by_id, target_ids)
        trader_restart = await self._restart_unhealthy_collector(
            "unique_traders", self._traders
        )
        if trader_restart is True:
            self._trader_pools.clear()
        if trader_restart is not False:
            await self._sync_traders(pools_by_id, target_ids)

        return ctx

    def _side_collector_max_queue_size(self) -> int | None:
        try:
            value = int(getattr(self._config, "SIDE_COLLECTOR_MAX_QUEUE_SIZE", 0))
        except (TypeError, ValueError):
            value = 0
        return value if value > 0 else None

    async def _restart_unhealthy_collector(
        self, component: str, collector: Any | None
    ) -> bool | None:
        """Restart a side collector whose own processor health says it is dead."""

        if collector is None:
            return None
        get_health = getattr(collector, "get_health", None)
        if not callable(get_health):
            return None
        try:
            health = get_health(max_queue_size=self._side_collector_max_queue_size())
        except Exception as exc:
            try:
                logger.warning(
                    "%s healthcheck failed err=%s",
                    component,
                    type(exc).__name__,
                )
            except Exception:
                pass
            return None
        if bool(health.get("is_healthy", False)):
            return None

        reason = str(health.get("reason") or "unknown")
        try:
            logger.error(
                "%s unhealthy; restarting collector reason=%s details=%s",
                component,
                reason,
                health,
            )
        except Exception:
            pass

        stop = getattr(collector, "stop", None)
        start = getattr(collector, "start", None)
        try:
            if callable(stop):
                await stop()
            if callable(start):
                await start()
        except Exception as exc:
            try:
                logger.warning(
                    "%s restart failed reason=%s err=%s",
                    component,
                    reason,
                    type(exc).__name__,
                )
            except Exception:
                pass
            return False
        return True

    async def _run_limited(self, coro) -> Optional[BaseException]:
        async with self._sem:
            try:
                await coro
                return None
            except Exception as e:
                return e

    def _log_add_failure(
        self, component: str, pool_id: str, err: BaseException
    ) -> None:
        try:
            if isinstance(err, PoolLogMuxShardCapacityError):
                logger.error(
                    "%s add_pool capacity_exhausted pid=%s err=%s",
                    component,
                    pool_id,
                    type(err).__name__,
                )
                return
            logger.warning(
                "%s add_pool failed pid=%s err=%s",
                component,
                pool_id,
                type(err).__name__,
            )
        except Exception:
            pass

    async def _sync_tx(self, target_ids: Set[str]) -> None:
        to_add = sorted(target_ids - self._tx_pools)[: self._add_cap]
        to_remove = sorted(self._tx_pools - target_ids)[: self._remove_cap]

        add_tasks = {
            pid: asyncio.create_task(self._run_limited(self._tx.add_pool(pid)))
            for pid in to_add
        }
        rem_tasks = {
            pid: asyncio.create_task(self._run_limited(self._tx.remove_pool(pid)))
            for pid in to_remove
        }

        for pid, task in add_tasks.items():
            err = await task
            if err is None:
                self._tx_pools.add(pid)
            else:
                self._log_add_failure("tx_counter", pid, err)

        for pid, task in rem_tasks.items():
            err = await task
            if err is None:
                self._tx_pools.discard(pid)
            else:
                try:
                    logger.warning(
                        "tx_counter remove_pool failed pid=%s err=%s",
                        pid,
                        type(err).__name__,
                    )
                except Exception:
                    pass

    async def _sync_volume(
        self, pools_by_id: Dict[str, PoolRecord], target_ids: Set[str]
    ) -> None:
        if self._volume is None:
            return
        volume = self._volume

        to_add = sorted(target_ids - self._volume_pools)[: self._add_cap]
        to_refresh = sorted(target_ids & self._volume_pools)
        to_remove = sorted(self._volume_pools - target_ids)[: self._remove_cap]

        def _add_or_refresh_task(
            pid: str,
        ) -> asyncio.Task[Optional[BaseException]] | None:
            p = pools_by_id.get(pid)
            if p is None:
                return None
            base_mint = (p.token1_address or "").strip()
            quote_mint = (p.token2_address or "").strip()
            if not base_mint or not quote_mint:
                return None
            base_vault = (p.token1_account or "").strip() or None
            quote_vault = (p.token2_account or "").strip() or None
            return asyncio.create_task(
                self._run_limited(
                    volume.add_pool(
                        pid,
                        base_mint,
                        quote_mint,
                        base_vault=base_vault,
                        quote_vault=quote_vault,
                        program_id=(p.program_id or "").strip() or None,
                    )
                )
            )

        add_tasks = {}
        for pid in to_add:
            task = _add_or_refresh_task(pid)
            if task is not None:
                add_tasks[pid] = task

        refresh_tasks = {}
        for pid in to_refresh:
            task = _add_or_refresh_task(pid)
            if task is not None:
                refresh_tasks[pid] = task

        rem_tasks = {
            pid: asyncio.create_task(self._run_limited(self._volume.remove_pool(pid)))
            for pid in to_remove
        }

        for pid, task in add_tasks.items():
            err = await task
            if err is None:
                self._volume_pools.add(pid)
            else:
                self._log_add_failure("volume_collector", pid, err)

        for pid, task in refresh_tasks.items():
            err = await task
            if err is not None:
                self._log_add_failure("volume_collector", pid, err)

        for pid, task in rem_tasks.items():
            err = await task
            if err is None:
                self._volume_pools.discard(pid)
            else:
                try:
                    logger.warning(
                        "volume_collector remove_pool failed pid=%s err=%s",
                        pid,
                        type(err).__name__,
                    )
                except Exception:
                    pass

    async def _sync_traders(
        self, pools_by_id: Dict[str, PoolRecord], target_ids: Set[str]
    ) -> None:
        if self._traders is None:
            return
        traders = self._traders

        to_add = sorted(target_ids - self._trader_pools)[: self._add_cap]
        to_refresh = sorted(target_ids & self._trader_pools)
        to_remove = sorted(self._trader_pools - target_ids)[: self._remove_cap]

        def _add_or_refresh_task(
            pid: str,
        ) -> asyncio.Task[Optional[BaseException]] | None:
            p = pools_by_id.get(pid)
            if p is None:
                return None
            return asyncio.create_task(
                self._run_limited(
                    traders.add_pool(
                        pid,
                        base_mint=(p.token1_address or "").strip() or None,
                        quote_mint=(p.token2_address or "").strip() or None,
                        base_vault=(p.token1_account or "").strip() or None,
                        quote_vault=(p.token2_account or "").strip() or None,
                        program_id=(p.program_id or "").strip() or None,
                    )
                )
            )

        add_tasks = {}
        for pid in to_add:
            task = _add_or_refresh_task(pid)
            if task is not None:
                add_tasks[pid] = task

        refresh_tasks = {}
        for pid in to_refresh:
            task = _add_or_refresh_task(pid)
            if task is not None:
                refresh_tasks[pid] = task
        rem_tasks = {
            pid: asyncio.create_task(self._run_limited(self._traders.remove_pool(pid)))
            for pid in to_remove
        }

        for pid, task in add_tasks.items():
            err = await task
            if err is None:
                self._trader_pools.add(pid)
            else:
                self._log_add_failure("unique_traders", pid, err)

        for pid, task in refresh_tasks.items():
            err = await task
            if err is not None:
                self._log_add_failure("unique_traders", pid, err)

        for pid, task in rem_tasks.items():
            err = await task
            if err is None:
                self._trader_pools.discard(pid)
            else:
                try:
                    logger.warning(
                        "unique_traders remove_pool failed pid=%s err=%s",
                        pid,
                        type(err).__name__,
                    )
                except Exception:
                    pass
