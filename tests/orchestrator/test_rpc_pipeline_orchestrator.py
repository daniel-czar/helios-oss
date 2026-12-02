"""Unit tests for `helios.orchestrator.rpc_pipeline_orchestrator`.

Tests focus on orchestration behavior (start/stop/run loops), guard loops, and
helper utilities. All external I/O is mocked.
"""

from __future__ import annotations

import asyncio
import sys
import types
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from prometheus_client import CollectorRegistry, generate_latest

import helios.orchestrator.rpc_pipeline_orchestrator as mod
from helios.monitoring import metrics_base
from helios.constants import (
    ORACLE_COMMITTEE_POOLS,
    USD1_MINT_ADDRESS,
    USDC_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)


def _reset_metrics_base_state() -> None:
    with metrics_base._factory_lock:
        metrics_base._factory_cache.clear()
        metrics_base._factory_conflicts_logged.clear()
    metrics_base._collectors_registered = False
    metrics_base._collectors_registered_by_registry.clear()


def _mk_orchestrator_minimal(
    *, config: object | None = None
) -> mod.RpcPipelineOrchestrator:
    orch = object.__new__(mod.RpcPipelineOrchestrator)
    orch.config = config or SimpleNamespace(
        ENABLE_LIFECYCLE_PROCESSOR=False,
        LABELLER_ENABLED=False,
    )
    orch.pipeline = MagicMock()
    orch.core = MagicMock()
    orch.reaper_dal = MagicMock()

    orch._helius = SimpleNamespace(__aenter__=AsyncMock(), close=AsyncMock())
    orch._cycle_state = SimpleNamespace(
        initialize=AsyncMock(), persist_if_needed=AsyncMock(), current=0
    )
    orch._ws = SimpleNamespace(connect=AsyncMock(), close=AsyncMock())
    orch._pool_log_mux = SimpleNamespace(connect=AsyncMock(), close=AsyncMock())
    orch._ws_side_collector_sharding_enabled = False
    orch._slots = SimpleNamespace(initialize=AsyncMock())
    orch._tx = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
    orch._shared_get_transaction = None

    orch._discovery_enhanced = None
    orch._discovery = None
    orch._volume_collector = None
    orch._unique_traders = None

    orch._reaper = SimpleNamespace(execute_cycle=AsyncMock())
    orch._labeller = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())

    orch._reference_pool = None
    orch._oracle_committee = []

    orch._pipeline = None
    orch._running = False
    orch._ws_fatal = False
    orch._fatal_shutdown_reason = "WS fatal disconnect"
    orch._enhanced_discovery_expected = False
    orch._enhanced_discovery_self_heal_attempts = 0

    orch._lifecycle_task = None
    orch._reaper_task = None
    orch._ops_guard_task = None

    orch._g_divergence = None
    orch._c_unavailable = None

    orch._price_oracle = None

    return orch


