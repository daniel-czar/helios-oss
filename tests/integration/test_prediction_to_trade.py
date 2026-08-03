"""
Integration tests for the trading entry flow: prediction claim -> decision -> execution -> reconciliation.

These tests intentionally mock external I/O (DB/RPC) but exercise the real orchestration across:
- `TradingWorker` (Phase 1 claim + orchestration)
- `DecisionAndRiskEngine` (risk gates)
- `EntryProcessor` (Phase 2 decide/screen/reserve/execute)
- `ReconciliationHandler` (Phase 3 reconcile/log/boost/claim clearing)
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, create_autospec, patch

import pytest
from solders.pubkey import Pubkey
from solana.rpc.async_api import AsyncClient

from helios.constants import (
    INTENT_RECONCILIATION_TIMEOUT_SECONDS,
    LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS,
    OPEN_POSITION_STATE_FLOOR_ENABLED,
    PREDICTION_FRESHNESS_THRESHOLD_SECONDS,
    USDC_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)
from helios.database.trading import TradingDataAccess
from helios.trading.engine import DecisionAndRiskEngine
from helios.trading.executor import PermanentProgramError, SlippageOnchainError
from helios.trading.logger import ExecutedTradesLogger
from helios.trading.metrics import TradingMetricsManager
from helios.trading.price_oracle import SolUsdQuote
from helios.trading.recovery.manager import BuyReconstructionResult
from helios.trading.registry import OpenPositionRegistry
from helios.trading.result_types import (
    PositionCreateFailed,
    PositionCreated,
    PositionExists,
    ReservationCommitted,
    ReservationCreated,
    ReservationRolledBack,
    SettlementBooked,
    SettlementFailed,
)
from helios.trading.wallet import WalletBalanceCache, WalletBalanceSnapshot
from helios.trading.worker import TradingWorker

pytestmark = pytest.mark.integration


class _StubConfig:
    # Entry flow controls
    TRADING_DRY_RUN = False
    SECURITY_CHECK_ENABLED = False
    ENABLE_SOL_INPUT = False
    ENABLE_USD1_SETTLEMENT = False
    ENABLED_STABLE_SETTLEMENT_MINTS = (USDC_MINT_ADDRESS,)
    SOLANA_RPC_ENDPOINTS: list[str] = []
    SOL_TRADE_PRICE_MAX_AGE_SECONDS = 300
    SOL_MIN_FEE_BUFFER_LAMPORTS = 50_000_000
    MIN_STABLECOIN_OPERATIONAL_FLOOR_USD = Decimal("0")

    # Risk/sizing knobs
    MIN_RESERVE_CAPITAL_USD = Decimal("50")
    MIN_TRADE_SIZE_USD = Decimal("10")
    MAX_TRADE_SIZE_USD = Decimal("100")
    FIXED_TRADE_SIZE_USD = Decimal("0")
    RISK_PCT = Decimal("0.10")

    # Engine gates
    MIN_LIQ_USD = Decimal("1000")
    SKIP_LIQUIDITY_FRESHNESS_CHECK = False


def _balance_resp(lamports: int) -> SimpleNamespace:
    return SimpleNamespace(value=lamports)


def _token_balance_resp(lamports: int) -> SimpleNamespace:
    return SimpleNamespace(value=SimpleNamespace(amount=str(lamports)))


def _make_prediction(*, pool_address: str, ts_utc: datetime) -> dict[str, Any]:
    return {
        "pool_address": pool_address,
        "main_token_address": "token_xyz",
        "ts_utc": ts_utc,
        "buy_prediction_set": [1],
        "buy_probability": 0.9,
        "entry_liquidity_usd": 5000.0,
        # The entry processor fails closed when quote_mint
        # is missing. Default to USDC for the legacy integration fixtures so
        # the stable-rail identity is explicit rather than implicit.
        "quote_mint": USDC_MINT_ADDRESS,
    }


def _sol_quote(
    *,
    price: Decimal = Decimal("50"),
    age_seconds: float = 0.0,
) -> SolUsdQuote:
    timestamp = datetime.now(timezone.utc) - timedelta(seconds=age_seconds)
    return SolUsdQuote(
        price=price,
        timestamp=timestamp,
        confidence="HIGH",
        pools_used=("P1", "P2"),
        source="db_committee_snapshots",
        source_age_seconds=age_seconds,
        cache_age_seconds=0.0,
    )


def _make_trading_dao(*, predictions: list[dict[str, Any]]) -> TradingDataAccess:
    dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)

    # Phase 1: claim + stale override
    dao.get_and_lock_unprocessed_predictions.return_value = predictions
    dao.get_pool_liquidity_age_seconds.return_value = None
    dao.mark_predictions_skipped.return_value = None

    # Engine checks
    dao.get_recent_positions_for_pool.return_value = []
    dao.get_latest_liquidity_with_timestamp.return_value = {
        "liquidity_usd": Decimal("5000"),
        "timestamp": datetime.now(timezone.utc),
    }

    # Phase 2: intent/receipt persistence
    dao.create_execution_intent.return_value = None
    dao.get_unreconciled_intents_for_claim.return_value = []
    dao.get_unreconciled_rail_locks.return_value = {USDC_MINT_ADDRESS: Decimal("0")}
    dao.has_unreconciled_maintenance_lock.return_value = False
    dao.update_pending_tx_sig.return_value = None
    dao.update_intent_executed.return_value = None
    dao.update_intent_failed.return_value = None
    dao.get_pending_reservation_id_for_pool.return_value = None

    async def _get_recovery_intents(pool_address: str) -> list[dict[str, Any]]:
        return await dao.get_unreconciled_intents_for_claim(pool_address)

    dao.get_recovery_intents_for_claim.side_effect = _get_recovery_intents

    # Phase 3: reconciliation mutations
    dao.update_security_result.return_value = None
    dao.set_pipeline_boost_flag.return_value = None
    dao.mark_prediction_blocked.return_value = None
    dao.clear_claims_and_mark_processed.return_value = None
    dao.clear_claims_and_mark_failed.return_value = None
    dao.clear_claim_after_reservation_rollback.return_value = None

    return dao


def _make_worker(
    *,
    config: _StubConfig,
    db_core: Any,
    trading_dao: TradingDataAccess,
    executor_buy: AsyncMock,
) -> tuple[TradingWorker, TradingDataAccess, Any, Any, Any]:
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

    engine = DecisionAndRiskEngine(trading_dao, bankroll, config)

    executor = MagicMock()
    executor.buy = executor_buy

    registry = create_autospec(OpenPositionRegistry, instance=True, spec_set=True)
    registry.create_position.return_value = PositionCreated(position_id=42)

    trade_logger = create_autospec(ExecutedTradesLogger, instance=True, spec_set=True)
    trade_logger.log_buy.return_value = None
    # Reconciliation and recovery pass fee-inclusive cost via
    # this helper. Default to echoing the reserved amount so integration
    # tests that don't explicitly exercise fee folding keep working.
    trade_logger.compute_buy_actual_cost_usd = AsyncMock(
        side_effect=lambda _receipt, reserved_amount_usd: reserved_amount_usd
    )

    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
    metrics.increment_sniffer_blocked.return_value = None
    metrics.increment_executor_errors.return_value = None
    metrics.increment_critical_errors.return_value = None
    metrics.increment_sniffer_errors.return_value = None
    metrics.increment_sniffer_checks.return_value = None
    metrics.increment_trade_skip.return_value = None

    worker = TradingWorker(
        config,
        db_core,
        engine,
        executor,
        registry,
        bankroll,
        trade_logger,
        price_oracle=None,
        metrics=metrics,
    )

    # Override DAL instances created inside worker components so we can assert behavior.
    worker.db = trading_dao
    worker.processor.db = trading_dao
    worker.reconciliation_handler.db = trading_dao

    wallet_cache = MagicMock()
    wallet_cache.get_fresh_balances = AsyncMock(
        return_value=WalletBalanceSnapshot(
            sol_lamports=3_000_000_000,
            stable_balances_lamports={
                USDC_MINT_ADDRESS: 10_000_000_000,
                USD1_MINT_ADDRESS: 10_000_000_000,
            },
        )
    )
    wallet_cache.invalidate = MagicMock()
    worker.wallet_cache = wallet_cache
    worker.processor.wallet_cache = wallet_cache

    return worker, trading_dao, bankroll, registry, trade_logger


@pytest.mark.asyncio
async def test_process_batch_success_executes_and_reconciles(mock_db_core: Any) -> None:
    """Happy path: one prediction is claimed, executed, and reconciled."""
    cfg = _StubConfig()
    pred = _make_prediction(pool_address="pool_ok", ts_utc=datetime.now(timezone.utc))
    dao = _make_trading_dao(predictions=[pred])

    executor_buy = AsyncMock(
        return_value={
            "tx_sig": "TX_OK",
            "price_usd": Decimal("1.25"),
            "qty_out": Decimal("40"),
            "qty_in": Decimal("50"),
            "fee_lamports": 5000,
            "slippage_bps": 50,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    worker, _, bankroll, registry, trade_logger = _make_worker(
        config=cfg, db_core=mock_db_core, trading_dao=dao, executor_buy=executor_buy
    )

    processed = await worker._process_batch()

    assert processed == 1
    executor_buy.assert_awaited_once()
    registry.create_position.assert_awaited()
    trade_logger.log_buy.assert_awaited()
    bankroll.commit_reservation.assert_awaited()
    dao.update_intent_executed.assert_awaited()
    if OPEN_POSITION_STATE_FLOOR_ENABLED:
        dao.set_pipeline_boost_flag.assert_awaited()
    dao.clear_claims_and_mark_processed.assert_awaited()


@pytest.mark.asyncio
async def test_process_batch_usd1_quoted_success_uses_matching_settlement_rail(
    mock_db_core: Any,
) -> None:
    """USD1-quoted BUYs should route on USD1 and persist that settlement rail."""
    cfg = _StubConfig()
    cfg.ENABLE_USD1_SETTLEMENT = True
    cfg.ENABLED_STABLE_SETTLEMENT_MINTS = (
        USDC_MINT_ADDRESS,
        USD1_MINT_ADDRESS,
    )

    pred = _make_prediction(
        pool_address="pool_usd1_ok",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["quote_mint"] = USD1_MINT_ADDRESS
    pred["program_id"] = "prog_usd1"
    dao = _make_trading_dao(predictions=[pred])
    dao.get_unreconciled_rail_locks.return_value = {
        USDC_MINT_ADDRESS: Decimal("0"),
        USD1_MINT_ADDRESS: Decimal("0"),
    }

    executor_buy = AsyncMock(
        return_value={
            "tx_sig": "TX_USD1_OK",
            "price_usd": Decimal("1.25"),
            "qty_out": Decimal("80"),
            "qty_in": Decimal("100"),
            "fee_lamports": 5000,
            "input_mint": USD1_MINT_ADDRESS,
            "output_mint": "token_xyz",
            "slippage_bps": 50,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    worker, _, bankroll, registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=executor_buy,
    )

    wallet_cache = MagicMock()
    wallet_cache.get_fresh_balances = AsyncMock(
        return_value=WalletBalanceSnapshot(
            sol_lamports=3_000_000_000,
            stable_balances_lamports={
                USDC_MINT_ADDRESS: 10_000_000_000,
                USD1_MINT_ADDRESS: 10_000_000_000,
            },
        )
    )
    wallet_cache.invalidate = MagicMock()
    worker.wallet_cache = wallet_cache
    worker.processor.wallet_cache = wallet_cache

    processed = await worker._process_batch()

    assert processed == 1
    executor_buy.assert_awaited_once_with(
        input_mint=USD1_MINT_ADDRESS,
        output_mint="token_xyz",
        qty_usd=ANY,
        slippage_bps=ANY,
        attempt=ANY,
        pool_address="pool_usd1_ok",
        program_id="prog_usd1",
        tx_sig_hook=ANY,
    )
    dao.create_execution_intent.assert_awaited_once()
    assert (
        dao.create_execution_intent.await_args.kwargs["settlement_mint"]
        == USD1_MINT_ADDRESS
    )
    registry.create_position.assert_awaited_once()
    assert (
        registry.create_position.await_args.kwargs["settlement_mint"]
        == USD1_MINT_ADDRESS
    )
    trade_logger.log_buy.assert_awaited_once()
    bankroll.commit_reservation.assert_awaited_once()
    wallet_cache.invalidate.assert_called_once()


@pytest.mark.asyncio
async def test_process_batch_usd1_quoted_fails_closed_when_spendable_inventory_is_insufficient(
    mock_db_core: Any,
) -> None:
    """USD1 BUYs should skip without inline conversion when spendable USD1 is insufficient."""
    cfg = _StubConfig()
    cfg.ENABLE_USD1_SETTLEMENT = True
    cfg.ENABLED_STABLE_SETTLEMENT_MINTS = (
        USDC_MINT_ADDRESS,
        USD1_MINT_ADDRESS,
    )
    cfg.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD = Decimal("0.5")

    pred = _make_prediction(
        pool_address="pool_usd1_low_inventory",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["quote_mint"] = USD1_MINT_ADDRESS
    pred["program_id"] = "prog_usd1"
    dao = _make_trading_dao(predictions=[pred])
    dao.get_unreconciled_rail_locks.return_value = {
        USDC_MINT_ADDRESS: Decimal("0"),
        USD1_MINT_ADDRESS: Decimal("100"),
    }

    executor_buy = AsyncMock()
    worker, _, bankroll, registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=executor_buy,
    )

    wallet_cache = MagicMock()
    wallet_cache.get_fresh_balances = AsyncMock(
        return_value=WalletBalanceSnapshot(
            sol_lamports=3_000_000_000,
            stable_balances_lamports={
                USDC_MINT_ADDRESS: 10_000_000_000,
                USD1_MINT_ADDRESS: 100_000_000,
            },
        )
    )
    wallet_cache.invalidate = MagicMock()
    worker.wallet_cache = wallet_cache
    worker.processor.wallet_cache = wallet_cache

    processed = await worker._process_batch()

    assert processed == 1
    executor_buy.assert_not_awaited()
    dao.create_execution_intent.assert_awaited_once()
    assert (
        dao.create_execution_intent.await_args.kwargs["settlement_mint"]
        == USD1_MINT_ADDRESS
    )
    dao.update_intent_failed.assert_awaited_once_with(ANY)
    registry.create_position.assert_not_awaited()
    trade_logger.log_buy.assert_not_awaited()
    bankroll.rollback_reservation.assert_awaited_once()
    dao.clear_claims_and_mark_failed.assert_awaited_once()
    worker.metrics.increment_trade_skip.assert_awaited_once_with(
        side="BUY",
        quote="USD1",
        reason="INSUFFICIENT_USD1_SPENDABLE_INVENTORY",
    )


@pytest.mark.asyncio
async def test_process_batch_real_logger_metric_failure_still_reconciles_success(
    mock_db_core: Any,
) -> None:
    """A BUY logger success-metric failure should not poison a completed reconciliation."""
    cfg = _StubConfig()
    pred = _make_prediction(
        pool_address="pool_buy_metric_logger",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["main_token_address"] = "token_buy_metric_logger"
    dao = _make_trading_dao(predictions=[pred])
    dao.insert_executed_trade = AsyncMock(return_value=1)

    executor_buy = AsyncMock(
        return_value={
            "tx_sig": "TX_BUY_METRIC_FAIL",
            "price_usd": Decimal("1.25"),
            "qty_out": Decimal("40"),
            "qty_in": Decimal("50"),
            "fee_lamports": 5000,
            "slippage_bps": 50,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    worker, _, bankroll, registry, _trade_logger = _make_worker(
        config=cfg, db_core=mock_db_core, trading_dao=dao, executor_buy=executor_buy
    )
    price_oracle = MagicMock()
    price_oracle.lamports_to_usd = AsyncMock(return_value=Decimal("0.001"))
    worker.metrics.increment_buys_executed = AsyncMock(
        side_effect=RuntimeError("metric down")
    )
    worker.trade_logger = ExecutedTradesLogger(
        cfg, dao, bankroll, price_oracle, worker.metrics
    )
    worker.reconciliation_handler.trade_logger = worker.trade_logger

    with patch(
        "helios.trading.logger.send_telegram_notification",
        new_callable=AsyncMock,
        return_value=True,
    ):
        processed = await worker._process_batch()

    assert processed == 1
    executor_buy.assert_awaited_once()
    registry.create_position.assert_awaited_once()
    dao.insert_executed_trade.assert_awaited_once()
    bankroll.commit_reservation.assert_awaited_once()
    dao.clear_claims_and_mark_processed.assert_awaited_once()


@pytest.mark.asyncio
async def test_process_batch_mixed_outcomes_reconcile_independently(
    mock_db_core: Any,
) -> None:
    """A mixed batch should reconcile each pool according to its own outcome."""
    cfg = _StubConfig()
    success_pred = _make_prediction(
        pool_address="pool_success",
        ts_utc=datetime.now(timezone.utc),
    )
    success_pred["main_token_address"] = "token_success"

    blocked_pred = _make_prediction(
        pool_address="pool_blocked",
        ts_utc=datetime.now(timezone.utc),
    )
    blocked_pred["main_token_address"] = "token_blocked"

    skipped_pred = _make_prediction(
        pool_address="pool_skip",
        ts_utc=datetime.now(timezone.utc),
    )
    skipped_pred["main_token_address"] = "token_skip"
    skipped_pred["buy_prediction_set"] = [0]

    critical_pred = _make_prediction(
        pool_address="pool_critical",
        ts_utc=datetime.now(timezone.utc),
    )
    critical_pred["main_token_address"] = "token_boom"

    dao = _make_trading_dao(
        predictions=[success_pred, blocked_pred, skipped_pred, critical_pred]
    )

    executor_buy = AsyncMock(
        return_value={
            "tx_sig": "TX_MIXED_OK",
            "price_usd": Decimal("1.25"),
            "qty_out": Decimal("40"),
            "qty_in": Decimal("50"),
            "fee_lamports": 5000,
            "slippage_bps": 50,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    worker, _, bankroll, registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=executor_buy,
    )

    async def check_token_security(
        token: str, _pool: str
    ) -> tuple[bool, str | None, dict[str, Any]]:
        if token == "token_blocked":
            return False, "freeze_authority", {"status": "blocked"}
        if token == "token_boom":
            raise RuntimeError("screener down")
        return True, None, {"status": "ok"}

    worker.screener.check_token_security = check_token_security  # type: ignore[method-assign]

    processed = await worker._process_batch()

    assert processed == 4
    executor_buy.assert_awaited_once()
    bankroll.reserve_capital_atomic.assert_awaited_once()
    bankroll.commit_reservation.assert_awaited_once()
    bankroll.rollback_reservation.assert_not_awaited()
    registry.create_position.assert_awaited_once()
    trade_logger.log_buy.assert_awaited_once()
    dao.update_intent_failed.assert_not_awaited()
    dao.mark_prediction_blocked.assert_awaited_once_with(
        ANY, "pool_blocked", "freeze_authority"
    )

    processed_pools = dao.clear_claims_and_mark_processed.await_args.args[1]
    assert processed_pools == ["pool_success"]

    failed_batches = [
        await_call.args[1]
        for await_call in dao.clear_claims_and_mark_failed.await_args_list
    ]
    assert failed_batches == [["pool_skip"], ["pool_blocked"]]
    assert all("pool_critical" not in batch for batch in failed_batches)


@pytest.mark.asyncio
async def test_process_batch_unexpected_processor_error_still_reconciles_later_pools(
    mock_db_core: Any,
) -> None:
    """One unexpected processor exception should not poison the rest of the batch."""
    cfg = _StubConfig()
    poison_pred = _make_prediction(
        pool_address="pool_poison_batch",
        ts_utc=datetime.now(timezone.utc),
    )
    poison_pred["main_token_address"] = "token_poison_batch"

    good_pred = _make_prediction(
        pool_address="pool_good_after_poison",
        ts_utc=datetime.now(timezone.utc),
    )
    good_pred["main_token_address"] = "token_good_after_poison"
    dao = _make_trading_dao(predictions=[poison_pred, good_pred])

    executor_buy = AsyncMock()
    worker, _, bankroll, registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=executor_buy,
    )

    async def _process(prediction: dict[str, Any], worker_id: str) -> dict[str, Any]:
        assert worker_id == worker.worker_id
        if prediction["pool_address"] == "pool_poison_batch":
            raise RuntimeError("poison")
        return {
            "pool_address": "pool_good_after_poison",
            "prediction": prediction,
            "critical_failure": False,
            "reservation_succeeded": False,
            "execution_success": False,
            "block_reason": None,
            "skip_reason": "synthetic_skip",
        }

    worker.processor.process = AsyncMock(side_effect=_process)

    processed = await worker._process_batch()

    assert processed == 2
    executor_buy.assert_not_awaited()
    bankroll.reserve_capital_atomic.assert_not_awaited()
    registry.create_position.assert_not_awaited()
    trade_logger.log_buy.assert_not_awaited()
    dao.clear_claims_and_mark_processed.assert_not_awaited()
    dao.clear_claims_and_mark_failed.assert_awaited_once_with(
        ANY, ["pool_good_after_poison"]
    )


@pytest.mark.asyncio
async def test_process_batch_commit_failure_after_execution_does_not_finalize_trade(
    mock_db_core: Any,
) -> None:
    """A falsey reservation commit isolates the row via savepoint, not finalize the BUY.

    C2 hardening regression guard: the explicit `raise RuntimeError` for a
    non-Committed reservation used to propagate out of `reconcile_batch` and
    abort the whole batch. After savepoint isolation, the failure is contained
    to its own savepoint and the outer transaction commits cleanly. The bad
    row's claim stays in_flight for reaper recovery.
    """
    cfg = _StubConfig()
    pred = _make_prediction(
        pool_address="pool_commit_false_finalize",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["main_token_address"] = "token_commit_false_finalize"
    dao = _make_trading_dao(predictions=[pred])

    executor_buy = AsyncMock(
        return_value={
            "tx_sig": "TX_COMMIT_FALSE",
            "price_usd": Decimal("2.0"),
            "qty_out": Decimal("50"),
            "qty_in": Decimal("100"),
            "fee_lamports": 5000,
            "slippage_bps": 50,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    worker, _, bankroll, registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=executor_buy,
    )
    bankroll.commit_reservation = AsyncMock(return_value=False)

    # No raise — RuntimeError is rolled back to the per-row savepoint
    await worker._process_batch()

    executor_buy.assert_awaited_once()
    registry.create_position.assert_awaited_once()
    bankroll.commit_reservation.assert_awaited_once()
    trade_logger.log_buy.assert_not_awaited()
    # Bad row's claim is left for reaper — neither cleanup runs
    dao.clear_claims_and_mark_processed.assert_not_awaited()
    dao.clear_claims_and_mark_failed.assert_not_awaited()
    dao.set_pipeline_boost_flag.assert_not_awaited()


@pytest.mark.asyncio
async def test_process_batch_duplicate_position_after_execution_flags_manual_without_refund(
    mock_db_core: Any,
) -> None:
    """A duplicate/no-insert position after real execution should not refund capital."""
    cfg = _StubConfig()
    pred = _make_prediction(
        pool_address="pool_duplicate_after_exec",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["main_token_address"] = "token_duplicate_after_exec"
    dao = _make_trading_dao(predictions=[pred])

    executor_buy = AsyncMock(
        return_value={
            "tx_sig": "TX_DUPLICATE_AFTER_EXEC",
            "price_usd": Decimal("2.0"),
            "qty_out": Decimal("50"),
            "qty_in": Decimal("100"),
            "fee_lamports": 5000,
            "slippage_bps": 50,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    worker, _, bankroll, registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=executor_buy,
    )
    registry.create_position = AsyncMock(
        return_value=PositionExists(code="duplicate_tx_sig")
    )
    worker.reconciliation_handler.recovery_manager.flag_for_manual_reconciliation = (
        AsyncMock(return_value=None)
    )

    processed = await worker._process_batch()

    assert processed == 1
    executor_buy.assert_awaited_once()
    registry.create_position.assert_awaited_once()
    bankroll.commit_reservation.assert_not_awaited()
    bankroll.rollback_reservation.assert_not_awaited()
    trade_logger.log_buy.assert_not_awaited()
    dao.clear_claims_and_mark_failed.assert_not_awaited()
    dao.clear_claims_and_mark_processed.assert_not_awaited()
    worker.reconciliation_handler.recovery_manager.flag_for_manual_reconciliation.assert_awaited_once()
    intent = worker.reconciliation_handler.recovery_manager.flag_for_manual_reconciliation.await_args.args[
        0
    ]
    reason = worker.reconciliation_handler.recovery_manager.flag_for_manual_reconciliation.await_args.args[
        1
    ]
    assert intent["pool_address"] == "pool_duplicate_after_exec"
    assert intent["tx_signature"] == "TX_DUPLICATE_AFTER_EXEC"
    assert "duplicate" in reason.lower() or "position" in reason.lower()


@pytest.mark.asyncio
async def test_process_batch_position_creation_db_error_after_execution_flags_manual_without_refund(
    mock_db_core: Any,
) -> None:
    """A confirmed BUY with local position db_error must not refund or clear the claim."""
    cfg = _StubConfig()
    pred = _make_prediction(
        pool_address="pool_position_db_error_after_exec",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["main_token_address"] = "token_position_db_error_after_exec"
    dao = _make_trading_dao(predictions=[pred])

    executor_buy = AsyncMock(
        return_value={
            "tx_sig": "TX_POSITION_DB_ERROR",
            "price_usd": Decimal("2.0"),
            "qty_out": Decimal("50"),
            "qty_in": Decimal("100"),
            "fee_lamports": 5000,
            "slippage_bps": 50,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    worker, _, bankroll, registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=executor_buy,
    )
    registry.create_position = AsyncMock(
        return_value=PositionCreateFailed(code="db_error", message="db down")
    )
    worker.reconciliation_handler.recovery_manager.flag_for_manual_reconciliation = (
        AsyncMock(return_value=None)
    )

    processed = await worker._process_batch()

    assert processed == 1
    executor_buy.assert_awaited_once()
    registry.create_position.assert_awaited_once()
    bankroll.commit_reservation.assert_not_awaited()
    bankroll.rollback_reservation.assert_not_awaited()
    trade_logger.log_buy.assert_not_awaited()
    dao.clear_claims_and_mark_failed.assert_not_awaited()
    dao.clear_claims_and_mark_processed.assert_not_awaited()
    worker.reconciliation_handler.recovery_manager.flag_for_manual_reconciliation.assert_awaited_once()
    reason = worker.reconciliation_handler.recovery_manager.flag_for_manual_reconciliation.await_args.args[
        1
    ]
    assert "db_error" in reason


@pytest.mark.asyncio
async def test_process_batch_boost_failure_after_successful_buy_is_best_effort(
    mock_db_core: Any,
) -> None:
    """A post-log boost write failure must NOT roll back the row's confirmed BUY.

    M2 hardening regression guard: `set_pipeline_boost_flag` is a
    pipeline-observability concern (signals the pipeline service to collect
    data more frequently). It is wrapped in a nested savepoint inside
    `_handle_success` so a failure rolls back to the boost savepoint only —
    the row's confirmed position/commit/log/intent_reconciled writes survive
    and the row finalizes as processed.

    Pre-M2 (C2-only) behavior was: boost failure isolated the row but rolled
    back the whole row, leaving the claim for the reaper. M2 keeps the
    confirmed BUY durable and just loses the observability flag.
    """
    cfg = _StubConfig()
    pred = _make_prediction(
        pool_address="pool_boost_fail_after_exec",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["main_token_address"] = "token_boost_fail_after_exec"
    dao = _make_trading_dao(predictions=[pred])

    executor_buy = AsyncMock(
        return_value={
            "tx_sig": "TX_BOOST_FAIL",
            "price_usd": Decimal("2.0"),
            "qty_out": Decimal("50"),
            "qty_in": Decimal("100"),
            "fee_lamports": 5000,
            "slippage_bps": 50,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    worker, _, bankroll, registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=executor_buy,
    )
    dao.set_pipeline_boost_flag = AsyncMock(
        side_effect=RuntimeError("boost write failed")
    )

    # No raise; boost failure absorbed by best-effort nested savepoint
    await worker._process_batch()

    executor_buy.assert_awaited_once()
    registry.create_position.assert_awaited_once()
    bankroll.commit_reservation.assert_awaited_once()
    trade_logger.log_buy.assert_awaited_once()
    dao.set_pipeline_boost_flag.assert_awaited_once()
    # M2: row finalizes as processed despite boost failure
    dao.clear_claims_and_mark_processed.assert_awaited_once()
    dao.clear_claims_and_mark_failed.assert_not_awaited()


@pytest.mark.asyncio
async def test_process_batch_claim_clear_failure_after_successful_buy_bubbles(
    mock_db_core: Any,
) -> None:
    """A final processed-claim clear failure should bubble and abort reconciliation."""
    cfg = _StubConfig()
    pred = _make_prediction(
        pool_address="pool_claim_clear_fail_after_exec",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["main_token_address"] = "token_claim_clear_fail_after_exec"
    dao = _make_trading_dao(predictions=[pred])

    executor_buy = AsyncMock(
        return_value={
            "tx_sig": "TX_CLAIM_CLEAR_FAIL",
            "price_usd": Decimal("2.0"),
            "qty_out": Decimal("50"),
            "qty_in": Decimal("100"),
            "fee_lamports": 5000,
            "slippage_bps": 50,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    worker, _, bankroll, registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=executor_buy,
    )
    dao.clear_claims_and_mark_processed = AsyncMock(
        side_effect=RuntimeError("claim clear failed")
    )

    with pytest.raises(RuntimeError, match="claim clear failed"):
        await worker._process_batch()

    executor_buy.assert_awaited_once()
    registry.create_position.assert_awaited_once()
    bankroll.commit_reservation.assert_awaited_once()
    trade_logger.log_buy.assert_awaited_once()
    dao.set_pipeline_boost_flag.assert_awaited_once()
    dao.clear_claims_and_mark_processed.assert_awaited_once()


@pytest.mark.asyncio
async def test_process_batch_sol_quoted_success_executes_and_reconciles(
    mock_db_core: Any,
) -> None:
    """Happy path: SOL-quoted prediction traverses worker orchestration end-to-end."""
    cfg = _StubConfig()
    cfg.ENABLE_SOL_INPUT = True
    cfg.SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING = True

    pred = _make_prediction(
        pool_address="pool_sol_ok",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["quote_mint"] = WSOL_MINT_ADDRESS
    pred["program_id"] = "prog_sol"
    dao = _make_trading_dao(predictions=[pred])

    worker, _, bankroll, registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=AsyncMock(),
    )

    price_oracle = MagicMock()
    price_oracle.get_best_effort_sol_usd_quote = AsyncMock(return_value=_sol_quote())
    price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50"))

    wallet_cache = MagicMock()
    wallet_cache.get_sol_balance = AsyncMock(return_value=3_000_000_000)
    wallet_cache.get_fresh_sol_balance = AsyncMock(return_value=3_000_000_000)
    wallet_cache.invalidate = MagicMock()

    worker.price_oracle = price_oracle
    worker.wallet_cache = wallet_cache
    worker.processor.price_oracle = price_oracle
    worker.processor.wallet_cache = wallet_cache

    sol_buy = AsyncMock(
        return_value={
            "tx_sig": "TX_SOL_OK",
            "price_usd": Decimal("0.50"),
            "qty_out": Decimal("190"),
            "qty_in": Decimal("95"),
            "fee_lamports": 9_000,
            "slippage_bps": 50,
            "slot": 456,
            "block_time": 1_710_000_123,
        }
    )
    worker.execution_handler.executor.buy_with_sol = sol_buy

    processed = await worker._process_batch()

    assert processed == 1
    sol_buy.assert_awaited_once()
    registry.create_position.assert_awaited()
    trade_logger.log_buy.assert_awaited_once()
    bankroll.commit_reservation.assert_awaited()
    intent_id = dao.create_execution_intent.await_args.kwargs["intent_id"]
    dao.update_intent_executed.assert_awaited_once_with(intent_id, "TX_SOL_OK")
    dao.clear_claims_and_mark_processed.assert_awaited_once()
    wallet_cache.invalidate.assert_called_once()

    sol_buy_kwargs = sol_buy.await_args.kwargs
    assert sol_buy_kwargs["output_mint"] == "token_xyz"
    assert sol_buy_kwargs["pool_address"] == "pool_sol_ok"
    assert sol_buy_kwargs["program_id"] == "prog_sol"
    assert sol_buy_kwargs["sol_lamports"] == 1_900_000_000
    assert sol_buy_kwargs["sol_price_usd"] == Decimal("50")
    assert sol_buy_kwargs["fx_estimated"] is False

    logged_receipt = trade_logger.log_buy.await_args.args[0]
    assert logged_receipt["tx_sig"] == "TX_SOL_OK"
    assert logged_receipt["fx_rate"] == Decimal("50")
    assert logged_receipt["fx_estimated"] is False
    assert logged_receipt["pool_address"] == "pool_sol_ok"


@pytest.mark.asyncio
async def test_process_batch_sol_quoted_skips_when_price_unavailable(
    mock_db_core: Any,
) -> None:
    """SOL-quoted worker path fails closed when the SOL/USD price cannot be fetched."""
    cfg = _StubConfig()
    cfg.ENABLE_SOL_INPUT = True

    pred = _make_prediction(
        pool_address="pool_sol_no_price",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["quote_mint"] = WSOL_MINT_ADDRESS
    pred["program_id"] = "prog_sol"
    dao = _make_trading_dao(predictions=[pred])

    worker, _, bankroll, registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=AsyncMock(),
    )

    price_oracle = MagicMock()
    price_oracle.get_best_effort_sol_usd_quote = AsyncMock(return_value=None)
    price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=None)

    wallet_cache = MagicMock()
    wallet_cache.get_sol_balance = AsyncMock(return_value=3_000_000_000)
    wallet_cache.get_fresh_sol_balance = AsyncMock(return_value=3_000_000_000)
    wallet_cache.invalidate = MagicMock()

    worker.price_oracle = price_oracle
    worker.wallet_cache = wallet_cache
    worker.processor.price_oracle = price_oracle
    worker.processor.wallet_cache = wallet_cache

    sol_buy = AsyncMock()
    worker.execution_handler.executor.buy_with_sol = sol_buy

    processed = await worker._process_batch()

    assert processed == 1
    sol_buy.assert_not_awaited()
    registry.create_position.assert_not_awaited()
    trade_logger.log_buy.assert_not_awaited()
    bankroll.rollback_reservation.assert_awaited_once()
    dao.update_pending_tx_sig.assert_not_awaited()
    dao.clear_claims_and_mark_failed.assert_awaited_once()
    dao.clear_claims_and_mark_processed.assert_not_awaited()
    worker.metrics.increment_trade_skip.assert_awaited_once_with(
        side="BUY",
        quote="SOL",
        reason="PRICE_UNAVAILABLE",
    )
    wallet_cache.get_fresh_sol_balance.assert_not_awaited()
    wallet_cache.invalidate.assert_not_called()


@pytest.mark.asyncio
async def test_process_batch_sol_quoted_skips_when_inventory_insufficient(
    mock_db_core: Any,
) -> None:
    """SOL-quoted worker path fails closed when wallet SOL cannot cover trade plus fees."""
    cfg = _StubConfig()
    cfg.ENABLE_SOL_INPUT = True

    pred = _make_prediction(
        pool_address="pool_sol_low_inventory",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["quote_mint"] = WSOL_MINT_ADDRESS
    pred["program_id"] = "prog_sol"
    dao = _make_trading_dao(predictions=[pred])

    worker, _, bankroll, registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=AsyncMock(),
    )

    price_oracle = MagicMock()
    price_oracle.get_best_effort_sol_usd_quote = AsyncMock(return_value=_sol_quote())
    price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50"))

    wallet_cache = MagicMock()
    wallet_cache.get_sol_balance = AsyncMock(return_value=1_900_000_000)
    wallet_cache.get_fresh_sol_balance = AsyncMock(return_value=1_900_000_000)
    wallet_cache.invalidate = MagicMock()

    worker.price_oracle = price_oracle
    worker.wallet_cache = wallet_cache
    worker.processor.price_oracle = price_oracle
    worker.processor.wallet_cache = wallet_cache

    sol_buy = AsyncMock()
    worker.execution_handler.executor.buy_with_sol = sol_buy

    processed = await worker._process_batch()

    assert processed == 1
    sol_buy.assert_not_awaited()
    registry.create_position.assert_not_awaited()
    trade_logger.log_buy.assert_not_awaited()
    bankroll.rollback_reservation.assert_awaited_once()
    dao.update_pending_tx_sig.assert_not_awaited()
    dao.clear_claims_and_mark_failed.assert_awaited_once()
    dao.clear_claims_and_mark_processed.assert_not_awaited()
    worker.metrics.increment_trade_skip.assert_awaited_once_with(
        side="BUY",
        quote="SOL",
        reason="INSUFFICIENT_INVENTORY",
    )
    wallet_cache.get_fresh_sol_balance.assert_awaited_once()
    wallet_cache.invalidate.assert_not_called()


@pytest.mark.asyncio
async def test_process_sol_quoted_prediction_warm_stale_high_wallet_cache_still_skips(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A warm high SOL cache must not bypass the processor's fresh inventory gate."""
    clock = {"now": 1_000.0}
    monkeypatch.setattr("time.monotonic", lambda: clock["now"])

    cfg = _StubConfig()
    cfg.ENABLE_SOL_INPUT = True

    pred = _make_prediction(
        pool_address="pool_sol_stale_cache",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["quote_mint"] = WSOL_MINT_ADDRESS
    pred["program_id"] = "prog_sol"
    dao = _make_trading_dao(predictions=[pred])

    worker, _, bankroll, _registry, _trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=AsyncMock(),
    )

    price_oracle = MagicMock()
    price_oracle.get_best_effort_sol_usd_quote = AsyncMock(return_value=_sol_quote())
    price_oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("50"))

    rpc_client = create_autospec(AsyncClient, instance=True, spec_set=True)
    rpc_client.get_balance = AsyncMock(return_value=_balance_resp(3_000_000_000))
    rpc_client.get_token_account_balance = AsyncMock(
        return_value=_token_balance_resp(0)
    )
    wallet_cache = WalletBalanceCache(
        rpc_client=rpc_client,
        wallet_pubkey=Pubkey.from_string("11111111111111111111111111111111"),
        usdc_mint=USDC_MINT_ADDRESS,
        ttl_seconds=15,
    )
    assert await wallet_cache.get_sol_balance() == 3_000_000_000

    # Actual wallet state drops below trade-plus-buffer requirements, but the cache
    # remains warm. The processor must still use a fresh SOL read and fail closed.
    rpc_client.get_balance.return_value = _balance_resp(1_900_000_000)

    worker.price_oracle = price_oracle
    worker.wallet_cache = wallet_cache
    worker.processor.price_oracle = price_oracle
    worker.processor.wallet_cache = wallet_cache

    sol_buy = AsyncMock()
    worker.execution_handler.executor.buy_with_sol = sol_buy
    worker.processor.execution_handler.executor.buy_with_sol = sol_buy

    result = await worker.processor.process(pred, worker_id=worker.worker_id)

    assert result["execution_success"] is False
    assert result["skip_reason"] == "INSUFFICIENT_SOL_INVENTORY"
    assert result["reservation_rolled_back"] is True
    sol_buy.assert_not_awaited()
    bankroll.rollback_reservation.assert_awaited_once()
    dao.update_pending_tx_sig.assert_not_awaited()
    rpc_client.get_balance.assert_awaited()
    assert rpc_client.get_balance.await_count == 2
    assert rpc_client.get_token_account_balance.await_count == 1


