"""Unit tests for `helios.orchestrator.pipeline.stages.ops_metrics_stage`."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest

from helios.database.pipeline import PipelineDataAccess
from helios.orchestrator.pipeline.interfaces import CycleContext, PoolRecord
from helios.orchestrator.pipeline.stages.ops_metrics_stage import OpsMetricsStage


def _pool(addr: str) -> PoolRecord:
    return PoolRecord(
        pool_address=addr,
        program_id="PROG",
        token1_address="T1",
        token1_account="a1",
        token2_address="T2",
        token2_account="a2",
        status="ACTIVE",
        is_reference_pool=False,
    )


class TestOpsMetricsStage:
    def test_init_uses_default_notification_interval_on_invalid_config(
        self, mock_app_config
    ) -> None:
        """Defaults to 120 seconds when NOTIFICATION_INTERVAL is not an int."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        cycle_state = SimpleNamespace(
            next=MagicMock(return_value=1),
            persist_if_needed=AsyncMock(return_value=None),
        )
        mock_app_config.NOTIFICATION_INTERVAL = "nope"
        stage = OpsMetricsStage(pipeline=pipeline, config=mock_app_config, cycle_state=cycle_state)  # type: ignore[arg-type]
        assert stage._notification_interval == 120

    @pytest.mark.asyncio
    async def test_process_updates_heartbeat_collection_ts_and_cycle_state(
        self, mock_app_config
    ) -> None:
        """Writes heartbeat, updates pool collection timestamps, and advances cycle state."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        pipeline.set_pipeline_state_value = MagicMock()
        pipeline.update_pools_last_collection_ts = MagicMock()

        cycle_state = SimpleNamespace(
            next=MagicMock(return_value=1),
            persist_if_needed=AsyncMock(return_value=None),
        )
        stage = OpsMetricsStage(pipeline=pipeline, config=mock_app_config, cycle_state=cycle_state)  # type: ignore[arg-type]

        now = datetime(2025, 1, 1, tzinfo=timezone.utc)
        ctx = CycleContext(
            cycle_index=7,
            slot_time=now,
            pools_monitored=[_pool("P1")],
            pools_sampled=[_pool("P1")],
            snapshots=[
                {"pool_address": "P1"},
                {"pool_address": "P1"},
                {"pool_address": "P2"},
            ],
            lag_slots=5,
        )

        out = await stage.process(ctx)
        assert out is ctx

        pipeline.set_pipeline_state_value.assert_called_once()
        args = pipeline.set_pipeline_state_value.call_args.args
        assert args[0] == "last_successful_run_timestamp"
        assert isinstance(args[1], str)
        assert isinstance(args[2], datetime)

        pipeline.update_pools_last_collection_ts.assert_called_once()
        addrs = pipeline.update_pools_last_collection_ts.call_args.args[0]
        assert set(addrs) == {"P1", "P2"}
        assert pipeline.update_pools_last_collection_ts.call_args.args[1] == now

        cycle_state.next.assert_called_once()
        cycle_state.persist_if_needed.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_process_schedules_notification_when_enabled_and_interval_hit(
        self, monkeypatch, mock_app_config
    ) -> None:
        """Schedules a telegram notification at the configured interval."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        cycle_state = SimpleNamespace(
            next=MagicMock(return_value=1),
            persist_if_needed=AsyncMock(return_value=None),
        )
        mock_app_config.ENABLE_NOTIFICATIONS = True
        mock_app_config.NOTIFICATION_INTERVAL = 2

        send = AsyncMock(return_value=None)
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.ops_metrics_stage.send_telegram_notification",
            send,
        )

        tasks: list[asyncio.Task[object]] = []
        real_create_task = asyncio.create_task

        def _capture_task(coro):
            t = real_create_task(coro)
            tasks.append(t)
            return t

        stage = OpsMetricsStage(pipeline=pipeline, config=mock_app_config, cycle_state=cycle_state)  # type: ignore[arg-type]
        now = datetime(2025, 1, 1, tzinfo=timezone.utc)
        ctx = CycleContext(
            cycle_index=4,  # divisible by 2
            slot_time=now,
            pools_monitored=[_pool("P1"), _pool("P2")],
            pools_sampled=[_pool("P1")],
            snapshots=[{"pool_address": "P1"}],
            lag_slots=1,
        )

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(asyncio, "create_task", _capture_task)
            out = await stage.process(ctx)
            await asyncio.gather(*tasks)

        assert out is ctx
        send.assert_awaited_once()
        msg = send.call_args.args[0]
        assert "RPC Pipeline Cycle 4" in msg

    @pytest.mark.asyncio
    async def test_send_notification_swallows_create_task_errors(
        self, monkeypatch, mock_app_config
    ) -> None:
        """Notification scheduling failures are swallowed."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        cycle_state = SimpleNamespace(
            next=MagicMock(return_value=1),
            persist_if_needed=AsyncMock(return_value=None),
        )
        mock_app_config.ENABLE_NOTIFICATIONS = True
        mock_app_config.NOTIFICATION_INTERVAL = 1

        send = AsyncMock(return_value=None)
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.ops_metrics_stage.send_telegram_notification",
            send,
        )

        def _boom_task(coro):
            try:
                coro.close()
            except Exception:
                pass
            raise RuntimeError("no loop")

        monkeypatch.setattr("asyncio.create_task", _boom_task)
        stage = OpsMetricsStage(pipeline=pipeline, config=mock_app_config, cycle_state=cycle_state)  # type: ignore[arg-type]

        now = datetime(2025, 1, 1, tzinfo=timezone.utc)
        await stage.process(
            CycleContext(
                cycle_index=1, slot_time=now, snapshots=[{"pool_address": "P1"}]
            )
        )

    @pytest.mark.asyncio
    async def test_process_swallows_cycle_state_errors(self, mock_app_config) -> None:
        """Cycle index persistence errors are swallowed."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        cycle_state = SimpleNamespace(
            next=MagicMock(side_effect=RuntimeError("boom")),
            persist_if_needed=AsyncMock(),
        )
        stage = OpsMetricsStage(pipeline=pipeline, config=mock_app_config, cycle_state=cycle_state)  # type: ignore[arg-type]
        now = datetime(2025, 1, 1, tzinfo=timezone.utc)
        out = await stage.process(CycleContext(slot_time=now))
        assert out.slot_time == now

    @pytest.mark.asyncio
    async def test_process_swallows_heartbeat_and_collection_errors(
        self, mock_app_config
    ) -> None:
        """Heartbeat/collection failures are logged and swallowed."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        pipeline.set_pipeline_state_value.side_effect = RuntimeError("db down")
        pipeline.update_pools_last_collection_ts.side_effect = RuntimeError("db down")
        cycle_state = SimpleNamespace(
            next=MagicMock(return_value=1),
            persist_if_needed=AsyncMock(return_value=None),
        )

        stage = OpsMetricsStage(pipeline=pipeline, config=mock_app_config, cycle_state=cycle_state)  # type: ignore[arg-type]
        now = datetime(2025, 1, 1, tzinfo=timezone.utc)
        ctx = CycleContext(slot_time=now, snapshots=[{"pool_address": "P1"}])
        out = await stage.process(ctx)
        assert out is ctx

    @pytest.mark.asyncio
    async def test_process_swallows_logging_failures_for_heartbeat_and_collection(
        self, monkeypatch, mock_app_config
    ) -> None:
        """Even logger.warning failures inside error handlers are swallowed."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        pipeline.set_pipeline_state_value.side_effect = RuntimeError("db down")
        pipeline.update_pools_last_collection_ts.side_effect = RuntimeError("db down")
        cycle_state = SimpleNamespace(
            next=MagicMock(return_value=1),
            persist_if_needed=AsyncMock(return_value=None),
        )
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.ops_metrics_stage.logger.warning",
            MagicMock(side_effect=RuntimeError("log down")),
        )

        stage = OpsMetricsStage(pipeline=pipeline, config=mock_app_config, cycle_state=cycle_state)  # type: ignore[arg-type]
        now = datetime(2025, 1, 1, tzinfo=timezone.utc)
        out = await stage.process(
            CycleContext(slot_time=now, snapshots=[{"pool_address": "P1"}])
        )
        assert out.slot_time == now

    @pytest.mark.asyncio
    async def test_process_swallows_notification_errors_including_send_notification_raise(
        self, mock_app_config
    ) -> None:
        """Notification errors are swallowed in the outer process() try/except."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        cycle_state = SimpleNamespace(
            next=MagicMock(return_value=1),
            persist_if_needed=AsyncMock(return_value=None),
        )
        mock_app_config.ENABLE_NOTIFICATIONS = True
        mock_app_config.NOTIFICATION_INTERVAL = 1

        stage = OpsMetricsStage(pipeline=pipeline, config=mock_app_config, cycle_state=cycle_state)  # type: ignore[arg-type]
        stage._send_notification = MagicMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]

        now = datetime(2025, 1, 1, tzinfo=timezone.utc)
        out = await stage.process(
            CycleContext(
                cycle_index=1, slot_time=now, snapshots=[{"pool_address": "P1"}]
            )
        )
        assert out.slot_time == now
