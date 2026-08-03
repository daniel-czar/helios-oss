# helios/orchestrator/pipeline/stages/filter_stage.py
"""FilterStage: apply sampling strategy to decide pools to snapshot this cycle.

Populates ctx.pools_sampled using SamplingStrategy and the current cycle index.
"""

from __future__ import annotations

import logging
from typing import List

from helios.config import AppConfig
from helios.orchestrator.state.cycle_state import CycleState
from helios.orchestrator.strategies.sampling_strategy import SamplingStrategy
from helios.orchestrator.pipeline.interfaces import (
    Stage,
    StageManifest,
    CycleContext,
    PoolRecord,
)
from helios.monitoring.metrics_base import CounterMetricProtocol, init_metrics


logger = logging.getLogger(__name__)


class FilterStage(Stage):
    """Select a subset of pools for RPC snapshot via modulo-based sampling."""

    def __init__(self, config: AppConfig, cycle_state: CycleState) -> None:
        self._config = config
        self._cycle_state = cycle_state
        # Best-effort metrics
        self._c_skipped: CounterMetricProtocol | None
        try:
            fac = init_metrics("rpc")
            self._c_skipped = fac.mk_counter(
                "skipped_snapshots_total",
                "Pools skipped by sampling strategy",
                labelnames=("status",),
            )
        except Exception:
            self._c_skipped = None

    @property
    def name(self) -> str:  # pragma: no cover - trivial accessor
        return "filter"

    @property
    def manifest(self) -> StageManifest:  # pragma: no cover - trivial accessor
        return StageManifest(
            name=self.name,
            requires=["pools_monitored"],
            provides=["pools_sampled"],
            critical=True,
        )

    async def process(self, ctx: CycleContext) -> CycleContext:
        try:
            current_idx = int(self._cycle_state.current)
            sampled: List[PoolRecord] = []
            for pool in ctx.pools_monitored:
                if SamplingStrategy.should_snapshot(
                    status=pool.status,
                    cycle_index=current_idx,
                    is_reference=pool.is_reference_pool,
                    config=self._config,
                ):
                    sampled.append(pool)
                else:
                    if self._c_skipped is not None:
                        try:
                            self._c_skipped.labels(
                                status=(pool.status or "UNKNOWN")
                            ).inc()
                        except Exception:
                            pass
            return ctx.with_updates(pools_sampled=sampled)
        except Exception as e:
            # Fallback: sample all pools to avoid missing snapshots due to filter errors
            try:
                logger.error(f"FilterStage failed, falling back to sample-all: {e}")
            except Exception:
                pass
            return ctx.with_updates(pools_sampled=ctx.pools_monitored)