def _mk_config(**overrides):
    base = dict(
        HELIUS_API_KEY="k",
        HELIUS_RPC_URL="https://example.invalid",
        HELIUS_WSS_URL="wss://example.invalid",
        HELIUS_ENHANCED_API_BASE="https://example.invalid",
        DECODER_PROBE_TTL_SECONDS=60,
        PROBE_CACHE_MAX_SIZE=100,
        DECIMALS_CACHE_MAX_SIZE=100,
        ENABLE_VOLUME_TRACKING=False,
        ENABLE_UNIQUE_TRADERS=False,
        POOL_DISCOVERY_ENABLE=False,
        ENABLE_DISCOVERY_RAYDIUM_V4=False,
        ENABLE_DISCOVERY_RAYDIUM_CLMM=False,
        ENABLE_DISCOVERY_RAYDIUM_CPMM=False,
        ENABLE_DISCOVERY_METEORA_DAMM_V2=False,
        ENABLE_DISCOVERY_PUMPSWAP_AMM=False,
        ENABLE_WS_SIDE_COLLECTOR_SHARDING=False,
        WS_SIDE_COLLECTOR_SHARD_COUNT=2,
        WS_SIDE_COLLECTOR_PHYSICAL_CAP_PER_SHARD=900,
        LABELLER_ENABLED=False,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


class TestVolumeStub:
    def test_from_swaps_returns_zero_decimal(self) -> None:
        """Volume stub always returns Decimal(0)."""
        assert mod._VolumeStub().from_swaps([], "mint") == Decimal(0)


class TestValidateAndAppendProgram:
    def test_disabled_does_not_append(self) -> None:
        """Disabled discovery flags never add programs."""
        orch = object.__new__(mod.RpcPipelineOrchestrator)
        programs: list[str] = []
        orch._validate_and_append_program(programs, False, "whatever", "X")
        assert programs == []

    def test_invalid_program_id_warns_and_skips(self, caplog) -> None:
        """Invalid program IDs are warned and skipped."""
        orch = object.__new__(mod.RpcPipelineOrchestrator)
        programs: list[str] = []
        orch._validate_and_append_program(programs, True, "not-base58!!", "Raydium V4")
        assert programs == []
        assert "Invalid Raydium V4 program ID" in caplog.text

    def test_invalid_program_id_logger_failure_is_best_effort(
        self, monkeypatch
    ) -> None:
        """Invalid program IDs still skip cleanly when warning logging fails."""
        orch = object.__new__(mod.RpcPipelineOrchestrator)
        programs: list[str] = []
        monkeypatch.setattr(
            mod.logger, "warning", MagicMock(side_effect=RuntimeError("logger down"))
        )

        orch._validate_and_append_program(programs, True, "not-base58!!", "Raydium V4")

        assert programs == []

    def test_valid_program_id_appends(self) -> None:
        """Valid base58 program IDs are added when enabled."""
        orch = object.__new__(mod.RpcPipelineOrchestrator)
        programs: list[str] = []
        valid = "So11111111111111111111111111111111111111112"
        orch._validate_and_append_program(programs, True, valid, "SOL")
        assert programs == [valid]


class TestPipelineWiring:
    def test_build_pipeline_constructs_ordered_stages(self, monkeypatch) -> None:
        """_build_pipeline wires stages in expected order (smoke)."""
        orch = _mk_orchestrator_minimal(config=SimpleNamespace())
        orch._slots = MagicMock()
        orch._tx = MagicMock()
        orch._snap = MagicMock()
        orch._probe_cache = MagicMock()
        orch._decimals_cache = MagicMock()
        orch._rpc = MagicMock()
        orch._cycle_state = MagicMock()
        orch._price_oracle = None

        created: list[str] = []

        def _mk_stage(name: str):
            def _ctor(*_args, **_kwargs):
                created.append(name)
                return name

            return _ctor

        monkeypatch.setattr(mod, "SyncStateStage", _mk_stage("sync"))
        monkeypatch.setattr(mod, "TxDrainStage", _mk_stage("tx_drain"))
        monkeypatch.setattr(mod, "DiscoveryStage", _mk_stage("discovery"))
        monkeypatch.setattr(mod, "PoolFetchStage", _mk_stage("pool_fetch"))
        monkeypatch.setattr(mod, "SideCollectorSyncStage", _mk_stage("side_sync"))
        monkeypatch.setattr(mod, "FilterStage", _mk_stage("filter"))
        monkeypatch.setattr(mod, "DecimalsStage", _mk_stage("decimals"))
        monkeypatch.setattr(mod, "SnapshotStage", _mk_stage("snapshot"))
        monkeypatch.setattr(mod, "PersistenceStage", _mk_stage("persistence"))
        monkeypatch.setattr(mod, "MLGridStage", _mk_stage("ml_grid"))
        monkeypatch.setattr(mod, "MultiPoolOracleStage", _mk_stage("oracle"))
        monkeypatch.setattr(mod, "OpsMetricsStage", _mk_stage("ops"))

        pipeline = MagicMock()

        def _cycle_pipeline(stages):
            pipeline.stages = stages
            return pipeline

        monkeypatch.setattr(mod, "CyclePipeline", _cycle_pipeline)

        out = orch._build_pipeline()
        assert out is pipeline
        assert pipeline.stages == [
            "sync",
            "tx_drain",
            "discovery",
            "pool_fetch",
            "side_sync",
            "filter",
            "decimals",
            "snapshot",
            "persistence",
            "ml_grid",
            "oracle",
            "ops",
        ]
        assert created == pipeline.stages


class TestStartStop:
    @pytest.mark.asyncio
    async def test_start_starts_collectors_and_resolves_reference_and_committee(
        self, monkeypatch
    ) -> None:
        """start() starts collectors and resolves reference pool + oracle committee from DB rows."""
        cfg = SimpleNamespace(
            ENABLE_LIFECYCLE_PROCESSOR=False,
            REAPER_ENABLED=False,
            LABELLER_ENABLED=False,
            ENABLE_SOL_USD_CANARY=False,
        )
        orch = _mk_orchestrator_minimal(config=cfg)
        committee_rows = [
            {
                "pool_address": ORACLE_COMMITTEE_POOLS[0],
                "is_reference_pool": False,
                "program_id": "P0",
                "token1_address": WSOL_MINT_ADDRESS,
                "token1_account": "A10",
                "token2_address": USDC_MINT_ADDRESS,
                "token2_account": "A20",
                "status": "ACTIVE",
            },
            {
                "pool_address": ORACLE_COMMITTEE_POOLS[1],
                "is_reference_pool": False,
                "program_id": "P1",
                "token1_address": WSOL_MINT_ADDRESS,
                "token1_account": "A11",
                "token2_address": USDC_MINT_ADDRESS,
                "token2_account": "A21",
                "status": "ACTIVE",
            },
            {
                "pool_address": ORACLE_COMMITTEE_POOLS[2],
                "is_reference_pool": False,
                "program_id": "P2",
                "token1_address": WSOL_MINT_ADDRESS,
                "token1_account": "A12",
                "token2_address": USDC_MINT_ADDRESS,
                "token2_account": "A22",
                "status": "ACTIVE",
            },
            {
                "pool_address": ORACLE_COMMITTEE_POOLS[3],
                "is_reference_pool": False,
                "program_id": "P3",
                "token1_address": WSOL_MINT_ADDRESS,
                "token1_account": "A13",
                "token2_address": USDC_MINT_ADDRESS,
                "token2_account": "A23",
                "status": "ACTIVE",
            },
            {
                "pool_address": ORACLE_COMMITTEE_POOLS[4],
                "is_reference_pool": False,
                "program_id": "P4",
                "token1_address": WSOL_MINT_ADDRESS,
                "token1_account": "A14",
                "token2_address": USD1_MINT_ADDRESS,
                "token2_account": "A24",
                "status": "ACTIVE",
            },
        ]
        orch.pipeline.get_pools_by_status = MagicMock(
            return_value=[
                {
                    "pool_address": "REF_POOL",
                    "is_reference_pool": True,
                    "program_id": "P",
                    "token1_address": "T1",
                    "token1_account": "A1",
                    "token2_address": "T2",
                    "token2_account": "A2",
                    "status": "ACTIVE",
                },
            ]
            + committee_rows
        )

        orch._build_pipeline = MagicMock(
            return_value=SimpleNamespace(execute=AsyncMock())
        )

        await orch.start()

        assert orch._running is True
        orch._helius.__aenter__.assert_awaited_once()
        orch._cycle_state.initialize.assert_awaited_once()
        orch._ws.connect.assert_awaited_once()
        orch._slots.initialize.assert_awaited_once()
        orch._tx.start.assert_awaited_once()

        assert orch._reference_pool is not None
        assert orch._reference_pool.is_reference_pool is True
        assert [pool.pool_address for pool in orch._oracle_committee] == list(
            ORACLE_COMMITTEE_POOLS
        )
        assert orch._oracle_committee[-1].token2_address == USD1_MINT_ADDRESS

    @pytest.mark.asyncio
    async def test_start_starts_optional_collectors_when_present(
        self, monkeypatch
    ) -> None:
        """start() starts optional collectors when set and schedules background tasks based on flags."""
        cfg = SimpleNamespace(
            ENABLE_LIFECYCLE_PROCESSOR=True,
            REAPER_ENABLED=True,
            LABELLER_ENABLED=True,
            ENABLE_SOL_USD_CANARY=True,
        )
        orch = _mk_orchestrator_minimal(config=cfg)

        orch._discovery_enhanced = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
        orch._discovery = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
        orch._volume_collector = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
        orch._unique_traders = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())

        orch.pipeline.get_pools_by_status = MagicMock(
            return_value=[
                {"pool_address": "REF_POOL", "is_reference_pool": True},
            ]
        )
        orch._build_pipeline = MagicMock(
            return_value=SimpleNamespace(execute=AsyncMock())
        )

        created_tasks: list[str] = []

        def _fake_create_task(coro):
            created_tasks.append(getattr(coro, "__name__", "task"))
            coro.close()  # prevent leaked coroutine warnings
            return SimpleNamespace(cancel=MagicMock())

        monkeypatch.setattr(asyncio, "create_task", _fake_create_task)

        orch._price_oracle = SimpleNamespace(
            get_canary_with_confidence=MagicMock(return_value=None)
        )

        await orch.start()

        orch._discovery_enhanced.start.assert_awaited_once()
        orch._discovery.start.assert_awaited_once()
        orch._volume_collector.start.assert_awaited_once()
        orch._unique_traders.start.assert_awaited_once()
        orch._labeller.start.assert_awaited_once()

        assert orch._lifecycle_task is not None
        assert orch._reaper_task is not None
        assert orch._ops_guard_task is not None

    @pytest.mark.asyncio
    async def test_start_success_logger_failures_are_best_effort(
        self, monkeypatch
    ) -> None:
        """Startup completes even if success-path info logging fails."""
        cfg = SimpleNamespace(
            ENABLE_LIFECYCLE_PROCESSOR=True,
            REAPER_ENABLED=True,
            LABELLER_ENABLED=True,
            ENABLE_SOL_USD_CANARY=True,
        )
        orch = _mk_orchestrator_minimal(config=cfg)

        orch.pipeline.get_pools_by_status = MagicMock(
            return_value=[
                {
                    "pool_address": "REF_POOL",
                    "is_reference_pool": True,
                    "program_id": "P",
                    "token1_address": "T1",
                    "token1_account": "A1",
                    "token2_address": "T2",
                    "token2_account": "A2",
                    "status": "ACTIVE",
                },
                {
                    "pool_address": ORACLE_COMMITTEE_POOLS[0],
                    "is_reference_pool": False,
                    "program_id": "P",
                    "token1_address": "T1",
                    "token1_account": "A1",
                    "token2_address": "T2",
                    "token2_account": "A2",
                    "status": "ACTIVE",
                },
            ]
        )
        orch._build_pipeline = MagicMock(
            return_value=SimpleNamespace(execute=AsyncMock())
        )
        orch._price_oracle = SimpleNamespace(
            get_canary_with_confidence=MagicMock(return_value=None)
        )
        monkeypatch.setattr(
            mod.logger, "info", MagicMock(side_effect=RuntimeError("logger down"))
        )

        def _fake_create_task(coro):
            coro.close()
            return SimpleNamespace(cancel=MagicMock())

        monkeypatch.setattr(asyncio, "create_task", _fake_create_task)

        await orch.start()

        assert orch._running is True
        assert orch._pipeline is not None
        assert orch._reference_pool is not None
        assert len(orch._oracle_committee) == 1
        orch._labeller.start.assert_awaited_once()
        assert orch._lifecycle_task is not None
        assert orch._reaper_task is not None
        assert orch._ops_guard_task is not None

    @pytest.mark.asyncio
    async def test_start_and_stop_manage_sharded_pool_log_mux_lifecycle(self) -> None:
        """Sharded mode connects shard managers via the mux and closes them on stop."""
        cfg = SimpleNamespace(
            ENABLE_LIFECYCLE_PROCESSOR=False,
            REAPER_ENABLED=False,
            LABELLER_ENABLED=False,
            ENABLE_SOL_USD_CANARY=False,
        )
        orch = _mk_orchestrator_minimal(config=cfg)
        orch._ws_side_collector_sharding_enabled = True
        call_order: list[str] = []
        orch._ws.close = AsyncMock(side_effect=lambda: call_order.append("ws_close"))
        orch._pool_log_mux.close = AsyncMock(
            side_effect=lambda: call_order.append("mux_close")
        )
        orch.pipeline.get_pools_by_status = MagicMock(return_value=[])
        orch._build_pipeline = MagicMock(
            return_value=SimpleNamespace(execute=AsyncMock())
        )

        await orch.start()
        await orch.stop()

        orch._ws.connect.assert_awaited_once()
        orch._pool_log_mux.connect.assert_awaited_once()
        orch._pool_log_mux.close.assert_awaited_once()
        orch._ws.close.assert_awaited_once()
        orch._helius.close.assert_awaited_once()
        assert call_order == ["mux_close", "ws_close"]

    @pytest.mark.asyncio
    async def test_stop_stops_collectors_and_cancels_tasks(self) -> None:
        """stop() stops collectors and cancels background tasks."""
        orch = _mk_orchestrator_minimal(config=SimpleNamespace())
        orch._running = True

        orch._lifecycle_task = SimpleNamespace(cancel=MagicMock())
        orch._reaper_task = SimpleNamespace(cancel=MagicMock())
        orch._ops_guard_task = SimpleNamespace(cancel=MagicMock())

        orch._discovery_enhanced = SimpleNamespace(stop=AsyncMock())
        orch._discovery = SimpleNamespace(stop=AsyncMock())
        orch._volume_collector = SimpleNamespace(stop=AsyncMock())
        orch._unique_traders = SimpleNamespace(stop=AsyncMock())

        await orch.stop()

        assert orch._running is False
        orch._cycle_state.persist_if_needed.assert_awaited_once()
        orch._lifecycle_task.cancel.assert_called_once()
        orch._reaper_task.cancel.assert_called_once()
        orch._ops_guard_task.cancel.assert_called_once()
        orch._labeller.stop.assert_awaited_once()
        orch._tx.stop.assert_awaited_once()
        orch._discovery_enhanced.stop.assert_awaited_once()
        orch._discovery.stop.assert_awaited_once()
        orch._volume_collector.stop.assert_awaited_once()
        orch._unique_traders.stop.assert_awaited_once()
        orch._ws.close.assert_awaited_once()
        orch._helius.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_start_logs_when_no_reference_pool_configured(self, caplog) -> None:
        """start() logs an error when no reference pool is configured."""
        cfg = SimpleNamespace(
            ENABLE_LIFECYCLE_PROCESSOR=False,
            REAPER_ENABLED=False,
            LABELLER_ENABLED=False,
            ENABLE_SOL_USD_CANARY=False,
        )
        orch = _mk_orchestrator_minimal(config=cfg)
        orch.pipeline.get_pools_by_status = MagicMock(
            return_value=[{"pool_address": "X", "is_reference_pool": False}]
        )
        orch._build_pipeline = MagicMock(
            return_value=SimpleNamespace(execute=AsyncMock())
        )

        await orch.start()
        assert "No reference pool configured" in caplog.text

    @pytest.mark.asyncio
    async def test_start_reference_pool_verification_exception_is_swallowed(
        self, caplog
    ) -> None:
        """start() swallows exceptions during reference pool verification."""
        cfg = SimpleNamespace(
            ENABLE_LIFECYCLE_PROCESSOR=False,
            REAPER_ENABLED=False,
            LABELLER_ENABLED=False,
            ENABLE_SOL_USD_CANARY=False,
        )
        orch = _mk_orchestrator_minimal(config=cfg)
        orch.pipeline.get_pools_by_status = MagicMock(
            side_effect=RuntimeError("db down")
        )
        orch._build_pipeline = MagicMock(
            return_value=SimpleNamespace(execute=AsyncMock())
        )

        await orch.start()
        assert "Reference pool verification failed" in caplog.text

    @pytest.mark.asyncio
    async def test_start_no_reference_pool_logger_failures_are_best_effort(
        self, monkeypatch
    ) -> None:
        """No-reference fallback still completes startup when degraded-path logging fails."""
        cfg = SimpleNamespace(
            ENABLE_LIFECYCLE_PROCESSOR=False,
            REAPER_ENABLED=False,
            LABELLER_ENABLED=False,
            ENABLE_SOL_USD_CANARY=False,
        )
        orch = _mk_orchestrator_minimal(config=cfg)
        orch.pipeline.get_pools_by_status = MagicMock(
            return_value=[{"pool_address": "X", "is_reference_pool": False}]
        )
        orch._build_pipeline = MagicMock(
            return_value=SimpleNamespace(execute=AsyncMock())
        )
        monkeypatch.setattr(
            mod.logger, "error", MagicMock(side_effect=RuntimeError("logger down"))
        )
        monkeypatch.setattr(
            mod.logger, "warning", MagicMock(side_effect=RuntimeError("logger down"))
        )

        await orch.start()

        assert orch._running is True
        assert orch._pipeline is not None

    @pytest.mark.asyncio
    async def test_start_reference_pool_verification_warning_failure_is_best_effort(
        self, monkeypatch
    ) -> None:
        """Reference-pool verification falls back cleanly even if warning logging fails."""
        cfg = SimpleNamespace(
            ENABLE_LIFECYCLE_PROCESSOR=False,
            REAPER_ENABLED=False,
            LABELLER_ENABLED=False,
            ENABLE_SOL_USD_CANARY=False,
        )
        orch = _mk_orchestrator_minimal(config=cfg)
        orch.pipeline.get_pools_by_status = MagicMock(
            side_effect=RuntimeError("db down")
        )
        orch._build_pipeline = MagicMock(
            return_value=SimpleNamespace(execute=AsyncMock())
        )
        monkeypatch.setattr(
            mod.logger, "warning", MagicMock(side_effect=RuntimeError("logger down"))
        )

        await orch.start()

        assert orch._running is True
        assert orch._pipeline is not None

    @pytest.mark.asyncio
    async def test_stop_swallow_persist_exception(self) -> None:
        """stop() continues even if cycle_state.persist_if_needed() raises."""
        orch = _mk_orchestrator_minimal(config=SimpleNamespace())
        orch._running = True
        orch._cycle_state.persist_if_needed.side_effect = RuntimeError("boom")
        await orch.stop()
        orch._ws.close.assert_awaited_once()
        orch._helius.close.assert_awaited_once()


