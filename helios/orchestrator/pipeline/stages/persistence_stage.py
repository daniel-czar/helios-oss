# helios/orchestrator/pipeline/stages/persistence_stage.py
"""PersistenceStage: enrich snapshots from side collectors and persist to DB.

Enriches snapshots with volume and trader data, then persists via source-aware DAL.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Optional, cast

from helios.config import AppConfig
from helios.database.pipeline import PipelineDataAccess
from helios.database.sources import DataSource, WriteContext
from helios.collectors.volume_collector import VolumeCollector
from helios.collectors.unique_trader_collector import UniqueTraderCollector
from helios.orchestrator.pipeline.interfaces import (
    Stage,
    StageManifest,
    CycleContext,
    RecoverableStageError,
)
from helios.monitoring.metrics_base import CounterMetricProtocol, init_metrics
from helios.utils.time_windows import window_15s_anchor


logger = logging.getLogger(__name__)


def _is_cycle_window(vol_window_start: object, cycle_window_start: datetime) -> bool:
    """Return True when the volume window is the cycle's 15 s window.

    The volume calculator's current window rotates only when a priced swap
    arrives, so for an idle pool, or while WSOL swaps are left unpriced, it
    stays at an older window; for a busy pool it can already be the next
    window. A naive start is read as UTC.
    """
    if not isinstance(vol_window_start, datetime):
        return False
    if (
        vol_window_start.tzinfo is None
        or vol_window_start.tzinfo.utcoffset(vol_window_start) is None
    ):
        vol_window_start = vol_window_start.replace(tzinfo=timezone.utc)
    return vol_window_start == cycle_window_start


class PersistenceStage(Stage):
    """Enrich snapshots and persist to pool_timeseries; flush side collectors."""

    def __init__(
        self,
        pipeline: PipelineDataAccess,
        config: AppConfig,
        volume_col: Optional[VolumeCollector],
        trader_col: Optional[UniqueTraderCollector],
    ) -> None:
        self._pipeline = pipeline
        self._config = config
        self._volume = volume_col
        self._traders = trader_col
        self._dry_run = bool(getattr(config, "DRYRUN_PIPELINE", False))
        self._volume_flush_task: asyncio.Task[None] | None = None
        self._trader_flush_task: asyncio.Task[None] | None = None

        self._c_snap_ok: CounterMetricProtocol | None
        self._c_snap_err: CounterMetricProtocol | None
        try:
            fac = init_metrics("rpc")
            self._c_snap_ok = fac.mk_counter(
                "snapshots_success_total", "Snapshots persisted"
            )
            self._c_snap_err = fac.mk_counter(
                "snapshot_errors_total", "Snapshot errors", labelnames=("reason",)
            )
        except Exception:
            self._c_snap_ok = None
            self._c_snap_err = None

    @property
    def name(self) -> str:  # pragma: no cover - trivial accessor
        return "persistence"

    @property
    def manifest(self) -> StageManifest:  # pragma: no cover - trivial accessor
        return StageManifest(
            name=self.name,
            requires=["snapshots"],
            provides=[],  # sink stage
            critical=False,
        )

    def _schedule_flush_once(
        self,
        current_task: asyncio.Task[None] | None,
        *,
        component: str,
        factory: Callable[[], Coroutine[Any, Any, None]],
    ) -> asyncio.Task[None] | None:
        """Schedule one side-collector flush without overlapping prior flushes."""

        if current_task is not None and not current_task.done():
            try:
                logger.warning(
                    "%s flush still running; skipping overlapping flush",
                    component,
                )
            except Exception:
                pass
            return current_task

        try:
            task: asyncio.Task[None] = asyncio.create_task(
                self._run_flush_with_timeout(component=component, factory=factory)
            )
        except Exception:
            return current_task

        def _consume_result(done_task: asyncio.Task[None]) -> None:
            try:
                done_task.result()
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                try:
                    logger.error(
                        "%s flush task failed err=%s",
                        component,
                        type(exc).__name__,
                    )
                except Exception:
                    pass

        task.add_done_callback(_consume_result)
        return task

    def _side_collector_flush_timeout_seconds(self) -> float:
        try:
            timeout = float(
                getattr(self._config, "SIDE_COLLECTOR_FLUSH_TIMEOUT_SECONDS", 30.0)
            )
        except (TypeError, ValueError):
            timeout = 30.0
        return max(0.001, timeout)

    async def _run_flush_with_timeout(
        self,
        *,
        component: str,
        factory: Callable[[], Coroutine[Any, Any, None]],
    ) -> None:
        """Run one side-collector flush with a bounded wait."""

        timeout = self._side_collector_flush_timeout_seconds()
        try:
            await asyncio.wait_for(factory(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            try:
                logger.error(
                    "%s flush timed out timeout_seconds=%s",
                    component,
                    timeout,
                )
            except Exception:
                pass
            raise TimeoutError(f"{component} flush timed out") from exc

    async def process(self, ctx: CycleContext) -> CycleContext:
        snapshots = ctx.snapshots
        if not snapshots:
            return ctx

        # The cycle's 15 s window, anchored the same way as MLGridStage.
        cycle_window_start = window_15s_anchor(ctx.slot_time)

        # 1) Enrichment from side collectors (mutates snapshot dicts created this cycle)
        for s in snapshots:
            pool_id = s.get("pool_address")
            if not isinstance(pool_id, str) or not pool_id:
                continue

            if self._volume is not None:
                try:
                    vols = self._volume.get_pool_volumes(pool_id)
                    if _is_cycle_window(vols.get("window_start"), cycle_window_start):
                        s["volume_15s_usd"] = vols.get("volume_15s_usd", 0)
                        s["buy_volume_15s_usd"] = vols.get("buy_volume_usd", 0)
                        s["sell_volume_15s_usd"] = vols.get("sell_volume_usd", 0)
                        s["tx_count_15s"] = max(
                            int(s.get("tx_count_15s") or 0),
                            int(vols.get("swap_count_15s") or 0),
                        )
                    else:
                        # The calculator holds an older window (no priced swap
                        # since) or has already rotated past the cycle's window:
                        # zero 15 s volume; tx_count_15s keeps the counter's value.
                        s["volume_15s_usd"] = Decimal(0)
                        s["buy_volume_15s_usd"] = Decimal(0)
                        s["sell_volume_15s_usd"] = Decimal(0)
                    # Trailing 24 h totals, not per-window values.
                    s["volume_24h"] = vols.get("volume_24h_usd", 0)
                    s["transaction_count_24h"] = vols.get("swap_count_24h", 0)
                except Exception:
                    pass

            if self._traders is not None:
                try:
                    t = self._traders.get_trader_counts(pool_id)
                    s["unique_traders_15s"] = int(t.get("unique_traders_15s", 0) or 0)
                    s["unique_traders_24h"] = int(t.get("unique_traders_24h", 0) or 0)
                except Exception:
                    pass

        # 2) Persistence
        if not self._dry_run:
            try:
                write_ctx = WriteContext(source=DataSource.RPC_LIVE)
                await asyncio.to_thread(
                    self._pipeline.store_pool_timeseries_batch,
                    cast(list[dict[str, Any]], snapshots),
                    ctx=write_ctx,
                )
                count = len(snapshots)
                try:
                    logger.info(
                        f"PERSISTED_SNAPSHOTS count={count} cycle={ctx.cycle_index}"
                    )
                except Exception:
                    pass
                if self._c_snap_ok is not None:
                    try:
                        self._c_snap_ok.inc(count)
                    except Exception:
                        pass
            except Exception as e:
                if self._c_snap_err is not None:
                    try:
                        self._c_snap_err.labels(reason="persist").inc()
                    except Exception:
                        pass
                raise RecoverableStageError(f"Persistence failed: {e}") from e
        else:
            try:
                logger.info(f"[DRYRUN] Would persist {len(snapshots)} snapshots")
            except Exception:
                pass

        # 3) Flush side collectors
        if not self._dry_run:
            if self._volume is not None:
                self._volume_flush_task = self._schedule_flush_once(
                    self._volume_flush_task,
                    component="volume",
                    factory=self._volume.flush_persistence,
                )
            if self._traders is not None and bool(
                getattr(self._config, "PERSIST_TRADER_WINDOWS", False)
            ):
                self._trader_flush_task = self._schedule_flush_once(
                    self._trader_flush_task,
                    component="trader",
                    factory=self._traders.flush_persistence,
                )

        return ctx
