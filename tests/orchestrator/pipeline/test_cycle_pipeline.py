"""Unit tests for `helios.orchestrator.pipeline.cycle_pipeline`."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from helios.orchestrator.pipeline.cycle_pipeline import CyclePipeline
from helios.orchestrator.pipeline.interfaces import (
    CycleContext,
    CriticalStageError,
    RecoverableStageError,
    StageAbort,
    StageManifest,
)


class _Stage:
    def __init__(self, name: str, *, critical: bool, process_impl: AsyncMock) -> None:
        self._name = name
        self._critical = critical
        self.process = process_impl

    @property
    def name(self) -> str:
        return self._name

    @property
    def manifest(self) -> StageManifest:
        return StageManifest(
            name=self._name, requires=[], provides=[], critical=self._critical
        )


def _metrics_factory_stub():
    stage_hist = MagicMock()
    stage_hist.labels.return_value = stage_hist
    stage_hist.observe = MagicMock()

    stage_err = MagicMock()
    stage_err.labels.return_value = stage_err
    stage_err.inc = MagicMock()

    cycle_hist = MagicMock()
    cycle_hist.observe = MagicMock()

    fac = MagicMock()
    fac.mk_histogram.side_effect = [stage_hist, cycle_hist]
    fac.mk_counter.return_value = stage_err
    return fac, stage_hist, stage_err, cycle_hist


class TestCyclePipeline:
    @pytest.mark.asyncio
    async def test_execute_happy_path_runs_all_stages_and_appends_audit(
        self, monkeypatch
    ) -> None:
        """Runs stages in order, updating context and audit trail."""
        s1 = _Stage(
            "s1",
            critical=True,
            process_impl=AsyncMock(side_effect=lambda ctx: ctx.with_updates(slot=1)),
        )
        s2 = _Stage(
            "s2",
            critical=True,
            process_impl=AsyncMock(
                side_effect=lambda ctx: ctx.with_updates(lag_slots=2)
            ),
        )

        # Deterministic timings (cycle_start, stage1_start, stage1_end, stage2_start, stage2_end, cycle_end)
        times = iter([100.0, 100.0, 100.5, 100.5, 101.0, 101.1])
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.cycle_pipeline.time.time", lambda: next(times)
        )

        fac, stage_hist, _stage_err, cycle_hist = _metrics_factory_stub()
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.cycle_pipeline.init_metrics",
            lambda *_a, **_k: fac,
        )

        pipe = CyclePipeline([s1, s2])
        out = await pipe.execute(CycleContext())

        assert out.slot == 1
        assert out.lag_slots == 2
        assert [name for name, _dur in out.audit_trail] == ["s1", "s2"]
        assert stage_hist.observe.call_count == 2
        cycle_hist.observe.assert_called_once()

    @pytest.mark.asyncio
    async def test_execute_aborts_when_ws_fatal_set(self) -> None:
        """Does not call any stages when ctx.ws_fatal is True."""
        s = _Stage("s", critical=True, process_impl=AsyncMock())
        pipe = CyclePipeline([s])
        out = await pipe.execute(CycleContext(ws_fatal=True))
        assert out.ws_fatal is True
        s.process.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_execute_ws_fatal_logging_failures_are_swallowed(
        self, monkeypatch
    ) -> None:
        """Logger failures during ws_fatal abort do not crash the cycle."""
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.cycle_pipeline.logger.warning",
            MagicMock(side_effect=RuntimeError("log down")),
        )
        s = _Stage("s", critical=True, process_impl=AsyncMock())
        pipe = CyclePipeline([s])
        out = await pipe.execute(CycleContext(ws_fatal=True))
        assert out.ws_fatal is True
        s.process.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_execute_stage_abort_breaks_cycle(self) -> None:
        """StageAbort stops further stage processing."""
        s1 = _Stage(
            "s1", critical=True, process_impl=AsyncMock(side_effect=StageAbort("stop"))
        )
        s2 = _Stage("s2", critical=True, process_impl=AsyncMock())
        pipe = CyclePipeline([s1, s2])
        out = await pipe.execute(CycleContext())
        assert out.audit_trail == []
        s2.process.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_execute_stage_abort_logging_failures_are_swallowed(
        self, monkeypatch
    ) -> None:
        """Logger failures on StageAbort do not crash the cycle."""
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.cycle_pipeline.logger.debug",
            MagicMock(side_effect=RuntimeError("log down")),
        )
        s1 = _Stage(
            "s1", critical=True, process_impl=AsyncMock(side_effect=StageAbort("stop"))
        )
        pipe = CyclePipeline([s1])
        out = await pipe.execute(CycleContext())
        assert out.audit_trail == []

    @pytest.mark.asyncio
    async def test_execute_critical_error_increments_metric_and_breaks(
        self, monkeypatch
    ) -> None:
        """CriticalStageError increments critical error counter and stops."""
        s1 = _Stage(
            "s1",
            critical=True,
            process_impl=AsyncMock(side_effect=CriticalStageError("boom")),
        )
        s2 = _Stage("s2", critical=True, process_impl=AsyncMock())

        fac, _stage_hist, stage_err, _cycle_hist = _metrics_factory_stub()
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.cycle_pipeline.init_metrics",
            lambda *_a, **_k: fac,
        )
        pipe = CyclePipeline([s1, s2])

        out = await pipe.execute(CycleContext())
        assert out.audit_trail == []
        stage_err.labels.assert_called_with(stage="s1", type="critical")
        stage_err.inc.assert_called_once_with()
        s2.process.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_execute_critical_error_logging_failures_are_swallowed(
        self, monkeypatch
    ) -> None:
        """Logger failures on CriticalStageError do not crash the cycle."""
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.cycle_pipeline.logger.error",
            MagicMock(side_effect=RuntimeError("log down")),
        )
        s1 = _Stage(
            "s1",
            critical=True,
            process_impl=AsyncMock(side_effect=CriticalStageError("boom")),
        )
        pipe = CyclePipeline([s1])
        await pipe.execute(CycleContext())

    @pytest.mark.asyncio
    async def test_execute_recoverable_error_adds_warning_and_continues(
        self, monkeypatch
    ) -> None:
        """RecoverableStageError adds warning and continues to next stage."""
        s1 = _Stage(
            "s1",
            critical=True,
            process_impl=AsyncMock(side_effect=RecoverableStageError("oops")),
        )
        s2 = _Stage(
            "s2",
            critical=True,
            process_impl=AsyncMock(side_effect=lambda ctx: ctx.with_updates(slot=9)),
        )

        fac, _stage_hist, stage_err, _cycle_hist = _metrics_factory_stub()
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.cycle_pipeline.init_metrics",
            lambda *_a, **_k: fac,
        )
        pipe = CyclePipeline([s1, s2])

        out = await pipe.execute(CycleContext())
        assert out.slot == 9
        assert any("[s1]" in w for w in out.warnings)
        stage_err.labels.assert_called_with(stage="s1", type="recoverable")

    @pytest.mark.asyncio
    async def test_execute_recoverable_error_logging_failures_are_swallowed(
        self, monkeypatch
    ) -> None:
        """Logger failures on RecoverableStageError do not crash the cycle."""
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.cycle_pipeline.logger.warning",
            MagicMock(side_effect=RuntimeError("log down")),
        )
        s1 = _Stage(
            "s1",
            critical=True,
            process_impl=AsyncMock(side_effect=RecoverableStageError("oops")),
        )
        s2 = _Stage(
            "s2", critical=True, process_impl=AsyncMock(side_effect=lambda ctx: ctx)
        )
        pipe = CyclePipeline([s1, s2])
        out = await pipe.execute(CycleContext())
        assert any("[s1]" in w for w in out.warnings)
        s2.process.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_execute_unexpected_exception_breaks_when_stage_manifest_critical(
        self, monkeypatch
    ) -> None:
        """Unexpected exceptions stop the cycle for critical stages."""
        s1 = _Stage(
            "s1", critical=True, process_impl=AsyncMock(side_effect=ValueError("bad"))
        )
        s2 = _Stage("s2", critical=True, process_impl=AsyncMock())

        fac, _stage_hist, stage_err, _cycle_hist = _metrics_factory_stub()
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.cycle_pipeline.init_metrics",
            lambda *_a, **_k: fac,
        )
        pipe = CyclePipeline([s1, s2])

        out = await pipe.execute(CycleContext())
        stage_err.labels.assert_called_with(stage="s1", type="unexpected")
        s2.process.assert_not_awaited()
        assert out.warnings == []

    @pytest.mark.asyncio
    async def test_execute_unexpected_exception_logging_failures_are_swallowed(
        self, monkeypatch
    ) -> None:
        """Logger failures on unexpected exceptions do not crash the cycle."""
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.cycle_pipeline.logger.exception",
            MagicMock(side_effect=RuntimeError("log down")),
        )
        s1 = _Stage(
            "s1", critical=False, process_impl=AsyncMock(side_effect=ValueError("bad"))
        )
        pipe = CyclePipeline([s1])
        out = await pipe.execute(CycleContext())
        assert any("Unexpected:" in w for w in out.warnings)

    @pytest.mark.asyncio
    async def test_execute_unexpected_exception_adds_warning_when_stage_noncritical(
        self, monkeypatch
    ) -> None:
        """Unexpected exceptions are warnings for non-critical stages."""
        s1 = _Stage(
            "s1", critical=False, process_impl=AsyncMock(side_effect=ValueError("bad"))
        )
        s2 = _Stage(
            "s2",
            critical=True,
            process_impl=AsyncMock(side_effect=lambda ctx: ctx.with_updates(slot=3)),
        )

        fac, _stage_hist, stage_err, _cycle_hist = _metrics_factory_stub()
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.cycle_pipeline.init_metrics",
            lambda *_a, **_k: fac,
        )
        pipe = CyclePipeline([s1, s2])

        out = await pipe.execute(CycleContext())
        assert out.slot == 3
        assert any("Unexpected:" in w for w in out.warnings)
        stage_err.labels.assert_called_with(stage="s1", type="unexpected")

    @pytest.mark.asyncio
    async def test_metrics_init_failure_is_swallowed(self, monkeypatch) -> None:
        """init_metrics failures do not prevent pipeline execution."""
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.cycle_pipeline.init_metrics",
            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("metrics down")),
        )
        s1 = _Stage(
            "s1", critical=True, process_impl=AsyncMock(side_effect=lambda ctx: ctx)
        )
        pipe = CyclePipeline([s1])
        out = await pipe.execute(CycleContext())
        assert [name for name, _ in out.audit_trail] == ["s1"]

    @pytest.mark.asyncio
    async def test_execute_ensure_metrics_runs_once(self, monkeypatch) -> None:
        """Second execute call uses cached metrics and does not re-initialize."""
        fac, _stage_hist, _stage_err, _cycle_hist = _metrics_factory_stub()
        init = MagicMock(return_value=fac)
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.cycle_pipeline.init_metrics", init
        )

        s1 = _Stage(
            "s1", critical=True, process_impl=AsyncMock(side_effect=lambda ctx: ctx)
        )
        pipe = CyclePipeline([s1])

        await pipe.execute(CycleContext())
        await pipe.execute(CycleContext())
        assert init.call_count == 1

    @pytest.mark.asyncio
    async def test_execute_stage_duration_metric_failure_is_best_effort(
        self, monkeypatch
    ) -> None:
        """Stage duration metric failures do not turn a successful stage into a cycle error."""
        s1 = _Stage(
            "s1", critical=True, process_impl=AsyncMock(side_effect=lambda ctx: ctx)
        )
        fac, stage_hist, _stage_err, cycle_hist = _metrics_factory_stub()
        stage_hist.observe.side_effect = RuntimeError("metric down")
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.cycle_pipeline.init_metrics",
            lambda *_a, **_k: fac,
        )

        pipe = CyclePipeline([s1])
        out = await pipe.execute(CycleContext())

        assert [name for name, _ in out.audit_trail] == ["s1"]
        assert out.warnings == []
        cycle_hist.observe.assert_called_once()

    @pytest.mark.asyncio
    async def test_execute_critical_error_metric_failure_is_best_effort(
        self, monkeypatch
    ) -> None:
        """Critical stage-error metric failures do not override cycle break semantics."""
        s1 = _Stage(
            "s1",
            critical=True,
            process_impl=AsyncMock(side_effect=CriticalStageError("boom")),
        )
        s2 = _Stage("s2", critical=True, process_impl=AsyncMock())

        fac, _stage_hist, stage_err, _cycle_hist = _metrics_factory_stub()
        stage_err.inc.side_effect = RuntimeError("metric down")
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.cycle_pipeline.init_metrics",
            lambda *_a, **_k: fac,
        )

        pipe = CyclePipeline([s1, s2])
        out = await pipe.execute(CycleContext())

        assert out.audit_trail == []
        s2.process.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_execute_cycle_duration_metric_failure_is_best_effort(
        self, monkeypatch
    ) -> None:
        """Cycle duration metric failures do not crash the cycle during finalization."""
        s1 = _Stage(
            "s1", critical=True, process_impl=AsyncMock(side_effect=lambda ctx: ctx)
        )
        fac, _stage_hist, _stage_err, cycle_hist = _metrics_factory_stub()
        cycle_hist.observe.side_effect = RuntimeError("metric down")
        monkeypatch.setattr(
            "helios.orchestrator.pipeline.cycle_pipeline.init_metrics",
            lambda *_a, **_k: fac,
        )

        pipe = CyclePipeline([s1])
        out = await pipe.execute(CycleContext())

        assert [name for name, _ in out.audit_trail] == ["s1"]
