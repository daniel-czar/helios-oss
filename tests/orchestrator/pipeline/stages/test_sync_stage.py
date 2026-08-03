"""Unit tests for `helios.orchestrator.pipeline.stages.sync_stage`."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from helios.orchestrator.pipeline.interfaces import CycleContext, CriticalStageError
from helios.orchestrator.pipeline.stages.sync_stage import SyncStateStage


class TestSyncStateStage:
    @pytest.mark.asyncio
    async def test_process_sets_slot_time_lag_and_updates_gauge(
        self, monkeypatch
    ) -> None:
        """Populates ctx.slot/slot_time/lag_slots and updates lag gauge when available."""
        gauge = MagicMock()
        fac = MagicMock()
        fac.mk_gauge.return_value = gauge
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.sync_stage.init_metrics",
            lambda *_a, **_k: fac,
        )

        now = datetime(2025, 1, 1, tzinfo=timezone.utc)
        slots = SimpleNamespace(
            update_sync_state=AsyncMock(
                return_value=SimpleNamespace(latest_slot=123, lag_slots=7)
            ),
            get_slot_time=AsyncMock(return_value=now),
        )
        stage = SyncStateStage(slots=slots)  # type: ignore[arg-type]

        out = await stage.process(CycleContext())
        assert out.slot == 123
        assert out.slot_time == now
        assert out.lag_slots == 7
        gauge.set.assert_called_once_with(7)

    @pytest.mark.asyncio
    async def test_process_slot_time_falls_back_to_now(self) -> None:
        """Falls back to datetime.now(timezone.utc) when slot time cannot be resolved."""
        slots = SimpleNamespace(
            update_sync_state=AsyncMock(
                return_value=SimpleNamespace(latest_slot=5, lag_slots=0)
            ),
            get_slot_time=AsyncMock(return_value=None),
        )
        stage = SyncStateStage(slots=slots)  # type: ignore[arg-type]
        out = await stage.process(CycleContext())
        assert out.slot == 5
        assert isinstance(out.slot_time, datetime)
        assert out.slot_time.tzinfo == timezone.utc

    @pytest.mark.asyncio
    async def test_process_wraps_errors_as_critical(self) -> None:
        """Raises CriticalStageError when sync state cannot be fetched."""
        slots = SimpleNamespace(
            update_sync_state=AsyncMock(side_effect=RuntimeError("rpc down")),
            get_slot_time=AsyncMock(),
        )
        stage = SyncStateStage(slots=slots)  # type: ignore[arg-type]
        with pytest.raises(CriticalStageError, match="Failed to sync slot state"):
            await stage.process(CycleContext())
