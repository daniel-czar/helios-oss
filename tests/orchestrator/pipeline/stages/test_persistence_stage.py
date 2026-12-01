"""Unit tests for `helios.orchestrator.pipeline.stages.persistence_stage`."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest

from helios.database.pipeline import PipelineDataAccess
from helios.database.sources import DataSource
from helios.orchestrator.pipeline.interfaces import CycleContext, RecoverableStageError
from helios.orchestrator.pipeline.stages.persistence_stage import PersistenceStage


class TestPersistenceStage:
    @pytest.mark.asyncio
    async def test_metrics_init_failure_falls_back_to_none(
        self, monkeypatch, mock_app_config
    ) -> None:
        """When init_metrics raises, counters fall back to None and process still works."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.persistence_stage.init_metrics",
            MagicMock(side_effect=RuntimeError("prometheus unavailable")),
        )

        stage = PersistenceStage(
            pipeline, mock_app_config, volume_col=None, trader_col=None
        )
        assert stage._c_snap_ok is None
        assert stage._c_snap_err is None

        # Should still process without crashing
        ctx = CycleContext(snapshots=[{"pool_address": "P1"}])
        await stage.process(ctx)
        pipeline.store_pool_timeseries_batch.assert_called_once()

    @pytest.mark.asyncio
    async def test_process_skips_invalid_pool_address(self, mock_app_config) -> None:
        """Snapshots with empty/non-string pool_address skip enrichment gracefully."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        mock_app_config.DRYRUN_PIPELINE = False

        volume = SimpleNamespace(
            get_pool_volumes=MagicMock(return_value={}),
            flush_persistence=AsyncMock(),
        )

        stage = PersistenceStage(
            pipeline, mock_app_config, volume_col=volume, trader_col=None
        )
        snapshots = [
            {"pool_address": "", "tx_count_15s": 0},  # empty string
            {"pool_address": None, "tx_count_15s": 0},  # None
            {"tx_count_15s": 0},  # missing key
            {"pool_address": 42, "tx_count_15s": 0},  # non-string
        ]
        ctx = CycleContext(snapshots=snapshots)
        await stage.process(ctx)

        volume.get_pool_volumes.assert_not_called()
        pipeline.store_pool_timeseries_batch.assert_called_once()

    @pytest.mark.asyncio
    async def test_volume_enrichment_exception_is_swallowed(
        self, mock_app_config
    ) -> None:
        """If volume_collector.get_pool_volumes raises, enrichment is silently skipped."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        mock_app_config.DRYRUN_PIPELINE = False

        volume = SimpleNamespace(
            get_pool_volumes=MagicMock(side_effect=RuntimeError("collector crash")),
            flush_persistence=AsyncMock(),
        )

        stage = PersistenceStage(
            pipeline, mock_app_config, volume_col=volume, trader_col=None
        )
        snapshots = [{"pool_address": "P1", "tx_count_15s": 5}]
        ctx = CycleContext(snapshots=snapshots)
        await stage.process(ctx)

        # Snapshot should NOT have volume fields injected
        assert "volume_15s_usd" not in snapshots[0]
        # Persistence still happens
        pipeline.store_pool_timeseries_batch.assert_called_once()

    @pytest.mark.asyncio
    async def test_trader_enrichment_exception_is_swallowed(
        self, mock_app_config
    ) -> None:
        """If unique_trader_collector.get_trader_counts raises, enrichment is skipped."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        mock_app_config.DRYRUN_PIPELINE = False

        traders = SimpleNamespace(
            get_trader_counts=MagicMock(side_effect=RuntimeError("collector crash")),
            flush_persistence=AsyncMock(),
        )

        stage = PersistenceStage(
            pipeline, mock_app_config, volume_col=None, trader_col=traders
        )
        snapshots = [{"pool_address": "P1", "tx_count_15s": 5}]
        ctx = CycleContext(snapshots=snapshots)
        await stage.process(ctx)

        assert "unique_traders_15s" not in snapshots[0]
        pipeline.store_pool_timeseries_batch.assert_called_once()

    @pytest.mark.asyncio
    async def test_process_no_snapshots_noop(self, mock_app_config) -> None:
        """Returns ctx unchanged when there are no snapshots."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        stage = PersistenceStage(
            pipeline, mock_app_config, volume_col=None, trader_col=None
        )
        ctx = CycleContext(snapshots=[])
        out = await stage.process(ctx)
        assert out is ctx
        pipeline.store_pool_timeseries_batch.assert_not_called()

    @pytest.mark.asyncio
    async def test_process_enriches_persists_and_flushes_collectors(
        self, monkeypatch, mock_app_config
    ) -> None:
        """Enriches snapshots using side collectors, persists, and flushes when enabled."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        mock_app_config.DRYRUN_PIPELINE = False
        mock_app_config.PERSIST_TRADER_WINDOWS = True

        # Metrics stubs
        counter_ok = MagicMock()
        counter_err = MagicMock()
        fac = MagicMock()
        fac.mk_counter.side_effect = [counter_ok, counter_err]
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.persistence_stage.init_metrics",
            lambda *_a, **_k: fac,
        )

        volume = SimpleNamespace(
            get_pool_volumes=MagicMock(
                return_value={
                    "volume_15s_usd": 12,
                    "buy_volume_usd": 3,
                    "sell_volume_usd": 9,
                    "volume_24h_usd": 100,
                    "swap_count_24h": 77,
                    "swap_count_15s": 10,
                }
            ),
            flush_persistence=AsyncMock(return_value=None),
        )
        traders = SimpleNamespace(
            get_trader_counts=MagicMock(
                return_value={"unique_traders_15s": 5, "unique_traders_24h": 55}
            ),
            flush_persistence=AsyncMock(return_value=None),
        )

        stage = PersistenceStage(
            pipeline, mock_app_config, volume_col=volume, trader_col=traders
        )

        snapshots = [
            {"pool_address": "P1", "tx_count_15s": 1},
            {"pool_address": "P2", "tx_count_15s": 99},
        ]
        ctx = CycleContext(snapshots=snapshots, cycle_index=7)

        tasks: list[asyncio.Task[object]] = []
        real_create_task = asyncio.create_task

        def _capture_task(coro):
            t = real_create_task(coro)
            tasks.append(t)
            return t

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(asyncio, "create_task", _capture_task)
            out = await stage.process(ctx)
            await asyncio.gather(*tasks)

        assert out is ctx
        assert snapshots[0]["volume_15s_usd"] == 12
        assert snapshots[0]["buy_volume_15s_usd"] == 3
        assert snapshots[0]["sell_volume_15s_usd"] == 9
        assert snapshots[0]["volume_24h"] == 100
        assert snapshots[0]["transaction_count_24h"] == 77
        assert snapshots[0]["unique_traders_15s"] == 5
        assert snapshots[0]["unique_traders_24h"] == 55
        assert snapshots[0]["tx_count_15s"] == 10
        assert snapshots[1]["tx_count_15s"] == 99

        pipeline.store_pool_timeseries_batch.assert_called_once()
        _rows = pipeline.store_pool_timeseries_batch.call_args.args[0]
        assert _rows is snapshots
        write_ctx = pipeline.store_pool_timeseries_batch.call_args.kwargs["ctx"]
        assert write_ctx.source == DataSource.RPC_LIVE

        counter_ok.inc.assert_called_once_with(2)
        volume.flush_persistence.assert_awaited_once()
        traders.flush_persistence.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_process_dry_run_skips_persist_and_flush(
        self, mock_app_config
    ) -> None:
        """Dry-run mode enriches but does not persist or flush."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        mock_app_config.DRYRUN_PIPELINE = True
        mock_app_config.PERSIST_TRADER_WINDOWS = True

        volume = SimpleNamespace(
            get_pool_volumes=MagicMock(return_value={"swap_count_15s": 1}),
            flush_persistence=AsyncMock(),
        )
        traders = SimpleNamespace(
            get_trader_counts=MagicMock(return_value={"unique_traders_15s": 1}),
            flush_persistence=AsyncMock(),
        )

        stage = PersistenceStage(
            pipeline, mock_app_config, volume_col=volume, trader_col=traders
        )
        snapshots = [{"pool_address": "P1", "tx_count_15s": 0}]
        await stage.process(CycleContext(snapshots=snapshots))

        pipeline.store_pool_timeseries_batch.assert_not_called()
        volume.flush_persistence.assert_not_awaited()
        traders.flush_persistence.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_process_skips_overlapping_volume_flush(
        self, mock_app_config
    ) -> None:
        """Slow side-collector flushes should not stack up every pipeline cycle."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        mock_app_config.DRYRUN_PIPELINE = False
        started = asyncio.Event()
        release = asyncio.Event()

        async def _flush() -> None:
            started.set()
            await release.wait()

        volume = SimpleNamespace(
            get_pool_volumes=MagicMock(return_value={}),
            flush_persistence=AsyncMock(side_effect=_flush),
        )
        stage = PersistenceStage(
            pipeline, mock_app_config, volume_col=volume, trader_col=None
        )
        ctx = CycleContext(snapshots=[{"pool_address": "P1"}])

        await stage.process(ctx)
        await asyncio.wait_for(started.wait(), timeout=1.0)
        await stage.process(ctx)

        assert volume.flush_persistence.await_count == 1

        release.set()
        assert stage._volume_flush_task is not None
        await stage._volume_flush_task

    @pytest.mark.asyncio
    async def test_hung_volume_flush_times_out_and_next_cycle_can_reschedule(
        self, mock_app_config
    ) -> None:
        """A wedged side-collector flush should not block future flushes forever."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        mock_app_config.DRYRUN_PIPELINE = False
        mock_app_config.SIDE_COLLECTOR_FLUSH_TIMEOUT_SECONDS = 0.001
        started = asyncio.Event()

        async def _flush() -> None:
            started.set()
            await asyncio.Event().wait()

        volume = SimpleNamespace(
            get_pool_volumes=MagicMock(return_value={}),
            flush_persistence=AsyncMock(side_effect=_flush),
        )
        stage = PersistenceStage(
            pipeline, mock_app_config, volume_col=volume, trader_col=None
        )
        ctx = CycleContext(snapshots=[{"pool_address": "P1"}])

        await stage.process(ctx)
        await asyncio.wait_for(started.wait(), timeout=1.0)
        assert stage._volume_flush_task is not None
        await asyncio.wait_for(
            asyncio.gather(stage._volume_flush_task, return_exceptions=True),
            timeout=1.0,
        )
        first_task = stage._volume_flush_task

        started.clear()
        await stage.process(ctx)

        assert stage._volume_flush_task is not first_task
        await asyncio.wait_for(started.wait(), timeout=1.0)
        assert volume.flush_persistence.await_count == 2

    @pytest.mark.asyncio
    async def test_process_persist_error_raises_recoverable_and_increments_metric(
        self, monkeypatch, mock_app_config
    ) -> None:
        """Persistence failures raise RecoverableStageError and update error counter."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        pipeline.store_pool_timeseries_batch.side_effect = RuntimeError("db down")
        mock_app_config.DRYRUN_PIPELINE = False

        counter_ok = MagicMock()
        counter_err = MagicMock()
        counter_err.labels.return_value = counter_err
        fac = MagicMock()
        fac.mk_counter.side_effect = [counter_ok, counter_err]
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.persistence_stage.init_metrics",
            lambda *_a, **_k: fac,
        )

        stage = PersistenceStage(
            pipeline, mock_app_config, volume_col=None, trader_col=None
        )
        snapshots = [{"pool_address": "P1"}]

        with pytest.raises(RecoverableStageError, match="Persistence failed"):
            await stage.process(CycleContext(snapshots=snapshots))

        counter_err.labels.assert_called_with(reason="persist")
        counter_err.inc.assert_called_once_with()
