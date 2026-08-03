"""Integration tests for the RPC lifecycle background logic.

These tests focus on the integration boundary inside
`helios.orchestrator.rpc_pipeline_orchestrator.RpcPipelineOrchestrator`:

- `_run_lifecycle_processor()` derives a reference-pool skip set from DB rows.
- `_run_lifecycle_once()` builds an adapter that:
  - forces `exclude_reference=True` when querying pools (to protect canaries),
  - applies the skip set as an additional safety filter, and
  - directly awaits `process_pool_lifecycle_transitions()` (async contract).

Note: We intentionally bypass `RpcPipelineOrchestrator.__init__()` via `__new__`
to avoid constructing networked providers/collectors; these tests are about the
lifecycle integration logic, not the full orchestrator wiring.
"""

from __future__ import annotations

from datetime import datetime
from unittest.mock import AsyncMock, create_autospec

import pytest

from helios.database.pipeline import PipelineDataAccess
from helios.orchestrator.rpc_pipeline_orchestrator import RpcPipelineOrchestrator


def _make_orchestrator_for_lifecycle(
    *, config, pipeline: PipelineDataAccess
) -> RpcPipelineOrchestrator:
    orch = RpcPipelineOrchestrator.__new__(RpcPipelineOrchestrator)
    orch.config = config
    orch.pipeline = pipeline
    orch._running = True
    return orch


class TestLifecycleIntegration:
    @pytest.mark.asyncio
    async def test_run_lifecycle_once_forces_exclude_reference_and_applies_skip_set(
        self, monkeypatch, mock_app_config
    ):
        """Ensures the lifecycle adapter always uses `exclude_reference=True` and applies `skip_addrs`."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        pipeline.get_pools_by_status.return_value = [
            {"pool_address": "POOL_REF", "status": "ACTIVE"},
            {"pool_address": "POOL_OK", "status": "ACTIVE"},
        ]

        orch = _make_orchestrator_for_lifecycle(
            config=mock_app_config, pipeline=pipeline
        )

        captured_rows: list[dict] = []

        async def fake_lifecycle(adapter, config, now):
            assert config is mock_app_config
            assert isinstance(now, datetime) and now.tzinfo is not None
            captured_rows.extend(
                adapter.get_pools_by_status(["ACTIVE"], exclude_reference=False)
            )
            return (0, 0)

        monkeypatch.setattr(
            "helios.orchestrator.rpc_pipeline_orchestrator.process_pool_lifecycle_transitions",
            fake_lifecycle,
        )

        await orch._run_lifecycle_once(skip_addrs={"POOL_REF"})

        pipeline.get_pools_by_status.assert_called_once_with(
            ["ACTIVE"], exclude_reference=True
        )
        assert [r.get("pool_address") for r in captured_rows] == ["POOL_OK"]

    @pytest.mark.asyncio
    async def test_run_lifecycle_processor_builds_skip_set_from_reference_rows(
        self, mock_app_config
    ):
        """Ensures reference pools (is_reference_pool=true) are turned into a skip set."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        pipeline.get_pools_by_status.return_value = [
            {
                "pool_address": "POOL_REF_1",
                "is_reference_pool": True,
                "status": "ACTIVE",
            },
            {
                "pool_address": "POOL_REF_2",
                "is_reference_pool": True,
                "status": "ACTIVE",
            },
            {
                "pool_address": "POOL_OTHER",
                "is_reference_pool": False,
                "status": "ACTIVE",
            },
        ]

        mock_app_config.LIFECYCLE_INTERVAL_SECONDS = 0
        orch = _make_orchestrator_for_lifecycle(
            config=mock_app_config, pipeline=pipeline
        )

        seen: dict[str, set[str]] = {}

        async def fake_run_lifecycle_once(*, skip_addrs: set[str]) -> None:
            seen["skip"] = set(skip_addrs)
            orch._running = False

        orch._run_lifecycle_once = AsyncMock(side_effect=fake_run_lifecycle_once)

        await orch._run_lifecycle_processor()

        pipeline.get_pools_by_status.assert_called_once_with(
            ["ACTIVE", "LATE_COOLDOWN"], exclude_reference=False
        )
        assert seen["skip"] == {"POOL_REF_1", "POOL_REF_2"}

    @pytest.mark.asyncio
    async def test_run_lifecycle_once_awaits_process_pool_lifecycle_transitions(
        self, monkeypatch, mock_app_config
    ):
        """Guards against wrapping the async lifecycle function in `asyncio.to_thread()`."""
        pipeline = create_autospec(PipelineDataAccess, instance=True, spec_set=True)
        pipeline.get_pools_by_status.return_value = []

        orch = _make_orchestrator_for_lifecycle(
            config=mock_app_config, pipeline=pipeline
        )

        lifecycle = AsyncMock(return_value=(0, 0))
        monkeypatch.setattr(
            "helios.orchestrator.rpc_pipeline_orchestrator.process_pool_lifecycle_transitions",
            lifecycle,
        )

        await orch._run_lifecycle_once(skip_addrs=set())

        lifecycle.assert_awaited_once()
