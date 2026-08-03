"""
Integration tests for Phase 3 reconciliation failure paths.

These cover safety behavior when reconciliation cannot finalize a successful Phase 2 outcome:
- Position creation exception => rollback reservation and mark failed
- Incomplete receipt with no signature => flag manual reconciliation and leave claim
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest

from helios.constants import USDC_MINT_ADDRESS
from helios.database.exceptions import QueryError
from helios.database.trading import TradingDataAccess
from helios.trading.entry.reconciliation import ReconciliationHandler
from helios.trading.logger import ExecutedTradesLogger
from helios.trading.metrics import TradingMetricsManager
from helios.trading.recovery.manager import BuyReconstructionResult, RecoveryManager
from helios.trading.registry import OpenPositionRegistry
from helios.trading.result_types import (
    PositionCreateFailed,
    PositionCreated,
    ReservationCommitted,
    ReservationRolledBack,
)

pytestmark = pytest.mark.integration


class _Cfg:
    pass


class _RecordingAsyncCM:
    def __init__(self, session: Any) -> None:
        self.session = session
        self.exit_args: tuple[Any, Any, Any] | None = None

    async def __aenter__(self) -> Any:
        return self.session

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self.exit_args = (exc_type, exc, tb)
        return False


def _make_handler(
    mock_db_core: Any,
) -> tuple[ReconciliationHandler, Any, Any, Any, Any]:
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.clear_claims_and_mark_processed = AsyncMock(return_value=None)
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)
    trading_dao.update_security_result = AsyncMock(return_value=None)
    trading_dao.set_pipeline_boost_flag = AsyncMock(return_value=None)
    trading_dao.mark_prediction_blocked = AsyncMock(return_value=None)

    registry = create_autospec(OpenPositionRegistry, instance=True, spec_set=True)
    trade_logger = create_autospec(ExecutedTradesLogger, instance=True, spec_set=True)
    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)

    bankroll = create_autospec(object, instance=True, spec_set=False)
    bankroll.commit_reservation = AsyncMock(
        return_value=ReservationCommitted(new_balance=Decimal("990"))
    )
    bankroll.rollback_reservation = AsyncMock(
        return_value=ReservationRolledBack(reservation_id=11)
    )

    recovery_manager = create_autospec(RecoveryManager, instance=True, spec_set=True)
    recovery_manager.reconstruct_buy_from_chain = AsyncMock(return_value=None)
    recovery_manager.reconstruct_buy_from_chain_detailed = AsyncMock(
        return_value=BuyReconstructionResult(
            receipt=None,
            failure_reason="transaction not found",
        )
    )
    recovery_manager.flag_for_manual_reconciliation = AsyncMock(return_value=None)

    handler = ReconciliationHandler(
        _Cfg(),
        mock_db_core,
        bankroll=bankroll,
        registry=registry,
        trade_logger=trade_logger,
        metrics=metrics,
        recovery_manager=recovery_manager,
    )
    handler.db = trading_dao
    return handler, trading_dao, bankroll, registry, trade_logger


@pytest.mark.asyncio
async def test_position_creation_failure_flags_manual_and_leaves_claim(
    mock_db_core: Any,
) -> None:
    """A confirmed BUY with local position db_error should stay fail-closed."""
    handler, trading_dao, bankroll, registry, trade_logger = _make_handler(mock_db_core)
    registry.create_position = AsyncMock(
        return_value=PositionCreateFailed(code="db_error", message="db down")
    )
    trade_logger.log_buy = AsyncMock(return_value=None)

    result = {
        "pool_address": "pool_pos_fail",
        "prediction": {"main_token_address": "token_xyz"},
        "intent_id": "intent_pos_fail",
        "trade_size": Decimal("10"),
        "execution_success": True,
        "critical_failure": False,
        "block_reason": None,
        "permanent_failure": False,
        "reservation_succeeded": True,
        "reservation_id": 11,
        "tx_signature": "SIG_OK",
        "execution_receipt": {
            "tx_sig": "SIG_OK",
            "price_usd": "1.0",
            "qty_out": "10.0",
        },
    }

    await handler.reconcile_batch([result])

    registry.create_position.assert_awaited()
    trade_logger.log_buy.assert_not_awaited()
    handler.recovery_manager.flag_for_manual_reconciliation.assert_awaited_once()
    bankroll.rollback_reservation.assert_not_awaited()
    bankroll.commit_reservation.assert_not_awaited()
    trading_dao.clear_claims_and_mark_failed.assert_not_awaited()
    trading_dao.clear_claims_and_mark_processed.assert_not_awaited()


@pytest.mark.asyncio
async def test_incomplete_receipt_reconstructs_and_reconciles_successfully(
    mock_db_core: Any,
) -> None:
    """Incomplete receipts can be reconstructed and still finalize the trade."""
    handler, trading_dao, bankroll, registry, trade_logger = _make_handler(mock_db_core)
    registry.create_position = AsyncMock(return_value=PositionCreated(position_id=77))
    trade_logger.log_buy = AsyncMock(return_value=None)

    reconstructed_receipt = {
        "tx_sig": "SIG_REBUILT",
        "price_usd": "1.25",
        "qty_out": "8.5",
        "qty_in": "10.0",
        "fee_lamports": 7000,
        "slot": 321,
        "block_time": 1_710_000_999,
    }
    handler.recovery_manager.reconstruct_buy_from_chain_detailed = AsyncMock(
        return_value=BuyReconstructionResult(receipt=reconstructed_receipt)
    )

    result = {
        "pool_address": "pool_rebuilt",
        "prediction": {
            "main_token_address": "token_xyz",
            "quote_mint": USDC_MINT_ADDRESS,
        },
        "intent_id": "intent_rebuilt",
        "trade_size": Decimal("10"),
        "execution_success": True,
        "critical_failure": False,
        "block_reason": None,
        "permanent_failure": False,
        "reservation_succeeded": True,
        "reservation_id": 5,
        "tx_signature": "SIG_REBUILT",
        "execution_receipt": {
            "tx_sig": "SIG_REBUILT",
        },
    }

    await handler.reconcile_batch([result])

    handler.recovery_manager.reconstruct_buy_from_chain_detailed.assert_awaited_once()
    call_args = handler.recovery_manager.reconstruct_buy_from_chain_detailed.call_args
    assert call_args[0] == ("SIG_REBUILT", "token_xyz")
    assert call_args.kwargs == {"settlement_mint": USDC_MINT_ADDRESS}
    handler.recovery_manager.flag_for_manual_reconciliation.assert_not_awaited()
    registry.create_position.assert_awaited_once()
    bankroll.commit_reservation.assert_awaited_once()
    bankroll.rollback_reservation.assert_not_awaited()
    trade_logger.log_buy.assert_awaited_once()
    trading_dao.clear_claims_and_mark_processed.assert_awaited_once()
    trading_dao.clear_claims_and_mark_failed.assert_not_awaited()

    await_args = trade_logger.log_buy.await_args
    assert await_args is not None
    logged_receipt = await_args.args[0]
    assert logged_receipt["tx_sig"] == "SIG_REBUILT"
    assert logged_receipt["pool_address"] == "pool_rebuilt"


@pytest.mark.asyncio
async def test_incomplete_receipt_without_any_signature_flags_manual_review_and_leaves_claim(
    mock_db_core: Any,
) -> None:
    """Missing receipt fields with no usable signature is flagged for manual reconciliation and left for reaper.

    Current behavior: reconciliation requires a real signature before attempting
    chain reconstruction, so a missing signature is flagged directly for manual review.
    """
    handler, trading_dao, _bankroll, _registry, _trade_logger = _make_handler(
        mock_db_core
    )

    result = {
        "pool_address": "pool_missing_sig",
        "prediction": {"main_token_address": "token_xyz"},
        "intent_id": "intent_missing_sig",
        "trade_size": Decimal("10"),
        "execution_success": True,
        "critical_failure": False,
        "block_reason": None,
        "permanent_failure": False,
        "reservation_succeeded": True,
        "reservation_id": 1,
        "tx_signature": None,
        "execution_receipt": {
            # Missing tx_sig, price_usd, qty_out
        },
    }

    await handler.reconcile_batch([result])

    handler.recovery_manager.flag_for_manual_reconciliation.assert_awaited()
    handler.recovery_manager.reconstruct_buy_from_chain.assert_not_awaited()
    handler.recovery_manager.reconstruct_buy_from_chain_detailed.assert_not_awaited()
    trading_dao.clear_claims_and_mark_processed.assert_not_awaited()
    trading_dao.clear_claims_and_mark_failed.assert_not_awaited()


@pytest.mark.asyncio
async def test_trade_log_failure_after_position_creation_isolates_via_savepoint(
    mock_db_core: Any,
) -> None:
    """A BUY log failure after position creation is isolated via savepoint.

    C2 hardening regression guard: previously the QueryError propagated out of
    `reconcile_batch` and rolled back the whole batch (position, commit,
    intent_reconciled, plus any sibling rows). After savepoint isolation, the
    failure is rolled back to this row's savepoint and the outer transaction
    commits cleanly with no entry for this row's claim cleanup.
    """
    handler, trading_dao, bankroll, registry, trade_logger = _make_handler(mock_db_core)
    session = MagicMock(name="session")
    # C2 hardening: per-row SAVEPOINT/ROLLBACK SQL is awaited on the session.
    session.execute = AsyncMock(return_value=None)
    recording_cm = _RecordingAsyncCM(session)
    mock_db_core.transaction_session.return_value = recording_cm

    registry.create_position = AsyncMock(return_value=PositionCreated(position_id=88))
    trade_logger.log_buy = AsyncMock(side_effect=QueryError("trade insert failed"))

    result = {
        "pool_address": "pool_log_failure",
        "prediction": {"main_token_address": "token_xyz"},
        "intent_id": "intent_log_failure",
        "trade_size": Decimal("10"),
        "execution_success": True,
        "critical_failure": False,
        "block_reason": None,
        "permanent_failure": False,
        "reservation_succeeded": True,
        "reservation_id": 22,
        "tx_signature": "SIG_LOG_FAIL",
        "execution_receipt": {
            "tx_sig": "SIG_LOG_FAIL",
            "price_usd": "1.0",
            "qty_out": "10.0",
        },
    }

    # No raise — failure isolated to the per-row savepoint
    await handler.reconcile_batch([result])

    create_position_await_args = registry.create_position.await_args
    commit_reservation_await_args = bankroll.commit_reservation.await_args
    log_buy_await_args = trade_logger.log_buy.await_args
    assert create_position_await_args is not None
    assert commit_reservation_await_args is not None
    assert log_buy_await_args is not None
    assert create_position_await_args.kwargs["session"] is session
    assert commit_reservation_await_args.kwargs["session"] is session
    assert log_buy_await_args.kwargs["session"] is session
    # Bad row's claim is in NEITHER cleanup list — stays in_flight for reaper
    trading_dao.clear_claims_and_mark_processed.assert_not_awaited()
    trading_dao.clear_claims_and_mark_failed.assert_not_awaited()
    trading_dao.set_pipeline_boost_flag.assert_not_awaited()
    # Outer batch transaction commits cleanly (no exception propagated)
    assert recording_cm.exit_args is not None
    assert recording_cm.exit_args[0] is None
