"""
Integration tests for TradingWorker run-loop gates.

These tests cover safety gates that operate outside of Phase 1/2/3 batch logic:
- Global pause gate (SafetyGatekeeper)
- SOL fee-buffer gate (multi-currency safety)
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest

from helios.database.trading import TradingDataAccess
from helios.trading.engine import DecisionAndRiskEngine
from helios.trading.logger import ExecutedTradesLogger
from helios.trading.metrics import TradingMetricsManager
from helios.trading.registry import OpenPositionRegistry
from helios.trading.worker import TradingWorker

pytestmark = pytest.mark.integration


class _Cfg:
    TRADING_ENABLED = True
    SECURITY_CHECK_ENABLED = False
    ENABLE_SOL_INPUT = False
    SOLANA_RPC_ENDPOINTS = ["https://rpc.invalid"]

    # Fee buffer knobs (used only when ENABLE_SOL_INPUT is True)
    SOL_MIN_FEE_BUFFER_LAMPORTS = 1_000

    # Minimal risk knobs (unused in these tests but required for engine init)
    MIN_RESERVE_CAPITAL_USD = 0
    MIN_TRADE_SIZE_USD = 10
    MAX_TRADE_SIZE_USD = 100
    FIXED_TRADE_SIZE_USD = 0
    RISK_PCT = 0
    MIN_LIQ_USD = 1000
    SKIP_LIQUIDITY_FRESHNESS_CHECK = False


def _make_worker(mock_db_core: Any, config: _Cfg) -> TradingWorker:
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    bankroll = MagicMock()
    bankroll.get_available_capital = AsyncMock(return_value=1000)

    executor = MagicMock()
    registry = create_autospec(OpenPositionRegistry, instance=True, spec_set=True)
    trade_logger = create_autospec(ExecutedTradesLogger, instance=True, spec_set=True)
    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
    metrics.increment_system_halt = AsyncMock(return_value=None)
    metrics.increment_critical_errors = AsyncMock(return_value=None)

    engine = DecisionAndRiskEngine(trading_dao, bankroll, config)

    worker = TradingWorker(
        config,
        mock_db_core,
        engine,
        executor,
        registry,
        bankroll,
        trade_logger,
        price_oracle=None,
        metrics=metrics,
        shutdown_event=asyncio.Event(),
        wallet_cache=None,
    )
    worker.db = trading_dao
    return worker


@pytest.mark.asyncio
async def test_run_loop_skips_processing_when_paused(
    mock_db_core: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When global pause is active, the worker does not process batches."""
    import helios.trading.worker as worker_module

    monkeypatch.setattr(worker_module, "TRADING_WORKER_SLEEP_EMPTY_BATCH", 0.01)

    cfg = _Cfg()
    worker = _make_worker(mock_db_core, cfg)
    worker._reconcile_stuck_reservations_on_startup = AsyncMock(return_value=0)  # type: ignore[method-assign]
    worker.safety.is_trading_paused = AsyncMock(return_value=True)  # type: ignore[method-assign]
    worker._process_batch = AsyncMock(return_value=0)  # type: ignore[method-assign]

    async def stop_soon() -> None:
        await asyncio.sleep(0.03)
        worker.shutdown_event.set()

    await asyncio.gather(worker.run(), stop_soon())

    worker._process_batch.assert_not_awaited()
    worker.safety.is_trading_paused.assert_awaited()


@pytest.mark.asyncio
async def test_run_loop_halts_on_fee_buffer_breach(
    mock_db_core: Any,
) -> None:
    """Fee-buffer breach halts new entries and records a system_halt metric."""
    cfg = _Cfg()
    cfg.ENABLE_SOL_INPUT = True

    worker = _make_worker(mock_db_core, cfg)
    worker._reconcile_stuck_reservations_on_startup = AsyncMock(return_value=0)  # type: ignore[method-assign]
    worker.safety.is_trading_paused = AsyncMock(return_value=False)  # type: ignore[method-assign]
    worker._process_batch = AsyncMock(return_value=0)  # type: ignore[method-assign]

    wallet_cache = MagicMock()
    wallet_cache.get_sol_balance = AsyncMock(return_value=0)
    wallet_cache.get_fresh_sol_balance = AsyncMock(return_value=0)
    worker.wallet_cache = wallet_cache

    await worker.run()

    worker._process_batch.assert_not_awaited()
    worker.metrics.increment_system_halt.assert_awaited_once_with(
        reason="FEE_BUFFER_BREACH"
    )
