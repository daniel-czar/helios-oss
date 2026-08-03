"""Unit tests for `helios.orchestrator.pipeline.stages.filter_stage`."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from helios.orchestrator.pipeline.interfaces import CycleContext, PoolRecord
from helios.orchestrator.pipeline.stages.filter_stage import FilterStage


def _pool(*, addr: str, status: str = "ACTIVE", is_ref: bool = False) -> PoolRecord:
    return PoolRecord(
        pool_address=addr,
        program_id="PROG",
        token1_address="T1",
        token1_account="a1",
        token2_address="T2",
        token2_account="a2",
        status=status,
        is_reference_pool=is_ref,
    )


class TestFilterStage:
    @pytest.mark.asyncio
    async def test_process_uses_sampling_strategy_and_counts_skips(
        self, monkeypatch, mock_app_config
    ) -> None:
        """Samples pools via strategy; increments skipped counter for others."""
        # Metrics stub
        counter = MagicMock()
        counter.labels.return_value = counter
        fac = MagicMock()
        fac.mk_counter.return_value = counter
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.filter_stage.init_metrics",
            lambda *_a, **_k: fac,
        )

        cycle_state = MagicMock()
        cycle_state.current = 7
        stage = FilterStage(config=mock_app_config, cycle_state=cycle_state)

        calls: list[str] = []

        def _should_snapshot(
            *, status: str, cycle_index: int, is_reference: bool, config
        ):
            calls.append(f"{status}:{cycle_index}:{is_reference}")
            return status == "ACTIVE"

        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.filter_stage.SamplingStrategy.should_snapshot",
            _should_snapshot,
        )

        p_ok = _pool(addr="P1", status="ACTIVE")
        p_skip = _pool(addr="P2", status="LATE_COOLDOWN")

        out = await stage.process(CycleContext(pools_monitored=[p_ok, p_skip]))
        assert out.pools_sampled == [p_ok]
        assert calls == ["ACTIVE:7:False", "LATE_COOLDOWN:7:False"]
        counter.labels.assert_called_with(status="LATE_COOLDOWN")
        counter.inc.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_process_on_error_falls_back_to_sample_all(
        self, monkeypatch, mock_app_config
    ) -> None:
        """If strategy evaluation fails, stage returns sample-all to avoid missed snapshots."""
        cycle_state = MagicMock()
        cycle_state.current = 1
        stage = FilterStage(config=mock_app_config, cycle_state=cycle_state)

        def _boom(*_a, **_k):
            raise RuntimeError("bad config")

        monkeypatch.setattr(
            "helios.orchestrator.pipeline.stages.filter_stage.SamplingStrategy.should_snapshot",
            _boom,
        )

        pools = [_pool(addr="P1"), _pool(addr="P2")]
        out = await stage.process(CycleContext(pools_monitored=pools))
        assert out.pools_sampled == pools
