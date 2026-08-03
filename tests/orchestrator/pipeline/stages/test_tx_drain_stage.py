"""Unit tests for `helios.orchestrator.pipeline.stages.tx_drain_stage`."""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from helios.orchestrator.pipeline.interfaces import CycleContext, RecoverableStageError
from helios.orchestrator.pipeline.stages.tx_drain_stage import TxDrainStage


@dataclass(frozen=True)
class _Bucket:
    pool_id: str
    tx_count: int


class TestTxDrainStage:
    @pytest.mark.asyncio
    async def test_process_drains_and_sums_counts_by_pool_and_sets_gauge(
        self, monkeypatch
    ) -> None:
        """Aggregates tx counts across buckets and updates monitored_pools gauge."""
        gauge = MagicMock()
        fac = MagicMock()
        fac.mk_gauge.return_value = gauge
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.tx_drain_stage.init_metrics",
            lambda *_a, **_k: fac,
        )

        tx_counter = SimpleNamespace()
        tx_counter.get_stats = MagicMock(return_value={"monitored_pools": 10})
        tx_counter.get_completed_buckets = AsyncMock(
            side_effect=[
                [_Bucket("P1", 2), _Bucket("P1", 3), _Bucket("P2", 1)],
                [_Bucket("P2", 4)],
                [],
            ]
        )

        stage = TxDrainStage(tx_counter=tx_counter)  # type: ignore[arg-type]
        out = await stage.process(CycleContext())

        assert out.tx_counts == {"P1": 5, "P2": 5}
        gauge.set.assert_called_once_with(10)
        # drain_limit=max(100, monitored*2)=100
        assert (
            tx_counter.get_completed_buckets.call_args_list[0].kwargs["max_items"]
            == 100
        )

    @pytest.mark.asyncio
    async def test_process_stops_at_max_total_and_warns(self, monkeypatch) -> None:
        """Stops draining when max_total bucket count is reached (backlog protection)."""
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.tx_drain_stage.init_metrics",
            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("metrics off")),
        )
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.tx_drain_stage.logger.warning",
            MagicMock(side_effect=RuntimeError("log down")),
        )

        tx_counter = SimpleNamespace()
        tx_counter.get_stats = MagicMock(return_value={"monitored_pools": 1})
        tx_counter.get_completed_buckets = AsyncMock(
            side_effect=[
                [_Bucket("P1", 1)] * 10_000,
                [],  # should not be reached
            ]
        )

        stage = TxDrainStage(tx_counter=tx_counter)  # type: ignore[arg-type]
        out = await stage.process(CycleContext())

        assert out.tx_counts["P1"] == 10_000
        assert tx_counter.get_completed_buckets.await_count == 1

    @pytest.mark.asyncio
    async def test_process_swallows_gauge_set_errors(self, monkeypatch) -> None:
        """Gauge failures must not break tx drain logic."""
        gauge = MagicMock()
        gauge.set.side_effect = RuntimeError("metrics down")
        fac = MagicMock()
        fac.mk_gauge.return_value = gauge
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.tx_drain_stage.init_metrics",
            lambda *_a, **_k: fac,
        )

        tx_counter = SimpleNamespace()
        tx_counter.get_stats = MagicMock(return_value={"monitored_pools": 0})
        tx_counter.get_completed_buckets = AsyncMock(return_value=[])

        stage = TxDrainStage(tx_counter=tx_counter)  # type: ignore[arg-type]
        out = await stage.process(CycleContext())
        assert out.tx_counts == {}

    @pytest.mark.asyncio
    async def test_process_wraps_errors_as_recoverable(self, monkeypatch) -> None:
        """Unexpected errors are surfaced as RecoverableStageError (non-critical stage)."""
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.tx_drain_stage.init_metrics",
            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("metrics off")),
        )

        tx_counter = SimpleNamespace()
        tx_counter.get_stats = MagicMock(side_effect=RuntimeError("boom"))
        tx_counter.get_completed_buckets = AsyncMock()

        stage = TxDrainStage(tx_counter=tx_counter)  # type: ignore[arg-type]
        with pytest.raises(RecoverableStageError, match="Failed to drain tx counts"):
            await stage.process(CycleContext())