@pytest.mark.asyncio
async def test_process_batch_post_send_persistence_failure_leaves_claim_for_recovery(
    mock_db_core: Any,
) -> None:
    """If tx persistence fails after a real receipt, reconciliation should not finalize or refund."""
    cfg = _StubConfig()
    pred = _make_prediction(
        pool_address="pool_post_send_db_fail",
        ts_utc=datetime.now(timezone.utc),
    )
    dao = _make_trading_dao(predictions=[pred])
    dao.update_intent_executed.side_effect = RuntimeError("intent persistence down")

    executor_buy = AsyncMock(
        return_value={
            "tx_sig": "TX_POST_SEND",
            "price_usd": Decimal("1.25"),
            "qty_out": Decimal("40"),
            "qty_in": Decimal("50"),
            "fee_lamports": 5000,
            "slippage_bps": 50,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    worker, _, bankroll, registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=executor_buy,
    )

    processed = await worker._process_batch()

    assert processed == 1
    executor_buy.assert_awaited_once()
    bankroll.rollback_reservation.assert_not_awaited()
    bankroll.commit_reservation.assert_not_awaited()
    registry.create_position.assert_not_awaited()
    trade_logger.log_buy.assert_not_awaited()
    dao.clear_claims_and_mark_processed.assert_not_awaited()
    dao.clear_claims_and_mark_failed.assert_not_awaited()
    dao.update_intent_failed.assert_not_awaited()
    worker.metrics.increment_critical_errors.assert_awaited_once_with(
        "buy_post_send_persistence_failure"
    )


@pytest.mark.asyncio
async def test_process_batch_execution_failure_metrics_error_still_reconciles_failed_path(
    mock_db_core: Any,
) -> None:
    """A metrics write failure must not escalate a handled buy failure into a critical one."""
    cfg = _StubConfig()
    pred = _make_prediction(
        pool_address="pool_exec_fail_metrics",
        ts_utc=datetime.now(timezone.utc),
    )
    dao = _make_trading_dao(predictions=[pred])

    executor_buy = AsyncMock(side_effect=RuntimeError("buy failed"))

    worker, _, bankroll, registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=executor_buy,
    )
    worker.metrics.increment_executor_errors.side_effect = RuntimeError("metrics down")

    processed = await worker._process_batch()

    assert processed == 1
    executor_buy.assert_awaited_once()
    bankroll.rollback_reservation.assert_awaited_once()
    bankroll.commit_reservation.assert_not_awaited()
    registry.create_position.assert_not_awaited()
    trade_logger.log_buy.assert_not_awaited()
    dao.update_intent_failed.assert_awaited_once()
    dao.clear_claims_and_mark_failed.assert_awaited_once()
    dao.clear_claims_and_mark_processed.assert_not_awaited()
    dao.update_pending_tx_sig.assert_awaited_once()
    dao.update_intent_executed.assert_not_awaited()
    worker.metrics.increment_critical_errors.assert_not_awaited()


