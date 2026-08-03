# helios/orchestrator/pipeline/stages/discovery_stage.py
"""DiscoveryStage: drain basic discovery and persist to pool_discovery_log.

Non-critical stage that processes basic pool discovery events. Failures are
recoverable and do not abort the cycle.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional, List, Tuple, Any

from helios.database.pipeline import PipelineDataAccess
from helios.collectors.pool_discovery import PoolDiscoveryCollector
from helios.orchestrator.pipeline.interfaces import (
    Stage,
    StageManifest,
    CycleContext,
    RecoverableStageError,
)
from helios.monitoring.metrics_base import (
    CounterMetricProtocol,
    GaugeMetricProtocol,
    init_metrics,
)


logger = logging.getLogger(__name__)


class DiscoveryStage(Stage):
    """Drain PoolDiscoveryCollector and persist to discovery log via DAL."""

    def __init__(
        self, pipeline: PipelineDataAccess, discovery: Optional[PoolDiscoveryCollector]
    ) -> None:
        self._pipeline = pipeline
        self._discovery = discovery
        # Best-effort discovery metrics
        self._c_discovery_events: CounterMetricProtocol | None
        self._g_discovery_queue: GaugeMetricProtocol | None
        try:
            fac = init_metrics("rpc")
            # Count drained discovery events by program id
            self._c_discovery_events = fac.mk_counter(
                "discovery_events_total",
                "Discovery events drained",
                labelnames=("program",),
            )
            # Queue size gauge (per collector)
            self._g_discovery_queue = fac.mk_gauge(
                "discovery_queue_size", "Discovery queue size"
            )
        except Exception:
            self._c_discovery_events = None
            self._g_discovery_queue = None

    @property
    def name(self) -> str:  # pragma: no cover - trivial accessor
        return "discovery"

    @property
    def manifest(self) -> StageManifest:  # pragma: no cover - trivial accessor
        return StageManifest(name=self.name, requires=[], provides=[], critical=False)

    async def process(self, ctx: CycleContext) -> CycleContext:
        if not self._discovery:
            return ctx
        try:
            # Update queue gauge before drain
            try:
                if self._g_discovery_queue is not None:
                    stats = self._discovery.get_stats()
                    self._g_discovery_queue.set(int(stats.get("queue_size", 0)))
            except Exception:
                pass

            items = await self._discovery.get_discoveries(max_items=500)
            if not items:
                return ctx
            values: List[Tuple[Any, ...]] = []
            for dp in items:
                # Increment per-program discovery events
                try:
                    if self._c_discovery_events is not None:
                        self._c_discovery_events.labels(
                            program=dp.program_id or ""
                        ).inc()
                except Exception:
                    pass
                values.append(
                    (
                        dp.pool_id,
                        dp.open_time,
                        dp.open_slot or 0,
                        "websocket",
                        dp.program_id,
                        dp.init_tx or None,
                        False,
                    )
                )
            if values:
                await asyncio.to_thread(self._pipeline.store_pool_discovery_log, values)
            # Update queue gauge after drain
            try:
                if self._g_discovery_queue is not None:
                    stats = self._discovery.get_stats()
                    self._g_discovery_queue.set(int(stats.get("queue_size", 0)))
            except Exception:
                pass
            return ctx
        except Exception as e:
            raise RecoverableStageError(f"Discovery persistence failed: {e}") from e