class TestRunAndRetry:
    @pytest.mark.asyncio
    async def test_start_with_retry_retries_and_backs_off(self, monkeypatch) -> None:
        """_start_with_retry retries start() and calls stop() on failures."""
        orch = _mk_orchestrator_minimal()
        orch.start = AsyncMock(
            side_effect=[RuntimeError("nope"), RuntimeError("nope2"), None]
        )
        orch.stop = AsyncMock()

        sleeps: list[float] = []

        async def _fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        monkeypatch.setattr(asyncio, "sleep", _fake_sleep)

        await orch._start_with_retry(max_attempts=5)
        assert orch.start.await_count == 3
        assert orch.stop.await_count == 2
        assert sleeps == [2, 4]

    @pytest.mark.asyncio
    async def test_start_with_retry_logger_failure_is_best_effort(
        self, monkeypatch
    ) -> None:
        """Retry backoff continues even if degraded-path warning logging fails."""
        orch = _mk_orchestrator_minimal()
        orch.start = AsyncMock(side_effect=[RuntimeError("nope"), None])
        orch.stop = AsyncMock()
        monkeypatch.setattr(
            mod.logger, "warning", MagicMock(side_effect=RuntimeError("logger down"))
        )

        sleeps: list[float] = []

        async def _fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        monkeypatch.setattr(asyncio, "sleep", _fake_sleep)

        await orch._start_with_retry(max_attempts=2)

        assert orch.start.await_count == 2
        assert orch.stop.await_count == 1
        assert sleeps == [2]

    @pytest.mark.asyncio
    async def test_run_breaks_on_ws_fatal_and_stops(self, monkeypatch) -> None:
        """run() exits when WS fatal flag is set and always calls stop()."""
        orch = _mk_orchestrator_minimal()
        orch._start_with_retry = AsyncMock(
            side_effect=lambda: setattr(orch, "_running", True)
        )
        orch.stop = AsyncMock()
        orch._ws_fatal = True

        monkeypatch.setattr(
            mod, "seconds_until_next_boundary", lambda *_args, **_kwargs: 0
        )
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())

        with pytest.raises(RuntimeError, match="WS fatal disconnect"):
            await orch.run()

        orch.stop.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_run_ws_fatal_logger_failure_still_breaks_and_stops(
        self, monkeypatch
    ) -> None:
        """WS-fatal shutdown still breaks the loop if critical logging fails."""
        orch = _mk_orchestrator_minimal()
        orch._start_with_retry = AsyncMock(
            side_effect=lambda: setattr(orch, "_running", True)
        )
        orch.stop = AsyncMock()
        orch._ws_fatal = True
        monkeypatch.setattr(
            mod.logger, "critical", MagicMock(side_effect=RuntimeError("logger down"))
        )

        monkeypatch.setattr(
            mod, "seconds_until_next_boundary", lambda *_args, **_kwargs: 0
        )

        sleeps: list[float] = []

        async def _sleep(delay: float) -> None:
            sleeps.append(delay)

        monkeypatch.setattr(asyncio, "sleep", _sleep)

        with pytest.raises(RuntimeError, match="WS fatal disconnect"):
            await orch.run()

        assert sleeps == [0]
        orch.stop.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_run_executes_one_cycle_and_stops(self, monkeypatch) -> None:
        """run() executes pipeline once and stops when _running becomes False."""
        orch = _mk_orchestrator_minimal()
        orch.stop = AsyncMock()

        async def _start_with_retry():
            orch._running = True
            orch._pipeline = SimpleNamespace(execute=AsyncMock())

            async def _exec(_ctx):
                orch._running = False

            orch._pipeline.execute.side_effect = _exec

        orch._start_with_retry = AsyncMock(side_effect=_start_with_retry)

        monkeypatch.setattr(
            mod, "seconds_until_next_boundary", lambda *_args, **_kwargs: 0
        )
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())

        await orch.run()

        assert orch._pipeline.execute.await_count == 1
        orch.stop.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_run_logs_pipeline_cycle_error_and_continues(
        self, monkeypatch, caplog
    ) -> None:
        """Pipeline exceptions are caught/logged and the loop continues to next boundary."""
        orch = _mk_orchestrator_minimal()
        orch.stop = AsyncMock()

        async def _start_with_retry():
            orch._running = True
            orch._pipeline = SimpleNamespace(
                execute=AsyncMock(side_effect=RuntimeError("cycle failed"))
            )
            orch._cycle_state.current = 0

        orch._start_with_retry = AsyncMock(side_effect=_start_with_retry)
        monkeypatch.setattr(
            mod, "seconds_until_next_boundary", lambda *_args, **_kwargs: 0
        )

        sleep_calls = {"n": 0}

        async def _sleep(_delay: float) -> None:
            sleep_calls["n"] += 1
            # After one iteration (initial alignment + one loop sleep), stop.
            if sleep_calls["n"] >= 2:
                orch._running = False

        monkeypatch.setattr(asyncio, "sleep", _sleep)

        await orch.run()
        assert "Pipeline cycle error" in caplog.text
        orch.stop.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_run_pipeline_error_logger_failure_still_continues(
        self, monkeypatch
    ) -> None:
        """Pipeline exceptions still fall through to the next boundary when error logging fails."""
        orch = _mk_orchestrator_minimal()
        orch.stop = AsyncMock()

        async def _start_with_retry():
            orch._running = True
            orch._pipeline = SimpleNamespace(
                execute=AsyncMock(side_effect=RuntimeError("cycle failed"))
            )
            orch._cycle_state.current = 0

        orch._start_with_retry = AsyncMock(side_effect=_start_with_retry)
        monkeypatch.setattr(
            mod, "seconds_until_next_boundary", lambda *_args, **_kwargs: 0
        )
        monkeypatch.setattr(
            mod.logger, "error", MagicMock(side_effect=RuntimeError("logger down"))
        )

        sleeps: list[float] = []

        async def _sleep(delay: float) -> None:
            sleeps.append(delay)
            if len(sleeps) >= 2:
                orch._running = False

        monkeypatch.setattr(asyncio, "sleep", _sleep)

        await orch.run()

        assert sleeps == [0, 0]
        orch.stop.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_enhanced_discovery_healthcheck_self_heals_once(self) -> None:
        """An unhealthy enhanced collector triggers WS handoff plus collector restart."""
        cfg = SimpleNamespace(
            ENABLE_LIFECYCLE_PROCESSOR=False,
            LABELLER_ENABLED=False,
            ENABLE_ENHANCED_DISCOVERY_HEALTHCHECK=True,
            ENHANCED_DISCOVERY_SELF_HEAL_ATTEMPTS=1,
            ENHANCED_DISCOVERY_STALE_EVENT_SECONDS=60,
            ENHANCED_DISCOVERY_STARTUP_GRACE_SECONDS=0,
            ENHANCED_DISCOVERY_MAX_QUEUE_SIZE=10,
        )
        orch = _mk_orchestrator_minimal(config=cfg)
        unhealthy = SimpleNamespace(
            is_healthy=False, reason="stale_events", details={"queue_size": 0}
        )
        healthy = SimpleNamespace(is_healthy=True, reason="ok", details={})
        collector = SimpleNamespace(
            get_health=MagicMock(side_effect=[unhealthy, healthy]),
            restart=AsyncMock(),
        )
        orch._discovery_enhanced = collector
        orch._ws = SimpleNamespace(force_reconnect_handoff=AsyncMock(return_value=True))

        should_restart = await orch._check_enhanced_discovery_health()

        assert should_restart is False
        orch._ws.force_reconnect_handoff.assert_awaited_once_with(
            reason="enhanced_discovery_stale_events"
        )
        collector.restart.assert_awaited_once_with(reason="stale_events")
        assert orch._enhanced_discovery_self_heal_attempts == 1

    @pytest.mark.asyncio
    async def test_enhanced_discovery_healthcheck_fails_closed_after_attempts(
        self,
    ) -> None:
        """A repeated unhealthy enhanced collector tells the orchestrator to restart."""
        cfg = SimpleNamespace(
            ENABLE_LIFECYCLE_PROCESSOR=False,
            LABELLER_ENABLED=False,
            ENABLE_ENHANCED_DISCOVERY_HEALTHCHECK=True,
            ENHANCED_DISCOVERY_SELF_HEAL_ATTEMPTS=0,
            ENHANCED_DISCOVERY_STALE_EVENT_SECONDS=60,
            ENHANCED_DISCOVERY_STARTUP_GRACE_SECONDS=0,
            ENHANCED_DISCOVERY_MAX_QUEUE_SIZE=10,
        )
        orch = _mk_orchestrator_minimal(config=cfg)
        unhealthy = SimpleNamespace(
            is_healthy=False, reason="processor_stopped", details={"queue_size": 0}
        )
        orch._discovery_enhanced = SimpleNamespace(
            get_health=MagicMock(return_value=unhealthy)
        )

        should_restart = await orch._check_enhanced_discovery_health()

        assert should_restart is True
        assert orch._fatal_shutdown_reason == (
            "Enhanced discovery unhealthy: processor_stopped"
        )

    @pytest.mark.asyncio
    async def test_enhanced_discovery_healthcheck_fails_closed_when_expected_missing(
        self,
    ) -> None:
        """If enhanced discovery is configured, a missing collector is unhealthy."""
        cfg = SimpleNamespace(
            ENABLE_LIFECYCLE_PROCESSOR=False,
            LABELLER_ENABLED=False,
            ENABLE_ENHANCED_DISCOVERY_HEALTHCHECK=True,
            ENHANCED_DISCOVERY_SELF_HEAL_ATTEMPTS=1,
            ENHANCED_DISCOVERY_STALE_EVENT_SECONDS=60,
            ENHANCED_DISCOVERY_STARTUP_GRACE_SECONDS=0,
            ENHANCED_DISCOVERY_MAX_QUEUE_SIZE=10,
        )
        orch = _mk_orchestrator_minimal(config=cfg)
        orch._enhanced_discovery_expected = True
        orch._discovery_enhanced = None

        should_restart = await orch._check_enhanced_discovery_health()

        assert should_restart is True
        assert orch._fatal_shutdown_reason == "Enhanced discovery collector missing"

    @pytest.mark.asyncio
    async def test_enhanced_discovery_healthcheck_resets_attempts_when_healthy(
        self,
    ) -> None:
        """Self-heal attempt accounting is per unhealthy episode, not lifetime."""
        cfg = SimpleNamespace(
            ENABLE_LIFECYCLE_PROCESSOR=False,
            LABELLER_ENABLED=False,
            ENABLE_ENHANCED_DISCOVERY_HEALTHCHECK=True,
            ENHANCED_DISCOVERY_SELF_HEAL_ATTEMPTS=1,
            ENHANCED_DISCOVERY_STALE_EVENT_SECONDS=60,
            ENHANCED_DISCOVERY_STARTUP_GRACE_SECONDS=0,
            ENHANCED_DISCOVERY_MAX_QUEUE_SIZE=10,
        )
        orch = _mk_orchestrator_minimal(config=cfg)
        orch._enhanced_discovery_self_heal_attempts = 1
        orch._discovery_enhanced = SimpleNamespace(
            get_health=MagicMock(
                return_value=SimpleNamespace(is_healthy=True, reason="ok", details={})
            )
        )

        should_restart = await orch._check_enhanced_discovery_health()

        assert should_restart is False
        assert orch._enhanced_discovery_self_heal_attempts == 0

    @pytest.mark.asyncio
    async def test_enhanced_discovery_healthcheck_keeps_attempts_during_startup_grace(
        self,
    ) -> None:
        """Startup grace after local restart must not reset self-heal attempts."""
        cfg = SimpleNamespace(
            ENABLE_LIFECYCLE_PROCESSOR=False,
            LABELLER_ENABLED=False,
            ENABLE_ENHANCED_DISCOVERY_HEALTHCHECK=True,
            ENHANCED_DISCOVERY_SELF_HEAL_ATTEMPTS=1,
            ENHANCED_DISCOVERY_STALE_EVENT_SECONDS=60,
            ENHANCED_DISCOVERY_STARTUP_GRACE_SECONDS=300,
            ENHANCED_DISCOVERY_MAX_QUEUE_SIZE=10,
        )
        orch = _mk_orchestrator_minimal(config=cfg)
        orch._enhanced_discovery_self_heal_attempts = 1
        orch._discovery_enhanced = SimpleNamespace(
            get_health=MagicMock(
                return_value=SimpleNamespace(
                    is_healthy=True,
                    reason="startup_grace",
                    details={"startup_grace_active": True},
                )
            )
        )

        should_restart = await orch._check_enhanced_discovery_health()

        assert should_restart is False
        assert orch._enhanced_discovery_self_heal_attempts == 1

    @pytest.mark.asyncio
    async def test_enhanced_discovery_self_heal_propagates_ws_fatal_handoff(
        self,
    ) -> None:
        """A fatal WS handoff during self-heal wins over a healthy post-restart check."""
        cfg = SimpleNamespace(
            ENABLE_LIFECYCLE_PROCESSOR=False,
            LABELLER_ENABLED=False,
            ENABLE_ENHANCED_DISCOVERY_HEALTHCHECK=True,
            ENHANCED_DISCOVERY_SELF_HEAL_ATTEMPTS=1,
            ENHANCED_DISCOVERY_STALE_EVENT_SECONDS=60,
            ENHANCED_DISCOVERY_STARTUP_GRACE_SECONDS=0,
            ENHANCED_DISCOVERY_MAX_QUEUE_SIZE=10,
        )
        orch = _mk_orchestrator_minimal(config=cfg)

        async def _handoff(*, reason: str) -> bool:  # noqa: ARG001
            orch._handle_ws_fatal()
            return False

        orch._ws = SimpleNamespace(
            force_reconnect_handoff=AsyncMock(side_effect=_handoff)
        )
        orch._discovery_enhanced = SimpleNamespace(restart=AsyncMock())

        healed = await orch._attempt_enhanced_discovery_self_heal(
            reason="stale_persistence"
        )

        assert healed is False
        assert orch._ws_fatal is True
        assert orch._fatal_shutdown_reason == (
            "WS fatal disconnect during enhanced discovery self-heal"
        )

    @pytest.mark.asyncio
    async def test_run_exits_when_enhanced_discovery_remains_unhealthy(
        self, monkeypatch
    ) -> None:
        """run() fails closed when enhanced discovery is unhealthy and cannot self-heal."""
        cfg = SimpleNamespace(
            ENABLE_LIFECYCLE_PROCESSOR=False,
            LABELLER_ENABLED=False,
            ENABLE_ENHANCED_DISCOVERY_HEALTHCHECK=True,
            ENHANCED_DISCOVERY_SELF_HEAL_ATTEMPTS=0,
            ENHANCED_DISCOVERY_STALE_EVENT_SECONDS=60,
            ENHANCED_DISCOVERY_STARTUP_GRACE_SECONDS=0,
            ENHANCED_DISCOVERY_MAX_QUEUE_SIZE=10,
        )
        orch = _mk_orchestrator_minimal(config=cfg)
        unhealthy = SimpleNamespace(
            is_healthy=False, reason="stale_events", details={"queue_size": 0}
        )
        orch._discovery_enhanced = SimpleNamespace(
            get_health=MagicMock(return_value=unhealthy)
        )
        orch._pipeline = SimpleNamespace(execute=AsyncMock())
        orch._start_with_retry = AsyncMock(
            side_effect=lambda: setattr(orch, "_running", True)
        )
        orch.stop = AsyncMock()

        monkeypatch.setattr(
            mod, "seconds_until_next_boundary", lambda *_args, **_kwargs: 0
        )
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())

        with pytest.raises(RuntimeError, match="Enhanced discovery unhealthy"):
            await orch.run()

        orch._pipeline.execute.assert_not_awaited()
        orch.stop.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_start_with_retry_swallows_stop_exception(self, monkeypatch) -> None:
        """If stop() fails during retry cleanup, _start_with_retry still retries."""
        orch = _mk_orchestrator_minimal()
        orch.start = AsyncMock(side_effect=[RuntimeError("nope"), None])
        orch.stop = AsyncMock(side_effect=RuntimeError("stop failed"))

        monkeypatch.setattr(asyncio, "sleep", AsyncMock())
        await orch._start_with_retry(max_attempts=2)
        assert orch.start.await_count == 2
        assert orch.stop.await_count == 1

    @pytest.mark.asyncio
    async def test_start_with_retry_raises_after_max_attempts(
        self, monkeypatch
    ) -> None:
        """_start_with_retry raises when start() fails for all attempts."""
        orch = _mk_orchestrator_minimal()
        orch.start = AsyncMock(side_effect=RuntimeError("nope"))
        orch.stop = AsyncMock()
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())

        with pytest.raises(RuntimeError, match="failed to start"):
            await orch._start_with_retry(max_attempts=2)


