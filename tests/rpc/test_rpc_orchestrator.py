from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from helios.orchestrator.rpc_pipeline_orchestrator import RpcPipelineOrchestrator
from helios.config import AppConfig
from helios.constants import WSOL_MINT_ADDRESS
from helios.database.core import DbCore
from helios.database.pipeline import PipelineDataAccess


@pytest.mark.asyncio
async def test_orchestrator_creation_smoke(monkeypatch, mock_reaper_dal):
    """Test that orchestrator can be created and key components initialized."""
    # Make config provider=helius to avoid SOLSCAN key requirement
    monkeypatch.setenv("PIPELINE_PROVIDER", "helius")
    # Disable all discovery and pool monitoring to avoid WS connections
    monkeypatch.setenv("POOL_DISCOVERY_ENABLE", "false")
    monkeypatch.setenv("ENABLE_DISCOVERY_RAYDIUM_V4", "false")
    monkeypatch.setenv("ENABLE_ENHANCED_DISCOVERY_RAYDIUM_V4", "false")
    monkeypatch.setenv("ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CLMM", "false")
    monkeypatch.setenv("ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CPMM", "false")
    monkeypatch.setenv("ENABLE_ENHANCED_DISCOVERY_PUMPSWAP_AMM", "false")
    monkeypatch.setenv("ENABLE_ENHANCED_DISCOVERY_METEORA_DAMM_V2", "false")
    monkeypatch.setenv("ENABLE_VOLUME_TRACKING", "false")
    monkeypatch.setenv("ENABLE_UNIQUE_TRADERS", "false")

    cfg = AppConfig()

    # Create mock DbCore and PipelineDataAccess
    mock_db_core = MagicMock(spec=DbCore)
    mock_pipeline = MagicMock(spec=PipelineDataAccess)

    # Mock the methods that orchestrator uses
    mock_pipeline.get_pools_by_status.return_value = [
        {
            "pool_address": "poolX",
            "program_id": "prog",
            "token1_address": "base_m",
            "token1_account": "base_v",
            "token2_address": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",  # USDC
            "token2_account": "quote_v",
            "status": "ACTIVE",
        }
    ]
    mock_pipeline.store_pool_timeseries_batch.return_value = True

    # Should not raise on creation
    orch = RpcPipelineOrchestrator(cfg, mock_pipeline, mock_db_core, mock_reaper_dal)

    # Verify key components were created
    assert orch._rpc is not None
    assert orch._slots is not None
    assert orch._tx is not None
    assert orch._ws is not None

    # Verify collectors are disabled as configured
    assert orch._volume_collector is None  # Disabled by ENABLE_VOLUME_TRACKING=false
    assert orch._unique_traders is None  # Disabled by ENABLE_UNIQUE_TRADERS=false
    # Note: _discovery may still be created due to default ENABLE_DISCOVERY_RAYDIUM_V4=true
    assert (
        orch._discovery_enhanced is None
    )  # No enhanced discovery when POOL_DISCOVERY_ENABLE=false