@pytest.mark.asyncio
async def test_process_batch_incomplete_receipt_reconstructs_and_reconciles_end_to_end(
    mock_db_core: Any,
) -> None:
    """A worker batch should reconstruct an incomplete BUY receipt and still finalize cleanly."""
    cfg = _StubConfig()
    pred = _make_prediction(
        pool_address="pool_receipt_rebuild",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["main_token_address"] = "token_receipt_rebuild"
    dao = _make_trading_dao(predictions=[pred])

    executor_buy = AsyncMock(
        return_value={
            "tx_sig": "TX_INCOMPLETE_BATCH",
        }
    )

    worker, _, bankroll, registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=executor_buy,
    )

    reconstructed_receipt = {
        "tx_sig": "TX_INCOMPLETE_BATCH",
        "price_usd": "1.25",
        "qty_out": "40.0",
        "qty_in": "50.0",
        "fee_lamports": 5000,
        "input_mint": USDC_MINT_ADDRESS,
        "output_mint": "token_receipt_rebuild",
        "slippage_bps": 0,
        "slot": 123,
        "block_time": 1_710_000_000,
    }
    worker.recovery_manager.reconstruct_buy_from_chain_detailed = AsyncMock(  # type: ignore[method-assign]
        return_value=BuyReconstructionResult(
            receipt=reconstructed_receipt,
            failure_reason=None,
        )
    )
    worker.recovery_manager.flag_for_manual_reconciliation = AsyncMock(  # type: ignore[method-assign]
        return_value=None
    )

    processed = await worker._process_batch()

    assert processed == 1
    executor_buy.assert_awaited_once()

    intent_id = dao.create_execution_intent.await_args.kwargs["intent_id"]
    dao.update_intent_executed.assert_awaited_once_with(
        intent_id, "TX_INCOMPLETE_BATCH"
    )
    worker.recovery_manager.reconstruct_buy_from_chain_detailed.assert_awaited_once_with(
        "TX_INCOMPLETE_BATCH",
        "token_receipt_rebuild",
        settlement_mint=USDC_MINT_ADDRESS,
    )
    worker.recovery_manager.flag_for_manual_reconciliation.assert_not_awaited()

    registry.create_position.assert_awaited_once()
    assert registry.create_position.await_args.kwargs["tx_sig_entry"] == (
        "TX_INCOMPLETE_BATCH"
    )
    assert registry.create_position.await_args.kwargs["entry_price_usd"] == Decimal(
        "1.25000000"
    )
    assert registry.create_position.await_args.kwargs["entry_qty"] == Decimal(
        "40.000000000000"
    )

    bankroll.commit_reservation.assert_awaited_once()
    bankroll.rollback_reservation.assert_not_awaited()
    trade_logger.log_buy.assert_awaited_once()
    logged_receipt = trade_logger.log_buy.await_args.args[0]
    assert logged_receipt["tx_sig"] == "TX_INCOMPLETE_BATCH"
    assert logged_receipt["price_usd"] == "1.25"
    assert logged_receipt["qty_out"] == "40.0"
    assert logged_receipt["pool_address"] == "pool_receipt_rebuild"

    dao.clear_claims_and_mark_processed.assert_awaited_once_with(
        ANY, ["pool_receipt_rebuild"]
    )
    dao.clear_claims_and_mark_failed.assert_not_awaited()