class TestLifecycleAndGuards:
    @pytest.mark.asyncio
    async def test_run_lifecycle_once_filters_skip_addresses(self, monkeypatch) -> None:
        """_run_lifecycle_once wraps DAL to skip specified pool addresses."""
        orch = _mk_orchestrator_minimal(config=SimpleNamespace())
        orch.pipeline.get_pools_by_status = MagicMock(
            return_value=[
                {"pool_address": "A", "is_reference_pool": False},
                {"pool_address": "SKIP", "is_reference_pool": True},
            ]
        )

        async def _fake_process(adapter, _config, _now):
            rows = adapter.get_pools_by_status(["ACTIVE"], exclude_reference=False)
            assert [r.get("pool_address") for r in rows] == ["A"]
            # Adapter should force exclude_reference=True on underlying DAL call.
            orch.pipeline.get_pools_by_status.assert_called_with(
                ["ACTIVE"], exclude_reference=True
            )
            # __getattr__ passthrough
            assert (
                adapter.set_pipeline_state_value
                is orch.pipeline.set_pipeline_state_value
            )

        monkeypatch.setattr(
            mod,
            "process_pool_lifecycle_transitions",
            AsyncMock(side_effect=_fake_process),
        )

        await orch._run_lifecycle_once(skip_addrs={"SKIP"})

    @pytest.mark.asyncio
    async def test_run_lifecycle_once_no_skip_returns_rows_unchanged(
        self, monkeypatch
    ) -> None:
        """When skip set is empty, adapter returns underlying rows unchanged."""
        orch = _mk_orchestrator_minimal(config=SimpleNamespace())
        orch.pipeline.get_pools_by_status = MagicMock(
            return_value=[{"pool_address": "A"}, {"pool_address": "B"}]
        )

        async def _fake_process(adapter, _config, _now):
            rows = adapter.get_pools_by_status(["ACTIVE"], exclude_reference=False)
            assert [r["pool_address"] for r in rows] == ["A", "B"]

        monkeypatch.setattr(
            mod,
            "process_pool_lifecycle_transitions",
            AsyncMock(side_effect=_fake_process),
        )
        await orch._run_lifecycle_once(skip_addrs=set())

    @pytest.mark.asyncio
    async def test_ops_guard_loop_no_oracle_sleeps_and_continues(
        self, monkeypatch
    ) -> None:
        """When no price oracle is configured, ops guard sleeps 5s and continues."""
        orch = _mk_orchestrator_minimal(
            config=SimpleNamespace(REFPRICE_SNAPSHOT_INTERVAL_SECONDS=60)
        )
        orch._running = True
        orch._price_oracle = None

        sleeps: list[float] = []

        async def _fake_sleep(delay: float) -> None:
            sleeps.append(delay)
            orch._running = False

        monkeypatch.setattr(asyncio, "sleep", _fake_sleep)

        await orch._run_ops_guard_loop()
        assert sleeps == [5]

    @pytest.mark.asyncio
    async def test_ops_guard_loop_persists_oracle_state(self, monkeypatch) -> None:
        """With canary info, the ops loop persists oracle state and zeroes divergence."""
        orch = _mk_orchestrator_minimal(
            config=SimpleNamespace(REFPRICE_SNAPSHOT_INTERVAL_SECONDS=60)
        )
        orch._running = True

        now = datetime.now(timezone.utc)
        canary = Decimal("123.45")
        pools_used = {"P1", "P2"}
        orch._price_oracle = SimpleNamespace(
            get_canary_with_confidence=MagicMock(
                return_value=(canary, None, "HIGH", pools_used)
            )
        )

        orch.pipeline.set_pipeline_state_value = MagicMock()
        orch._g_divergence = MagicMock()
        orch._c_unavailable = MagicMock()

        async def _fake_to_thread(fn, *args, **kwargs):
            fn(*args, **kwargs)

        monkeypatch.setattr(asyncio, "to_thread", _fake_to_thread)

        async def _fake_sleep(_delay: float) -> None:
            orch._running = False

        monkeypatch.setattr(asyncio, "sleep", _fake_sleep)
        monkeypatch.setattr(
            mod, "datetime", SimpleNamespace(now=lambda tz=None: now, timezone=timezone)
        )

        await orch._run_ops_guard_loop()

        keys = [
            c.args[0] for c in orch.pipeline.set_pipeline_state_value.call_args_list
        ]
        assert "sol_usd_oracle_price" in keys
        assert "sol_usd_oracle_timestamp" in keys
        assert "sol_usd_oracle_confidence" in keys
        assert "sol_usd_oracle_pools_used" in keys
        assert "trading:paused" not in keys
        orch._g_divergence.set.assert_called_with(0.0)
        orch._c_unavailable.inc.assert_not_called()

    @pytest.mark.asyncio
    async def test_ops_guard_loop_no_price_increments_unavailable(
        self, monkeypatch
    ) -> None:
        """When canary info is absent, unavailable counter increments and divergence set to 0."""
        orch = _mk_orchestrator_minimal(
            config=SimpleNamespace(REFPRICE_SNAPSHOT_INTERVAL_SECONDS=60)
        )
        orch._running = True
        orch._price_oracle = SimpleNamespace(
            get_canary_with_confidence=MagicMock(return_value=None)
        )

        orch._c_unavailable = MagicMock()
        orch._g_divergence = MagicMock()

        async def _fake_sleep(_delay: float) -> None:
            orch._running = False

        monkeypatch.setattr(asyncio, "sleep", _fake_sleep)

        await orch._run_ops_guard_loop()

        orch._c_unavailable.inc.assert_called_once_with()
        orch._g_divergence.set.assert_called_with(0.0)

    @pytest.mark.asyncio
    async def test_ops_guard_loop_metric_failure_is_best_effort(
        self, monkeypatch
    ) -> None:
        """Ops-guard metric failures do not force the loop into the error-backoff path."""
        orch = _mk_orchestrator_minimal(
            config=SimpleNamespace(REFPRICE_SNAPSHOT_INTERVAL_SECONDS=60)
        )
        orch._running = True
        orch._price_oracle = SimpleNamespace(
            get_canary_with_confidence=MagicMock(return_value=None)
        )
        orch._c_unavailable = MagicMock()
        orch._c_unavailable.inc.side_effect = RuntimeError("metric down")
        orch._g_divergence = MagicMock()

        monkeypatch.setattr(mod.time, "time", lambda: 100.0)

        sleeps: list[float] = []

        async def _fake_sleep(delay: float) -> None:
            sleeps.append(delay)
            orch._running = False

        monkeypatch.setattr(asyncio, "sleep", _fake_sleep)

        await orch._run_ops_guard_loop()

        assert sleeps == [60.0]
        orch._g_divergence.set.assert_called_with(0.0)

    @pytest.mark.asyncio
    async def test_ops_guard_loop_exception_sleeps_5s(self, monkeypatch) -> None:
        """Ops guard catches exceptions and sleeps 5 seconds."""
        orch = _mk_orchestrator_minimal(
            config=SimpleNamespace(REFPRICE_SNAPSHOT_INTERVAL_SECONDS=60)
        )
        orch._running = True
        orch._price_oracle = SimpleNamespace(
            get_canary_with_confidence=MagicMock(side_effect=RuntimeError("boom"))
        )

        sleeps: list[float] = []

        async def _fake_sleep(delay: float) -> None:
            sleeps.append(delay)
            orch._running = False

        monkeypatch.setattr(asyncio, "sleep", _fake_sleep)

        await orch._run_ops_guard_loop()
        assert sleeps == [5]

    @pytest.mark.asyncio
    async def test_ops_guard_loop_logger_failure_still_sleeps_5s(
        self, monkeypatch
    ) -> None:
        """Ops-guard exception path still backs off if error logging fails."""
        orch = _mk_orchestrator_minimal(
            config=SimpleNamespace(REFPRICE_SNAPSHOT_INTERVAL_SECONDS=60)
        )
        orch._running = True
        orch._price_oracle = SimpleNamespace(
            get_canary_with_confidence=MagicMock(side_effect=RuntimeError("boom"))
        )
        monkeypatch.setattr(
            mod.logger, "error", MagicMock(side_effect=RuntimeError("logger down"))
        )

        sleeps: list[float] = []

        async def _fake_sleep(delay: float) -> None:
            sleeps.append(delay)
            orch._running = False

        monkeypatch.setattr(asyncio, "sleep", _fake_sleep)

        await orch._run_ops_guard_loop()
        assert sleeps == [5]


