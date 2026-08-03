# helios/orchestrator/pipeline/stages/tx_drain_stage.py
"""TxDrainStage: drain completed transaction buckets from TransactionCounter.

Non-critical stage that accumulates per-pool tx counts for previous windows.
"""

from __future__ import annotations

import logging
from typing import Dict

from helios.collectors.tx_counter import TransactionCounter
from helios.monitoring.metrics_base import GaugeMetricProtocol, init_metrics
from helios.orchestrator.pipeline.interfaces import (
    Stage,
    StageManifest,
    CycleContext,
    RecoverableStageError,
)


logger = logging.getLogger(__name__)


class TxDrainStage(Stage):
    """Drain TransactionCounter and update ctx.tx_counts."""

    def __init__(self, tx_counter: TransactionCounter) -> None:
        self._tx = tx_counter
        # Best-effort gauge for monitored pools count parity with legacy metrics
        self._g_monitored_pools: GaugeMetricProtocol | None
        try:
            fac = init_metrics("rpc")
            self._g_monitored_pools = fac.mk_gauge(
                "monitored_pools", "Number of monitored pools"
            )
        except Exception:
            self._g_monitored_pools = None

    @property
    def name(self) -> str:  # pragma: no cover - trivial accessor
        return "tx_drain"

    @property
    def manifest(self) -> StageManifest:  # pragma: no cover - trivial accessor
        return StageManifest(
            name=self.name,
            requires=[],
            provides=["tx_counts"],
            critical=False,  # Can proceed with partial/zero metrics
        )

    async def process(self, ctx: CycleContext) -> CycleContext:
        tx_counts: Dict[str, int] = {}
        try:
            # Adaptive drain limit mirrors legacy orchestrator logic
            stats = self._tx.get_stats()
            monitored = (
                int(stats.get("monitored_pools", 0)) if isinstance(stats, dict) else 0
            )
            # Gauge update for dashboards
            if self._g_monitored_pools is not None:
                try:
                    self._g_monitored_pools.set(monitored)
                except Exception:
                    pass
            drain_limit = max(100, monitored * 2)

            max_total = 10_000
            total_drained = 0

            while True:
                buckets = await self._tx.get_completed_buckets(max_items=drain_limit)
                if not buckets:
                    break
                for b in buckets:
                    current = tx_counts.get(b.pool_id, 0)
                    tx_counts[b.pool_id] = current + int(getattr(b, "tx_count", 0) or 0)
                total_drained += len(buckets)
                if total_drained >= max_total:
                    try:
                        logger.warning("tx_drain hit max_total cap; potential backlog")
                    except Exception:
                        pass
                    break

            return ctx.with_updates(tx_counts=tx_counts)
        except Exception as e:
            raise RecoverableStageError(f"Failed to drain tx counts: {e}") from e