@pytest.mark.asyncio
async def test_shutdown_after_pending_marker_before_receipt_persistence_halts_restart_reconciliation(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fresh missing-signature intent should halt startup reconciliation."""
    cfg = _StubConfig()
    cfg.SOLANA_RPC_ENDPOINTS = ["https://rpc.invalid"]
    pred = _make_prediction(
        pool_address="pool_shutdown_window",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["main_token_address"] = "token_shutdown_window"
    dao = _make_trading_dao(predictions=[pred])
    dao.get_pending_reservations_without_positions.return_value = []

    sent_trade: dict[str, str] = {}

    class _CrashAfterSend(BaseException):
        pass

    async def _crash_after_send(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        sent_trade["tx_sig"] = "TX_SENT_BEFORE_CRASH"
        raise _CrashAfterSend("crash after send before receipt durability")

    worker, _, bankroll, registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=AsyncMock(side_effect=_crash_after_send),
    )

    with pytest.raises(
        _CrashAfterSend, match="crash after send before receipt durability"
    ):
        await worker._process_batch()

    assert sent_trade["tx_sig"] == "TX_SENT_BEFORE_CRASH"
    assert dao.update_pending_tx_sig.await_count == 1
    pending_marker = dao.update_pending_tx_sig.await_args.kwargs["tx_sig"]
    assert pending_marker.startswith("pending_")
    dao.update_intent_executed.assert_not_awaited()
    bankroll.rollback_reservation.assert_not_awaited()
    registry.create_position.assert_not_awaited()
    trade_logger.log_buy.assert_not_awaited()
    dao.clear_claims_and_mark_processed.assert_not_awaited()
    dao.clear_claims_and_mark_failed.assert_not_awaited()

    intent_id = dao.create_execution_intent.await_args.kwargs["intent_id"]
    dao.get_pending_reservations_without_positions.return_value = [
        {
            "id": 1,
            "prediction_pool_address": "pool_shutdown_window",
            "pending_tx_sig": pending_marker,
        }
    ]
    dao.get_unreconciled_intents_for_claim.return_value = [
        {
            "intent_id": intent_id,
            "pool_address": "pool_shutdown_window",
            "tx_signature": None,
            "created_at": datetime.now(timezone.utc),
        }
    ]
    dao.mark_predictions_skipped.return_value = None

    class _FakeRpc:
        last: "_FakeRpc | None" = None

        def __init__(self, _url: str) -> None:
            self.close = AsyncMock(return_value=None)
            self.get_signature_statuses = AsyncMock()
            _FakeRpc.last = self

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )

    result = await worker._reconcile_stuck_reservations_on_startup()

    assert result == -1
    dao.update_intent_failed.assert_not_awaited()
    bankroll.rollback_reservation.assert_not_awaited()
    dao.mark_predictions_skipped.assert_not_awaited()
    dao.get_unreconciled_intents_for_claim.assert_awaited_once_with(
        "pool_shutdown_window"
    )
    assert _FakeRpc.last is not None
    _FakeRpc.last.get_signature_statuses.assert_not_awaited()
    _FakeRpc.last.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_startup_safe_rollback_does_not_leave_stale_claim_for_reaper(
    mock_db_core: Any,
) -> None:
    """Startup rollback should fully clear claim state so the reaper cannot refund it later."""
    cfg = _StubConfig()
    cfg.SOLANA_RPC_ENDPOINTS = ["https://rpc.invalid"]
    pred = _make_prediction(
        pool_address="pool_startup_rollback_reaper_gap",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["main_token_address"] = "token_startup_rollback_reaper_gap"
    dao = _make_trading_dao(predictions=[pred])

    old_created = datetime.now(timezone.utc) - timedelta(seconds=60 * 15)
    state = {
        "reservation_pending": True,
        "in_flight": True,
        "reserved_amount_usd": Decimal("100.00"),
        "intent_failed": False,
    }

    async def get_pending_reservations_without_positions() -> list[dict[str, Any]]:
        if not state["reservation_pending"]:
            return []
        return [
            {
                "id": 501,
                "prediction_pool_address": "pool_startup_rollback_reaper_gap",
                "pending_tx_sig": "pending_deadbeef",
            }
        ]

    async def get_unreconciled_intents_for_claim(
        pool_address: str,
    ) -> list[dict[str, Any]]:
        assert pool_address == "pool_startup_rollback_reaper_gap"
        if state["intent_failed"]:
            return []
        return [
            {
                "intent_id": 911,
                "pool_address": pool_address,
                "tx_signature": None,
                "created_at": old_created,
            }
        ]

    async def update_intent_failed(intent_id: int) -> None:
        assert intent_id == 911
        state["intent_failed"] = True

    async def clear_claims_and_mark_failed(
        _session: Any, pool_addresses: list[str]
    ) -> None:
        assert pool_addresses == ["pool_startup_rollback_reaper_gap"]
        state["in_flight"] = False
        state["skipped"] = True
        state["reserved_amount_usd"] = None

    async def get_stale_claims(*, timeout_minutes: int = 10) -> list[dict[str, Any]]:
        assert timeout_minutes > 0
        if not state["in_flight"]:
            return []
        return [
            {
                "pool_address": "pool_startup_rollback_reaper_gap",
                "claimed_by": "worker_crashed",
            }
        ]

    async def clear_stale_claim(_session: Any, pool_address: str) -> Decimal | None:
        assert pool_address == "pool_startup_rollback_reaper_gap"
        if not state["in_flight"]:
            return None
        state["in_flight"] = False
        reserved_amount = state["reserved_amount_usd"]
        state["reserved_amount_usd"] = None
        return reserved_amount

    dao.get_pending_reservations_without_positions = AsyncMock(
        side_effect=get_pending_reservations_without_positions
    )
    dao.get_unreconciled_intents_for_claim = AsyncMock(
        side_effect=get_unreconciled_intents_for_claim
    )
    dao.update_intent_failed = AsyncMock(side_effect=update_intent_failed)
    dao.clear_claims_and_mark_failed = AsyncMock(
        side_effect=clear_claims_and_mark_failed
    )
    dao.get_stale_claims = AsyncMock(side_effect=get_stale_claims)
    dao.clear_stale_claim = AsyncMock(side_effect=clear_stale_claim)

    worker, _, bankroll, _registry, _trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=AsyncMock(),
    )
    worker.recovery_manager.db = dao
    bankroll.commit_trade_settlement = AsyncMock(
        return_value=SettlementFailed(code="db_error", message="db down")
    )

    async def rollback_reservation(**kwargs: Any) -> ReservationRolledBack:
        assert kwargs == {
            "reservation_id": 501,
            "notes": "STARTUP_RECONCILIATION",
        }
        state["reservation_pending"] = False
        return ReservationRolledBack(reservation_id=501)

    bankroll.rollback_reservation = AsyncMock(side_effect=rollback_reservation)

    startup_result = await worker._reconcile_stuck_reservations_on_startup()

    assert startup_result == 1
    dao.update_intent_failed.assert_awaited_once_with(911)
    bankroll.rollback_reservation.assert_awaited_once()
    dao.clear_claims_and_mark_failed.assert_awaited_once()

    await worker.recovery_manager.reap_stale_claims()

    dao.clear_stale_claim.assert_not_awaited()
    bankroll.commit_trade_settlement.assert_not_awaited()


@pytest.mark.asyncio
async def test_startup_cleanup_failure_after_rollback_does_not_allow_reaper_refund(
    mock_db_core: Any,
) -> None:
    """A post-rollback cleanup failure should not let the reaper refund already-safe capital."""
    cfg = _StubConfig()
    cfg.SOLANA_RPC_ENDPOINTS = ["https://rpc.invalid"]
    pred = _make_prediction(
        pool_address="pool_startup_cleanup_failure_reaper_gap",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["main_token_address"] = "token_startup_cleanup_failure_reaper_gap"
    dao = _make_trading_dao(predictions=[pred])

    old_created = datetime.now(timezone.utc) - timedelta(seconds=60 * 15)
    state = {
        "reservation_pending": True,
        "in_flight": True,
        "reserved_amount_usd": Decimal("100.00"),
        "intent_failed": False,
    }

    async def get_pending_reservations_without_positions() -> list[dict[str, Any]]:
        if not state["reservation_pending"]:
            return []
        return [
            {
                "id": 502,
                "prediction_pool_address": "pool_startup_cleanup_failure_reaper_gap",
                "pending_tx_sig": "pending_deadbeef",
            }
        ]

    async def get_unreconciled_intents_for_claim(
        pool_address: str,
    ) -> list[dict[str, Any]]:
        assert pool_address == "pool_startup_cleanup_failure_reaper_gap"
        if state["intent_failed"]:
            return []
        return [
            {
                "intent_id": 912,
                "pool_address": pool_address,
                "tx_signature": None,
                "created_at": old_created,
            }
        ]

    async def update_intent_failed(intent_id: int) -> None:
        assert intent_id == 912
        state["intent_failed"] = True

    async def clear_claims_and_mark_failed(
        _session: Any, pool_addresses: list[str]
    ) -> None:
        assert pool_addresses == ["pool_startup_cleanup_failure_reaper_gap"]
        raise RuntimeError("claim cleanup down")

    async def clear_claim_after_reservation_rollback(
        _session: Any, pool_address: str
    ) -> None:
        assert pool_address == "pool_startup_cleanup_failure_reaper_gap"
        state["in_flight"] = False
        state["skipped"] = True
        state["reserved_amount_usd"] = None

    async def get_stale_claims(*, timeout_minutes: int = 10) -> list[dict[str, Any]]:
        assert timeout_minutes > 0
        if not state["in_flight"]:
            return []
        return [
            {
                "pool_address": "pool_startup_cleanup_failure_reaper_gap",
                "claimed_by": "worker_crashed",
            }
        ]

    async def clear_stale_claim(_session: Any, pool_address: str) -> Decimal | None:
        assert pool_address == "pool_startup_cleanup_failure_reaper_gap"
        if not state["in_flight"]:
            return None
        state["in_flight"] = False
        reserved_amount = state["reserved_amount_usd"]
        state["reserved_amount_usd"] = None
        return reserved_amount

    dao.get_pending_reservations_without_positions = AsyncMock(
        side_effect=get_pending_reservations_without_positions
    )
    dao.get_unreconciled_intents_for_claim = AsyncMock(
        side_effect=get_unreconciled_intents_for_claim
    )
    dao.update_intent_failed = AsyncMock(side_effect=update_intent_failed)
    dao.clear_claims_and_mark_failed = AsyncMock(
        side_effect=clear_claims_and_mark_failed
    )
    dao.clear_claim_after_reservation_rollback = AsyncMock(
        side_effect=clear_claim_after_reservation_rollback
    )
    dao.get_stale_claims = AsyncMock(side_effect=get_stale_claims)
    dao.clear_stale_claim = AsyncMock(side_effect=clear_stale_claim)

    worker, _, bankroll, _registry, _trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=AsyncMock(),
    )
    worker.recovery_manager.db = dao
    bankroll.commit_trade_settlement = AsyncMock(
        return_value=SettlementFailed(code="db_error", message="db down")
    )

    async def rollback_reservation(**kwargs: Any) -> ReservationRolledBack:
        assert kwargs == {
            "reservation_id": 502,
            "notes": "STARTUP_RECONCILIATION",
        }
        state["reservation_pending"] = False
        return ReservationRolledBack(reservation_id=502)

    bankroll.rollback_reservation = AsyncMock(side_effect=rollback_reservation)

    startup_result = await worker._reconcile_stuck_reservations_on_startup()

    assert startup_result == -1
    dao.update_intent_failed.assert_awaited_once_with(912)
    bankroll.rollback_reservation.assert_awaited_once()
    dao.clear_claims_and_mark_failed.assert_awaited_once()
    dao.clear_claim_after_reservation_rollback.assert_awaited_once()

    await worker.recovery_manager.reap_stale_claims()

    dao.clear_stale_claim.assert_not_awaited()
    bankroll.commit_trade_settlement.assert_not_awaited()


@pytest.mark.asyncio
async def test_crash_after_send_then_reaper_recovers_trade_without_refund(
    mock_db_core: Any,
) -> None:
    """A sent BUY can be reconstructed by the reaper after a crash before Phase 3."""
    cfg = _StubConfig()
    pred = _make_prediction(
        pool_address="pool_reaper_recover",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["main_token_address"] = "token_recover"
    dao = _make_trading_dao(predictions=[pred])
    dao.get_stale_claims.return_value = [
        {"pool_address": "pool_reaper_recover", "claimed_by": "worker_crashed"}
    ]
    dao.clear_stale_claim.return_value = Decimal("0")
    dao.insert_open_position.return_value = PositionCreated(position_id=77)
    dao.update_intent_reconciled.return_value = None
    dao.update_intent_manual_reconciliation.return_value = None

    executor_buy = AsyncMock(
        return_value={
            "tx_sig": "TX_RECOVERED",
            "price_usd": Decimal("1.25"),
            "qty_out": Decimal("40"),
            "qty_in": Decimal("50"),
            "fee_lamports": 5000,
            "slippage_bps": 50,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    worker, _, bankroll, _registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=executor_buy,
    )
    bankroll.commit_trade_settlement = AsyncMock(
        return_value=SettlementFailed(code="db_error", message="db down")
    )
    worker.recovery_manager.db = dao
    worker.metrics.increment_positions_recovered.return_value = None
    worker.metrics.increment_stale_claims_reaped.return_value = None

    phase2_result = await worker.processor.process(pred, worker_id=worker.worker_id)

    assert phase2_result["execution_success"] is True
    assert phase2_result["tx_signature"] == "TX_RECOVERED"
    executor_buy.assert_awaited_once()

    intent_id = dao.create_execution_intent.await_args.kwargs["intent_id"]
    dao.get_unreconciled_intents_for_claim.return_value = [
        {
            "intent_id": intent_id,
            "pool_address": pred["pool_address"],
            "token_address": pred["main_token_address"],
            "amount_usd": Decimal("100.00"),
            "tx_signature": "TX_RECOVERED",
            "created_at": datetime.now(timezone.utc),
        }
    ]
    dao.get_pending_reservation_id_for_pool.return_value = 1

    worker.recovery_manager._verify_trade_on_chain = AsyncMock(  # type: ignore[method-assign]
        return_value="confirmed"
    )
    worker.recovery_manager.reconstruct_buy_from_chain = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "tx_sig": "TX_RECOVERED",
            "price_usd": "1.25",
            "qty_in": "50.0",
            "qty_out": "40.0",
            "fee_lamports": 5000,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    await worker.recovery_manager.reap_stale_claims()

    worker.recovery_manager._verify_trade_on_chain.assert_awaited_once_with(
        "TX_RECOVERED"
    )
    worker.recovery_manager.reconstruct_buy_from_chain.assert_awaited_once_with(
        "TX_RECOVERED",
        "token_recover",
        settlement_mint=None,
    )
    dao.clear_stale_claim.assert_awaited_once()
    dao.insert_open_position.assert_awaited_once()
    trade_logger.log_buy.assert_awaited_once()
    bankroll.commit_reservation.assert_awaited_once_with(
        reservation_id=1,
        actual_cost_usd=Decimal("100.00"),
        session=ANY,
    )
    dao.clear_claims_and_mark_processed.assert_awaited_once_with(
        ANY, ["pool_reaper_recover"]
    )
    dao.update_intent_reconciled.assert_awaited_once_with(ANY, intent_id)
    dao.update_intent_manual_reconciliation.assert_not_awaited()
    bankroll.commit_trade_settlement.assert_not_awaited()
    worker.metrics.increment_positions_recovered.assert_awaited_once()
    worker.metrics.increment_stale_claims_reaped.assert_not_awaited()


@pytest.mark.asyncio
async def test_reaper_confirmed_recovery_fails_stale_sibling_locks(
    mock_db_core: Any,
) -> None:
    """A confirmed stale-claim recovery clears stale sibling intents in the same transaction."""
    cfg = _StubConfig()
    pred = _make_prediction(
        pool_address="pool_reaper_sibling_cleanup",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["main_token_address"] = "token_reaper_sibling_cleanup"
    dao = _make_trading_dao(predictions=[pred])
    dao.get_stale_claims.return_value = [
        {"pool_address": "pool_reaper_sibling_cleanup", "claimed_by": "worker_crashed"}
    ]
    dao.clear_stale_claim.return_value = Decimal("0")
    dao.insert_open_position.return_value = PositionCreated(position_id=79)
    dao.update_intent_reconciled.return_value = None
    dao.update_intent_manual_reconciliation.return_value = None

    stale_created = datetime.now(timezone.utc) - timedelta(
        seconds=INTENT_RECONCILIATION_TIMEOUT_SECONDS + 5
    )
    dao.get_unreconciled_intents_for_claim.return_value = [
        {
            "intent_id": 820,
            "pool_address": pred["pool_address"],
            "token_address": pred["main_token_address"],
            "amount_usd": Decimal("100.00"),
            "tx_signature": "TX_RECOVER_MAIN",
            "created_at": datetime.now(timezone.utc),
        },
        {
            "intent_id": 821,
            "pool_address": pred["pool_address"],
            "token_address": pred["main_token_address"],
            "amount_usd": Decimal("100.00"),
            "tx_signature": None,
            "created_at": stale_created,
        },
    ]

    worker, _, bankroll, _registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=AsyncMock(),
    )
    worker.recovery_manager.db = dao
    worker.metrics.increment_positions_recovered.return_value = None
    worker.recovery_manager._verify_trade_on_chain = AsyncMock(  # type: ignore[method-assign]
        return_value="confirmed"
    )
    worker.recovery_manager.reconstruct_buy_from_chain = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "tx_sig": "TX_RECOVER_MAIN",
            "price_usd": "1.25",
            "qty_in": "50.0",
            "qty_out": "40.0",
            "fee_lamports": 5000,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    await worker.recovery_manager.reap_stale_claims()

    dao.update_intent_failed.assert_awaited_once_with("821", session=ANY)
    dao.clear_stale_claim.assert_awaited_once()
    dao.insert_open_position.assert_awaited_once()
    trade_logger.log_buy.assert_awaited_once()
    dao.update_intent_reconciled.assert_awaited_once_with(ANY, 820)
    dao.update_intent_manual_reconciliation.assert_not_awaited()
    bankroll.commit_trade_settlement.assert_not_called()


@pytest.mark.asyncio
async def test_reaper_escalates_manual_when_stale_sibling_cleanup_fails_before_confirmed_recovery(
    mock_db_core: Any,
) -> None:
    """A confirmed recovery must fail closed if stale sibling cleanup already failed."""
    cfg = _StubConfig()
    pred = _make_prediction(
        pool_address="pool_reaper_intent_poison",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["main_token_address"] = "token_intent_poison"
    dao = _make_trading_dao(predictions=[pred])
    dao.get_stale_claims.return_value = [
        {"pool_address": "pool_reaper_intent_poison", "claimed_by": "worker_crashed"}
    ]
    dao.clear_stale_claim.return_value = Decimal("0")
    dao.insert_open_position.return_value = PositionCreated(position_id=88)
    dao.update_intent_reconciled.return_value = None
    dao.update_intent_manual_reconciliation.return_value = None

    expired_created = datetime.now(timezone.utc) - timedelta(
        seconds=INTENT_RECONCILIATION_TIMEOUT_SECONDS + 5
    )
    dao.get_unreconciled_intents_for_claim.return_value = [
        {
            "intent_id": 810,
            "pool_address": pred["pool_address"],
            "token_address": pred["main_token_address"],
            "amount_usd": Decimal("100.00"),
            "tx_signature": None,
            "created_at": expired_created,
        },
        {
            "intent_id": 811,
            "pool_address": pred["pool_address"],
            "token_address": pred["main_token_address"],
            "amount_usd": Decimal("100.00"),
            "tx_signature": "TX_LATER_CONFIRMED",
            "created_at": datetime.now(timezone.utc),
        },
    ]
    dao.update_intent_failed = AsyncMock(side_effect=RuntimeError("db down"))

    worker, _, bankroll, _registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=AsyncMock(),
    )
    bankroll.commit_trade_settlement = AsyncMock(
        return_value=SettlementFailed(code="db_error", message="db down")
    )
    worker.recovery_manager.db = dao
    worker.metrics.increment_positions_recovered.return_value = None
    worker.metrics.increment_stale_claims_reaped.return_value = None
    worker.recovery_manager._verify_trade_on_chain = AsyncMock(  # type: ignore[method-assign]
        return_value="confirmed"
    )
    worker.recovery_manager.reconstruct_buy_from_chain = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "tx_sig": "TX_LATER_CONFIRMED",
            "price_usd": "1.25",
            "qty_in": "50.0",
            "qty_out": "40.0",
            "fee_lamports": 5000,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    await worker.recovery_manager.reap_stale_claims()

    dao.update_intent_failed.assert_awaited_once_with(810)
    worker.recovery_manager._verify_trade_on_chain.assert_awaited_once_with(
        "TX_LATER_CONFIRMED"
    )
    dao.update_intent_manual_reconciliation.assert_awaited_once_with(
        ANY,
        811,
        "reaper recovery found stale sibling intents that could not be cleared cleanly",
        "TX_LATER_CONFIRMED",
    )
    worker.recovery_manager.reconstruct_buy_from_chain.assert_not_awaited()
    dao.clear_stale_claim.assert_not_awaited()
    dao.insert_open_position.assert_not_awaited()
    trade_logger.log_buy.assert_not_awaited()
    dao.clear_claims_and_mark_processed.assert_not_awaited()
    dao.update_intent_reconciled.assert_not_awaited()
    worker.metrics.increment_positions_recovered.assert_not_awaited()
    worker.metrics.increment_stale_claims_reaped.assert_not_awaited()


@pytest.mark.asyncio
async def test_reaper_recovery_metric_failure_does_not_drop_claim_into_error_lane(
    mock_db_core: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """A positions-recovered metric failure should not poison a successful recovery."""
    cfg = _StubConfig()
    pred = _make_prediction(
        pool_address="pool_reaper_recover_metric_failure",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["main_token_address"] = "token_recover_metric_failure"
    dao = _make_trading_dao(predictions=[pred])
    dao.get_stale_claims.return_value = [
        {
            "pool_address": "pool_reaper_recover_metric_failure",
            "claimed_by": "worker_crashed",
        }
    ]
    dao.clear_stale_claim.return_value = Decimal("0")
    dao.insert_open_position.return_value = PositionCreated(position_id=78)
    dao.update_intent_reconciled.return_value = None
    dao.update_intent_manual_reconciliation.return_value = None

    executor_buy = AsyncMock(
        return_value={
            "tx_sig": "TX_RECOVERED_METRIC_FAIL",
            "price_usd": Decimal("1.25"),
            "qty_out": Decimal("40"),
            "qty_in": Decimal("50"),
            "fee_lamports": 5000,
            "slippage_bps": 50,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    worker, _, bankroll, _registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=executor_buy,
    )
    bankroll.commit_trade_settlement = AsyncMock(
        return_value=SettlementFailed(code="db_error", message="db down")
    )
    worker.recovery_manager.db = dao
    worker.metrics.increment_positions_recovered = AsyncMock(
        side_effect=RuntimeError("metric down")
    )
    worker.metrics.increment_stale_claims_reaped.return_value = None

    phase2_result = await worker.processor.process(pred, worker_id=worker.worker_id)
    assert phase2_result["execution_success"] is True

    intent_id = dao.create_execution_intent.await_args.kwargs["intent_id"]
    dao.get_unreconciled_intents_for_claim.return_value = [
        {
            "intent_id": intent_id,
            "pool_address": pred["pool_address"],
            "token_address": pred["main_token_address"],
            "amount_usd": Decimal("100.00"),
            "tx_signature": "TX_RECOVERED_METRIC_FAIL",
            "created_at": datetime.now(timezone.utc),
        }
    ]

    worker.recovery_manager._verify_trade_on_chain = AsyncMock(  # type: ignore[method-assign]
        return_value="confirmed"
    )
    worker.recovery_manager.reconstruct_buy_from_chain = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "tx_sig": "TX_RECOVERED_METRIC_FAIL",
            "price_usd": "1.25",
            "qty_in": "50.0",
            "qty_out": "40.0",
            "fee_lamports": 5000,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    caplog.set_level(logging.ERROR, logger="RecoveryManager")
    await worker.recovery_manager.reap_stale_claims()

    dao.clear_stale_claim.assert_awaited_once()
    dao.insert_open_position.assert_awaited_once()
    trade_logger.log_buy.assert_awaited_once()
    dao.update_intent_reconciled.assert_awaited_once_with(ANY, intent_id)
    dao.update_intent_manual_reconciliation.assert_not_awaited()
    worker.metrics.increment_positions_recovered.assert_awaited_once()
    assert "Failed to reconstruct position" not in caplog.text


@pytest.mark.asyncio
async def test_reaper_with_real_signature_and_ambiguous_verification_leaves_claim_intact(
    mock_db_core: Any,
) -> None:
    """A stale claim with a real tx must not be refunded when verification is unknown."""
    cfg = _StubConfig()
    pred = _make_prediction(
        pool_address="pool_reaper_unknown",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["main_token_address"] = "token_unknown"
    dao = _make_trading_dao(predictions=[pred])
    dao.get_stale_claims.return_value = [
        {"pool_address": "pool_reaper_unknown", "claimed_by": "worker_crashed"}
    ]
    dao.get_unreconciled_intents_for_claim.return_value = [
        {
            "intent_id": 71,
            "pool_address": pred["pool_address"],
            "token_address": pred["main_token_address"],
            "amount_usd": Decimal("100.00"),
            "tx_signature": "TX_UNKNOWN",
            "created_at": datetime.now(timezone.utc),
        }
    ]
    dao.clear_stale_claim.return_value = Decimal("100.00")
    dao.update_intent_failed.return_value = None
    dao.update_intent_reconciled.return_value = None
    dao.update_intent_manual_reconciliation.return_value = None

    worker, _, bankroll, _registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=AsyncMock(),
    )
    bankroll.commit_trade_settlement = AsyncMock(
        return_value=SettlementFailed(code="db_error", message="db down")
    )
    worker.recovery_manager.db = dao
    worker.metrics.increment_positions_recovered.return_value = None
    worker.metrics.increment_stale_claims_reaped.return_value = None
    worker.recovery_manager._verify_trade_on_chain = AsyncMock(  # type: ignore[method-assign]
        return_value="unknown"
    )
    worker.recovery_manager.reconstruct_buy_from_chain = AsyncMock(  # type: ignore[method-assign]
        return_value=None
    )

    await worker.recovery_manager.reap_stale_claims()

    worker.recovery_manager._verify_trade_on_chain.assert_awaited_once_with(
        "TX_UNKNOWN"
    )
    worker.recovery_manager.reconstruct_buy_from_chain.assert_not_awaited()
    dao.clear_stale_claim.assert_not_awaited()
    dao.clear_claims_and_mark_processed.assert_not_awaited()
    dao.update_intent_failed.assert_not_awaited()
    dao.update_intent_reconciled.assert_not_awaited()
    dao.update_intent_manual_reconciliation.assert_not_awaited()
    trade_logger.log_buy.assert_not_awaited()
    bankroll.commit_trade_settlement.assert_not_awaited()
    worker.metrics.increment_positions_recovered.assert_not_awaited()
    worker.metrics.increment_stale_claims_reaped.assert_not_awaited()


@pytest.mark.asyncio
async def test_reaper_with_expired_missing_signature_fails_intent_and_refunds_claim(
    mock_db_core: Any,
) -> None:
    """An expired no-signature intent should be failed and refunded on the reaper path."""
    cfg = _StubConfig()
    pred = _make_prediction(
        pool_address="pool_reaper_expired_missing_sig",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["main_token_address"] = "token_expired_missing_sig"
    dao = _make_trading_dao(predictions=[pred])
    dao.get_stale_claims.return_value = [
        {
            "pool_address": "pool_reaper_expired_missing_sig",
            "claimed_by": "worker_crashed",
        }
    ]
    dao.get_unreconciled_intents_for_claim.return_value = [
        {
            "intent_id": 73,
            "pool_address": pred["pool_address"],
            "token_address": pred["main_token_address"],
            "amount_usd": Decimal("100.00"),
            "tx_signature": None,
            "created_at": datetime.now(timezone.utc) - timedelta(minutes=6),
        }
    ]
    dao.clear_stale_claim.return_value = Decimal("100.00")
    dao.update_intent_failed.return_value = None
    dao.update_intent_reconciled.return_value = None
    dao.update_intent_manual_reconciliation.return_value = None

    worker, _, bankroll, _registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=AsyncMock(),
    )
    bankroll.commit_trade_settlement = AsyncMock(
        return_value=SettlementBooked(new_balance=Decimal("1080.00"))
    )
    worker.recovery_manager.db = dao
    worker.metrics.increment_positions_recovered.return_value = None
    worker.metrics.increment_stale_claims_reaped.return_value = None
    worker.recovery_manager._verify_trade_on_chain = AsyncMock(  # type: ignore[method-assign]
        return_value="confirmed"
    )
    worker.recovery_manager.reconstruct_buy_from_chain = AsyncMock(  # type: ignore[method-assign]
        return_value=None
    )

    await worker.recovery_manager.reap_stale_claims()

    worker.recovery_manager._verify_trade_on_chain.assert_not_awaited()
    worker.recovery_manager.reconstruct_buy_from_chain.assert_not_awaited()
    dao.update_intent_failed.assert_awaited_once_with(73)
    dao.update_intent_reconciled.assert_not_awaited()
    dao.update_intent_manual_reconciliation.assert_not_awaited()
    dao.clear_stale_claim.assert_awaited_once_with(
        ANY, "pool_reaper_expired_missing_sig"
    )
    dao.clear_claims_and_mark_processed.assert_not_awaited()
    trade_logger.log_buy.assert_not_awaited()
    bankroll.commit_trade_settlement.assert_awaited_once_with(Decimal("100.00"), ANY)
    worker.metrics.increment_positions_recovered.assert_not_awaited()
    worker.metrics.increment_stale_claims_reaped.assert_awaited_once()


@pytest.mark.asyncio
async def test_reaper_silent_settlement_failure_does_not_count_refund_as_reaped(
    mock_db_core: Any,
) -> None:
    """A silent bankroll settlement failure must not be counted as a completed refund."""
    cfg = _StubConfig()
    pred = _make_prediction(
        pool_address="pool_reaper_silent_settlement_failure",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["main_token_address"] = "token_silent_settlement_failure"
    dao = _make_trading_dao(predictions=[pred])
    dao.get_stale_claims.return_value = [
        {
            "pool_address": "pool_reaper_silent_settlement_failure",
            "claimed_by": "worker_crashed",
        }
    ]
    dao.get_unreconciled_intents_for_claim.return_value = [
        {
            "intent_id": 74,
            "pool_address": pred["pool_address"],
            "token_address": pred["main_token_address"],
            "amount_usd": Decimal("100.00"),
            "tx_signature": None,
            "created_at": datetime.now(timezone.utc) - timedelta(minutes=6),
        }
    ]
    dao.clear_stale_claim.return_value = Decimal("100.00")
    dao.update_intent_failed.return_value = None
    dao.update_intent_reconciled.return_value = None
    dao.update_intent_manual_reconciliation.return_value = None

    worker, _, bankroll, _registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=AsyncMock(),
    )
    bankroll.commit_trade_settlement = AsyncMock(
        return_value=SettlementFailed(code="db_error", message="db down")
    )
    worker.recovery_manager.db = dao
    worker.metrics.increment_positions_recovered.return_value = None
    worker.metrics.increment_stale_claims_reaped.return_value = None
    worker.recovery_manager._verify_trade_on_chain = AsyncMock(  # type: ignore[method-assign]
        return_value="confirmed"
    )
    worker.recovery_manager.reconstruct_buy_from_chain = AsyncMock(  # type: ignore[method-assign]
        return_value=None
    )

    await worker.recovery_manager.reap_stale_claims()

    worker.recovery_manager._verify_trade_on_chain.assert_not_awaited()
    worker.recovery_manager.reconstruct_buy_from_chain.assert_not_awaited()
    dao.update_intent_failed.assert_awaited_once_with(74)
    dao.update_intent_reconciled.assert_not_awaited()
    dao.update_intent_manual_reconciliation.assert_not_awaited()
    dao.clear_stale_claim.assert_awaited_once_with(
        ANY, "pool_reaper_silent_settlement_failure"
    )
    dao.clear_claims_and_mark_processed.assert_not_awaited()
    trade_logger.log_buy.assert_not_awaited()
    bankroll.commit_trade_settlement.assert_awaited_once_with(Decimal("100.00"), ANY)
    worker.metrics.increment_positions_recovered.assert_not_awaited()
    worker.metrics.increment_stale_claims_reaped.assert_not_awaited()


@pytest.mark.asyncio
async def test_reaper_metric_failure_after_refund_does_not_abort_reap(
    mock_db_core: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """A stale-claim metric failure should not undo an otherwise successful refund."""
    cfg = _StubConfig()
    pred = _make_prediction(
        pool_address="pool_reaper_metric_failure_after_refund",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["main_token_address"] = "token_metric_failure_after_refund"
    dao = _make_trading_dao(predictions=[pred])
    dao.get_stale_claims.return_value = [
        {
            "pool_address": "pool_reaper_metric_failure_after_refund",
            "claimed_by": "worker_crashed",
        }
    ]
    dao.get_unreconciled_intents_for_claim.return_value = [
        {
            "intent_id": 75,
            "pool_address": pred["pool_address"],
            "token_address": pred["main_token_address"],
            "amount_usd": Decimal("100.00"),
            "tx_signature": None,
            "created_at": datetime.now(timezone.utc) - timedelta(minutes=6),
        }
    ]
    dao.clear_stale_claim.return_value = Decimal("100.00")
    dao.update_intent_failed.return_value = None
    dao.update_intent_reconciled.return_value = None
    dao.update_intent_manual_reconciliation.return_value = None

    worker, _, bankroll, _registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=AsyncMock(),
    )
    bankroll.commit_trade_settlement = AsyncMock(
        return_value=SettlementBooked(new_balance=Decimal("1080.00"))
    )
    worker.recovery_manager.db = dao
    worker.metrics.increment_positions_recovered.return_value = None
    worker.metrics.increment_stale_claims_reaped = AsyncMock(
        side_effect=RuntimeError("metric down")
    )

    caplog.set_level(logging.ERROR, logger="RecoveryManager")
    await worker.recovery_manager.reap_stale_claims()

    dao.update_intent_failed.assert_awaited_once_with(75)
    dao.clear_stale_claim.assert_awaited_once_with(
        ANY, "pool_reaper_metric_failure_after_refund"
    )
    bankroll.commit_trade_settlement.assert_awaited_once_with(Decimal("100.00"), ANY)
    worker.metrics.increment_stale_claims_reaped.assert_awaited_once()
    trade_logger.log_buy.assert_not_awaited()
    assert "Error reaping stale claim" not in caplog.text


@pytest.mark.asyncio
async def test_reaper_mixed_claim_outcomes_stay_isolated_within_single_sweep(
    mock_db_core: Any,
) -> None:
    """One reaper pass should reconstruct, refund, and hold claims independently."""
    cfg = _StubConfig()
    recover_pred = _make_prediction(
        pool_address="pool_reaper_batch_recover",
        ts_utc=datetime.now(timezone.utc),
    )
    recover_pred["main_token_address"] = "token_batch_recover"

    refund_pred = _make_prediction(
        pool_address="pool_reaper_batch_refund",
        ts_utc=datetime.now(timezone.utc),
    )
    refund_pred["main_token_address"] = "token_batch_refund"

    hold_pred = _make_prediction(
        pool_address="pool_reaper_batch_hold",
        ts_utc=datetime.now(timezone.utc),
    )
    hold_pred["main_token_address"] = "token_batch_hold"

    dao = _make_trading_dao(predictions=[recover_pred, refund_pred, hold_pred])
    dao.get_stale_claims.return_value = [
        {"pool_address": recover_pred["pool_address"], "claimed_by": "worker_a"},
        {"pool_address": refund_pred["pool_address"], "claimed_by": "worker_b"},
        {"pool_address": hold_pred["pool_address"], "claimed_by": "worker_c"},
    ]
    dao.get_unreconciled_intents_for_claim.side_effect = [
        [
            {
                "intent_id": 81,
                "pool_address": recover_pred["pool_address"],
                "token_address": recover_pred["main_token_address"],
                "amount_usd": Decimal("100.00"),
                "tx_signature": "TX_BATCH_RECOVER",
                "created_at": datetime.now(timezone.utc),
            }
        ],
        [
            {
                "intent_id": 82,
                "pool_address": refund_pred["pool_address"],
                "token_address": refund_pred["main_token_address"],
                "amount_usd": Decimal("80.00"),
                "tx_signature": None,
                "created_at": datetime.now(timezone.utc) - timedelta(minutes=6),
            }
        ],
        [
            {
                "intent_id": 83,
                "pool_address": hold_pred["pool_address"],
                "token_address": hold_pred["main_token_address"],
                "amount_usd": Decimal("120.00"),
                "tx_signature": "TX_BATCH_UNKNOWN",
                "created_at": datetime.now(timezone.utc),
            }
        ],
    ]
    dao.clear_stale_claim.side_effect = [Decimal("0"), Decimal("80.00")]
    dao.insert_open_position.return_value = PositionCreated(position_id=81)
    dao.update_intent_failed.return_value = None
    dao.update_intent_reconciled.return_value = None
    dao.update_intent_manual_reconciliation.return_value = None

    worker, _, bankroll, _registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=AsyncMock(),
    )
    bankroll.commit_trade_settlement = AsyncMock(
        return_value=SettlementBooked(new_balance=Decimal("1080.00"))
    )
    worker.recovery_manager.db = dao
    worker.metrics.increment_positions_recovered.return_value = None
    worker.metrics.increment_stale_claims_reaped.return_value = None

    async def verify_trade_on_chain(tx_sig: str) -> str:
        if tx_sig == "TX_BATCH_RECOVER":
            return "confirmed"
        if tx_sig == "TX_BATCH_UNKNOWN":
            return "unknown"
        raise AssertionError(f"unexpected tx_sig: {tx_sig}")

    worker.recovery_manager._verify_trade_on_chain = AsyncMock(  # type: ignore[method-assign]
        side_effect=verify_trade_on_chain
    )
    worker.recovery_manager.reconstruct_buy_from_chain = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "tx_sig": "TX_BATCH_RECOVER",
            "price_usd": "1.25",
            "qty_in": "50.0",
            "qty_out": "40.0",
            "fee_lamports": 5000,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    await worker.recovery_manager.reap_stale_claims()

    assert [
        call.args[0] for call in dao.get_unreconciled_intents_for_claim.await_args_list
    ] == [
        recover_pred["pool_address"],
        refund_pred["pool_address"],
        hold_pred["pool_address"],
    ]
    assert [
        call.args[0]
        for call in worker.recovery_manager._verify_trade_on_chain.await_args_list
    ] == [
        "TX_BATCH_RECOVER",
        "TX_BATCH_UNKNOWN",
    ]
    worker.recovery_manager.reconstruct_buy_from_chain.assert_awaited_once_with(
        "TX_BATCH_RECOVER",
        "token_batch_recover",
        settlement_mint=None,
    )
    assert [call.args[1] for call in dao.clear_stale_claim.await_args_list] == [
        recover_pred["pool_address"],
        refund_pred["pool_address"],
    ]
    dao.insert_open_position.assert_awaited_once()
    dao.clear_claims_and_mark_processed.assert_awaited_once_with(
        ANY, [recover_pred["pool_address"]]
    )
    dao.update_intent_reconciled.assert_awaited_once_with(ANY, 81)
    dao.update_intent_failed.assert_awaited_once_with(82)
    dao.update_intent_manual_reconciliation.assert_not_awaited()
    trade_logger.log_buy.assert_awaited_once()
    bankroll.commit_trade_settlement.assert_awaited_once_with(Decimal("80.00"), ANY)
    worker.metrics.increment_positions_recovered.assert_awaited_once()
    worker.metrics.increment_stale_claims_reaped.assert_awaited_once()


@pytest.mark.asyncio
async def test_reaper_claim_error_continues_to_later_recover_and_refund_paths(
    mock_db_core: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A single claim-local failure should not stop later reaper work in the same pass."""
    cfg = _StubConfig()
    broken_pred = _make_prediction(
        pool_address="pool_reaper_broken_first",
        ts_utc=datetime.now(timezone.utc),
    )
    broken_pred["main_token_address"] = "token_broken_first"

    recover_pred = _make_prediction(
        pool_address="pool_reaper_recover_after_error",
        ts_utc=datetime.now(timezone.utc),
    )
    recover_pred["main_token_address"] = "token_recover_after_error"

    refund_pred = _make_prediction(
        pool_address="pool_reaper_refund_after_error",
        ts_utc=datetime.now(timezone.utc),
    )
    refund_pred["main_token_address"] = "token_refund_after_error"

    dao = _make_trading_dao(predictions=[broken_pred, recover_pred, refund_pred])
    dao.get_stale_claims.return_value = [
        {"pool_address": broken_pred["pool_address"], "claimed_by": "worker_a"},
        {"pool_address": recover_pred["pool_address"], "claimed_by": "worker_b"},
        {"pool_address": refund_pred["pool_address"], "claimed_by": "worker_c"},
    ]
    dao.get_unreconciled_intents_for_claim.side_effect = [
        RuntimeError("intent lookup down"),
        [
            {
                "intent_id": 91,
                "pool_address": recover_pred["pool_address"],
                "token_address": recover_pred["main_token_address"],
                "amount_usd": Decimal("100.00"),
                "tx_signature": "TX_RECOVER_AFTER_ERROR",
                "created_at": datetime.now(timezone.utc),
            }
        ],
        [
            {
                "intent_id": 92,
                "pool_address": refund_pred["pool_address"],
                "token_address": refund_pred["main_token_address"],
                "amount_usd": Decimal("80.00"),
                "tx_signature": None,
                "created_at": datetime.now(timezone.utc) - timedelta(minutes=6),
            }
        ],
    ]
    dao.clear_stale_claim.side_effect = [Decimal("0"), Decimal("80.00")]
    dao.insert_open_position.return_value = PositionCreated(position_id=91)
    dao.update_intent_failed.return_value = None
    dao.update_intent_reconciled.return_value = None
    dao.update_intent_manual_reconciliation.return_value = None

    worker, _, bankroll, _registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=AsyncMock(),
    )
    bankroll.commit_trade_settlement = AsyncMock(
        return_value=SettlementBooked(new_balance=Decimal("1080.00"))
    )
    worker.recovery_manager.db = dao
    worker.metrics.increment_positions_recovered.return_value = None
    worker.metrics.increment_stale_claims_reaped.return_value = None
    worker.recovery_manager._verify_trade_on_chain = AsyncMock(  # type: ignore[method-assign]
        return_value="confirmed"
    )
    worker.recovery_manager.reconstruct_buy_from_chain = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "tx_sig": "TX_RECOVER_AFTER_ERROR",
            "price_usd": "1.25",
            "qty_in": "50.0",
            "qty_out": "40.0",
            "fee_lamports": 5000,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    caplog.set_level(logging.ERROR, logger="RecoveryManager")
    await worker.recovery_manager.reap_stale_claims()

    assert [
        call.args[0] for call in dao.get_unreconciled_intents_for_claim.await_args_list
    ] == [
        broken_pred["pool_address"],
        recover_pred["pool_address"],
        refund_pred["pool_address"],
    ]
    assert "Error reaping stale claim for pool_reaper_broken_first" in caplog.text
    assert "intent lookup down" in caplog.text
    worker.recovery_manager._verify_trade_on_chain.assert_awaited_once_with(
        "TX_RECOVER_AFTER_ERROR"
    )
    worker.recovery_manager.reconstruct_buy_from_chain.assert_awaited_once_with(
        "TX_RECOVER_AFTER_ERROR",
        "token_recover_after_error",
        settlement_mint=None,
    )
    assert [call.args[1] for call in dao.clear_stale_claim.await_args_list] == [
        recover_pred["pool_address"],
        refund_pred["pool_address"],
    ]
    dao.insert_open_position.assert_awaited_once()
    dao.clear_claims_and_mark_processed.assert_awaited_once_with(
        ANY, [recover_pred["pool_address"]]
    )
    dao.update_intent_reconciled.assert_awaited_once_with(ANY, 91)
    dao.update_intent_failed.assert_awaited_once_with(92)
    dao.update_intent_manual_reconciliation.assert_not_awaited()
    trade_logger.log_buy.assert_awaited_once()
    bankroll.commit_trade_settlement.assert_awaited_once_with(Decimal("80.00"), ANY)
    worker.metrics.increment_positions_recovered.assert_awaited_once()
    worker.metrics.increment_stale_claims_reaped.assert_awaited_once()


