# helios/orchestrator/pipeline/stages/ops_metrics_stage.py
"""OpsMetricsStage: operational housekeeping after snapshot/persist phases.

Updates heartbeat, collection timestamps, and cycle index after persistence.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from helios.config import AppConfig
from helios.database.pipeline import PipelineDataAccess
from helios.orchestrator.state.cycle_state import CycleState
from helios.monitoring.monitoring_utils import send_telegram_notification
from helios.orchestrator.pipeline.interfaces import (
    Stage,
    StageManifest,
    CycleContext,
)


logger = logging.getLogger(__name__)


class OpsMetricsStage(Stage):
    """Final stage for operational housekeeping and optional notifications."""

    def __init__(
        self, pipeline: PipelineDataAccess, config: AppConfig, cycle_state: CycleState
    ) -> None:
        self._pipeline = pipeline
        self._config = config
        self._cycle_state = cycle_state
        try:
            self._notification_interval = int(
                getattr(config, "NOTIFICATION_INTERVAL", 120)
            )
        except Exception:
            self._notification_interval = 120

    @property
    def name(self) -> str:  # pragma: no cover - trivial accessor
        return "ops_metrics"

    @property
    def manifest(self) -> StageManifest:  # pragma: no cover - trivial accessor
        return StageManifest(
            name=self.name,
            requires=["snapshots"],  # Needs snapshots to know what to update
            provides=[],
            critical=False,
        )

    async def process(self, ctx: CycleContext) -> CycleContext:
        now = datetime.now(timezone.utc)

        # 1) Heartbeat
        try:
            await asyncio.to_thread(
                self._pipeline.set_pipeline_state_value,
                "last_successful_run_timestamp",
                now.isoformat(),
                now,
            )
        except Exception as e:
            try:
                logger.warning(f"Heartbeat update failed: {e}")
            except Exception:
                pass

        # 2) Collection timestamps for pools present in snapshots
        if ctx.snapshots:
            try:
                addrs = [
                    pool_address
                    for pool_address in {s.get("pool_address") for s in ctx.snapshots}
                    if isinstance(pool_address, str) and pool_address
                ]
                if addrs:
                    await asyncio.to_thread(
                        self._pipeline.update_pools_last_collection_ts,
                        addrs,
                        ctx.slot_time,
                    )
            except Exception as e:
                try:
                    logger.warning(f"Collection timestamp update failed: {e}")
                except Exception:
                    pass

        # 3) Persist cycle index periodically
        try:
            self._cycle_state.next()
            await self._cycle_state.persist_if_needed()
        except Exception:
            # Never fail ops stage
            pass

        # 4) Optional notifications (throttled)
        try:
            if bool(getattr(self._config, "ENABLE_NOTIFICATIONS", False)):
                if (ctx.cycle_index % max(1, self._notification_interval)) == 0:
                    self._send_notification(ctx, now)
        except Exception:
            pass

        return ctx

    def _send_notification(self, ctx: CycleContext, now: datetime) -> None:
        msg = (
            f"RPC Pipeline Cycle {ctx.cycle_index}\n"
            f"Time: {now.strftime('%H:%M:%S UTC')}\n"
            f"Monitored: {len(ctx.pools_monitored)}\n"
            f"Sampled: {len(ctx.pools_sampled)}\n"
            f"Persisted: {len(ctx.snapshots)}\n"
            f"Lag: {ctx.lag_slots} slots"
        )
        try:
            asyncio.create_task(send_telegram_notification(msg, self._config))
        except Exception:
            pass
