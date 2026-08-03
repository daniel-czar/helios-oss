# helios/orchestrator/pipeline/stages/sync_stage.py
"""SyncStateStage: update SlotTracker and populate slot, slot_time, and lag.

Critical stage - if sync state cannot be determined, the cycle aborts.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from helios.providers.slot_tracker import SlotTracker
from helios.monitoring.metrics_base import GaugeMetricProtocol, init_metrics
from helios.orchestrator.pipeline.interfaces import (
    Stage,
    StageManifest,
    CycleContext,
    CriticalStageError,
)


logger = logging.getLogger(__name__)


class SyncStateStage(Stage):
    """Update sync state (slot, slot_time, lag) using SlotTracker."""

    def __init__(self, slots: SlotTracker) -> None:
        self._slots = slots
        # Best-effort gauge for slot lag parity with legacy metrics
        self._g_slot_lag: GaugeMetricProtocol | None
        try:
            fac = init_metrics("rpc")
            self._g_slot_lag = fac.mk_gauge(
                "slot_lag", "Processed vs finalized slot lag"
            )
        except Exception:
            self._g_slot_lag = None

    @property
    def name(self) -> str:  # pragma: no cover - trivial accessor
        return "sync_state"

    @property
    def manifest(self) -> StageManifest:  # pragma: no cover - trivial accessor
        return StageManifest(
            name=self.name,
            requires=[],
            provides=["slot", "slot_time", "lag_slots"],
            critical=True,
        )

    async def process(self, ctx: CycleContext) -> CycleContext:
        try:
            sync = await self._slots.update_sync_state()
            current_slot = int(getattr(sync, "latest_slot", 0) or 0)
            # Resolve slot time; fallback to now if lookup fails
            slot_time = await self._slots.get_slot_time(current_slot) or datetime.now(
                timezone.utc
            )
            lag = int(getattr(sync, "lag_slots", 0) or 0)
            # Gauge update
            if self._g_slot_lag is not None:
                try:
                    self._g_slot_lag.set(lag)
                except Exception:
                    pass
            return ctx.with_updates(
                slot=current_slot, slot_time=slot_time, lag_slots=lag
            )
        except Exception as e:  # pragma: no cover - defensive
            raise CriticalStageError(f"Failed to sync slot state: {e}") from e