@pytest.mark.asyncio
async def test_reaper_duplicate_replay_flags_manual_without_refund(
    mock_db_core: Any,
) -> None:
    """Duplicate replay during reconstruction should escalate to manual review, not refund."""
    cfg = _StubConfig()
    pred = _make_prediction(
        pool_address="pool_reaper_duplicate",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["main_token_address"] = "token_duplicate"
    dao = _make_trading_dao(predictions=[pred])
    dao.get_stale_claims.return_value = [
        {"pool_address": "pool_reaper_duplicate", "claimed_by": "worker_crashed"}
    ]
    dao.get_unreconciled_intents_for_claim.return_value = [
        {
            "intent_id": 72,
            "pool_address": pred["pool_address"],
            "token_address": pred["main_token_address"],
            "amount_usd": Decimal("100.00"),
            "tx_signature": "TX_DUPLICATE",
            "created_at": datetime.now(timezone.utc),
        }
    ]
    dao.clear_stale_claim.return_value = Decimal("0")
    dao.insert_open_position.return_value = PositionExists(code="duplicate_tx_sig")
    dao.update_intent_reconciled.return_value = None
    dao.update_intent_manual_reconciliation.return_value = None

    worker, _, bankroll, _registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=AsyncMock(),
    )
    bankroll.commit_trade_settlement = AsyncMock(
        return_value=SettlementFailed(code="db_error", message="db down")
    )
    worker.recovery_manager.db = dao
    worker.metrics.increment_positions_recovered.return_value = None
    worker.metrics.increment_stale_claims_reaped.return_value = None
    worker.recovery_manager._verify_trade_on_chain = AsyncMock(  # type: ignore[method-assign]
        return_value="confirmed"
    )
    worker.recovery_manager.reconstruct_buy_from_chain = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "tx_sig": "TX_DUPLICATE",
            "price_usd": "1.25",
            "qty_in": "50.0",
            "qty_out": "40.0",
            "fee_lamports": 5000,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    await worker.recovery_manager.reap_stale_claims()

    worker.recovery_manager._verify_trade_on_chain.assert_awaited_once_with(
        "TX_DUPLICATE"
    )
    worker.recovery_manager.reconstruct_buy_from_chain.assert_awaited_once_with(
        "TX_DUPLICATE",
        "token_duplicate",
        settlement_mint=None,
    )
    dao.clear_stale_claim.assert_awaited_once()
    dao.insert_open_position.assert_awaited_once()
    dao.update_intent_manual_reconciliation.assert_awaited_once_with(
        ANY,
        72,
        "duplicate replay detected: position already exists for tx_signature",
        "TX_DUPLICATE",
    )
    dao.update_intent_reconciled.assert_not_awaited()
    dao.clear_claims_and_mark_processed.assert_not_awaited()
    trade_logger.log_buy.assert_not_awaited()
    bankroll.commit_trade_settlement.assert_not_awaited()
    worker.metrics.increment_positions_recovered.assert_not_awaited()
    worker.metrics.increment_stale_claims_reaped.assert_not_awaited()


