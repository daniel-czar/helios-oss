"""Unit tests for `CycleState` persistence and progression behavior."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

import helios.orchestrator.state.cycle_state as cycle_state_mod
from helios.orchestrator.state.cycle_state import CycleState


class TestCycleStateInitialize:
    """Initialize loads from persistence or seeds random index."""

    @pytest.mark.asyncio
    async def test_initialize_persistence_disabled_seeds_random(
        self, mock_app_config: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """When persistence is disabled, initialize always seeds random without DB calls."""
        mock_app_config.ENABLE_CYCLE_INDEX_PERSISTENCE = False
        mock_app_config.SAMPLE_LATE_EVERY_M = 20
        monkeypatch.setattr(
            cycle_state_mod.random, "randint", MagicMock(return_value=7)
        )
        to_thread = AsyncMock()
        monkeypatch.setattr(cycle_state_mod.asyncio, "to_thread", to_thread)

        pipeline = MagicMock()
        state = CycleState(pipeline, mock_app_config)
        await state.initialize()

        assert state.current == 7
        to_thread.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_initialize_loads_index_from_pipeline_when_value_valid(
        self, mock_app_config: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Valid persisted values are parsed and restored as non-negative ints."""
        mock_app_config.ENABLE_CYCLE_INDEX_PERSISTENCE = True
        to_thread = AsyncMock(return_value="42")
        monkeypatch.setattr(cycle_state_mod.asyncio, "to_thread", to_thread)

        pipeline = MagicMock()
        pipeline.get_pipeline_state_value = MagicMock(return_value="42")

        state = CycleState(pipeline, mock_app_config, key="k")
        await state.initialize()

        assert state.current == 42
        to_thread.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_initialize_negative_loaded_value_is_clamped_to_zero(
        self, mock_app_config: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Negative persisted values are treated as 0 to keep index monotonic."""
        mock_app_config.ENABLE_CYCLE_INDEX_PERSISTENCE = True
        to_thread = AsyncMock(return_value="-5")
        monkeypatch.setattr(cycle_state_mod.asyncio, "to_thread", to_thread)

        pipeline = MagicMock()
        pipeline.get_pipeline_state_value = MagicMock(return_value="-5")

        state = CycleState(pipeline, mock_app_config, key="k")
        await state.initialize()

        assert state.current == 0

    @pytest.mark.asyncio
    async def test_initialize_seeds_random_when_pipeline_returns_none(
        self, mock_app_config: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Missing persisted values trigger randomized seeding."""
        mock_app_config.ENABLE_CYCLE_INDEX_PERSISTENCE = True
        mock_app_config.SAMPLE_LATE_EVERY_M = 20
        monkeypatch.setattr(
            cycle_state_mod.random, "randint", MagicMock(return_value=3)
        )
        monkeypatch.setattr(
            cycle_state_mod.asyncio, "to_thread", AsyncMock(return_value=None)
        )

        pipeline = MagicMock()
        pipeline.get_pipeline_state_value = MagicMock(return_value=None)

        state = CycleState(pipeline, mock_app_config, key="k")
        await state.initialize()

        assert state.current == 3

    @pytest.mark.asyncio
    async def test_initialize_seeds_random_when_pipeline_returns_invalid_string(
        self, mock_app_config: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Non-integer persisted values trigger randomized seeding."""
        mock_app_config.ENABLE_CYCLE_INDEX_PERSISTENCE = True
        mock_app_config.SAMPLE_LATE_EVERY_M = 20
        monkeypatch.setattr(
            cycle_state_mod.random, "randint", MagicMock(return_value=2)
        )
        monkeypatch.setattr(
            cycle_state_mod.asyncio, "to_thread", AsyncMock(return_value="nope")
        )

        pipeline = MagicMock()
        pipeline.get_pipeline_state_value = MagicMock(return_value="nope")

        state = CycleState(pipeline, mock_app_config, key="k")
        await state.initialize()

        assert state.current == 2

    @pytest.mark.asyncio
    async def test_initialize_seeds_random_when_load_raises(
        self, mock_app_config: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Load errors are swallowed and random seeding is used as fallback."""
        mock_app_config.ENABLE_CYCLE_INDEX_PERSISTENCE = True
        mock_app_config.SAMPLE_LATE_EVERY_M = 20
        monkeypatch.setattr(
            cycle_state_mod.random, "randint", MagicMock(return_value=1)
        )

        async def _raise(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("db down")

        monkeypatch.setattr(
            cycle_state_mod.asyncio, "to_thread", AsyncMock(side_effect=_raise)
        )

        pipeline = MagicMock()
        state = CycleState(pipeline, mock_app_config, key="k")
        await state.initialize()

        assert state.current == 1

    @pytest.mark.asyncio
    async def test_seed_random_invalid_sample_late_every_m_defaults_to_20(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Seeding uses SAMPLE_LATE_EVERY_M with a safe default if parsing fails."""
        config = SimpleNamespace(
            ENABLE_CYCLE_INDEX_PERSISTENCE=False, SAMPLE_LATE_EVERY_M="nope"
        )
        monkeypatch.setattr(
            cycle_state_mod.random, "randint", MagicMock(return_value=19)
        )
        state = CycleState(MagicMock(), config)
        await state.initialize()
        assert state.current == 19


class TestCycleStateProgression:
    """Index increment and persistence cadence tests."""

    def test_next_increments_and_wraps_conservatively(
        self, mock_app_config: Any
    ) -> None:
        """Indices wrap by modulo 1000 when exceeding wrap threshold."""
        state = CycleState(MagicMock(), mock_app_config, wrap_threshold=1000)
        state._index = 1000  # intentional white-box setup for wrap path
        assert state.next() == 1
        assert state.current == 1

    @pytest.mark.asyncio
    async def test_persist_if_needed_noop_when_persistence_disabled(
        self, mock_app_config: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """No DB writes occur if persistence is disabled."""
        mock_app_config.ENABLE_CYCLE_INDEX_PERSISTENCE = False
        to_thread = AsyncMock()
        monkeypatch.setattr(cycle_state_mod.asyncio, "to_thread", to_thread)

        state = CycleState(MagicMock(), mock_app_config)
        state._index = 10
        await state.persist_if_needed()

        to_thread.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_persist_if_needed_noop_when_not_on_interval(
        self, mock_app_config: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Only every Nth cycle is persisted."""
        mock_app_config.ENABLE_CYCLE_INDEX_PERSISTENCE = True
        to_thread = AsyncMock()
        monkeypatch.setattr(cycle_state_mod.asyncio, "to_thread", to_thread)

        state = CycleState(MagicMock(), mock_app_config, persist_interval=3)
        state._index = 1
        await state.persist_if_needed()

        to_thread.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_persist_if_needed_persists_on_interval_and_dedupes(
        self, mock_app_config: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Persist writes occur on interval and are skipped if already persisted for same index."""
        mock_app_config.ENABLE_CYCLE_INDEX_PERSISTENCE = True
        to_thread = AsyncMock(return_value=None)
        monkeypatch.setattr(cycle_state_mod.asyncio, "to_thread", to_thread)

        pipeline = MagicMock()
        pipeline.set_pipeline_state_value = MagicMock(return_value=None)
        state = CycleState(pipeline, mock_app_config, key="k", persist_interval=2)
        state._index = 2

        await state.persist_if_needed()
        assert state._last_persisted == 2

        await state.persist_if_needed()
        assert to_thread.await_count == 1

    @pytest.mark.asyncio
    async def test_persist_if_needed_swallows_errors(
        self, mock_app_config: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Persist failures are logged and swallowed (no exception raised)."""
        mock_app_config.ENABLE_CYCLE_INDEX_PERSISTENCE = True
        monkeypatch.setattr(
            cycle_state_mod.asyncio,
            "to_thread",
            AsyncMock(side_effect=RuntimeError("fail")),
        )

        state = CycleState(MagicMock(), mock_app_config, persist_interval=1)
        state._index = 1
        await state.persist_if_needed()
        assert state._last_persisted == -1

    @pytest.mark.asyncio
    async def test_initialize_and_persist_suppress_logger_failures(
        self, mock_app_config: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Logging failures should never change control flow."""
        mock_app_config.ENABLE_CYCLE_INDEX_PERSISTENCE = True

        # initialize() restore path -> logger.info exception swallowed
        monkeypatch.setattr(
            cycle_state_mod.asyncio, "to_thread", AsyncMock(return_value="1")
        )
        monkeypatch.setattr(
            cycle_state_mod.logger,
            "info",
            MagicMock(side_effect=RuntimeError("log fail")),
        )
        state = CycleState(MagicMock(), mock_app_config, key="k")
        await state.initialize()
        assert state.current == 1

        # persist_if_needed() failure path -> logger.debug exception swallowed
        monkeypatch.setattr(
            cycle_state_mod.asyncio,
            "to_thread",
            AsyncMock(side_effect=RuntimeError("persist fail")),
        )
        monkeypatch.setattr(
            cycle_state_mod.logger,
            "debug",
            MagicMock(side_effect=RuntimeError("log fail")),
        )
        state._index = 1
        state._persist_interval = 1
        await state.persist_if_needed()

    @pytest.mark.asyncio
    async def test_initialize_suppresses_logger_warning_failures(
        self, mock_app_config: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Logger.warning failures in initialize() exception path are swallowed."""
        mock_app_config.ENABLE_CYCLE_INDEX_PERSISTENCE = True
        mock_app_config.SAMPLE_LATE_EVERY_M = 20

        monkeypatch.setattr(
            cycle_state_mod.logger,
            "warning",
            MagicMock(side_effect=RuntimeError("log fail")),
        )
        monkeypatch.setattr(
            cycle_state_mod.asyncio,
            "to_thread",
            AsyncMock(side_effect=RuntimeError("load fail")),
        )
        monkeypatch.setattr(
            cycle_state_mod.random, "randint", MagicMock(return_value=5)
        )

        state = CycleState(MagicMock(), mock_app_config)
        await state.initialize()
        assert state.current == 5

    @pytest.mark.asyncio
    async def test_seed_random_suppresses_logger_info_failures(
        self, mock_app_config: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Logger.info failures in _seed_random are swallowed."""
        mock_app_config.ENABLE_CYCLE_INDEX_PERSISTENCE = False
        mock_app_config.SAMPLE_LATE_EVERY_M = 20

        monkeypatch.setattr(
            cycle_state_mod.logger,
            "info",
            MagicMock(side_effect=RuntimeError("log fail")),
        )
        monkeypatch.setattr(
            cycle_state_mod.random, "randint", MagicMock(return_value=6)
        )
        state = CycleState(MagicMock(), mock_app_config)
        await state.initialize()
        assert state.current == 6
