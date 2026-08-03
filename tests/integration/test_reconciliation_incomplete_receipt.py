"""
Integration tests for Phase 3 reconciliation edge cases.

These tests validate safety behavior across `ReconciliationHandler` and
`RecoveryManager` when Phase 2 receipts are incomplete.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, create_autospec

import pytest

from helios.constants import USDC_MINT_ADDRESS
from helios.database.trading import TradingDataAccess
from helios.trading.entry.reconciliation import ReconciliationHandler
from helios.trading.logger import ExecutedTradesLogger
from helios.trading.metrics import TradingMetricsManager
from helios.trading.recovery.manager import BuyReconstructionResult, RecoveryManager
from helios.trading.registry import OpenPositionRegistry
from helios.trading.result_types import PositionCreated

pytestmark = pytest.mark.integration


class _Cfg:
    pass


@pytest.mark.asyncio
async def test_incomplete_receipt_flags_manual_review_and_leaves_claim(
    mock_db_core: Any,
) -> None:
    """Incomplete receipts are flagged for manual reconciliation and not cleared in Phase 3.

    Contract: `_validate_or_reconstruct_receipt()` returns None on reconstruction
    failure; `_handle_success()` then returns early without appending to
    successful/failed pools. This intentionally leaves the claim for the reaper.
    """
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.clear_claims_and_mark_processed = AsyncMock(return_value=None)
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)
    trading_dao.update_security_result = AsyncMock(return_value=None)
    trading_dao.set_pipeline_boost_flag = AsyncMock(return_value=None)
    trading_dao.mark_prediction_blocked = AsyncMock(return_value=None)

    registry = create_autospec(OpenPositionRegistry, instance=True, spec_set=True)
    registry.create_position = AsyncMock(return_value=PositionCreated(position_id=123))

    trade_logger = create_autospec(ExecutedTradesLogger, instance=True, spec_set=True)
    trade_logger.log_buy = AsyncMock(return_value=None)

    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)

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
        bankroll=create_autospec(object, instance=True, spec_set=False),
        registry=registry,
        trade_logger=trade_logger,
        metrics=metrics,
        recovery_manager=recovery_manager,
    )
    handler.db = trading_dao

    result = {
        "pool_address": "pool_incomplete",
        "prediction": {
            "main_token_address": "token_xyz",
            "quote_mint": USDC_MINT_ADDRESS,
        },
        "intent_id": "intent_123",
        "trade_size": Decimal("10"),
        "execution_success": True,
        "critical_failure": False,
        "block_reason": None,
        "permanent_failure": False,
        "reservation_succeeded": True,
        "reservation_id": 1,
        "tx_signature": "SIG_FROM_RESULT",
        # Missing required fields `price_usd` and `qty_out` -> triggers reconstruction
        "execution_receipt": {"tx_sig": "SIG_ABC"},
    }

    await handler.reconcile_batch([result])

    recovery_manager.reconstruct_buy_from_chain.assert_not_awaited()
    recovery_manager.reconstruct_buy_from_chain_detailed.assert_awaited_once()
    call_args = recovery_manager.reconstruct_buy_from_chain_detailed.call_args
    assert call_args[0] == ("SIG_ABC", "token_xyz")
    assert call_args.kwargs == {"settlement_mint": USDC_MINT_ADDRESS}
    recovery_manager.flag_for_manual_reconciliation.assert_awaited()

    trading_dao.clear_claims_and_mark_processed.assert_not_awaited()
    trading_dao.clear_claims_and_mark_failed.assert_not_awaited()
    trading_dao.mark_prediction_blocked.assert_not_awaited()