@pytest.mark.asyncio
async def test_reaper_manual_required_claim_remains_fail_closed_without_refund(
    mock_db_core: Any,
) -> None:
    """A claim escalated to manual reconciliation must never be auto-refunded later."""
    cfg = _StubConfig()
    pred = _make_prediction(
        pool_address="pool_reaper_manual_required",
        ts_utc=datetime.now(timezone.utc),
    )
    pred["main_token_address"] = "token_manual_required"
    dao = _make_trading_dao(predictions=[pred])
    dao.get_stale_claims.return_value = [
        {
            "pool_address": "pool_reaper_manual_required",
            "claimed_by": "worker_crashed",
        }
    ]
    dao.get_recovery_intents_for_claim.return_value = [
        {
            "intent_id": 88,
            "pool_address": pred["pool_address"],
            "token_address": pred["main_token_address"],
            "amount_usd": Decimal("100.00"),
            "tx_signature": "TX_MANUAL",
            "execution_status": "manual_required",
            "created_at": datetime.now(timezone.utc),
            "reconciled_at": datetime.now(timezone.utc),
        }
    ]
    dao.get_recovery_intents_for_claim.side_effect = None

    worker, _, bankroll, _registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=AsyncMock(),
    )
    worker.recovery_manager.db = dao
    worker.metrics.increment_recovery_outcome.return_value = None
    worker.metrics.increment_stale_claims_reaped.return_value = None

    await worker.recovery_manager.reap_stale_claims()

    dao.clear_stale_claim.assert_not_awaited()
    dao.clear_claims_and_mark_processed.assert_not_awaited()
    bankroll.commit_trade_settlement.assert_not_called()
    bankroll.commit_reservation.assert_not_awaited()
    trade_logger.log_buy.assert_not_awaited()
    worker.metrics.increment_recovery_outcome.assert_awaited_once_with(
        stage="reaper",
        result="manual_required",
    )
    worker.metrics.increment_stale_claims_reaped.assert_not_awaited()


