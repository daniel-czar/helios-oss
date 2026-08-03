"""Integration test covering the full USD1 lifecycle across WS2 seams."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, create_autospec

import pytest

from helios.constants import USDC_MINT_ADDRESS, USD1_MINT_ADDRESS, WSOL_MINT_ADDRESS
from helios.database.trading import TradingDataAccess
from helios.trading.engine import DecisionAndRiskEngine
from helios.trading.logger import ExecutedTradesLogger
from helios.trading.metrics import TradingMetricsManager
from helios.trading.registry import OpenPositionRegistry
from helios.trading.result_types import (
    PositionCreated,
    ReservationCommitted,
    ReservationCreated,
    ReservationRolledBack,
)
from helios.trading.tasks.monitor import PriceMonitorTask
from helios.trading.wallet import WalletBalanceSnapshot
from helios.trading.worker import TradingWorker

pytestmark = pytest.mark.integration


class _LifecycleConfig:
    TRADING_DRY_RUN = False
    TRADING_ENABLED = True
    SECURITY_CHECK_ENABLED = False
    ENABLE_SOL_INPUT = False
    ENABLE_USD1_SETTLEMENT = True
    ENABLED_STABLE_SETTLEMENT_MINTS = (
        USDC_MINT_ADDRESS,
        USD1_MINT_ADDRESS,
    )
    ENABLED_STABLE_BUCKET_SHARES = {
        USDC_MINT_ADDRESS: Decimal("0.5"),
        USD1_MINT_ADDRESS: Decimal("0.5"),
    }
    USDC_SHARE_STABLE_BUCKET = Decimal("0.5")
    USD1_SHARE_STABLE_BUCKET = Decimal("0.5")
    SWAP_PROVIDER = "direct"
    SOLANA_RPC_ENDPOINTS = ["https://rpc.invalid"]
    SOL_TRADE_PRICE_MAX_AGE_SECONDS = 300
    SOL_MIN_FEE_BUFFER_LAMPORTS = 50_000_000
    MIN_STABLECOIN_OPERATIONAL_FLOOR_USD = Decimal("0")

    MIN_RESERVE_CAPITAL_USD = Decimal("50")
    MIN_TRADE_SIZE_USD = Decimal("10")
    MAX_TRADE_SIZE_USD = Decimal("100")
    FIXED_TRADE_SIZE_USD = Decimal("0")
    RISK_PCT = Decimal("0.10")

    MIN_LIQ_USD = Decimal("1000")
    SKIP_LIQUIDITY_FRESHNESS_CHECK = False

    TARGET_SOL_ALLOCATION_PCT = Decimal("0.50")
    REBALANCE_DRIFT_THRESHOLD_PCT = Decimal("0.20")
    REBALANCE_MAX_AMOUNT_USD = Decimal("500.00")
    REBALANCE_MIN_AMOUNT_USD = Decimal("10.00")
    REBALANCE_CHECK_INTERVAL_SECONDS = 3600
    REBALANCE_FAILURE_BACKOFF_SECONDS = 1800


def _async_cm(session_obj: object | None = None) -> MagicMock:
    session = session_obj if session_obj is not None else MagicMock(name="session")
    # Reconciliation awaits session.execute() for per-row SAVEPOINT management;
    # a plain MagicMock.execute is not awaitable, so stub it as async.
    if isinstance(session, MagicMock):
        session.execute = AsyncMock(return_value=None)
    cm = MagicMock(name="async_cm")
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=None)
    return cm


def _make_prediction(*, pool_address: str) -> dict[str, Any]:
    return {
        "pool_address": pool_address,
        "main_token_address": "token_usd1_lifecycle",
        "quote_mint": USD1_MINT_ADDRESS,
        "program_id": "prog_usd1_lifecycle",
        "ts_utc": datetime.now(timezone.utc),
        "buy_prediction_set": [1],
        "buy_probability": 0.9,
        "entry_liquidity_usd": 5000.0,
    }


def _make_trading_dao(*, predictions: list[dict[str, Any]]) -> TradingDataAccess:
    dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    dao.get_and_lock_unprocessed_predictions = AsyncMock(return_value=predictions)
    dao.get_pool_liquidity_age_seconds = AsyncMock(return_value=None)
    dao.mark_predictions_skipped = AsyncMock(return_value=None)
    dao.get_recent_positions_for_pool = AsyncMock(return_value=[])
    dao.get_latest_liquidity_with_timestamp = AsyncMock(
        return_value={
            "liquidity_usd": Decimal("5000"),
            "timestamp": datetime.now(timezone.utc),
        }
    )
    dao.create_execution_intent = AsyncMock(return_value=None)
    dao.get_unreconciled_intents_for_claim = AsyncMock(return_value=[])
    dao.get_unreconciled_intents_for_scope = AsyncMock(return_value=[])
    dao.get_unreconciled_rail_locks = AsyncMock(
        return_value={
            USDC_MINT_ADDRESS: Decimal("0"),
            USD1_MINT_ADDRESS: Decimal("0"),
        }
    )
    dao.has_unreconciled_maintenance_lock = AsyncMock(return_value=False)
    dao.update_pending_tx_sig = AsyncMock(return_value=None)
    dao.update_intent_tx_signature = AsyncMock(return_value=None)
    dao.update_intent_executed = AsyncMock(return_value=None)
    dao.update_intent_reconciled = AsyncMock(return_value=None)
    dao.update_intent_failed = AsyncMock(return_value=None)
    dao.get_pending_reservation_id_for_pool = AsyncMock(return_value=None)
    dao.update_security_result = AsyncMock(return_value=None)
    dao.set_pipeline_boost_flag = AsyncMock(return_value=None)
    dao.mark_prediction_blocked = AsyncMock(return_value=None)
    dao.clear_claims_and_mark_processed = AsyncMock(return_value=None)
    dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)
    dao.clear_claim_after_reservation_rollback = AsyncMock(return_value=None)
    dao.insert_open_position = AsyncMock(return_value=PositionCreated(position_id=901))
    dao.update_position_status = AsyncMock(return_value=True)
    dao.extend_pipeline_boost_flag = AsyncMock(return_value=None)
    dao.clear_pipeline_boost_flag = AsyncMock(return_value=None)
    dao.get_pending_reservations_without_positions = AsyncMock(return_value=[])
    return dao


def _make_worker(
    *,
    config: _LifecycleConfig,
    dao: TradingDataAccess,
    db_core: Any,
    wallet_cache: Any,
    executor_buy: AsyncMock,
    price_oracle: Any,
) -> tuple[TradingWorker, OpenPositionRegistry, Any, Any, Any]:
    bankroll = MagicMock()
    bankroll.get_available_capital = AsyncMock(return_value=Decimal("1000"))
    bankroll.reserve_capital_atomic = AsyncMock(
        return_value=ReservationCreated(
            reservation_id=1,
            amount_usd=Decimal("100.00"),
        )
    )
    bankroll.commit_reservation = AsyncMock(
        return_value=ReservationCommitted(new_balance=Decimal("900.00"))
    )
    bankroll.rollback_reservation = AsyncMock(
        return_value=ReservationRolledBack(reservation_id=1)
    )

    executor = MagicMock()
    executor.buy = executor_buy

    registry = OpenPositionRegistry(trading=dao, config=config)

    trade_logger = create_autospec(ExecutedTradesLogger, instance=True, spec_set=True)
    trade_logger.log_buy = AsyncMock(return_value=None)
    trade_logger.log_sell = AsyncMock(return_value=None)

    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
    metrics.increment_sniffer_blocked = AsyncMock(return_value=None)
    metrics.increment_executor_errors = AsyncMock(return_value=None)
    metrics.increment_critical_errors = AsyncMock(return_value=None)
    metrics.increment_sniffer_errors = AsyncMock(return_value=None)
    metrics.increment_sniffer_checks = AsyncMock(return_value=None)
    metrics.increment_trade_skip = AsyncMock(return_value=None)
    metrics.increment_rebalance_triggered = AsyncMock(return_value=None)
    metrics.increment_rebalance_skip = AsyncMock(return_value=None)
    metrics.increment_maintenance_swap = AsyncMock(return_value=None)
    metrics.increment_recovery_outcome = AsyncMock(return_value=None)

    engine = DecisionAndRiskEngine(dao, bankroll, config)
    worker = TradingWorker(
        config,
        db_core,
        engine,
        executor,
        registry,
        bankroll,
        trade_logger,
        price_oracle=price_oracle,
        metrics=metrics,
        wallet_cache=wallet_cache,
    )

    worker.db = dao
    worker.processor.db = dao
    worker.reconciliation_handler.db = dao
    worker.wallet_cache = wallet_cache
    worker.processor.wallet_cache = wallet_cache
    worker.recovery_manager.db = dao

    return worker, registry, trade_logger, metrics, bankroll


@pytest.mark.asyncio
async def test_usd1_lifecycle_end_to_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """USD1 should persist through BUY, EXIT, maintenance rebalance, and restart recovery."""
    config = _LifecycleConfig()
    prediction = _make_prediction(pool_address="pool_usd1_lifecycle")
    dao = _make_trading_dao(predictions=[prediction])

    db_core = MagicMock()
    db_core.transaction_session.side_effect = lambda: _async_cm(
        MagicMock(name="lifecycle_session")
    )
    db_core._execute_query_async = AsyncMock(
        return_value={
            "program_id": "prog_usd1_lifecycle",
            "quote_mint": USDC_MINT_ADDRESS,
        }
    )

    wallet_cache = MagicMock()
    wallet_cache.get_fresh_balances = AsyncMock(
        return_value=WalletBalanceSnapshot(
            sol_lamports=3_000_000_000,
            stable_balances_lamports={
                USDC_MINT_ADDRESS: 1_000_000_000,
                USD1_MINT_ADDRESS: 1_000_000_000,
            },
        )
    )
    wallet_cache.invalidate = MagicMock()

    price_oracle = MagicMock()
    price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50.00"))

    executor_buy = AsyncMock(
        return_value={
            "tx_sig": "TX_USD1_LIFECYCLE_BUY",
            "price_usd": Decimal("1.25"),
            "qty_out": Decimal("80"),
            "qty_in": Decimal("100"),
            "fee_lamports": 5000,
            "input_mint": USD1_MINT_ADDRESS,
            "output_mint": prediction["main_token_address"],
            "slippage_bps": 25,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    worker, registry, trade_logger, metrics, bankroll = _make_worker(
        config=config,
        dao=dao,
        db_core=db_core,
        wallet_cache=wallet_cache,
        executor_buy=executor_buy,
        price_oracle=price_oracle,
    )

    processed = await worker._process_batch()

    assert processed == 1
    executor_buy.assert_awaited_once_with(
        input_mint=USD1_MINT_ADDRESS,
        output_mint=prediction["main_token_address"],
        qty_usd=ANY,
        slippage_bps=ANY,
        attempt=ANY,
        pool_address="pool_usd1_lifecycle",
        program_id="prog_usd1_lifecycle",
        tx_sig_hook=ANY,
    )
    assert (
        dao.create_execution_intent.await_args.kwargs["settlement_mint"]
        == USD1_MINT_ADDRESS
    )
    assert dao.insert_open_position.await_args.kwargs["settlement_mint"] == (
        USD1_MINT_ADDRESS
    )
    logged_buy = trade_logger.log_buy.await_args.args[0]
    assert logged_buy["input_mint"] == USD1_MINT_ADDRESS
    assert logged_buy["output_mint"] == prediction["main_token_address"]

    monitor_executor = MagicMock()
    monitor_executor.rpc_client = MagicMock()
    monitor_executor._decimals_cache = MagicMock()
    monitor_executor._decimals_cache.get_or_fetch = AsyncMock(return_value=6)
    monitor = PriceMonitorTask(
        config,
        db_core,
        registry,
        monitor_executor,
        trade_logger,
        metrics,
    )
    monitor.db = dao
    monitor.execution_handler = MagicMock()
    monitor.execution_handler.execute_sell = AsyncMock(
        return_value={
            "tx_sig": "TX_USD1_LIFECYCLE_SELL",
            "qty_in": "80.0",
            "qty_out": "99.0",
            "fee_lamports": 7000,
            "price_usd": "1.2375",
        }
    )

    dao.update_position_status.reset_mock()
    position = {
        "id": 901,
        "pool_address": "pool_usd1_lifecycle",
        "token_mint_address": prediction["main_token_address"],
        "entry_qty": "80.0",
        "settlement_mint": USD1_MINT_ADDRESS,
    }

    sell_ok = await monitor._execute_sell(position, "lifecycle_exit")

    assert sell_ok is True
    monitor.execution_handler.execute_sell.assert_awaited_once_with(
        input_mint=prediction["main_token_address"],
        output_mint=USD1_MINT_ADDRESS,
        qty_lamports=80_000_000,
        context_id="Pos_901",
        pool_address="pool_usd1_lifecycle",
        program_id="prog_usd1_lifecycle",
    )
    dao.update_position_status.assert_awaited_once_with(901, "SOLD", session=ANY)

    dao.create_execution_intent.reset_mock()
    dao.update_intent_tx_signature.reset_mock()
    dao.update_intent_executed.reset_mock()
    dao.update_intent_reconciled.reset_mock()
    wallet_cache.get_fresh_balances.return_value = WalletBalanceSnapshot(
        sol_lamports=8_000_000_000,
        stable_balances_lamports={
            USDC_MINT_ADDRESS: 300_000_000,
            USD1_MINT_ADDRESS: 100_000_000,
        },
    )
    dao.get_unreconciled_rail_locks.return_value = {
        USDC_MINT_ADDRESS: Decimal("0"),
        USD1_MINT_ADDRESS: Decimal("0"),
        WSOL_MINT_ADDRESS: Decimal("0"),
    }

    async def _maintenance_buy(**kwargs: Any) -> dict[str, str]:
        await kwargs["tx_sig_hook"]("TX_USD1_LIFECYCLE_MAINT")
        return {"tx_sig": "TX_USD1_LIFECYCLE_MAINT"}

    worker.execution_handler.execute_maintenance_buy = AsyncMock(
        side_effect=_maintenance_buy
    )
    worker._last_rebalance_check = datetime.now(timezone.utc)
    worker._next_rebalance_eligible_at = datetime.now(timezone.utc)

    await worker._check_and_rebalance()

    dao.create_execution_intent.assert_awaited_once()
    maintenance_intent = dao.create_execution_intent.await_args.kwargs
    assert maintenance_intent["intent_scope"] == "maintenance"
    assert maintenance_intent["settlement_mint"] == USDC_MINT_ADDRESS
    worker.execution_handler.execute_maintenance_buy.assert_awaited_once_with(
        input_mint=USDC_MINT_ADDRESS,
        output_mint=USD1_MINT_ADDRESS,
        qty_usd=Decimal("100.00"),
        context_id="maintenance:USDC_TO_USD1",
        tx_sig_hook=ANY,
    )
    dao.update_intent_reconciled.assert_awaited_once_with(ANY, ANY)

    dao.get_pending_reservations_without_positions.return_value = [
        {
            "id": 12,
            "prediction_pool_address": "pool_usd1_lifecycle",
            "pending_tx_sig": "REAL_SIG_STARTUP_USD1",
        }
    ]
    dao.get_unreconciled_intents_for_claim.return_value = [
        {
            "intent_id": "intent_startup_usd1",
            "pool_address": "pool_usd1_lifecycle",
            "token_address": prediction["main_token_address"],
            "amount_usd": Decimal("25.00"),
            "settlement_mint": USD1_MINT_ADDRESS,
            "tx_signature": None,
            "created_at": datetime.now(timezone.utc),
        }
    ]
    dao.update_intent_executed.reset_mock()

    class _FakeRpc:
        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)

        async def get_signature_statuses(self, _sigs: list[str]) -> SimpleNamespace:
            return SimpleNamespace(
                value=[SimpleNamespace(err=None, confirmation_status="confirmed")]
            )

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )
    worker.recovery_manager._reconstruct_position_from_intent = AsyncMock(  # type: ignore[method-assign]
        return_value=True
    )

    startup_result = await worker._reconcile_stuck_reservations_on_startup()

    assert startup_result == 0
    dao.update_intent_executed.assert_awaited_once_with(
        "intent_startup_usd1",
        "REAL_SIG_STARTUP_USD1",
    )
    reconstructed_intent = (
        worker.recovery_manager._reconstruct_position_from_intent.await_args.args[0]
    )  # type: ignore[attr-defined]
    assert reconstructed_intent["settlement_mint"] == USD1_MINT_ADDRESS
    bankroll.rollback_reservation.assert_not_awaited()