class TestInitBehavior:
    def test_init_injects_pool_log_mux_into_side_collectors_only(
        self, monkeypatch
    ) -> None:
        """Tx/volume/trader collectors receive the mux, while discovery keeps raw WS."""
        cfg = _mk_config(
            ENABLE_VOLUME_TRACKING=True,
            ENABLE_UNIQUE_TRADERS=True,
            ENABLE_DISCOVERY_RAYDIUM_V4=True,
        )
        pipeline = MagicMock()
        core = MagicMock()
        reaper_dal = MagicMock()

        fake_rpc = MagicMock()

        class _Helius:
            def __init__(self, _cfg):
                self.rpc = fake_rpc

            def get_websocket_url(self):
                return "wss://test"

        class _WS:
            def __init__(self, *, url, config, metrics, on_fatal_disconnect):
                self.url = url
                self.metrics = metrics
                self.on_fatal_disconnect = on_fatal_disconnect

        discovery_ctor = MagicMock(return_value=SimpleNamespace())
        tx_ctor = MagicMock(return_value=SimpleNamespace())
        price_oracle = SimpleNamespace(get_canary_with_confidence=MagicMock())
        price_oracle_ctor = MagicMock(return_value=price_oracle)
        volume_ctor = MagicMock(return_value=SimpleNamespace())
        trader_ctor = MagicMock(return_value=SimpleNamespace())
        mux_instances: list[SimpleNamespace] = []

        def _mux_ctor(underlying, *, metrics=None):
            mux = SimpleNamespace(underlying=underlying, metrics=metrics)
            mux_instances.append(mux)
            return mux

        monkeypatch.setattr(mod, "HeliusClient", _Helius)
        monkeypatch.setattr(mod, "WebSocketConnectionManager", _WS)
        monkeypatch.setattr(mod, "PoolLogMux", _mux_ctor)
        monkeypatch.setattr(mod, "PoolDiscoveryCollector", discovery_ctor)
        monkeypatch.setattr(mod, "TransactionCounter", tx_ctor)
        monkeypatch.setattr(mod, "PriceOracle", price_oracle_ctor)
        monkeypatch.setattr(
            mod, "CycleState", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecoderProbeCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecimalsCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "SlotTracker", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolSnapshotter", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolReaper", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod,
            "PoolLabeller",
            lambda *_args, **_kwargs: SimpleNamespace(
                start=AsyncMock(), stop=AsyncMock()
            ),
        )
        monkeypatch.setattr(
            mod,
            "init_metrics",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("no metrics")),
        )

        vol_mod = types.ModuleType("helios.collectors.volume_collector")
        vol_mod.VolumeCollector = volume_ctor  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "helios.collectors.volume_collector", vol_mod)

        ut_mod = types.ModuleType("helios.collectors.unique_trader_collector")
        ut_mod.UniqueTraderCollector = trader_ctor  # type: ignore[attr-defined]
        monkeypatch.setitem(
            sys.modules, "helios.collectors.unique_trader_collector", ut_mod
        )

        orch = mod.RpcPipelineOrchestrator(cfg, pipeline, core, reaper_dal)

        assert len(mux_instances) == 1
        assert orch._pool_log_mux is mux_instances[0]
        assert tx_ctor.call_args.args[0] is orch._pool_log_mux
        assert volume_ctor.call_args.args[0] is orch._pool_log_mux
        assert trader_ctor.call_args.args[0] is orch._pool_log_mux
        assert discovery_ctor.call_args.args[0] is orch._ws

    def test_init_passes_ws_metrics_to_pool_log_mux(self, monkeypatch) -> None:
        """When websocket metrics are enabled, the same metrics instance is shared with the mux."""
        cfg = _mk_config()
        pipeline = MagicMock()
        core = MagicMock()
        reaper_dal = MagicMock()

        fake_rpc = MagicMock()

        class _Helius:
            def __init__(self, _cfg):
                self.rpc = fake_rpc

            def get_websocket_url(self):
                return "wss://test"

        class _WS:
            def __init__(self, *, url, config, metrics, on_fatal_disconnect):
                self.metrics = metrics
                self.on_fatal_disconnect = on_fatal_disconnect

        tx_ctor = MagicMock(return_value=SimpleNamespace())
        metrics_obj = SimpleNamespace()
        mux_calls: list[tuple[object, object | None]] = []

        def _mux_ctor(underlying, *, metrics=None):
            mux_calls.append((underlying, metrics))
            return SimpleNamespace(underlying=underlying, metrics=metrics)

        monkeypatch.setattr(mod, "HeliusClient", _Helius)
        monkeypatch.setattr(mod, "WebSocketConnectionManager", _WS)
        monkeypatch.setattr(mod, "PoolLogMux", _mux_ctor)
        monkeypatch.setattr(
            mod, "WebSocketMetrics", MagicMock(return_value=metrics_obj)
        )
        monkeypatch.setattr(mod, "TransactionCounter", tx_ctor)
        monkeypatch.setattr(
            mod, "CycleState", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecoderProbeCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecimalsCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "SlotTracker", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolSnapshotter", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolReaper", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod,
            "PoolLabeller",
            lambda *_args, **_kwargs: SimpleNamespace(
                start=AsyncMock(), stop=AsyncMock()
            ),
        )
        monkeypatch.setattr(mod, "init_metrics", MagicMock(return_value=MagicMock()))

        orch = mod.RpcPipelineOrchestrator(cfg, pipeline, core, reaper_dal)

        assert mux_calls == [(orch._ws, metrics_obj)]
        assert tx_ctor.call_args.args[0] is orch._pool_log_mux

    def test_init_injects_one_shared_get_transaction_service_into_side_collectors(
        self, monkeypatch
    ) -> None:
        """Volume and unique-trader collectors share one orchestrator-owned fetcher."""
        cfg = _mk_config(
            ENABLE_VOLUME_TRACKING=True,
            ENABLE_UNIQUE_TRADERS=True,
        )
        pipeline = MagicMock()
        core = MagicMock()
        reaper_dal = MagicMock()

        fake_rpc = MagicMock()

        class _Helius:
            def __init__(self, _cfg):
                self.rpc = fake_rpc

            def get_websocket_url(self):
                return "wss://test"

        class _WS:
            def __init__(self, *, url, config, metrics, on_fatal_disconnect):
                self.url = url
                self.config = config
                self.metrics = metrics
                self.on_fatal_disconnect = on_fatal_disconnect

        tx_ctor = MagicMock(return_value=SimpleNamespace())
        volume_ctor = MagicMock(return_value=SimpleNamespace())
        trader_ctor = MagicMock(return_value=SimpleNamespace())
        shared_fetcher = SimpleNamespace(fetch=AsyncMock(), fetch_many=AsyncMock())
        shared_metrics = SimpleNamespace()

        monkeypatch.setattr(mod, "HeliusClient", _Helius)
        monkeypatch.setattr(mod, "WebSocketConnectionManager", _WS)
        monkeypatch.setattr(
            mod,
            "PoolLogMux",
            lambda underlying, *, metrics=None: SimpleNamespace(
                underlying=underlying, metrics=metrics
            ),
        )
        monkeypatch.setattr(mod, "TransactionCounter", tx_ctor)
        shared_service_ctor = MagicMock(return_value=shared_fetcher)
        monkeypatch.setattr(
            mod,
            "SharedGetTransactionService",
            shared_service_ctor,
        )
        monkeypatch.setattr(
            mod,
            "SharedGetTransactionMetrics",
            MagicMock(return_value=shared_metrics),
        )
        monkeypatch.setattr(mod, "WebSocketMetrics", MagicMock(return_value=None))
        monkeypatch.setattr(
            mod, "CycleState", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecoderProbeCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecimalsCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "SlotTracker", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PriceOracle", MagicMock(return_value=SimpleNamespace())
        )
        monkeypatch.setattr(
            mod, "PoolSnapshotter", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolReaper", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod,
            "PoolLabeller",
            lambda *_args, **_kwargs: SimpleNamespace(
                start=AsyncMock(), stop=AsyncMock()
            ),
        )
        monkeypatch.setattr(mod, "init_metrics", MagicMock(return_value=MagicMock()))

        vol_mod = types.ModuleType("helios.collectors.volume_collector")
        vol_mod.VolumeCollector = volume_ctor  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "helios.collectors.volume_collector", vol_mod)

        ut_mod = types.ModuleType("helios.collectors.unique_trader_collector")
        ut_mod.UniqueTraderCollector = trader_ctor  # type: ignore[attr-defined]
        monkeypatch.setitem(
            sys.modules, "helios.collectors.unique_trader_collector", ut_mod
        )

        orch = mod.RpcPipelineOrchestrator(cfg, pipeline, core, reaper_dal)

        assert orch._shared_get_transaction is shared_fetcher
        assert shared_service_ctor.call_args.kwargs["metrics"] is shared_metrics
        assert tx_ctor.call_args.args[0] is orch._pool_log_mux
        assert "transaction_fetcher" not in tx_ctor.call_args.kwargs
        assert volume_ctor.call_args.kwargs["transaction_fetcher"] is shared_fetcher
        assert trader_ctor.call_args.kwargs["transaction_fetcher"] is shared_fetcher

    def test_init_builds_sharded_pool_log_mux_and_preserves_fatal_callback(
        self, monkeypatch
    ) -> None:
        """Sharded mode keeps discovery on raw WS and routes side collectors through PoolLogMux.from_shards()."""
        cfg = _mk_config(
            ENABLE_VOLUME_TRACKING=True,
            ENABLE_UNIQUE_TRADERS=True,
            ENABLE_DISCOVERY_RAYDIUM_V4=True,
            ENABLE_WS_SIDE_COLLECTOR_SHARDING=True,
            WS_SIDE_COLLECTOR_SHARD_COUNT=2,
            WS_SIDE_COLLECTOR_PHYSICAL_CAP_PER_SHARD=700,
        )
        pipeline = MagicMock()
        core = MagicMock()
        reaper_dal = MagicMock()

        fake_rpc = MagicMock()

        class _Helius:
            def __init__(self, _cfg):
                self.rpc = fake_rpc

            def get_websocket_url(self):
                return "wss://test"

        ws_instances: list[SimpleNamespace] = []

        class _WS:
            def __init__(self, *, url, config, metrics, on_fatal_disconnect):
                instance = SimpleNamespace(
                    url=url,
                    config=config,
                    metrics=metrics,
                    on_fatal_disconnect=on_fatal_disconnect,
                )
                ws_instances.append(instance)
                self.__dict__.update(instance.__dict__)

        discovery_ctor = MagicMock(return_value=SimpleNamespace())
        tx_ctor = MagicMock(return_value=SimpleNamespace())
        price_oracle = SimpleNamespace(get_canary_with_confidence=MagicMock())
        price_oracle_ctor = MagicMock(return_value=price_oracle)
        volume_ctor = MagicMock(return_value=SimpleNamespace())
        trader_ctor = MagicMock(return_value=SimpleNamespace())
        metrics_obj = SimpleNamespace()
        mux_obj = SimpleNamespace(connect=AsyncMock(), close=AsyncMock())
        mux_calls: list[dict[str, object]] = []

        def _from_shards(
            log_clients,
            *,
            physical_log_cap_per_shard,
            program_client=None,
            metrics=None,
            logger_override=None,
        ):
            mux_calls.append(
                {
                    "log_clients": tuple(log_clients),
                    "physical_log_cap_per_shard": physical_log_cap_per_shard,
                    "program_client": program_client,
                    "metrics": metrics,
                    "logger_override": logger_override,
                }
            )
            return mux_obj

        monkeypatch.setattr(mod, "HeliusClient", _Helius)
        monkeypatch.setattr(mod, "WebSocketConnectionManager", _WS)
        monkeypatch.setattr(
            mod, "PoolLogMux", SimpleNamespace(from_shards=_from_shards)
        )
        monkeypatch.setattr(
            mod, "WebSocketMetrics", MagicMock(return_value=metrics_obj)
        )
        monkeypatch.setattr(mod, "TransactionCounter", tx_ctor)
        monkeypatch.setattr(mod, "PoolDiscoveryCollector", discovery_ctor)
        monkeypatch.setattr(mod, "PriceOracle", price_oracle_ctor)
        monkeypatch.setattr(
            mod, "CycleState", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecoderProbeCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecimalsCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "SlotTracker", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolSnapshotter", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolReaper", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod,
            "PoolLabeller",
            lambda *_args, **_kwargs: SimpleNamespace(
                start=AsyncMock(), stop=AsyncMock()
            ),
        )
        monkeypatch.setattr(mod, "init_metrics", MagicMock(return_value=MagicMock()))

        vol_mod = types.ModuleType("helios.collectors.volume_collector")
        vol_mod.VolumeCollector = volume_ctor  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "helios.collectors.volume_collector", vol_mod)

        ut_mod = types.ModuleType("helios.collectors.unique_trader_collector")
        ut_mod.UniqueTraderCollector = trader_ctor  # type: ignore[attr-defined]
        monkeypatch.setitem(
            sys.modules, "helios.collectors.unique_trader_collector", ut_mod
        )

        orch = mod.RpcPipelineOrchestrator(cfg, pipeline, core, reaper_dal)

        assert orch._ws_side_collector_sharding_enabled is True
        assert len(orch._ws_side_collector_shards) == 2
        assert len(ws_instances) == 3
        assert ws_instances[0].metrics is metrics_obj
        assert ws_instances[1].metrics is None
        assert ws_instances[2].metrics is None
        assert mux_calls == [
            {
                "log_clients": tuple(orch._ws_side_collector_shards),
                "physical_log_cap_per_shard": 700,
                "program_client": None,
                "metrics": metrics_obj,
                "logger_override": None,
            }
        ]
        assert orch._pool_log_mux is mux_obj
        assert tx_ctor.call_args.args[0] is mux_obj
        assert volume_ctor.call_args.args[0] is mux_obj
        assert trader_ctor.call_args.args[0] is mux_obj
        assert discovery_ctor.call_args.args[0] is orch._ws

        assert orch._ws_fatal is False
        ws_instances[1].on_fatal_disconnect()
        assert orch._ws_fatal is True

    def test_init_no_discovery_logger_failure_is_best_effort(self, monkeypatch) -> None:
        """The no-discovery startup path still initializes when info logging fails."""
        cfg = _mk_config()
        pipeline = MagicMock()
        core = MagicMock()
        reaper_dal = MagicMock()

        class _Helius:
            def __init__(self, _cfg):
                self.rpc = MagicMock()

            def get_websocket_url(self):
                return "wss://test"

        monkeypatch.setattr(mod, "HeliusClient", _Helius)
        monkeypatch.setattr(
            mod, "WebSocketConnectionManager", lambda **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "CycleState", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecoderProbeCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecimalsCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "SlotTracker", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "TransactionCounter", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolSnapshotter", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolReaper", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod,
            "PoolLabeller",
            lambda *_args, **_kwargs: SimpleNamespace(
                start=AsyncMock(), stop=AsyncMock()
            ),
        )
        monkeypatch.setattr(
            mod,
            "init_metrics",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("no metrics")),
        )
        monkeypatch.setattr(
            mod.logger, "info", MagicMock(side_effect=RuntimeError("logger down"))
        )

        orch = mod.RpcPipelineOrchestrator(cfg, pipeline, core, reaper_dal)

        assert orch._discovery is None

    def test_init_enhanced_discovery_logger_failure_is_best_effort(
        self, monkeypatch
    ) -> None:
        """Enhanced-discovery degraded init still succeeds when warning logging fails."""
        cfg = _mk_config(
            POOL_DISCOVERY_ENABLE=True,
            ENABLE_ENHANCED_DISCOVERY_RAYDIUM_V4=True,
        )
        pipeline = MagicMock()
        core = MagicMock()
        reaper_dal = MagicMock()

        class _Helius:
            def __init__(self, _cfg):
                self.rpc = MagicMock()

            def get_websocket_url(self):
                return "wss://test"

        class _BadEnhanced:
            def __init__(self, *_args, **_kwargs):
                raise RuntimeError("enhanced down")

        monkeypatch.setattr(mod, "HeliusClient", _Helius)
        monkeypatch.setattr(
            mod, "WebSocketConnectionManager", lambda **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "CycleState", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecoderProbeCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecimalsCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "SlotTracker", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "TransactionCounter", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolSnapshotter", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolReaper", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod,
            "PoolLabeller",
            lambda *_args, **_kwargs: SimpleNamespace(
                start=AsyncMock(), stop=AsyncMock()
            ),
        )
        monkeypatch.setattr(
            mod,
            "init_metrics",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("no metrics")),
        )
        monkeypatch.setitem(
            sys.modules,
            "helios.collectors.pool_discovery_enhanced",
            types.SimpleNamespace(EnhancedPoolDiscoveryCollector=_BadEnhanced),
        )
        monkeypatch.setattr(
            mod.logger, "warning", MagicMock(side_effect=RuntimeError("logger down"))
        )

        orch = mod.RpcPipelineOrchestrator(cfg, pipeline, core, reaper_dal)

        assert orch._discovery_enhanced is None

    def test_init_creates_basic_discovery_when_programs_enabled(
        self, monkeypatch
    ) -> None:
        """__init__ wires basic discovery collector when enabled programs exist."""
        cfg = _mk_config(ENABLE_DISCOVERY_RAYDIUM_V4=True)
        pipeline = MagicMock()
        core = MagicMock()
        reaper_dal = MagicMock()

        fake_rpc = MagicMock()

        class _Helius:
            def __init__(self, _cfg):
                self.rpc = fake_rpc

            def get_websocket_url(self):
                return "wss://test"

        class _WS:
            def __init__(self, *, url, config, metrics, on_fatal_disconnect):
                self.url = url
                self.on_fatal_disconnect = on_fatal_disconnect

        discovery_ctor = MagicMock(return_value=SimpleNamespace())

        monkeypatch.setattr(mod, "HeliusClient", _Helius)
        monkeypatch.setattr(mod, "WebSocketConnectionManager", _WS)
        monkeypatch.setattr(
            mod, "CycleState", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecoderProbeCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecimalsCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "SlotTracker", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "TransactionCounter", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolSnapshotter", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolReaper", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod,
            "PoolLabeller",
            lambda *_args, **_kwargs: SimpleNamespace(
                start=AsyncMock(), stop=AsyncMock()
            ),
        )
        monkeypatch.setattr(mod, "PoolDiscoveryCollector", discovery_ctor)
        monkeypatch.setattr(
            mod,
            "init_metrics",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("no metrics")),
        )

        orch = mod.RpcPipelineOrchestrator(cfg, pipeline, core, reaper_dal)
        assert orch._discovery is not None
        discovery_ctor.assert_called_once()
        args = discovery_ctor.call_args.args
        assert args[3] == [mod.RAYDIUM_V4_PROGRAM_DEFAULT]

        # Fatal callback wiring should flip flag when invoked.
        assert orch._ws_fatal is False
        orch._ws.on_fatal_disconnect()
        assert orch._ws_fatal is True

    def test_init_disables_basic_discovery_when_no_programs(self, monkeypatch) -> None:
        """__init__ sets discovery=None when no discovery programs are enabled."""
        cfg = _mk_config()
        pipeline = MagicMock()
        core = MagicMock()
        reaper_dal = MagicMock()

        class _Helius:
            def __init__(self, _cfg):
                self.rpc = MagicMock()

            def get_websocket_url(self):
                return "wss://test"

        monkeypatch.setattr(mod, "HeliusClient", _Helius)
        monkeypatch.setattr(
            mod, "WebSocketConnectionManager", lambda **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "CycleState", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecoderProbeCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecimalsCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "SlotTracker", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "TransactionCounter", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolSnapshotter", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolReaper", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod,
            "PoolLabeller",
            lambda *_args, **_kwargs: SimpleNamespace(
                start=AsyncMock(), stop=AsyncMock()
            ),
        )
        monkeypatch.setattr(
            mod,
            "init_metrics",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("no metrics")),
        )

        orch = mod.RpcPipelineOrchestrator(cfg, pipeline, core, reaper_dal)
        assert orch._discovery is None

    def test_init_volume_tracking_disabled_still_creates_price_oracle(
        self, monkeypatch
    ) -> None:
        """When ENABLE_VOLUME_TRACKING=False, __init__ still creates a PriceOracle best-effort."""
        cfg = _mk_config(ENABLE_VOLUME_TRACKING=False)
        pipeline = MagicMock()
        core = MagicMock()
        reaper_dal = MagicMock()

        class _Helius:
            def __init__(self, _cfg):
                self.rpc = MagicMock()

            def get_websocket_url(self):
                return "wss://test"

        price_oracle_ctor = MagicMock(
            return_value=SimpleNamespace(get_canary_with_confidence=MagicMock())
        )

        monkeypatch.setattr(mod, "HeliusClient", _Helius)
        monkeypatch.setattr(
            mod, "WebSocketConnectionManager", lambda **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "CycleState", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecoderProbeCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecimalsCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "SlotTracker", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "TransactionCounter", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolSnapshotter", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolReaper", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod,
            "PoolLabeller",
            lambda *_args, **_kwargs: SimpleNamespace(
                start=AsyncMock(), stop=AsyncMock()
            ),
        )
        monkeypatch.setattr(mod, "PriceOracle", price_oracle_ctor)
        monkeypatch.setattr(
            mod,
            "init_metrics",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("no metrics")),
        )

        orch = mod.RpcPipelineOrchestrator(cfg, pipeline, core, reaper_dal)
        assert orch._price_oracle is not None
        price_oracle_ctor.assert_called_once()

    def test_init_volume_and_unique_traders_enabled_with_ctor_failures(
        self, monkeypatch
    ) -> None:
        """If VolumeCollector/UniqueTraderCollector init fails, __init__ degrades gracefully."""
        cfg = _mk_config(ENABLE_VOLUME_TRACKING=True, ENABLE_UNIQUE_TRADERS=True)
        pipeline = MagicMock()
        core = MagicMock()
        reaper_dal = MagicMock()

        class _Helius:
            def __init__(self, _cfg):
                self.rpc = MagicMock()

            def get_websocket_url(self):
                return "wss://test"

        monkeypatch.setattr(mod, "HeliusClient", _Helius)
        monkeypatch.setattr(
            mod, "WebSocketConnectionManager", lambda **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "CycleState", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecoderProbeCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecimalsCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "SlotTracker", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "TransactionCounter", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolSnapshotter", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolReaper", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod,
            "PoolLabeller",
            lambda *_args, **_kwargs: SimpleNamespace(
                start=AsyncMock(), stop=AsyncMock()
            ),
        )

        price_oracle_ctor = MagicMock(
            return_value=SimpleNamespace(get_canary_with_confidence=MagicMock())
        )
        monkeypatch.setattr(mod, "PriceOracle", price_oracle_ctor)
        monkeypatch.setattr(
            mod,
            "init_metrics",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("no metrics")),
        )

        # Inject dummy collector modules so the in-function imports resolve.
        vol_mod = types.ModuleType("helios.collectors.volume_collector")

        class _VolCollector:
            def __init__(self, *_args, **_kwargs):
                raise RuntimeError("init failed")

        vol_mod.VolumeCollector = _VolCollector  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "helios.collectors.volume_collector", vol_mod)

        ut_mod = types.ModuleType("helios.collectors.unique_trader_collector")

        class _UTCollector:
            def __init__(self, *_args, **_kwargs):
                raise RuntimeError("init failed")

        ut_mod.UniqueTraderCollector = _UTCollector  # type: ignore[attr-defined]
        monkeypatch.setitem(
            sys.modules, "helios.collectors.unique_trader_collector", ut_mod
        )

        orch = mod.RpcPipelineOrchestrator(cfg, pipeline, core, reaper_dal)
        # PriceOracle should exist despite collector init failures.
        assert orch._price_oracle is not None
        # Unique traders should fall back to None on ctor failure.
        assert orch._unique_traders is None

    def test_init_metrics_success_path_sets_ops_metrics(self, monkeypatch) -> None:
        """When init_metrics works, ops gauges/counters are created."""
        cfg = _mk_config(ENABLE_DISCOVERY_RAYDIUM_V4=True)
        pipeline = MagicMock()
        core = MagicMock()
        reaper_dal = MagicMock()

        class _Helius:
            def __init__(self, _cfg):
                self.rpc = MagicMock()

            def get_websocket_url(self):
                return "wss://test"

        class _WS:
            def __init__(self, **_kwargs):
                pass

        fac = SimpleNamespace(
            mk_gauge=MagicMock(return_value=MagicMock()),
            mk_counter=MagicMock(return_value=MagicMock()),
        )

        monkeypatch.setattr(mod, "HeliusClient", _Helius)
        monkeypatch.setattr(mod, "WebSocketConnectionManager", _WS)
        monkeypatch.setattr(mod, "WebSocketMetrics", MagicMock())
        monkeypatch.setattr(
            mod, "CycleState", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecoderProbeCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecimalsCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "SlotTracker", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "TransactionCounter", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolSnapshotter", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolReaper", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod,
            "PoolLabeller",
            lambda *_args, **_kwargs: SimpleNamespace(
                start=AsyncMock(), stop=AsyncMock()
            ),
        )
        monkeypatch.setattr(
            mod, "PoolDiscoveryCollector", MagicMock(return_value=SimpleNamespace())
        )
        monkeypatch.setattr(mod, "init_metrics", MagicMock(return_value=fac))

        orch = mod.RpcPipelineOrchestrator(cfg, pipeline, core, reaper_dal)
        assert orch._g_divergence is not None
        assert orch._c_unavailable is not None

    @staticmethod
    def _stub_init_collaborators(monkeypatch, init_metrics: MagicMock) -> None:
        """Replace I/O-bound collaborators so ``__init__`` runs in isolation."""

        class _Helius:
            def __init__(self, _cfg):
                self.rpc = MagicMock()

            def get_websocket_url(self):
                return "wss://test"

        class _WS:
            def __init__(self, **_kwargs):
                pass

        monkeypatch.setattr(mod, "HeliusClient", _Helius)
        monkeypatch.setattr(mod, "WebSocketConnectionManager", _WS)
        monkeypatch.setattr(mod, "WebSocketMetrics", MagicMock())
        for name in (
            "CycleState",
            "DecoderProbeCache",
            "DecimalsCache",
            "SlotTracker",
            "TransactionCounter",
            "PoolSnapshotter",
            "PoolReaper",
        ):
            monkeypatch.setattr(mod, name, lambda *_args, **_kwargs: SimpleNamespace())
        monkeypatch.setattr(
            mod,
            "PoolLabeller",
            lambda *_args, **_kwargs: SimpleNamespace(
                start=AsyncMock(), stop=AsyncMock()
            ),
        )
        monkeypatch.setattr(
            mod, "PoolDiscoveryCollector", MagicMock(return_value=SimpleNamespace())
        )
        monkeypatch.setattr(mod, "init_metrics", init_metrics)

    def test_init_attaches_rpc_metrics_factory_to_db_core(self, monkeypatch) -> None:
        """The rpc metrics factory is attached to DbCore so DAL counters emit."""
        fac = SimpleNamespace(
            mk_gauge=MagicMock(return_value=MagicMock()),
            mk_counter=MagicMock(return_value=MagicMock()),
        )
        self._stub_init_collaborators(monkeypatch, MagicMock(return_value=fac))
        core = MagicMock()

        mod.RpcPipelineOrchestrator(
            _mk_config(ENABLE_DISCOVERY_RAYDIUM_V4=True),
            MagicMock(),
            core,
            MagicMock(),
        )

        core.set_metrics.assert_called_once_with(fac)

    def test_init_leaves_db_core_metrics_unset_without_factory(
        self, monkeypatch
    ) -> None:
        """If the rpc metrics factory cannot be built, DbCore gets no metrics."""
        self._stub_init_collaborators(
            monkeypatch, MagicMock(side_effect=RuntimeError("metrics down"))
        )
        core = MagicMock()

        mod.RpcPipelineOrchestrator(
            _mk_config(ENABLE_DISCOVERY_RAYDIUM_V4=True),
            MagicMock(),
            core,
            MagicMock(),
        )

        core.set_metrics.assert_not_called()

    def test_init_db_core_metrics_attach_failure_is_best_effort(
        self, monkeypatch
    ) -> None:
        """A DbCore that rejects metrics does not stop orchestrator construction."""
        fac = SimpleNamespace(
            mk_gauge=MagicMock(return_value=MagicMock()),
            mk_counter=MagicMock(return_value=MagicMock()),
        )
        self._stub_init_collaborators(monkeypatch, MagicMock(return_value=fac))
        core = MagicMock()
        core.set_metrics.side_effect = RuntimeError("no metrics here")

        orch = mod.RpcPipelineOrchestrator(
            _mk_config(ENABLE_DISCOVERY_RAYDIUM_V4=True),
            MagicMock(),
            core,
            MagicMock(),
        )

        core.set_metrics.assert_called_once_with(fac)
        assert orch.core is core

    def test_init_metrics_disabled_bootstrap_keeps_rpc_metrics_unexported(
        self, monkeypatch
    ) -> None:
        """Disabled bootstrap pre-seeds rpc/token_age/oracle factories as no-op."""
        cfg = _mk_config(ENABLE_DISCOVERY_RAYDIUM_V4=True)
        cfg.METRICS_ENABLED = False
        pipeline = MagicMock()
        core = MagicMock()
        reaper_dal = MagicMock()
        registry = CollectorRegistry()
        init_calls: list[tuple[str, bool | None]] = []

        class _Helius:
            def __init__(self, _cfg):
                self.rpc = MagicMock()

            def get_websocket_url(self):
                return "wss://test"

        class _WS:
            def __init__(self, **_kwargs):
                pass

        def _init_metrics(service_name: str, enabled: bool | None = None):
            init_calls.append((service_name, enabled))
            return metrics_base.init_metrics(service_name, enabled=enabled)

        monkeypatch.setattr(metrics_base, "REGISTRY", registry)
        _reset_metrics_base_state()
        monkeypatch.setattr(mod, "HeliusClient", _Helius)
        monkeypatch.setattr(mod, "WebSocketConnectionManager", _WS)
        monkeypatch.setattr(mod, "WebSocketMetrics", MagicMock())
        monkeypatch.setattr(mod, "SharedGetTransactionMetrics", MagicMock())
        monkeypatch.setattr(
            mod,
            "SharedGetTransactionService",
            lambda *_args, **_kwargs: SimpleNamespace(),
        )
        monkeypatch.setattr(
            mod, "CycleState", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecoderProbeCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecimalsCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "SlotTracker", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "TransactionCounter", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolSnapshotter", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolReaper", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod,
            "PoolLabeller",
            lambda *_args, **_kwargs: SimpleNamespace(
                start=AsyncMock(), stop=AsyncMock()
            ),
        )
        monkeypatch.setattr(
            mod, "PoolDiscoveryCollector", MagicMock(return_value=SimpleNamespace())
        )
        monkeypatch.setattr(
            mod, "PriceOracle", MagicMock(return_value=SimpleNamespace())
        )
        monkeypatch.setattr(mod, "init_metrics", _init_metrics)

        orch = mod.RpcPipelineOrchestrator(cfg, pipeline, core, reaper_dal)
        orch._g_divergence.set(0.0)
        orch._c_unavailable.inc()

        assert init_calls[:3] == [
            ("rpc", False),
            ("token_age", False),
            ("sol_usd_oracle", False),
        ]
        assert ("rpc", None) in init_calls[3:]
        assert orch._g_divergence is not None
        assert orch._c_unavailable is not None
        assert generate_latest(registry).decode() == ""

        _reset_metrics_base_state()

    def test_init_enhanced_discovery_enabled_constructs_collector_and_warns_on_dedup(
        self, monkeypatch, caplog
    ) -> None:
        """Enhanced discovery is initialized when enabled and warns if basic discovery overlaps."""
        cfg = _mk_config(
            POOL_DISCOVERY_ENABLE=True,
            ENABLE_ENHANCED_DISCOVERY_RAYDIUM_V4=True,
            ENABLE_DISCOVERY_RAYDIUM_V4=True,
        )
        pipeline = MagicMock()
        core = MagicMock()
        reaper_dal = MagicMock()

        class _Helius:
            def __init__(self, _cfg):
                self.rpc = MagicMock()

            def get_websocket_url(self):
                return "wss://test"

        monkeypatch.setattr(mod, "HeliusClient", _Helius)
        monkeypatch.setattr(
            mod, "WebSocketConnectionManager", lambda **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "CycleState", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecoderProbeCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "DecimalsCache", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "SlotTracker", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "TransactionCounter", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolSnapshotter", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod, "PoolReaper", lambda *_args, **_kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            mod,
            "PoolLabeller",
            lambda *_args, **_kwargs: SimpleNamespace(
                start=AsyncMock(), stop=AsyncMock()
            ),
        )

        # Make init_metrics succeed so startup log block doesn't get swallowed.
        fac = SimpleNamespace(
            mk_gauge=MagicMock(return_value=MagicMock()),
            mk_counter=MagicMock(return_value=MagicMock()),
        )
        monkeypatch.setattr(mod, "init_metrics", MagicMock(return_value=fac))

        # Inject enhanced discovery collector module for the in-function import.
        enh_mod = types.ModuleType("helios.collectors.pool_discovery_enhanced")

        class _Enhanced:
            def __init__(self, *_args, **_kwargs):
                pass

        enh_mod.EnhancedPoolDiscoveryCollector = _Enhanced  # type: ignore[attr-defined]
        monkeypatch.setitem(
            sys.modules, "helios.collectors.pool_discovery_enhanced", enh_mod
        )

        orch = mod.RpcPipelineOrchestrator(cfg, pipeline, core, reaper_dal)
        assert orch._discovery_enhanced is not None
        assert "Both Enhanced and basic discovery enabled for Raydium V4" in caplog.text