@pytest.mark.asyncio
async def test_process_batch_dry_run_skips_execution_and_marks_failed(
    mock_db_core: Any,
) -> None:
    """Dry-run mode skips execution but still clears claims as failed."""
    cfg = _StubConfig()
    cfg.TRADING_DRY_RUN = True

    pred = _make_prediction(pool_address="pool_dry", ts_utc=datetime.now(timezone.utc))
    dao = _make_trading_dao(predictions=[pred])

    executor_buy = AsyncMock()
    worker, _, bankroll, _, _ = _make_worker(
        config=cfg, db_core=mock_db_core, trading_dao=dao, executor_buy=executor_buy
    )

    processed = await worker._process_batch()

    assert processed == 1
    executor_buy.assert_not_awaited()
    bankroll.reserve_capital_atomic.assert_not_awaited()
    dao.create_execution_intent.assert_not_awaited()
    dao.clear_claims_and_mark_failed.assert_awaited()


@pytest.mark.asyncio
async def test_stale_prediction_bypasses_when_liquidity_fresh(
    mock_db_core: Any,
) -> None:
    """Phase 1 bypasses prediction staleness when liquidity age is fresh."""
    cfg = _StubConfig()

    stale_ts = datetime.now(timezone.utc) - timedelta(
        seconds=PREDICTION_FRESHNESS_THRESHOLD_SECONDS + 10
    )
    pred = _make_prediction(pool_address="pool_stale_bypass", ts_utc=stale_ts)
    dao = _make_trading_dao(predictions=[pred])
    dao.get_pool_liquidity_age_seconds.return_value = Decimal("10")

    executor_buy = AsyncMock(
        return_value={"tx_sig": "TX_BYPASS", "price_usd": "2.0", "qty_out": "10.0"}
    )
    worker, _, _, _, _ = _make_worker(
        config=cfg, db_core=mock_db_core, trading_dao=dao, executor_buy=executor_buy
    )

    processed = await worker._process_batch()

    assert processed == 1
    dao.mark_predictions_skipped.assert_not_awaited()
    executor_buy.assert_awaited_once()


