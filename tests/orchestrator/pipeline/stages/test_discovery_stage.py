"""Unit tests for `helios.orchestrator.pipeline.stages.discovery_stage`."""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest

from helios.database.pipeline import PipelineDataAccess
from helios.orchestrator.pipeline.interfaces import CycleContext, RecoverableStageError
from helios.orchestrator.pipeline.stages.discovery_stage import DiscoveryStage


@dataclass(frozen=True)
class _Discovery:
    pool_id: str
    open_time: int
    open_slot: int
    program_id: str
    init_tx: str | None = None


class TestDiscoveryStage:
    @pytest.mark.asyncio
    async def test_process_no_collector_returns_ctx_unchanged(self) -> None:
        """When discovery collector is disabled/missing, stage is a no-op."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        stage = DiscoveryStage(pipeline=pipeline, discovery=None)

        ctx = CycleContext()
        out = await stage.process(ctx)
        assert out is ctx
        pipeline.store_pool_discovery_log.assert_not_called()

    @pytest.mark.asyncio
    async def test_process_drains_items_updates_metrics_and_persists(
        self, monkeypatch
    ) -> None:
        """Drains collector queue and persists a normalized tuple batch."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)

        # Metrics stubs
        counter = MagicMock()
        counter.labels.return_value = counter
        gauge = MagicMock()
        fac = MagicMock()
        fac.mk_counter.return_value = counter
        fac.mk_gauge.return_value = gauge
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.discovery_stage.init_metrics",
            lambda *_a, **_k: fac,
        )

        discovery = SimpleNamespace()
        discovery.get_stats = MagicMock(
            side_effect=[{"queue_size": 2}, {"queue_size": 0}]
        )
        discovery.get_discoveries = AsyncMock(
            return_value=[
                _Discovery("P1", 111, 10, "PROG1", init_tx="TX1"),
                _Discovery("P2", 222, 0, "PROG2", init_tx=None),
            ]
        )

        stage = DiscoveryStage(pipeline=pipeline, discovery=discovery)
        ctx = CycleContext()
        out = await stage.process(ctx)
        assert out is ctx

        assert gauge.set.call_count == 2
        counter.labels.assert_any_call(program="PROG1")
        counter.labels.assert_any_call(program="PROG2")
        assert counter.inc.call_count == 2

        pipeline.store_pool_discovery_log.assert_called_once()
        values = pipeline.store_pool_discovery_log.call_args.args[0]
        assert values == [
            ("P1", 111, 10, "websocket", "PROG1", "TX1", False),
            ("P2", 222, 0, "websocket", "PROG2", None, False),
        ]

    @pytest.mark.asyncio
    async def test_process_wraps_persist_errors_as_recoverable(
        self, monkeypatch
    ) -> None:
        """Unexpected persistence errors are raised as RecoverableStageError."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        pipeline.store_pool_discovery_log.side_effect = RuntimeError("db down")

        discovery = SimpleNamespace()
        discovery.get_stats = MagicMock(return_value={"queue_size": 1})
        discovery.get_discoveries = AsyncMock(
            return_value=[_Discovery("P", 1, 0, "PROG")]
        )

        # Disable metrics to keep failure surface minimal
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.discovery_stage.init_metrics",
            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("metrics off")),
        )
        stage = DiscoveryStage(pipeline=pipeline, discovery=discovery)

        with pytest.raises(RecoverableStageError, match="Discovery persistence failed"):
            await stage.process(CycleContext())