def test_validate_and_append_program_skips_disabled_and_invalid(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Program list composition rejects invalid IDs and respects enable flags."""
    orch = RpcPipelineOrchestrator.__new__(RpcPipelineOrchestrator)

    programs: list[str] = []
    orch._validate_and_append_program(
        programs, enabled=False, program_id="bad", name="X"
    )
    assert programs == []

    with caplog.at_level("WARNING"):
        orch._validate_and_append_program(
            programs, enabled=True, program_id="not-base58", name="X"
        )
    assert programs == []
    assert any("Invalid X program ID" in rec.message for rec in caplog.records)

    orch._validate_and_append_program(
        programs, enabled=True, program_id=WSOL_MINT_ADDRESS, name="WSOL"
    )
    assert programs == [WSOL_MINT_ADDRESS]


@pytest.mark.asyncio
async def test_start_starts_collectors_and_ops_guard_when_reference_pool_present(
    monkeypatch, mock_reaper_dal, reset_prometheus_registry
) -> None:
    """Startup sequence starts collectors and schedules ops-guard when reference pool exists."""
    monkeypatch.setenv("PIPELINE_PROVIDER", "helius")
    monkeypatch.setenv("ENABLE_VOLUME_TRACKING", "false")
    monkeypatch.setenv("ENABLE_UNIQUE_TRADERS", "false")
    monkeypatch.setenv("POOL_DISCOVERY_ENABLE", "false")

    cfg = AppConfig()
    cfg.ENABLE_LIFECYCLE_PROCESSOR = False
    cfg.REAPER_ENABLED = False
    cfg.LABELLER_ENABLED = False
    cfg.ENABLE_SOL_USD_CANARY = True
    cfg.POOL_DISCOVERY_ENABLE = False
    cfg.ENABLE_DISCOVERY_RAYDIUM_V4 = False
    cfg.ENABLE_ENHANCED_DISCOVERY_RAYDIUM_V4 = False

    mock_db_core = MagicMock(spec=DbCore)
    mock_pipeline = MagicMock(spec=PipelineDataAccess)
    mock_pipeline.get_pools_by_status.return_value = [
        {
            "pool_address": "RefPool1111111111111111111111111111111111111",
            "program_id": "Prog111111111111111111111111111111111111111",
            "token1_address": "Token11111111111111111111111111111111111111",
            "token1_account": "Acc111111111111111111111111111111111111111",
            "token2_address": "Token22222222222222222222222222222222222222",
            "token2_account": "Acc222222222222222222222222222222222222222",
            "status": "ACTIVE",
            "is_reference_pool": True,
        }
    ]

    orch = RpcPipelineOrchestrator(cfg, mock_pipeline, mock_db_core, mock_reaper_dal)
    orch._discovery_enhanced = None

    orch._helius = MagicMock(__aenter__=AsyncMock(return_value=None))
    orch._ws.connect = AsyncMock(return_value=None)
    orch._ws.close = AsyncMock(return_value=None)
    # With WS side-collector sharding enabled by default, the mux owns its own
    # shard connection managers (not orch._ws); stub the mux boundary so start()
    # does not attempt real WebSocket connections.
    orch._pool_log_mux.connect = AsyncMock(return_value=None)
    orch._pool_log_mux.close = AsyncMock(return_value=None)
    orch._slots.initialize = AsyncMock(return_value=None)
    orch._tx.start = AsyncMock(return_value=None)
    orch._tx.stop = AsyncMock(return_value=None)
    orch._cycle_state.initialize = AsyncMock(return_value=None)
    orch._cycle_state.persist_if_needed = AsyncMock(return_value=None)
    orch._build_pipeline = MagicMock(return_value=MagicMock())

    orch._labeller = MagicMock()
    orch._labeller.start = AsyncMock(return_value=None)
    orch._labeller.stop = AsyncMock(return_value=None)

    orch._discovery = MagicMock()
    orch._discovery.start = AsyncMock(return_value=None)
    orch._discovery.stop = AsyncMock(return_value=None)

    created_coros: list[object] = []

    def fake_create_task(coro):  # noqa: ANN001
        created_coros.append(coro)
        coro.close()
        return MagicMock(cancel=MagicMock())

    with patch("asyncio.create_task", side_effect=fake_create_task):
        await orch.start()

    assert orch._running is True
    assert orch._reference_pool is not None
    assert any(
        getattr(c, "cr_code", None) and c.cr_code.co_name == "_run_ops_guard_loop"
        for c in created_coros
    )
    orch._discovery.start.assert_awaited_once()


@pytest.mark.asyncio
async def test_stop_cancels_tasks_and_stops_collectors(
    monkeypatch, mock_reaper_dal, reset_prometheus_registry
) -> None:
    """Stop is best-effort and shuts down all running components."""
    monkeypatch.setenv("PIPELINE_PROVIDER", "helius")
    monkeypatch.setenv("ENABLE_VOLUME_TRACKING", "false")
    monkeypatch.setenv("ENABLE_UNIQUE_TRADERS", "false")
    monkeypatch.setenv("POOL_DISCOVERY_ENABLE", "false")

    cfg = AppConfig()
    cfg.ENABLE_LIFECYCLE_PROCESSOR = False
    cfg.REAPER_ENABLED = False
    cfg.LABELLER_ENABLED = False
    cfg.POOL_DISCOVERY_ENABLE = False
    cfg.ENABLE_DISCOVERY_RAYDIUM_V4 = False
    cfg.ENABLE_ENHANCED_DISCOVERY_RAYDIUM_V4 = False

    mock_db_core = MagicMock(spec=DbCore)
    mock_pipeline = MagicMock(spec=PipelineDataAccess)
    orch = RpcPipelineOrchestrator(cfg, mock_pipeline, mock_db_core, mock_reaper_dal)

    orch._tx.stop = AsyncMock(return_value=None)
    orch._ws.close = AsyncMock(return_value=None)
    orch._helius.close = AsyncMock(return_value=None)
    orch._cycle_state.persist_if_needed = AsyncMock(return_value=None)

    orch._discovery = MagicMock()
    orch._discovery.stop = AsyncMock(return_value=None)
    orch._discovery_enhanced = MagicMock()
    orch._discovery_enhanced.stop = AsyncMock(return_value=None)

    orch._labeller = MagicMock()
    orch._labeller.stop = AsyncMock(return_value=None)

    orch._lifecycle_task = MagicMock(cancel=MagicMock())
    orch._reaper_task = MagicMock(cancel=MagicMock())
    orch._ops_guard_task = MagicMock(cancel=MagicMock())

    await orch.stop()

    orch._lifecycle_task.cancel.assert_called_once()
    orch._reaper_task.cancel.assert_called_once()
    orch._ops_guard_task.cancel.assert_called_once()
    orch._tx.stop.assert_awaited_once()
    orch._discovery.stop.assert_awaited_once()
    orch._discovery_enhanced.stop.assert_awaited_once()
    orch._ws.close.assert_awaited_once()
    orch._helius.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_start_with_retry_retries_and_sleeps_backoff(monkeypatch) -> None:
    """Retry wrapper calls stop after failure and retries with exponential backoff."""
    orch = RpcPipelineOrchestrator.__new__(RpcPipelineOrchestrator)
    orch.start = AsyncMock(side_effect=[RuntimeError("boom"), None])  # type: ignore[assignment]
    orch.stop = AsyncMock(return_value=None)  # type: ignore[assignment]

    with patch("asyncio.sleep", new=AsyncMock(return_value=None)) as slp:
        await orch._start_with_retry(max_attempts=2)  # type: ignore[attr-defined]

    assert orch.start.await_count == 2
    orch.stop.assert_awaited()
    slp.assert_awaited()


@pytest.mark.asyncio
async def test_run_executes_pipeline_and_calls_stop(monkeypatch) -> None:
    """Run loop executes pipeline once then stops when `_running` becomes false."""
    orch = RpcPipelineOrchestrator.__new__(RpcPipelineOrchestrator)
    orch._ws_fatal = False
    orch._running = True
    orch._cycle_state = MagicMock(current=123)
    orch._pipeline = MagicMock()
    orch._pipeline.execute = AsyncMock(return_value=None)
    orch._start_with_retry = AsyncMock(return_value=None)  # type: ignore[assignment]
    orch.stop = AsyncMock(return_value=None)  # type: ignore[assignment]

    sleeps = {"n": 0}

    async def fake_sleep(_sec: float) -> None:
        sleeps["n"] += 1
        if sleeps["n"] >= 2:
            orch._running = False

    with (
        patch(
            "helios.orchestrator.rpc_pipeline_orchestrator.seconds_until_next_boundary",
            return_value=0.0,
        ),
        patch("asyncio.sleep", new=fake_sleep),
    ):
        await orch.run()  # type: ignore[attr-defined]

    orch._pipeline.execute.assert_awaited_once()
    ctx = orch._pipeline.execute.await_args.args[0]
    assert ctx.cycle_index == 123 and ctx.ws_fatal is False
    orch.stop.assert_awaited_once()