class TestBackgroundLoops:
    @pytest.mark.asyncio
    async def test_run_lifecycle_processor_computes_skip_set(self, monkeypatch) -> None:
        """_run_lifecycle_processor builds skip set from reference pools and passes it to _run_lifecycle_once()."""
        cfg = SimpleNamespace(LIFECYCLE_INTERVAL_SECONDS=0)
        orch = _mk_orchestrator_minimal(config=cfg)
        orch._running = True
        orch.pipeline.get_pools_by_status = MagicMock(
            return_value=[
                {"pool_address": "A", "is_reference_pool": False},
                {"pool_address": "REF", "is_reference_pool": True},
            ]
        )

        async def _once(*, skip_addrs):
            assert skip_addrs == {"REF"}
            orch._running = False

        orch._run_lifecycle_once = AsyncMock(side_effect=_once)
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())

        await orch._run_lifecycle_processor()
        orch._run_lifecycle_once.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_run_lifecycle_processor_handles_pool_fetch_error(
        self, monkeypatch
    ) -> None:
        """If pool fetch fails, _run_lifecycle_processor falls back to an empty skip set."""
        cfg = SimpleNamespace(LIFECYCLE_INTERVAL_SECONDS=0)
        orch = _mk_orchestrator_minimal(config=cfg)
        orch._running = True
        orch.pipeline.get_pools_by_status = MagicMock(
            side_effect=RuntimeError("db down")
        )

        async def _once(*, skip_addrs):
            assert skip_addrs == set()
            orch._running = False

        orch._run_lifecycle_once = AsyncMock(side_effect=_once)
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())

        await orch._run_lifecycle_processor()
        orch._run_lifecycle_once.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_run_reaper_loop_breaks_on_cancelled_error(self, monkeypatch) -> None:
        """_run_reaper_loop exits cleanly on CancelledError."""
        cfg = SimpleNamespace(REAPER_INTERVAL_SECONDS=0)
        orch = _mk_orchestrator_minimal(config=cfg)
        orch._running = True
        orch._reaper.execute_cycle.side_effect = asyncio.CancelledError()

        sleep = AsyncMock()
        monkeypatch.setattr(asyncio, "sleep", sleep)

        await orch._run_reaper_loop()
        sleep.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_reaper_loop_logs_and_sleeps_on_exception(
        self, monkeypatch
    ) -> None:
        """_run_reaper_loop sleeps for interval after errors."""
        cfg = SimpleNamespace(REAPER_INTERVAL_SECONDS=7)
        orch = _mk_orchestrator_minimal(config=cfg)
        orch._running = True
        orch._reaper.execute_cycle.side_effect = RuntimeError("boom")

        async def _sleep(delay: float) -> None:
            assert delay == 7
            orch._running = False

        monkeypatch.setattr(asyncio, "sleep", _sleep)

        await orch._run_reaper_loop()

    @pytest.mark.asyncio
    async def test_run_reaper_loop_logger_failure_still_sleeps_on_exception(
        self, monkeypatch
    ) -> None:
        """Reaper loop still sleeps for the configured interval if error logging fails."""
        cfg = SimpleNamespace(REAPER_INTERVAL_SECONDS=7)
        orch = _mk_orchestrator_minimal(config=cfg)
        orch._running = True
        orch._reaper.execute_cycle.side_effect = RuntimeError("boom")
        monkeypatch.setattr(
            mod.logger, "error", MagicMock(side_effect=RuntimeError("logger down"))
        )

        sleeps: list[float] = []

        async def _sleep(delay: float) -> None:
            sleeps.append(delay)
            orch._running = False

        monkeypatch.setattr(asyncio, "sleep", _sleep)

        await orch._run_reaper_loop()

        assert sleeps == [7]

    @pytest.mark.asyncio
    async def test_run_lifecycle_processor_logs_errors_from_run_lifecycle_once(
        self, monkeypatch, caplog
    ) -> None:
        """Errors from _run_lifecycle_once are caught/logged and the loop keeps going."""
        cfg = SimpleNamespace(LIFECYCLE_INTERVAL_SECONDS=0)
        orch = _mk_orchestrator_minimal(config=cfg)
        orch._running = True
        orch.pipeline.get_pools_by_status = MagicMock(return_value=[])
        orch._run_lifecycle_once = AsyncMock(side_effect=RuntimeError("boom"))

        async def _sleep(_delay: float) -> None:
            orch._running = False

        monkeypatch.setattr(asyncio, "sleep", _sleep)

        await orch._run_lifecycle_processor()
        assert "Lifecycle processor error" in caplog.text

    @pytest.mark.asyncio
    async def test_run_lifecycle_processor_logger_failure_still_sleeps(
        self, monkeypatch
    ) -> None:
        """Lifecycle processor still sleeps and continues when error logging fails."""
        cfg = SimpleNamespace(LIFECYCLE_INTERVAL_SECONDS=0)
        orch = _mk_orchestrator_minimal(config=cfg)
        orch._running = True
        orch.pipeline.get_pools_by_status = MagicMock(return_value=[])
        orch._run_lifecycle_once = AsyncMock(side_effect=RuntimeError("boom"))
        monkeypatch.setattr(
            mod.logger, "error", MagicMock(side_effect=RuntimeError("logger down"))
        )

        sleeps: list[float] = []

        async def _sleep(delay: float) -> None:
            sleeps.append(delay)
            orch._running = False

        monkeypatch.setattr(asyncio, "sleep", _sleep)

        await orch._run_lifecycle_processor()

        assert sleeps == [0]