@pytest.mark.asyncio
async def test_stale_prediction_skipped_when_liquidity_not_fresh(
    mock_db_core: Any,
) -> None:
    """Stale predictions are skipped (and never reach Phase 2) without a fresh-liquidity override."""
    cfg = _StubConfig()

    stale_ts = datetime.now(timezone.utc) - timedelta(
        seconds=PREDICTION_FRESHNESS_THRESHOLD_SECONDS + 10
    )
    pred = _make_prediction(pool_address="pool_stale_skip", ts_utc=stale_ts)
    dao = _make_trading_dao(predictions=[pred])
    dao.get_pool_liquidity_age_seconds.return_value = Decimal(
        str(LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS + 10)
    )

    executor_buy = AsyncMock()
    worker, _, _, _, _ = _make_worker(
        config=cfg, db_core=mock_db_core, trading_dao=dao, executor_buy=executor_buy
    )

    processed = await worker._process_batch()

    assert processed == 0
    dao.mark_predictions_skipped.assert_awaited_once()
    executor_buy.assert_not_awaited()


@pytest.mark.asyncio
async def test_malformed_claimed_prediction_does_not_block_later_fresh_prediction(
    mock_db_core: Any,
) -> None:
    """One malformed claimed row should not stop a later valid prediction from processing."""
    cfg = _StubConfig()

    bad_pred = {
        "pool_address": "pool_claim_poison",
        "main_token_address": "token_claim_poison",
        "buy_prediction_set": [1],
        "buy_probability": 0.9,
        "entry_liquidity_usd": 5000.0,
    }
    good_pred = _make_prediction(
        pool_address="pool_claim_good",
        ts_utc=datetime.now(timezone.utc),
    )
    dao = _make_trading_dao(predictions=[bad_pred, good_pred])

    executor_buy = AsyncMock(
        return_value={
            "tx_sig": "TX_GOOD",
            "price_usd": Decimal("1.25"),
            "qty_out": Decimal("40"),
            "qty_in": Decimal("50"),
            "fee_lamports": 5000,
            "slippage_bps": 50,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    worker, _, bankroll, registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=executor_buy,
    )

    processed = await worker._process_batch()

    assert processed == 1
    dao.mark_predictions_skipped.assert_awaited_once_with(ANY, ["pool_claim_poison"])
    executor_buy.assert_awaited_once()
    registry.create_position.assert_awaited_once()
    trade_logger.log_buy.assert_awaited_once()
    bankroll.commit_reservation.assert_awaited_once()
    dao.clear_claims_and_mark_processed.assert_awaited_once()


@pytest.mark.asyncio
async def test_claim_batch_skip_write_failure_does_not_block_later_fresh_prediction(
    mock_db_core: Any,
) -> None:
    """A malformed-row skip write failure should not stop a later valid prediction."""
    cfg = _StubConfig()

    bad_pred = {
        "pool_address": "pool_claim_skip_write_failure",
        "main_token_address": "token_claim_skip_write_failure",
        "ts_utc": "bad",
        "buy_prediction_set": [1],
        "buy_probability": 0.9,
        "entry_liquidity_usd": 5000.0,
    }
    good_pred = _make_prediction(
        pool_address="pool_claim_good_after_skip_failure",
        ts_utc=datetime.now(timezone.utc),
    )
    dao = _make_trading_dao(predictions=[bad_pred, good_pred])

    async def mark_predictions_skipped(
        _session: Any, pool_addresses: list[str]
    ) -> None:
        assert pool_addresses == ["pool_claim_skip_write_failure"]
        raise RuntimeError("db down")

    dao.mark_predictions_skipped = AsyncMock(side_effect=mark_predictions_skipped)

    executor_buy = AsyncMock(
        return_value={
            "tx_sig": "TX_GOOD_SKIP_WRITE",
            "price_usd": Decimal("1.25"),
            "qty_out": Decimal("40"),
            "qty_in": Decimal("50"),
            "fee_lamports": 5000,
            "slippage_bps": 50,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    worker, _, bankroll, registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=executor_buy,
    )

    processed = await worker._process_batch()

    assert processed == 1
    dao.mark_predictions_skipped.assert_awaited_once()
    executor_buy.assert_awaited_once()
    registry.create_position.assert_awaited_once()
    trade_logger.log_buy.assert_awaited_once()
    bankroll.commit_reservation.assert_awaited_once()
    dao.clear_claims_and_mark_processed.assert_awaited_once()


@pytest.mark.asyncio
async def test_claim_batch_liquidity_lookup_failure_does_not_block_later_fresh_prediction(
    mock_db_core: Any,
) -> None:
    """A stale-row liquidity lookup failure should not stop a later valid prediction."""
    cfg = _StubConfig()

    stale_ts = datetime.now(timezone.utc) - timedelta(
        seconds=PREDICTION_FRESHNESS_THRESHOLD_SECONDS + 10
    )
    stale_pred = _make_prediction(
        pool_address="pool_stale_liq_lookup_failure",
        ts_utc=stale_ts,
    )
    good_pred = _make_prediction(
        pool_address="pool_claim_good_after_liq_lookup_failure",
        ts_utc=datetime.now(timezone.utc),
    )
    dao = _make_trading_dao(predictions=[stale_pred, good_pred])
    dao.get_pool_liquidity_age_seconds = AsyncMock(side_effect=RuntimeError("db down"))

    executor_buy = AsyncMock(
        return_value={
            "tx_sig": "TX_GOOD_LIQ_LOOKUP",
            "price_usd": Decimal("1.25"),
            "qty_out": Decimal("40"),
            "qty_in": Decimal("50"),
            "fee_lamports": 5000,
            "slippage_bps": 50,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    worker, _, bankroll, registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=executor_buy,
    )

    processed = await worker._process_batch()

    assert processed == 1
    dao.get_pool_liquidity_age_seconds.assert_awaited_once()
    dao.mark_predictions_skipped.assert_awaited_once_with(
        ANY, ["pool_stale_liq_lookup_failure"]
    )
    executor_buy.assert_awaited_once()
    registry.create_position.assert_awaited_once()
    trade_logger.log_buy.assert_awaited_once()
    bankroll.commit_reservation.assert_awaited_once()
    dao.clear_claims_and_mark_processed.assert_awaited_once()


@pytest.mark.asyncio
async def test_claim_batch_nondict_row_does_not_block_later_fresh_prediction(
    mock_db_core: Any,
) -> None:
    """A non-dict claimed row should not stop a later valid prediction."""
    cfg = _StubConfig()

    bad_row: Any = "bad-claimed-row"
    good_pred = _make_prediction(
        pool_address="pool_claim_good_after_nondict_row",
        ts_utc=datetime.now(timezone.utc),
    )
    dao = _make_trading_dao(predictions=[bad_row, good_pred])

    executor_buy = AsyncMock(
        return_value={
            "tx_sig": "TX_GOOD_NONDICT_ROW",
            "price_usd": Decimal("1.25"),
            "qty_out": Decimal("40"),
            "qty_in": Decimal("50"),
            "fee_lamports": 5000,
            "slippage_bps": 50,
            "slot": 123,
            "block_time": 1_710_000_000,
        }
    )

    worker, _, bankroll, registry, trade_logger = _make_worker(
        config=cfg,
        db_core=mock_db_core,
        trading_dao=dao,
        executor_buy=executor_buy,
    )

    processed = await worker._process_batch()

    assert processed == 1
    dao.mark_predictions_skipped.assert_not_awaited()
    executor_buy.assert_awaited_once()
    registry.create_position.assert_awaited_once()
    trade_logger.log_buy.assert_awaited_once()
    bankroll.commit_reservation.assert_awaited_once()
    dao.clear_claims_and_mark_processed.assert_awaited_once()


@pytest.mark.asyncio
async def test_security_block_prevents_execution_and_marks_blocked(
    mock_db_core: Any,
) -> None:
    """Security blocks short-circuit Phase 2 and reconcile as blocked."""
    cfg = _StubConfig()
    pred = _make_prediction(
        pool_address="pool_blocked", ts_utc=datetime.now(timezone.utc)
    )
    dao = _make_trading_dao(predictions=[pred])

    executor_buy = AsyncMock()
    worker, _, bankroll, _, _ = _make_worker(
        config=cfg, db_core=mock_db_core, trading_dao=dao, executor_buy=executor_buy
    )

    async def blocked(
        _token: str, _pool: str
    ) -> tuple[bool, str | None, dict[str, Any]]:
        return False, "freeze_authority", {"status": "blocked"}

    worker.screener.check_token_security = blocked  # type: ignore[method-assign]

    processed = await worker._process_batch()

    assert processed == 1
    executor_buy.assert_not_awaited()
    bankroll.reserve_capital_atomic.assert_not_awaited()
    dao.mark_prediction_blocked.assert_awaited()
    dao.clear_claims_and_mark_failed.assert_awaited()


@pytest.mark.asyncio
async def test_insufficient_liquidity_rejects_and_marks_failed(
    mock_db_core: Any,
) -> None:
    """Engine-level rejection (low liquidity) yields a failed reconciliation and no execution."""
    cfg = _StubConfig()
    pred = _make_prediction(
        pool_address="pool_low_liq", ts_utc=datetime.now(timezone.utc)
    )
    dao = _make_trading_dao(predictions=[pred])
    dao.get_latest_liquidity_with_timestamp.return_value = {
        "liquidity_usd": Decimal("10"),
        "timestamp": datetime.now(timezone.utc),
    }

    executor_buy = AsyncMock()
    worker, _, bankroll, _, _ = _make_worker(
        config=cfg, db_core=mock_db_core, trading_dao=dao, executor_buy=executor_buy
    )

    processed = await worker._process_batch()

    assert processed == 1
    executor_buy.assert_not_awaited()
    bankroll.reserve_capital_atomic.assert_not_awaited()
    dao.clear_claims_and_mark_failed.assert_awaited()


@pytest.mark.asyncio
async def test_onchain_slippage_error_rolls_back_and_marks_failed(
    mock_db_core: Any,
) -> None:
    """With retry disabled by default, a slippage error results in a single attempt and rollback."""
    cfg = _StubConfig()
    pred = _make_prediction(pool_address="pool_slip", ts_utc=datetime.now(timezone.utc))
    dao = _make_trading_dao(predictions=[pred])

    executor_buy = AsyncMock(
        side_effect=SlippageOnchainError("slippage", code=6000, program="JUP")
    )
    worker, _, bankroll, _, _ = _make_worker(
        config=cfg, db_core=mock_db_core, trading_dao=dao, executor_buy=executor_buy
    )

    processed = await worker._process_batch()

    assert processed == 1
    executor_buy.assert_awaited_once()
    bankroll.rollback_reservation.assert_awaited()
    dao.update_intent_failed.assert_awaited()
    dao.clear_claims_and_mark_failed.assert_awaited()


@pytest.mark.asyncio
async def test_permanent_program_error_blocks_prediction(mock_db_core: Any) -> None:
    """Permanent program errors are classified as permanent and reconciled as blocked."""
    cfg = _StubConfig()
    pred = _make_prediction(pool_address="pool_perm", ts_utc=datetime.now(timezone.utc))
    dao = _make_trading_dao(predictions=[pred])

    executor_buy = AsyncMock(
        side_effect=PermanentProgramError("program", code=1234, program="JUP")
    )
    worker, _, bankroll, _, _ = _make_worker(
        config=cfg, db_core=mock_db_core, trading_dao=dao, executor_buy=executor_buy
    )

    processed = await worker._process_batch()

    assert processed == 1
    executor_buy.assert_awaited_once()
    # Rollback may occur in Phase 2 and again in Phase 3 permanent-failure handling.
    assert bankroll.rollback_reservation.await_count >= 1
    dao.mark_prediction_blocked.assert_awaited()
    dao.clear_claims_and_mark_failed.assert_awaited()
