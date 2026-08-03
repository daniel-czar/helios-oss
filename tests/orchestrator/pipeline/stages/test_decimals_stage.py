"""Unit tests for `helios.orchestrator.pipeline.stages.decimals_stage`."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, create_autospec

import pytest

from helios.orchestrator.pipeline.interfaces import (
    CycleContext,
    PoolRecord,
    RecoverableStageError,
)
from helios.orchestrator.pipeline.stages.decimals_stage import DecimalsStage
from helios.orchestrator.state.decimals_cache import DecimalsCache
from helios.database.pipeline import PipelineDataAccess


def _pool(*, t1: str = "M1", t2: str = "M2") -> PoolRecord:
    return PoolRecord(
        pool_address="P",
        program_id="PROG",
        token1_address=t1,
        token1_account="a1",
        token2_address=t2,
        token2_account="a2",
        status="ACTIVE",
        is_reference_pool=False,
    )


class TestDecimalsStageProcess:
    @pytest.mark.asyncio
    async def test_process_no_mints_returns_empty_map(self, mock_app_config) -> None:
        """Returns decimals_map={} when no pools have token addresses."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        cache = create_autospec(DecimalsCache, instance=True, spec_set=True)
        stage = DecimalsStage(pipeline, cache, mock_app_config)

        ctx = CycleContext(pools_sampled=[_pool(t1="", t2="")])
        out = await stage.process(ctx)

        assert out.decimals_map == {}
        pipeline.get_token_decimals_batch.assert_not_called()
        cache.fill_missing.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_process_merges_db_and_cache_and_schedules_persistence(
        self, mock_app_config
    ) -> None:
        """Uses DB decimals when present; resolves missing via cache and schedules async persistence."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        cache = create_autospec(DecimalsCache, instance=True, spec_set=True)
        mock_app_config.ENABLE_DECIMALS_PERSISTENCE = True

        pipeline.get_token_decimals_batch.return_value = {"M_DB": 6, "M_RPC": 0}
        cache.fill_missing = AsyncMock(return_value={"M_RPC": 9})
        cache.get_supply.return_value = "123"

        stage = DecimalsStage(pipeline, cache, mock_app_config)
        stage._persist_decimals = AsyncMock(return_value=None)  # type: ignore[method-assign]

        tasks: list[asyncio.Task[object]] = []
        real_create_task = asyncio.create_task

        def _capture_task(coro):
            t = real_create_task(coro)
            tasks.append(t)
            return t

        ctx = CycleContext(pools_sampled=[_pool(t1="M_DB", t2="M_RPC")])
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(asyncio, "create_task", _capture_task)
            out = await stage.process(ctx)
            await asyncio.gather(*tasks)

        assert out.decimals_map["M_DB"] == 6
        assert out.decimals_map["M_RPC"] == 9
        stage._persist_decimals.assert_awaited_once()
        args = stage._persist_decimals.call_args.args[0]
        assert args == [("M_RPC", 9, "123")]

    @pytest.mark.asyncio
    async def test_process_wraps_unexpected_errors_as_recoverable(
        self, mock_app_config
    ) -> None:
        """Raises RecoverableStageError on unexpected failures."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        cache = create_autospec(DecimalsCache, instance=True, spec_set=True)
        pipeline.get_token_decimals_batch.return_value = {"M": 0}
        cache.fill_missing = AsyncMock(side_effect=RuntimeError("rpc down"))

        stage = DecimalsStage(pipeline, cache, mock_app_config)
        ctx = CycleContext(pools_sampled=[_pool(t1="M", t2="")])

        with pytest.raises(RecoverableStageError, match="Decimals resolution failed"):
            await stage.process(ctx)


class TestDecimalsStagePersist:
    @pytest.mark.asyncio
    async def test_persist_decimals_caps_batch_to_500(self, mock_app_config) -> None:
        """Caps updates to avoid huge background persistence batches."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        cache = create_autospec(DecimalsCache, instance=True, spec_set=True)
        pipeline.update_token_decimals_and_supply_bulk.return_value = 1

        stage = DecimalsStage(pipeline, cache, mock_app_config)
        updates = [(f"M{i}", 9, "0") for i in range(600)]
        await stage._persist_decimals(updates)

        called_updates = pipeline.update_token_decimals_and_supply_bulk.call_args.args[
            0
        ]
        assert len(called_updates) == 500
        assert called_updates[0] == ("M0", 9, "0")
        assert called_updates[-1] == ("M499", 9, "0")

    @pytest.mark.asyncio
    async def test_persist_decimals_swallows_errors(self, mock_app_config) -> None:
        """Background persistence must never raise."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        cache = create_autospec(DecimalsCache, instance=True, spec_set=True)
        pipeline.update_token_decimals_and_supply_bulk.side_effect = RuntimeError(
            "db down"
        )

        stage = DecimalsStage(pipeline, cache, mock_app_config)
        await stage._persist_decimals([("M", 9, "0")])
