"""Unit tests for RecoveryManager crash recovery logic."""

from __future__ import annotations

import logging
import builtins
import importlib.util
from pathlib import Path
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest

import helios.constants as constants
import helios.trading.recovery.manager as manager_module
from helios.trading.recovery.manager import RecoveryManager
from helios.trading.result_types import (
    PositionCreated,
    PositionExists,
    ReservationCommitted,
    SettlementBooked,
    SettlementFailed,
)


def _async_cm(session_obj: object | None = None) -> MagicMock:
    session = session_obj if session_obj is not None else MagicMock(name="session")
    cm = MagicMock(name="async_cm")
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=None)
    return cm


def _make_manager() -> (
    tuple[RecoveryManager, MagicMock, MagicMock, MagicMock, MagicMock, MagicMock]
):
    cfg = SimpleNamespace()
    db_core = MagicMock()
    db_core.transaction_session.return_value = _async_cm()

    db = AsyncMock()
    bankroll = AsyncMock()
    bankroll.commit_reservation = AsyncMock(
        return_value=ReservationCommitted(new_balance=Decimal("900"))
    )
    executor = MagicMock()
    executor.rpc_client = AsyncMock()
    trade_logger = AsyncMock()
    # Recovery reconstruction commits fee-inclusive cost via
    # this helper. Default to echoing the reserved amount so existing
    # assertions (which expect trade_size-based actual_cost) still hold.
    trade_logger.compute_buy_actual_cost_usd = AsyncMock(
        side_effect=lambda _receipt, reserved_amount_usd: reserved_amount_usd
    )
    metrics = AsyncMock()

    async def _get_claim_intents(pool_address: str) -> list[dict[str, Any]]:
        return await db.get_unreconciled_intents_for_claim(pool_address)

    db.get_recovery_intents_for_claim = AsyncMock(side_effect=_get_claim_intents)
    db.get_pending_reservation_id_for_pool = AsyncMock(return_value=None)

    mgr = RecoveryManager(
        config=cfg,
        db_core=db_core,
        db=db,
        bankroll=bankroll,
        executor=executor,
        trade_logger=trade_logger,
        metrics=metrics,
    )
    return mgr, db_core, db, bankroll, executor, metrics


@pytest.mark.asyncio
async def test_reap_stale_claims_noop_when_none() -> None:
    mgr, _, db, _, _, _ = _make_manager()
    db.get_stale_claims = AsyncMock(return_value=[])

    await mgr.reap_stale_claims()

    db.get_stale_claims.assert_awaited_once()


@pytest.mark.asyncio
async def test_reap_stale_claims_invokes_single_reap_for_each_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mgr, _, db, _, _, _ = _make_manager()
    db.get_stale_claims = AsyncMock(
        return_value=[
            {"pool_address": "pool1", "claimed_by": "w1"},
            {"pool_address": "pool2", "claimed_by": "w2"},
        ]
    )
    mgr._reap_single_claim_with_verification = AsyncMock()

    await mgr.reap_stale_claims()

    assert mgr._reap_single_claim_with_verification.await_count == 2


@pytest.mark.asyncio
async def test_reap_stale_claims_db_error_is_swallowed_and_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    mgr, _, db, _, _, _ = _make_manager()
    db.get_stale_claims = AsyncMock(side_effect=RuntimeError("db down"))

    caplog.set_level(logging.ERROR, logger="RecoveryManager")
    await mgr.reap_stale_claims()

    assert "Error reaping stale claims" in caplog.text


@pytest.mark.asyncio
async def test_reap_stale_claims_db_error_logger_failure_still_returns() -> None:
    mgr, _, db, _, _, _ = _make_manager()
    db.get_stale_claims = AsyncMock(side_effect=RuntimeError("db down"))

    with patch.object(mgr.logger, "error", side_effect=RuntimeError("logger down")):
        await mgr.reap_stale_claims()

    db.get_stale_claims.assert_awaited_once()


@pytest.mark.asyncio
async def test_reap_stale_claims_claim_error_does_not_abort_later_claims(
    caplog: pytest.LogCaptureFixture,
) -> None:
    mgr, _, db, _, _, _ = _make_manager()
    db.get_stale_claims = AsyncMock(
        return_value=[
            {"pool_address": "pool1", "claimed_by": "w1"},
            {"pool_address": "pool2", "claimed_by": "w2"},
            {"pool_address": "pool3", "claimed_by": "w3"},
        ]
    )

    async def reap_single(claim: dict[str, str]) -> None:
        if claim["pool_address"] == "pool2":
            raise RuntimeError("claim boom")

    mgr._reap_single_claim_with_verification = AsyncMock(side_effect=reap_single)

    caplog.set_level(logging.ERROR, logger="RecoveryManager")
    await mgr.reap_stale_claims()

    assert [
        call.args[0]["pool_address"]
        for call in mgr._reap_single_claim_with_verification.await_args_list
    ] == ["pool1", "pool2", "pool3"]
    assert "Error reaping stale claim for pool2" in caplog.text
    assert "claim boom" in caplog.text


@pytest.mark.asyncio
async def test_reap_single_claim_refunds_when_no_intents() -> None:
    mgr, _, db, _, _, _ = _make_manager()
    db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[])
    mgr._simple_refund_claim = AsyncMock()

    claim = {"pool_address": "poolX", "claimed_by": "worker1"}
    await mgr._reap_single_claim_with_verification(claim)

    mgr._simple_refund_claim.assert_awaited_once_with(claim)


@pytest.mark.asyncio
async def test_reap_single_claim_manual_required_intent_blocks_refund() -> None:
    mgr, _, db, _, _, metrics = _make_manager()
    db.get_recovery_intents_for_claim = AsyncMock(
        return_value=[
            {
                "intent_id": 77,
                "pool_address": "poolX",
                "execution_status": "manual_required",
                "tx_signature": "TX_MANUAL",
            }
        ]
    )
    mgr._simple_refund_claim = AsyncMock()

    claim = {"pool_address": "poolX", "claimed_by": "worker1"}
    await mgr._reap_single_claim_with_verification(claim)

    mgr._simple_refund_claim.assert_not_awaited()
    metrics.increment_recovery_outcome.assert_awaited_once_with(
        stage="reaper",
        result="manual_required",
    )


@pytest.mark.asyncio
async def test_reap_single_claim_reconstructs_on_confirmed_intent() -> None:
    mgr, _, db, _, _, _ = _make_manager()
    intent = {
        "intent_id": 1,
        "pool_address": "poolX",
        "token_address": "mintX",
        "amount_usd": Decimal("25"),
        "tx_signature": "SIG123",
        "created_at": datetime.now(timezone.utc),
    }
    db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[intent])
    mgr._verify_trade_on_chain = AsyncMock(return_value="confirmed")
    mgr._reconstruct_position_from_intent = AsyncMock()
    mgr._simple_refund_claim = AsyncMock()

    claim = {"pool_address": "poolX", "claimed_by": "worker1"}
    await mgr._reap_single_claim_with_verification(claim)

    mgr._verify_trade_on_chain.assert_awaited_once_with("SIG123")
    mgr._reconstruct_position_from_intent.assert_awaited_once_with(
        intent,
        claim,
        sibling_intent_ids_to_fail=[],
    )
    mgr._simple_refund_claim.assert_not_called()


@pytest.mark.asyncio
async def test_reap_single_claim_confirmed_intent_fails_stale_siblings_during_recovery() -> (
    None
):
    mgr, _, db, _, _, _ = _make_manager()
    stale_created = datetime.now(timezone.utc) - timedelta(
        seconds=constants.INTENT_RECONCILIATION_TIMEOUT_SECONDS + 5
    )
    confirmed_intent = {
        "intent_id": 1,
        "pool_address": "poolX",
        "token_address": "mintX",
        "amount_usd": Decimal("25"),
        "tx_signature": "SIG123",
        "created_at": datetime.now(timezone.utc),
    }
    stale_sibling = {
        "intent_id": 2,
        "pool_address": "poolX",
        "token_address": "mintX",
        "amount_usd": Decimal("25"),
        "tx_signature": None,
        "created_at": stale_created,
    }
    db.get_unreconciled_intents_for_claim = AsyncMock(
        return_value=[confirmed_intent, stale_sibling]
    )
    mgr._verify_trade_on_chain = AsyncMock(return_value="confirmed")
    mgr._reconstruct_position_from_intent = AsyncMock()

    claim = {"pool_address": "poolX", "claimed_by": "worker1"}
    await mgr._reap_single_claim_with_verification(claim)

    mgr._reconstruct_position_from_intent.assert_awaited_once_with(
        confirmed_intent,
        claim,
        sibling_intent_ids_to_fail=["2"],
    )


@pytest.mark.asyncio
async def test_reap_single_claim_confirmed_intent_marks_reconciled_without_manual_review() -> (
    None
):
    mgr, db_core, db, bankroll, _, metrics = _make_manager()
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    claim = {"pool_address": "pool_reconcile", "claimed_by": "worker1"}
    intent = {
        "intent_id": 41,
        "pool_address": "pool_reconcile",
        "token_address": "mint_reconcile",
        "amount_usd": Decimal("25"),
        "tx_signature": "SIG_RECONCILE",
        "created_at": datetime.now(timezone.utc),
    }

    db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[intent])
    db.clear_stale_claim = AsyncMock(return_value=Decimal("0"))
    db.insert_open_position = AsyncMock(return_value=PositionCreated(position_id=321))
    db.clear_claims_and_mark_processed = AsyncMock()
    db.update_intent_reconciled = AsyncMock()
    db.update_intent_manual_reconciliation = AsyncMock()
    db.update_intent_failed = AsyncMock()
    db.get_pending_reservation_id_for_pool = AsyncMock(return_value=9)
    mgr._verify_trade_on_chain = AsyncMock(return_value="confirmed")
    mgr.reconstruct_buy_from_chain = AsyncMock(
        return_value={"tx_sig": "SIG_RECONCILE", "price_usd": "1.5", "qty_out": "10.0"}
    )
    mgr.trade_logger.log_buy = AsyncMock()
    mgr._simple_refund_claim = AsyncMock()
    metrics.increment_positions_recovered = AsyncMock()

    await mgr._reap_single_claim_with_verification(claim)

    mgr._verify_trade_on_chain.assert_awaited_once_with("SIG_RECONCILE")
    db.clear_stale_claim.assert_awaited_once_with(session, "pool_reconcile")
    db.insert_open_position.assert_awaited_once()
    mgr.trade_logger.log_buy.assert_awaited_once()
    bankroll.commit_reservation.assert_awaited_once_with(
        reservation_id=9,
        actual_cost_usd=Decimal("25"),
        session=session,
    )
    db.clear_claims_and_mark_processed.assert_awaited_once_with(
        session, ["pool_reconcile"]
    )
    db.update_intent_reconciled.assert_awaited_once_with(session, 41)
    db.update_intent_manual_reconciliation.assert_not_awaited()
    db.update_intent_failed.assert_not_awaited()
    mgr._simple_refund_claim.assert_not_awaited()
    metrics.increment_positions_recovered.assert_awaited_once()


@pytest.mark.asyncio
async def test_reap_single_claim_with_old_missing_signature_marks_failed_then_refunds() -> (
    None
):
    mgr, _, db, _, _, _ = _make_manager()
    old_created = datetime.now(timezone.utc) - timedelta(
        seconds=constants.INTENT_RECONCILIATION_TIMEOUT_SECONDS + 5
    )
    intent = {
        "intent_id": 99,
        "pool_address": "poolX",
        "token_address": "mintX",
        "amount_usd": Decimal("25"),
        "tx_signature": None,
        "created_at": old_created,
    }
    db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[intent])
    db.update_intent_failed = AsyncMock()
    db.update_intent_manual_reconciliation = AsyncMock()
    mgr._simple_refund_claim = AsyncMock()

    claim = {"pool_address": "poolX", "claimed_by": "worker1"}
    await mgr._reap_single_claim_with_verification(claim)

    db.update_intent_failed.assert_awaited_once_with(99)
    db.update_intent_manual_reconciliation.assert_not_awaited()
    mgr._simple_refund_claim.assert_awaited_once_with(claim)


@pytest.mark.asyncio
async def test_reap_single_claim_continues_after_failed_intent_update_to_later_confirmed_intent() -> (
    None
):
    mgr, _, db, _, _, _ = _make_manager()
    old_created = datetime.now(timezone.utc) - timedelta(
        seconds=constants.INTENT_RECONCILIATION_TIMEOUT_SECONDS + 5
    )
    expired_intent = {
        "intent_id": 99,
        "pool_address": "poolX",
        "token_address": "mintX",
        "amount_usd": Decimal("25"),
        "tx_signature": None,
        "created_at": old_created,
    }
    confirmed_intent = {
        "intent_id": 100,
        "pool_address": "poolX",
        "token_address": "mintX",
        "amount_usd": Decimal("25"),
        "tx_signature": "SIG_RECOVER",
        "created_at": datetime.now(timezone.utc),
    }
    db.get_unreconciled_intents_for_claim = AsyncMock(
        return_value=[expired_intent, confirmed_intent]
    )
    db.update_intent_failed = AsyncMock(side_effect=RuntimeError("db down"))
    mgr._verify_trade_on_chain = AsyncMock(return_value="confirmed")
    mgr._reconstruct_position_from_intent = AsyncMock()
    mgr.flag_for_manual_reconciliation = AsyncMock()
    mgr._simple_refund_claim = AsyncMock()

    claim = {"pool_address": "poolX", "claimed_by": "worker1"}
    await mgr._reap_single_claim_with_verification(claim)

    db.update_intent_failed.assert_awaited_once_with(99)
    mgr._verify_trade_on_chain.assert_awaited_once_with("SIG_RECOVER")
    mgr.flag_for_manual_reconciliation.assert_awaited_once_with(
        confirmed_intent,
        "reaper recovery found stale sibling intents that could not be cleared cleanly",
    )
    mgr._reconstruct_position_from_intent.assert_not_awaited()
    mgr._simple_refund_claim.assert_not_awaited()


@pytest.mark.asyncio
async def test_reap_single_claim_failed_intent_update_leaves_claim_intact() -> None:
    mgr, _, db, _, _, _ = _make_manager()
    old_created = datetime.now(timezone.utc) - timedelta(
        seconds=constants.INTENT_RECONCILIATION_TIMEOUT_SECONDS + 5
    )
    intent = {
        "intent_id": 101,
        "pool_address": "poolX",
        "token_address": "mintX",
        "amount_usd": Decimal("25"),
        "tx_signature": None,
        "created_at": old_created,
    }
    db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[intent])
    db.update_intent_failed = AsyncMock(side_effect=RuntimeError("db down"))
    mgr._simple_refund_claim = AsyncMock()

    claim = {"pool_address": "poolX", "claimed_by": "worker1"}
    await mgr._reap_single_claim_with_verification(claim)

    db.update_intent_failed.assert_awaited_once_with(101)
    mgr._simple_refund_claim.assert_not_awaited()


@pytest.mark.asyncio
async def test_reap_single_claim_failed_intent_update_logger_failures_leave_claim_intact() -> (
    None
):
    mgr, _, db, _, _, _ = _make_manager()
    old_created = datetime.now(timezone.utc) - timedelta(
        seconds=constants.INTENT_RECONCILIATION_TIMEOUT_SECONDS + 5
    )
    intent = {
        "intent_id": 101,
        "pool_address": "poolX",
        "token_address": "mintX",
        "amount_usd": Decimal("25"),
        "tx_signature": None,
        "created_at": old_created,
    }
    db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[intent])
    db.update_intent_failed = AsyncMock(side_effect=RuntimeError("db down"))
    mgr._simple_refund_claim = AsyncMock()

    claim = {"pool_address": "poolX", "claimed_by": "worker1"}
    with (
        patch.object(mgr.logger, "error", side_effect=RuntimeError("logger down")),
        patch.object(mgr.logger, "warning", side_effect=RuntimeError("logger down")),
    ):
        await mgr._reap_single_claim_with_verification(claim)

    db.update_intent_failed.assert_awaited_once_with(101)
    mgr._simple_refund_claim.assert_not_awaited()


@pytest.mark.asyncio
async def test_reap_single_claim_confirmed_intent_reconstruction_failure_marks_manual() -> (
    None
):
    mgr, db_core, db, _, _, metrics = _make_manager()
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    claim = {"pool_address": "pool_manual", "claimed_by": "worker1"}
    intent = {
        "intent_id": 56,
        "pool_address": "pool_manual",
        "token_address": "mint_manual",
        "amount_usd": Decimal("25"),
        "settlement_mint": constants.USD1_MINT_ADDRESS,
        "tx_signature": "SIG_MANUAL",
        "created_at": datetime.now(timezone.utc),
    }

    db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[intent])
    db.clear_stale_claim = AsyncMock(return_value=Decimal("0"))
    db.insert_open_position = AsyncMock()
    db.clear_claims_and_mark_processed = AsyncMock()
    db.update_intent_reconciled = AsyncMock()
    db.update_intent_manual_reconciliation = AsyncMock()
    db.update_intent_failed = AsyncMock()
    mgr._verify_trade_on_chain = AsyncMock(return_value="confirmed")
    mgr.reconstruct_buy_from_chain = AsyncMock(return_value=None)
    mgr.trade_logger.log_buy = AsyncMock()
    mgr._simple_refund_claim = AsyncMock()
    metrics.increment_positions_recovered = AsyncMock()

    await mgr._reap_single_claim_with_verification(claim)

    mgr._verify_trade_on_chain.assert_awaited_once_with("SIG_MANUAL")
    mgr.reconstruct_buy_from_chain.assert_awaited_once_with(
        "SIG_MANUAL",
        "mint_manual",
        settlement_mint=constants.USD1_MINT_ADDRESS,
    )
    db.update_intent_manual_reconciliation.assert_awaited_once_with(
        session,
        56,
        "reconstruction_failed",
        "SIG_MANUAL",
    )
    db.update_intent_reconciled.assert_not_awaited()
    db.update_intent_failed.assert_not_awaited()
    db.clear_stale_claim.assert_not_awaited()
    db.insert_open_position.assert_not_awaited()
    db.clear_claims_and_mark_processed.assert_not_awaited()
    mgr.trade_logger.log_buy.assert_not_awaited()
    mgr._simple_refund_claim.assert_not_awaited()
    metrics.increment_positions_recovered.assert_not_awaited()


@pytest.mark.asyncio
async def test_reap_single_claim_with_real_signature_and_unverified_status_leaves_claim_for_retry() -> (
    None
):
    mgr, _, db, _, _, _ = _make_manager()
    intent = {
        "intent_id": 55,
        "pool_address": "pool_lag",
        "token_address": "mint_lag",
        "amount_usd": Decimal("25"),
        "tx_signature": "SIG_LAG",
        "created_at": datetime.now(timezone.utc),
    }
    db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[intent])
    db.update_intent_failed = AsyncMock()
    mgr._verify_trade_on_chain = AsyncMock(return_value="unknown")
    mgr._reconstruct_position_from_intent = AsyncMock()
    mgr._simple_refund_claim = AsyncMock()

    claim = {"pool_address": "pool_lag", "claimed_by": "worker1"}
    await mgr._reap_single_claim_with_verification(claim)

    mgr._verify_trade_on_chain.assert_awaited_once_with("SIG_LAG")
    mgr._reconstruct_position_from_intent.assert_not_awaited()
    db.update_intent_failed.assert_not_awaited()
    mgr._simple_refund_claim.assert_not_awaited()


@pytest.mark.asyncio
async def test_reap_single_claim_with_real_signature_and_failed_status_refunds() -> (
    None
):
    mgr, _, db, _, _, _ = _make_manager()
    intent = {
        "intent_id": 57,
        "pool_address": "pool_failed",
        "token_address": "mint_failed",
        "amount_usd": Decimal("25"),
        "tx_signature": "SIG_FAIL",
        "created_at": datetime.now(timezone.utc),
    }
    db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[intent])
    db.update_intent_failed = AsyncMock()
    mgr._verify_trade_on_chain = AsyncMock(return_value="failed")
    mgr._reconstruct_position_from_intent = AsyncMock()
    mgr._simple_refund_claim = AsyncMock()

    claim = {"pool_address": "pool_failed", "claimed_by": "worker1"}
    await mgr._reap_single_claim_with_verification(claim)

    mgr._verify_trade_on_chain.assert_awaited_once_with("SIG_FAIL")
    mgr._reconstruct_position_from_intent.assert_not_awaited()
    db.update_intent_failed.assert_awaited_once_with(57)
    mgr._simple_refund_claim.assert_awaited_once_with(claim)


@pytest.mark.asyncio
async def test_reap_single_claim_one_second_before_timeout_does_not_expire_intent() -> (
    None
):
    """Intent age 1s within timeout must NOT be marked failed (strict > comparison).

    Paired with existing TIMEOUT+5 test to bound the > boundary tightly.
    Targets triage survivor at manager.py:163 timeout boundary.
    """
    mgr, _, db, _, _, _ = _make_manager()
    within_timeout = datetime.now(timezone.utc) - timedelta(
        seconds=constants.INTENT_RECONCILIATION_TIMEOUT_SECONDS - 1
    )
    intent = {
        "intent_id": 200,
        "pool_address": "poolX",
        "token_address": "mintX",
        "amount_usd": Decimal("25"),
        "tx_signature": None,
        "created_at": within_timeout,
    }
    db.get_unreconciled_intents_for_claim = AsyncMock(return_value=[intent])
    db.update_intent_failed = AsyncMock()
    mgr._simple_refund_claim = AsyncMock()

    claim = {"pool_address": "poolX", "claimed_by": "worker1"}
    await mgr._reap_single_claim_with_verification(claim)

    # Not old enough to expire: update_intent_failed must NOT be called
    db.update_intent_failed.assert_not_awaited()
    # Claim should still be refunded (no blocking intents)
    mgr._simple_refund_claim.assert_awaited_once_with(claim)


@pytest.mark.asyncio
async def test_verify_trade_on_chain_exactly_one_confirmation_confirms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """confirmations == 1 is the boundary for confirmed (>= 1).

    Targets triage survivor at manager.py:291.
    """
    mgr, _, _, _, executor, _ = _make_manager()

    class _Sig:
        @staticmethod
        def from_string(s: str) -> object:
            return object()

    class _Status:
        err = None
        confirmation_status = None
        confirmations = 1

    class _Resp:
        value = [_Status()]

    monkeypatch.setattr(manager_module, "Signature", _Sig)

    rpc_client = AsyncMock()
    rpc_client.get_signature_statuses = AsyncMock(return_value=_Resp())
    executor.rpc_client = rpc_client

    assert await mgr._verify_trade_on_chain("SIG_ONE") == "confirmed"


@pytest.mark.asyncio
async def test_verify_trade_on_chain_zero_confirmations_returns_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """confirmations == 0 must NOT confirm (>= 1 boundary)."""
    mgr, _, _, _, executor, _ = _make_manager()

    class _Sig:
        @staticmethod
        def from_string(s: str) -> object:
            return object()

    class _Status:
        err = None
        confirmation_status = None
        confirmations = 0

    class _Resp:
        value = [_Status()]

    monkeypatch.setattr(manager_module, "Signature", _Sig)

    rpc_client = AsyncMock()
    rpc_client.get_signature_statuses = AsyncMock(return_value=_Resp())
    executor.rpc_client = rpc_client

    assert await mgr._verify_trade_on_chain("SIG_ZERO") == "unknown"


@pytest.mark.asyncio
async def test_simple_refund_claim_refunds_and_increments_metrics() -> None:
    mgr, db_core, db, bankroll, _, metrics = _make_manager()
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)
    db.clear_stale_claim = AsyncMock(return_value=Decimal("12.34"))
    bankroll.commit_trade_settlement = AsyncMock(
        return_value=SettlementBooked(new_balance=Decimal("112.34"))
    )
    metrics.increment_stale_claims_reaped = AsyncMock()

    await mgr._simple_refund_claim({"pool_address": "poolX", "claimed_by": "worker1"})

    db.clear_stale_claim.assert_awaited_once_with(session, "poolX")
    bankroll.commit_trade_settlement.assert_awaited_once_with(Decimal("12.34"), session)
    metrics.increment_stale_claims_reaped.assert_awaited_once()


@pytest.mark.asyncio
async def test_simple_refund_claim_zero_reserved_amount_skips_settlement() -> None:
    """reserved_amount == Decimal('0') skips settlement (no capital to refund).

    Targets triage survivor at manager.py:203 refund guard.
    """
    mgr, db_core, db, bankroll, _, metrics = _make_manager()
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)
    db.clear_stale_claim = AsyncMock(return_value=Decimal("0"))
    bankroll.commit_trade_settlement = AsyncMock()
    metrics.increment_stale_claims_reaped = AsyncMock()

    await mgr._simple_refund_claim({"pool_address": "poolX", "claimed_by": "worker1"})

    db.clear_stale_claim.assert_awaited_once_with(session, "poolX")
    bankroll.commit_trade_settlement.assert_not_awaited()
    metrics.increment_stale_claims_reaped.assert_awaited_once()


@pytest.mark.asyncio
async def test_simple_refund_claim_none_reserved_amount_skips_settlement() -> None:
    """reserved_amount is None skips settlement."""
    mgr, db_core, db, bankroll, _, metrics = _make_manager()
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)
    db.clear_stale_claim = AsyncMock(return_value=None)
    bankroll.commit_trade_settlement = AsyncMock()
    metrics.increment_stale_claims_reaped = AsyncMock()

    await mgr._simple_refund_claim({"pool_address": "poolX", "claimed_by": "worker1"})

    db.clear_stale_claim.assert_awaited_once_with(session, "poolX")
    bankroll.commit_trade_settlement.assert_not_awaited()
    metrics.increment_stale_claims_reaped.assert_awaited_once()


@pytest.mark.asyncio
async def test_simple_refund_claim_silent_settlement_failure_does_not_count_as_reaped() -> (
    None
):
    """A failed settlement result must not be treated as a successful reaper refund."""
    mgr, db_core, db, bankroll, _, metrics = _make_manager()
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)
    db.clear_stale_claim = AsyncMock(return_value=Decimal("12.34"))
    bankroll.commit_trade_settlement = AsyncMock(
        return_value=SettlementFailed(code="db_error", message="down")
    )
    metrics.increment_stale_claims_reaped = AsyncMock()

    with pytest.raises(
        RuntimeError, match="Failed to settle stale-claim refund for pool poolX"
    ):
        await mgr._simple_refund_claim(
            {"pool_address": "poolX", "claimed_by": "worker1"}
        )

    db.clear_stale_claim.assert_awaited_once_with(session, "poolX")
    bankroll.commit_trade_settlement.assert_awaited_once_with(Decimal("12.34"), session)
    metrics.increment_stale_claims_reaped.assert_not_awaited()


@pytest.mark.asyncio
async def test_simple_refund_claim_metric_failure_does_not_abort_refund() -> None:
    """A stale-claim metric failure should not change refund outcome."""
    mgr, db_core, db, bankroll, _, metrics = _make_manager()
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)
    db.clear_stale_claim = AsyncMock(return_value=Decimal("12.34"))
    bankroll.commit_trade_settlement = AsyncMock(
        return_value=SettlementBooked(new_balance=Decimal("112.34"))
    )
    metrics.increment_stale_claims_reaped = AsyncMock(
        side_effect=RuntimeError("metric down")
    )

    await mgr._simple_refund_claim({"pool_address": "poolX", "claimed_by": "worker1"})

    db.clear_stale_claim.assert_awaited_once_with(session, "poolX")
    bankroll.commit_trade_settlement.assert_awaited_once_with(Decimal("12.34"), session)
    metrics.increment_stale_claims_reaped.assert_awaited_once()


@pytest.mark.asyncio
async def test_verify_trade_on_chain_missing_libs_returns_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mgr, _, _, _, _, _ = _make_manager()
    monkeypatch.setattr(manager_module, "Signature", None)

    assert await mgr._verify_trade_on_chain("SIG") == "unknown"


def test_import_without_solana_libs_executes_fallback_warning(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager_path = Path(manager_module.__file__).resolve()
    original_import = builtins.__import__

    def _blocked_import(
        name: str, globals=None, locals=None, fromlist=(), level: int = 0
    ):
        if name.startswith(("solders", "solana")):
            raise ImportError("blocked for test")
        return original_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", _blocked_import)

    caplog.set_level(logging.WARNING)
    spec = importlib.util.spec_from_file_location(
        "tests._manager_no_solana", manager_path
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.Signature is None
    assert module.Finalized is None
    assert "Solana/Solders libraries not found" in caplog.text


@pytest.mark.asyncio
async def test_verify_trade_on_chain_typeerror_fallback_and_confirmed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mgr, _, _, _, executor, _ = _make_manager()

    class _Sig:
        @staticmethod
        def from_string(s: str) -> object:  # noqa: D401
            return object()

    class _Status:
        err = None
        confirmation_status = SimpleNamespace(name="Finalized")
        confirmations = None

    class _Resp:
        value = [_Status()]

    monkeypatch.setattr(manager_module, "Signature", _Sig)

    rpc_client = AsyncMock()
    rpc_client.get_signature_statuses = AsyncMock(
        side_effect=[TypeError("expects string"), _Resp()]
    )
    executor.rpc_client = rpc_client

    assert await mgr._verify_trade_on_chain("SIG123") == "confirmed"
    assert rpc_client.get_signature_statuses.await_count == 2


@pytest.mark.asyncio
async def test_verify_trade_on_chain_status_missing_returns_unknown_and_logs_debug(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    mgr, _, _, _, executor, _ = _make_manager()

    class _Sig:
        @staticmethod
        def from_string(s: str) -> object:
            return object()

    class _Resp:
        value: list[object] = []

    monkeypatch.setattr(manager_module, "Signature", _Sig)

    rpc_client = AsyncMock()
    rpc_client.get_signature_statuses = AsyncMock(return_value=_Resp())
    executor.rpc_client = rpc_client

    caplog.set_level(logging.DEBUG, logger="RecoveryManager")
    assert await mgr._verify_trade_on_chain("SIG_MISSING") == "unknown"
    assert "not found on-chain" in caplog.text


@pytest.mark.asyncio
async def test_verify_trade_on_chain_onchain_failure_returns_failed_and_logs_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    mgr, _, _, _, executor, _ = _make_manager()

    class _Sig:
        @staticmethod
        def from_string(s: str) -> object:
            return object()

    class _Status:
        err = {"InstructionError": [0, "Custom"]}
        confirmation_status = None
        confirmations = None

    class _Resp:
        value = [_Status()]

    monkeypatch.setattr(manager_module, "Signature", _Sig)

    rpc_client = AsyncMock()
    rpc_client.get_signature_statuses = AsyncMock(return_value=_Resp())
    executor.rpc_client = rpc_client

    caplog.set_level(logging.WARNING, logger="RecoveryManager")
    assert await mgr._verify_trade_on_chain("SIG_FAIL") == "failed"
    assert "failed on-chain" in caplog.text


@pytest.mark.asyncio
async def test_verify_trade_on_chain_confirmations_count_confirms_trade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mgr, _, _, _, executor, _ = _make_manager()

    class _Sig:
        @staticmethod
        def from_string(s: str) -> object:
            return object()

    class _Status:
        err = None
        confirmation_status = None
        confirmations = 2

    class _Resp:
        value = [_Status()]

    monkeypatch.setattr(manager_module, "Signature", _Sig)

    rpc_client = AsyncMock()
    rpc_client.get_signature_statuses = AsyncMock(return_value=_Resp())
    executor.rpc_client = rpc_client

    assert await mgr._verify_trade_on_chain("SIG_CONF") == "confirmed"


@pytest.mark.asyncio
async def test_verify_trade_on_chain_rpc_error_returns_unknown_and_logs_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    mgr, _, _, _, executor, _ = _make_manager()

    class _Sig:
        @staticmethod
        def from_string(s: str) -> object:
            return object()

    monkeypatch.setattr(manager_module, "Signature", _Sig)

    rpc_client = AsyncMock()
    rpc_client.get_signature_statuses = AsyncMock(side_effect=RuntimeError("rpc down"))
    executor.rpc_client = rpc_client

    caplog.set_level(logging.ERROR, logger="RecoveryManager")
    assert await mgr._verify_trade_on_chain("SIG_ERR") == "unknown"
    assert "Error verifying tx SIG_ERR" in caplog.text


@pytest.mark.asyncio
async def test_reconstruct_buy_from_chain_missing_libs_returns_none(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    mgr, _, _, _, _, _ = _make_manager()
    monkeypatch.setattr(manager_module, "Finalized", None)

    caplog.set_level(logging.ERROR, logger="RecoveryManager")
    assert await mgr.reconstruct_buy_from_chain("SIG", "MINT_OUT") is None
    assert "Cannot reconstruct on-chain" in caplog.text


@pytest.mark.asyncio
async def test_reconstruct_buy_from_chain_missing_value_returns_none() -> None:
    mgr, _, _, _, executor, _ = _make_manager()

    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(return_value={"value": None})
    executor.rpc_client = rpc_client

    assert await mgr.reconstruct_buy_from_chain("SIG", "MINT_OUT") is None


@pytest.mark.asyncio
async def test_reconstruct_buy_from_chain_missing_meta_returns_none() -> None:
    mgr, _, _, _, executor, _ = _make_manager()

    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(
        return_value={"value": {"meta": None, "slot": 1, "blockTime": 2}}
    )
    executor.rpc_client = rpc_client

    assert await mgr.reconstruct_buy_from_chain("SIG", "MINT_OUT") is None


@pytest.mark.asyncio
async def test_reconstruct_buy_from_chain_meta_object_uses_attribute_access_and_fee_fallback_to_zero() -> (
    None
):
    mgr, _, _, _, executor, _ = _make_manager()

    output_mint = "MINT_OUT"
    usdc_mint = constants.USDC_MINT_ADDRESS

    def _tb(mint: str, amount: str, decimals: int) -> dict[str, object]:
        return {"mint": mint, "uiTokenAmount": {"amount": amount, "decimals": decimals}}

    class _Meta:
        pre_token_balances = [_tb(output_mint, "0", 6), _tb(usdc_mint, "10000000", 6)]
        post_token_balances = [
            _tb(output_mint, "2000000", 6),
            _tb(usdc_mint, "4000000", 6),
        ]

    class _Value:
        meta = _Meta()
        slot = 99
        block_time = 123456

    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(return_value=SimpleNamespace(value=_Value()))
    executor.rpc_client = rpc_client

    receipt = await mgr.reconstruct_buy_from_chain("SIG", output_mint)
    assert receipt is not None
    assert receipt["fee_lamports"] == 0


@pytest.mark.asyncio
async def test_reconstruct_buy_from_chain_uses_canonical_usdc_mint_constant() -> None:
    mgr, _, _, _, executor, _ = _make_manager()

    output_mint = "MINT_OUT"
    usdc_mint = constants.USDC_MINT_ADDRESS

    def _tb(mint: str, amount: str, decimals: int) -> dict[str, object]:
        return {"mint": mint, "uiTokenAmount": {"amount": amount, "decimals": decimals}}

    meta = {
        "fee": 0,
        "preTokenBalances": [_tb(output_mint, "0", 6), _tb(usdc_mint, "10000000", 6)],
        "postTokenBalances": [
            _tb(output_mint, "2000000", 6),
            _tb(usdc_mint, "4000000", 6),
        ],
    }
    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(
        return_value={"value": {"meta": meta, "slot": 1, "blockTime": 2}}
    )
    executor.rpc_client = rpc_client

    receipt = await mgr.reconstruct_buy_from_chain("SIG", output_mint)
    assert receipt is not None
    assert receipt["input_mint"] == constants.USDC_MINT_ADDRESS


@pytest.mark.asyncio
async def test_reconstruct_buy_from_chain_uses_usd1_delta_when_enabled_stable_rails_include_usd1() -> (
    None
):
    mgr, _, _, _, executor, _ = _make_manager()
    mgr.config.ENABLED_STABLE_SETTLEMENT_MINTS = (
        constants.USDC_MINT_ADDRESS,
        constants.USD1_MINT_ADDRESS,
    )

    output_mint = "MINT_OUT"
    usd1_mint = constants.USD1_MINT_ADDRESS

    def _tb(mint: str, amount: str, decimals: int) -> dict[str, object]:
        return {"mint": mint, "uiTokenAmount": {"amount": amount, "decimals": decimals}}

    meta = {
        "fee": 0,
        "preTokenBalances": [_tb(output_mint, "0", 6), _tb(usd1_mint, "8000000", 6)],
        "postTokenBalances": [
            _tb(output_mint, "1000000", 6),
            _tb(usd1_mint, "5000000", 6),
        ],
    }
    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(
        return_value={"value": {"meta": meta, "slot": 1, "blockTime": 2}}
    )
    executor.rpc_client = rpc_client

    receipt = await mgr.reconstruct_buy_from_chain("SIG", output_mint)
    assert receipt is not None
    assert receipt["input_mint"] == constants.USD1_MINT_ADDRESS
    assert receipt["qty_in"] == Decimal("3")


@pytest.mark.asyncio
async def test_reconstruct_buy_from_chain_returns_none_for_ambiguous_multi_stable_spend() -> (
    None
):
    mgr, _, _, _, executor, _ = _make_manager()
    mgr.config.ENABLED_STABLE_SETTLEMENT_MINTS = (
        constants.USDC_MINT_ADDRESS,
        constants.USD1_MINT_ADDRESS,
    )

    output_mint = "MINT_OUT"
    usdc_mint = constants.USDC_MINT_ADDRESS
    usd1_mint = constants.USD1_MINT_ADDRESS

    def _tb(mint: str, amount: str, decimals: int) -> dict[str, object]:
        return {"mint": mint, "uiTokenAmount": {"amount": amount, "decimals": decimals}}

    meta = {
        "fee": 0,
        "preTokenBalances": [
            _tb(output_mint, "0", 6),
            _tb(usdc_mint, "10000000", 6),
            _tb(usd1_mint, "10000000", 6),
        ],
        "postTokenBalances": [
            _tb(output_mint, "4000000", 6),
            _tb(usdc_mint, "7000000", 6),
            _tb(usd1_mint, "8000000", 6),
        ],
    }
    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(
        return_value={"value": {"meta": meta, "slot": 1, "blockTime": 2}}
    )
    executor.rpc_client = rpc_client

    assert await mgr.reconstruct_buy_from_chain("SIG", output_mint) is None


@pytest.mark.asyncio
async def test_reconstruct_buy_from_chain_accepts_non_stable_settlement_hint() -> None:
    mgr, _, _, _, executor, _ = _make_manager()

    output_mint = "MINT_OUT"

    def _tb(mint: str, amount: str, decimals: int) -> dict[str, object]:
        return {"mint": mint, "uiTokenAmount": {"amount": amount, "decimals": decimals}}

    meta = {
        "fee": 0,
        "preTokenBalances": [
            _tb(output_mint, "0", 6),
            _tb(constants.WSOL_MINT_ADDRESS, "5000000000", 9),
        ],
        "postTokenBalances": [
            _tb(output_mint, "1000000", 6),
            _tb(constants.WSOL_MINT_ADDRESS, "3000000000", 9),
        ],
    }
    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(
        return_value={"value": {"meta": meta, "slot": 1, "blockTime": 2}}
    )
    executor.rpc_client = rpc_client

    receipt = await mgr.reconstruct_buy_from_chain(
        "SIG",
        output_mint,
        settlement_mint=constants.WSOL_MINT_ADDRESS,
    )

    assert receipt is not None
    assert receipt["input_mint"] == constants.WSOL_MINT_ADDRESS
    assert receipt["qty_in"] == Decimal("2")
    assert receipt["qty_out"] == Decimal("1")


@pytest.mark.asyncio
async def test_reconstruct_buy_from_chain_non_positive_deltas_returns_none() -> None:
    mgr, _, _, _, executor, _ = _make_manager()

    output_mint = "MINT_OUT"
    usdc_mint = constants.USDC_MINT_ADDRESS

    def _tb(mint: str, amount: str, decimals: int) -> dict[str, object]:
        return {"mint": mint, "uiTokenAmount": {"amount": amount, "decimals": decimals}}

    meta = {
        "fee": 0,
        "preTokenBalances": [
            _tb(output_mint, "1000000", 6),
            _tb(usdc_mint, "1000000", 6),
        ],
        "postTokenBalances": [
            _tb(output_mint, "1000000", 6),
            _tb(usdc_mint, "2000000", 6),
        ],
    }
    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(
        return_value={"value": {"meta": meta, "slot": 1, "blockTime": 2}}
    )
    executor.rpc_client = rpc_client

    assert await mgr.reconstruct_buy_from_chain("SIG", output_mint) is None


@pytest.mark.asyncio
async def test_reconstruct_buy_from_chain_happy_path_uses_amount_and_decimals() -> None:
    mgr, _, _, _, executor, _ = _make_manager()

    output_mint = "MINT_OUT"
    usdc_mint = constants.USDC_MINT_ADDRESS

    def _tb(mint: str, amount: str, decimals: int) -> dict[str, object]:
        return {"mint": mint, "uiTokenAmount": {"amount": amount, "decimals": decimals}}

    meta = {
        "fee": 123,
        "preTokenBalances": [_tb(output_mint, "0", 6), _tb(usdc_mint, "10000000", 6)],
        "postTokenBalances": [
            _tb(output_mint, "2000000", 6),
            _tb(usdc_mint, "4000000", 6),
        ],
    }
    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(
        return_value={"value": {"meta": meta, "slot": 99, "blockTime": 123456}}
    )
    executor.rpc_client = rpc_client

    receipt = await mgr.reconstruct_buy_from_chain("SIG", output_mint)
    assert receipt is not None
    assert receipt["tx_sig"] == "SIG"
    assert receipt["input_mint"] == usdc_mint
    assert receipt["output_mint"] == output_mint
    assert receipt["qty_in"] == Decimal("6")
    assert receipt["qty_out"] == Decimal("2")
    assert receipt["price_usd"] == Decimal("3")
    assert receipt["fee_lamports"] == 123
    assert receipt["slot"] == 99
    assert receipt["block_time"] == 123456


@pytest.mark.asyncio
async def test_reconstruct_buy_from_chain_uses_signature_object_when_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mgr, _, _, _, executor, _ = _make_manager()

    output_mint = "MINT_OUT"
    usdc_mint = constants.USDC_MINT_ADDRESS
    signature_object = object()

    def _tb(mint: str, amount: str, decimals: int) -> dict[str, object]:
        return {"mint": mint, "uiTokenAmount": {"amount": amount, "decimals": decimals}}

    meta = {
        "fee": 123,
        "preTokenBalances": [_tb(output_mint, "0", 6), _tb(usdc_mint, "10000000", 6)],
        "postTokenBalances": [
            _tb(output_mint, "2000000", 6),
            _tb(usdc_mint, "4000000", 6),
        ],
    }
    rpc_client = AsyncMock()

    async def _get_transaction(signature: object, **_: object) -> dict[str, object]:
        assert signature is signature_object
        return {"value": {"meta": meta, "slot": 99, "blockTime": 123456}}

    rpc_client.get_transaction = AsyncMock(side_effect=_get_transaction)
    executor.rpc_client = rpc_client
    monkeypatch.setattr(
        manager_module,
        "Signature",
        SimpleNamespace(from_string=lambda raw: signature_object),
    )

    receipt = await mgr.reconstruct_buy_from_chain("SIG", output_mint)

    assert receipt is not None
    assert receipt["tx_sig"] == "SIG"
    rpc_client.get_transaction.assert_awaited_once()


@pytest.mark.asyncio
async def test_reconstruct_buy_from_chain_falls_back_to_confirmed_when_finalized_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mgr, _, _, _, executor, _ = _make_manager()

    output_mint = "MINT_OUT"
    usdc_mint = constants.USDC_MINT_ADDRESS

    def _tb(mint: str, amount: str, decimals: int) -> dict[str, object]:
        return {"mint": mint, "uiTokenAmount": {"amount": amount, "decimals": decimals}}

    meta = {
        "fee": 123,
        "preTokenBalances": [_tb(output_mint, "0", 6), _tb(usdc_mint, "10000000", 6)],
        "postTokenBalances": [
            _tb(output_mint, "2000000", 6),
            _tb(usdc_mint, "4000000", 6),
        ],
    }

    finalized_commitment = object()
    confirmed_commitment = object()
    monkeypatch.setattr(manager_module, "Finalized", finalized_commitment)
    monkeypatch.setattr(manager_module, "Confirmed", confirmed_commitment)

    async def _get_transaction(
        signature: object,
        *,
        encoding: str,
        commitment: object,
        max_supported_transaction_version: int,
    ) -> dict[str, object]:
        del signature, encoding, max_supported_transaction_version
        if commitment is finalized_commitment:
            return {"value": None}
        assert commitment is confirmed_commitment
        return {"value": {"meta": meta, "slot": 99, "blockTime": 123456}}

    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(side_effect=_get_transaction)
    executor.rpc_client = rpc_client

    receipt = await mgr.reconstruct_buy_from_chain("SIG", output_mint)

    assert receipt is not None
    assert receipt["tx_sig"] == "SIG"
    assert rpc_client.get_transaction.await_count == 2


@pytest.mark.asyncio
async def test_reconstruct_buy_from_chain_filters_by_wallet_owner_and_supports_fallback_ui_fields() -> (
    None
):
    mgr, _, _, _, executor, _ = _make_manager()

    class _Wallet:
        @staticmethod
        def pubkey() -> str:
            return "WALLET_1"

    executor.wallet = _Wallet()

    output_mint = "MINT_OUT"
    usdc_mint = constants.USDC_MINT_ADDRESS

    good_owner = "WALLET_1"
    other_owner = "NOT_WALLET"

    class _RowObj:
        def __init__(self, row: dict[str, object]) -> None:
            self._row = row

        @property
        def __dict__(self) -> dict[str, object]:
            return self._row

    class _ExplodingRow:
        def __getattribute__(self, name: str) -> object:
            if name == "__dict__":
                raise RuntimeError("boom")
            return super().__getattribute__(name)

    meta = {
        # Intentionally omit "fee" to exercise fee fallback-to-0 path.
        "preTokenBalances": [
            _RowObj(
                {
                    "mint": output_mint,
                    "owner": good_owner,
                    "uiTokenAmount": {"uiAmountString": "0"},
                }
            ),
            _RowObj(
                {
                    "mint": usdc_mint,
                    "owner": good_owner,
                    "uiTokenAmount": {"uiAmount": 10},
                }
            ),
            {
                "mint": usdc_mint,
                "owner": other_owner,
                "uiTokenAmount": {"amount": "999999999", "decimals": 6},
            },
            _ExplodingRow(),
        ],
        "postTokenBalances": [
            _RowObj(
                {
                    "mint": output_mint,
                    "owner": good_owner,
                    "uiTokenAmount": {"uiAmountString": "2"},
                }
            ),
            _RowObj(
                {
                    "mint": usdc_mint,
                    "owner": good_owner,
                    # Trigger exception path inside _sum_amount fallback (non-dict uiTokenAmount)
                    "uiTokenAmount": "not-a-dict",
                }
            ),
            _RowObj(
                {
                    "mint": usdc_mint,
                    "owner": good_owner,
                    "uiTokenAmount": {"uiAmount": 4},
                }
            ),
            {
                "mint": output_mint,
                "owner": other_owner,
                "uiTokenAmount": {"amount": "9000000", "decimals": 6},
            },
        ],
    }

    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(
        return_value={"value": {"meta": meta, "slot": 5, "blockTime": 6}}
    )
    executor.rpc_client = rpc_client

    receipt = await mgr.reconstruct_buy_from_chain("SIG", output_mint)
    assert receipt is not None
    assert receipt["qty_out"] == Decimal("2")
    assert receipt["qty_in"] == Decimal("6")
    assert receipt["price_usd"] == Decimal("3")
    assert receipt["fee_lamports"] == 0


@pytest.mark.asyncio
async def test_reconstruct_buy_from_chain_rpc_error_returns_none_and_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    mgr, _, _, _, executor, _ = _make_manager()
    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(side_effect=RuntimeError("rpc down"))
    executor.rpc_client = rpc_client

    caplog.set_level(logging.WARNING, logger="RecoveryManager")
    result = await mgr.reconstruct_buy_from_chain_detailed("SIG", "MINT_OUT")

    assert result.receipt is None
    assert result.failure_reason == "transaction meta missing"
    assert "RPC transaction lookup failed for SIG" in caplog.text


@pytest.mark.asyncio
async def test_reconstruct_sell_from_chain_uses_wallet_token_deltas() -> None:
    mgr, _, _, _, executor, _ = _make_manager()

    input_mint = "MINT_IN"
    output_mint = constants.USDC_MINT_ADDRESS

    def _tb(mint: str, amount: str, decimals: int) -> dict[str, object]:
        return {"mint": mint, "uiTokenAmount": {"amount": amount, "decimals": decimals}}

    meta = {
        "fee": 0,
        "preTokenBalances": [
            _tb(input_mint, "2000000", 6),
            _tb(output_mint, "4000000", 6),
        ],
        "postTokenBalances": [
            _tb(input_mint, "500000", 6),
            _tb(output_mint, "9980000", 6),
        ],
    }
    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(
        return_value={"value": {"meta": meta, "slot": 7, "blockTime": 8}}
    )
    executor.rpc_client = rpc_client

    result = await mgr.reconstruct_sell_from_chain_detailed(
        "1111111111111111111111111111111111111111111111111111111111111111",
        input_mint=input_mint,
        output_mint=output_mint,
    )

    assert result.failure_reason is None
    receipt = result.receipt
    assert receipt is not None
    assert receipt["qty_in"] == Decimal("1.5")
    assert receipt["qty_out"] == Decimal("5.98")
    assert receipt["price_usd"] == Decimal("5.98") / Decimal("1.5")
    assert receipt["fill_actualized"] is True


@pytest.mark.asyncio
async def test_reconstruct_buy_from_chain_uses_helius_enhanced_when_meta_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mgr, _, _, _, executor, _ = _make_manager()
    mgr.config.HELIUS_API_KEY = "test-helius-key"

    class _Wallet:
        @staticmethod
        def pubkey() -> str:
            return "WALLET_1"

    executor.wallet = _Wallet()

    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(
        return_value={"value": {"meta": None, "slot": 99, "blockTime": 123456}}
    )
    executor.rpc_client = rpc_client

    parsed_transactions = [
        {
            "fee": 123,
            "slot": 414920945,
            "timestamp": 1776865212,
            "feePayer": "WALLET_1",
            "transactionError": None,
            "tokenTransfers": [
                {
                    "fromUserAccount": "pool",
                    "toUserAccount": "WALLET_1",
                    "mint": "MINT_OUT",
                    "tokenAmount": 150.508686,
                },
                {
                    "fromUserAccount": "WALLET_1",
                    "toUserAccount": "pool",
                    "mint": constants.WSOL_MINT_ADDRESS,
                    "tokenAmount": 0.049351003,
                },
                {
                    "fromUserAccount": "WALLET_1",
                    "toUserAccount": "fee_one",
                    "mint": constants.WSOL_MINT_ADDRESS,
                    "tokenAmount": 0.000024627,
                },
                {
                    "fromUserAccount": "WALLET_1",
                    "toUserAccount": "fee_two",
                    "mint": constants.WSOL_MINT_ADDRESS,
                    "tokenAmount": 0.000024627,
                },
            ],
        }
    ]

    helius_client = AsyncMock()
    helius_client.get_parsed_transactions = AsyncMock(return_value=parsed_transactions)

    helius_cm = MagicMock()
    helius_cm.__aenter__ = AsyncMock(return_value=helius_client)
    helius_cm.__aexit__ = AsyncMock(return_value=None)
    helius_ctor = MagicMock(return_value=helius_cm)
    monkeypatch.setattr(manager_module, "HeliusClient", helius_ctor)

    receipt = await mgr.reconstruct_buy_from_chain(
        "SIG",
        "MINT_OUT",
        settlement_mint=constants.WSOL_MINT_ADDRESS,
    )

    assert receipt is not None
    assert receipt["tx_sig"] == "SIG"
    assert receipt["input_mint"] == constants.WSOL_MINT_ADDRESS
    assert receipt["output_mint"] == "MINT_OUT"
    assert receipt["qty_in"] == Decimal("0.049400257")
    assert receipt["qty_out"] == Decimal("150.508686")
    assert receipt["price_usd"] == Decimal("0.049400257") / Decimal("150.508686")
    assert receipt["fee_lamports"] == 123
    assert receipt["slot"] == 414920945
    assert receipt["block_time"] == 1776865212
    assert receipt["fill_actualized"] is True
    helius_ctor.assert_called_once()
    helius_client.get_parsed_transactions.assert_awaited_once_with(
        ["SIG"], commitment="confirmed"
    )


@pytest.mark.asyncio
async def test_reconstruct_buy_from_chain_uses_helius_enhanced_when_rpc_lookup_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mgr, _, _, _, executor, _ = _make_manager()
    mgr.config.HELIUS_API_KEY = "test-helius-key"

    class _Wallet:
        @staticmethod
        def pubkey() -> str:
            return "WALLET_1"

    executor.wallet = _Wallet()

    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(side_effect=RuntimeError("rpc down"))
    executor.rpc_client = rpc_client

    parsed_transactions = [
        {
            "fee": 123,
            "slot": 414920945,
            "timestamp": 1776865212,
            "feePayer": "WALLET_1",
            "transactionError": None,
            "tokenTransfers": [
                {
                    "fromUserAccount": "pool",
                    "toUserAccount": "WALLET_1",
                    "mint": "MINT_OUT",
                    "tokenAmount": 150.508686,
                },
                {
                    "fromUserAccount": "WALLET_1",
                    "toUserAccount": "pool",
                    "mint": constants.WSOL_MINT_ADDRESS,
                    "tokenAmount": 0.049351003,
                },
                {
                    "fromUserAccount": "WALLET_1",
                    "toUserAccount": "fee_one",
                    "mint": constants.WSOL_MINT_ADDRESS,
                    "tokenAmount": 0.000024627,
                },
                {
                    "fromUserAccount": "WALLET_1",
                    "toUserAccount": "fee_two",
                    "mint": constants.WSOL_MINT_ADDRESS,
                    "tokenAmount": 0.000024627,
                },
            ],
        }
    ]

    helius_client = AsyncMock()
    helius_client.get_parsed_transactions = AsyncMock(return_value=parsed_transactions)

    helius_cm = MagicMock()
    helius_cm.__aenter__ = AsyncMock(return_value=helius_client)
    helius_cm.__aexit__ = AsyncMock(return_value=None)
    helius_ctor = MagicMock(return_value=helius_cm)
    monkeypatch.setattr(manager_module, "HeliusClient", helius_ctor)

    receipt = await mgr.reconstruct_buy_from_chain(
        "SIG",
        "MINT_OUT",
        settlement_mint=constants.WSOL_MINT_ADDRESS,
    )

    assert receipt is not None
    assert receipt["tx_sig"] == "SIG"
    assert receipt["input_mint"] == constants.WSOL_MINT_ADDRESS
    assert receipt["output_mint"] == "MINT_OUT"
    assert receipt["qty_in"] == Decimal("0.049400257")
    assert receipt["qty_out"] == Decimal("150.508686")
    assert receipt["price_usd"] == Decimal("0.049400257") / Decimal("150.508686")
    assert receipt["fee_lamports"] == 123
    assert receipt["slot"] == 414920945
    assert receipt["block_time"] == 1776865212
    assert receipt["fill_actualized"] is True
    assert rpc_client.get_transaction.await_count == 2
    helius_ctor.assert_called_once()
    helius_client.get_parsed_transactions.assert_awaited_once_with(
        ["SIG"], commitment="confirmed"
    )


@pytest.mark.asyncio
async def test_reconstruct_buy_from_chain_uses_helius_enhanced_when_rpc_returns_no_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mgr, _, _, _, executor, _ = _make_manager()
    mgr.config.HELIUS_API_KEY = "test-helius-key"

    class _Wallet:
        @staticmethod
        def pubkey() -> str:
            return "WALLET_1"

    executor.wallet = _Wallet()

    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(return_value={"value": None})
    executor.rpc_client = rpc_client

    parsed_transactions = [
        {
            "fee": 123,
            "slot": 414920945,
            "timestamp": 1776865212,
            "feePayer": "WALLET_1",
            "transactionError": None,
            "tokenTransfers": [
                {
                    "fromUserAccount": "pool",
                    "toUserAccount": "WALLET_1",
                    "mint": "MINT_OUT",
                    "tokenAmount": 150.508686,
                },
                {
                    "fromUserAccount": "WALLET_1",
                    "toUserAccount": "pool",
                    "mint": constants.WSOL_MINT_ADDRESS,
                    "tokenAmount": 0.049351003,
                },
                {
                    "fromUserAccount": "WALLET_1",
                    "toUserAccount": "fee_one",
                    "mint": constants.WSOL_MINT_ADDRESS,
                    "tokenAmount": 0.000024627,
                },
                {
                    "fromUserAccount": "WALLET_1",
                    "toUserAccount": "fee_two",
                    "mint": constants.WSOL_MINT_ADDRESS,
                    "tokenAmount": 0.000024627,
                },
            ],
        }
    ]

    helius_client = AsyncMock()
    helius_client.get_parsed_transactions = AsyncMock(return_value=parsed_transactions)

    helius_cm = MagicMock()
    helius_cm.__aenter__ = AsyncMock(return_value=helius_client)
    helius_cm.__aexit__ = AsyncMock(return_value=None)
    helius_ctor = MagicMock(return_value=helius_cm)
    monkeypatch.setattr(manager_module, "HeliusClient", helius_ctor)

    receipt = await mgr.reconstruct_buy_from_chain(
        "SIG",
        "MINT_OUT",
        settlement_mint=constants.WSOL_MINT_ADDRESS,
    )

    assert receipt is not None
    assert receipt["tx_sig"] == "SIG"
    assert receipt["input_mint"] == constants.WSOL_MINT_ADDRESS
    assert receipt["output_mint"] == "MINT_OUT"
    assert receipt["qty_in"] == Decimal("0.049400257")
    assert receipt["qty_out"] == Decimal("150.508686")
    assert receipt["price_usd"] == Decimal("0.049400257") / Decimal("150.508686")
    assert receipt["fee_lamports"] == 123
    assert receipt["slot"] == 414920945
    assert receipt["block_time"] == 1776865212
    assert receipt["fill_actualized"] is True
    assert rpc_client.get_transaction.await_count == 2
    helius_ctor.assert_called_once()
    helius_client.get_parsed_transactions.assert_awaited_once_with(
        ["SIG"], commitment="confirmed"
    )


@pytest.mark.asyncio
async def test_reconstruct_position_from_intent_success_updates_all_records() -> None:
    mgr, db_core, db, _, _, metrics = _make_manager()
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    mgr.reconstruct_buy_from_chain = AsyncMock(
        return_value={
            "tx_sig": "SIG123",
            "price_usd": Decimal("1.5"),
            "qty_out": Decimal("10.0"),
        }
    )
    db.clear_stale_claim = AsyncMock(return_value=Decimal("0"))
    db.insert_open_position = AsyncMock(return_value=PositionCreated(position_id=123))
    mgr.trade_logger.log_buy = AsyncMock()
    db.clear_claims_and_mark_processed = AsyncMock()
    db.update_intent_reconciled = AsyncMock()
    db.update_intent_failed = AsyncMock()
    metrics.increment_positions_recovered = AsyncMock()

    intent = {
        "intent_id": 7,
        "pool_address": "poolX",
        "token_address": "mintX",
        "amount_usd": Decimal("25"),
        "tx_signature": "SIG123",
        "settlement_mint": constants.USD1_MINT_ADDRESS,
    }
    claim = {"pool_address": "poolX", "claimed_by": "worker1"}

    await mgr._reconstruct_position_from_intent(
        intent,
        claim,
        sibling_intent_ids_to_fail=("intent_stale_a", "intent_stale_b"),
    )

    db.clear_stale_claim.assert_awaited_once_with(session, "poolX")
    db.insert_open_position.assert_awaited_once()
    mgr.trade_logger.log_buy.assert_awaited_once()
    db.clear_claims_and_mark_processed.assert_awaited_once_with(session, ["poolX"])
    db.update_intent_reconciled.assert_awaited_once_with(session, 7)
    db.update_intent_failed.assert_has_awaits(
        [
            call("intent_stale_a", session=session),
            call("intent_stale_b", session=session),
        ]
    )
    metrics.increment_positions_recovered.assert_awaited_once()
    reconstructed_receipt = mgr.trade_logger.log_buy.await_args.args[0]
    assert reconstructed_receipt["input_mint"] == constants.USD1_MINT_ADDRESS
    assert reconstructed_receipt["output_mint"] == "mintX"


@pytest.mark.asyncio
async def test_reconstruct_position_from_intent_preserves_route_exit_metadata() -> None:
    """Stale-claim reconstruction persists resolved route-specific exits."""

    mgr, db_core, db, _, _, _ = _make_manager()
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)
    mgr.config.S1_TARGET_MULTIPLE = Decimal("4.0")
    mgr.config.S1_MAX_HOLD_HOURS = 6
    mgr.reconstruct_buy_from_chain = AsyncMock(
        return_value={
            "tx_sig": "SIG123",
            "price_usd": Decimal("1.5"),
            "qty_out": Decimal("10.0"),
        }
    )
    db.clear_stale_claim = AsyncMock(return_value=Decimal("0"))
    db.insert_open_position = AsyncMock(return_value=PositionCreated(position_id=123))
    mgr.trade_logger.log_buy = AsyncMock()
    db.clear_claims_and_mark_processed = AsyncMock()
    db.update_intent_reconciled = AsyncMock()

    intent = {
        "intent_id": 7,
        "pool_address": "poolX",
        "token_address": "mintX",
        "amount_usd": Decimal("25"),
        "tx_signature": "SIG123",
        "settlement_mint": constants.USD1_MINT_ADDRESS,
    }
    claim = {
        "pool_address": "poolX",
        "claimed_by": "worker1",
        "exit_policy_id": "model_a_exit_v1",
        "exit_policy_version": "1.0.0",
        "exit_target_multiple": "3.5",
        "exit_max_hold_seconds": 7200,
    }

    await mgr._reconstruct_position_from_intent(intent, claim)

    db.insert_open_position.assert_awaited_once()
    kwargs = db.insert_open_position.await_args.kwargs
    assert kwargs["target_multiple"] == Decimal("3.5")
    assert kwargs["max_hold_hours"] == 2


@pytest.mark.asyncio
async def test_reconstruct_position_from_intent_rejects_invalid_route_exit_metadata() -> (
    None
):
    """Invalid route exits fail closed before recovery creates a position."""

    mgr, _, db, _, _, _ = _make_manager()
    mgr.reconstruct_buy_from_chain = AsyncMock(
        return_value={
            "tx_sig": "SIG123",
            "price_usd": Decimal("1.5"),
            "qty_out": Decimal("10.0"),
        }
    )
    db.insert_open_position = AsyncMock()
    mgr.flag_for_manual_reconciliation = AsyncMock()
    intent = {
        "intent_id": 7,
        "pool_address": "poolX",
        "token_address": "mintX",
        "amount_usd": Decimal("25"),
        "tx_signature": "SIG123",
        "settlement_mint": constants.USD1_MINT_ADDRESS,
    }
    claim = {
        "pool_address": "poolX",
        "claimed_by": "worker1",
        "exit_policy_id": "model_a_exit_v1",
        "exit_max_hold_seconds": 5400,
    }

    ok = await mgr._reconstruct_position_from_intent(intent, claim)

    assert ok is False
    db.insert_open_position.assert_not_awaited()
    mgr.flag_for_manual_reconciliation.assert_awaited_once()


@pytest.mark.asyncio
async def test_reconstruct_position_from_intent_normalizes_wsol_accounting_when_enabled() -> (
    None
):
    mgr, db_core, db, _, _, _ = _make_manager()
    mgr.config.SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING = True
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    mgr.reconstruct_buy_from_chain = AsyncMock(
        return_value={
            "tx_sig": "SIG_SOL",
            "price_usd": Decimal("0.02"),
            "qty_in": Decimal("2.0"),
            "qty_out": Decimal("100.0"),
            "input_mint": constants.WSOL_MINT_ADDRESS,
            "output_mint": "mintX",
        }
    )
    db.clear_stale_claim = AsyncMock(return_value=Decimal("0"))
    db.insert_open_position = AsyncMock(return_value=PositionCreated(position_id=321))
    mgr.trade_logger.log_buy = AsyncMock()
    db.clear_claims_and_mark_processed = AsyncMock()
    db.update_intent_reconciled = AsyncMock()
    db.update_intent_failed = AsyncMock()

    intent = {
        "intent_id": 17,
        "pool_address": "pool_sol_recover",
        "token_address": "mintX",
        "amount_usd": Decimal("50"),
        "tx_signature": "SIG_SOL",
        "settlement_mint": constants.WSOL_MINT_ADDRESS,
    }
    claim = {"pool_address": "pool_sol_recover", "claimed_by": "worker1"}

    await mgr._reconstruct_position_from_intent(intent, claim)

    insert_kwargs = db.insert_open_position.await_args.kwargs
    assert insert_kwargs["entry_price_usd"] == Decimal("0.5")
    assert insert_kwargs["settlement_mint"] == constants.WSOL_MINT_ADDRESS

    reconstructed_receipt = mgr.trade_logger.log_buy.await_args.args[0]
    assert reconstructed_receipt["price_usd"] == Decimal("0.5")
    assert reconstructed_receipt["fx_rate"] == Decimal("25")
    assert reconstructed_receipt["input_mint"] == constants.WSOL_MINT_ADDRESS


@pytest.mark.asyncio
async def test_reconstruct_position_from_intent_preserves_legacy_wsol_trade_size_normalization_when_flag_off() -> (
    None
):
    mgr, db_core, db, _, _, _ = _make_manager()
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    mgr.reconstruct_buy_from_chain = AsyncMock(
        return_value={
            "tx_sig": "SIG_SOL_LEGACY",
            "price_usd": Decimal("0.02"),
            "qty_in": Decimal("2.0"),
            "qty_out": Decimal("100.0"),
            "input_mint": constants.WSOL_MINT_ADDRESS,
            "output_mint": "mintX",
        }
    )
    db.clear_stale_claim = AsyncMock(return_value=Decimal("0"))
    db.insert_open_position = AsyncMock(return_value=PositionCreated(position_id=654))
    mgr.trade_logger.log_buy = AsyncMock()
    db.clear_claims_and_mark_processed = AsyncMock()
    db.update_intent_reconciled = AsyncMock()
    db.update_intent_failed = AsyncMock()

    intent = {
        "intent_id": 18,
        "pool_address": "pool_sol_recover_legacy",
        "token_address": "mintX",
        "amount_usd": Decimal("50"),
        "tx_signature": "SIG_SOL_LEGACY",
        "settlement_mint": constants.WSOL_MINT_ADDRESS,
    }
    claim = {"pool_address": "pool_sol_recover_legacy", "claimed_by": "worker1"}

    await mgr._reconstruct_position_from_intent(intent, claim)

    insert_kwargs = db.insert_open_position.await_args.kwargs
    assert insert_kwargs["entry_price_usd"] == Decimal("0.5")
    assert insert_kwargs["settlement_mint"] == constants.WSOL_MINT_ADDRESS

    reconstructed_receipt = mgr.trade_logger.log_buy.await_args.args[0]
    assert reconstructed_receipt["price_usd"] == Decimal("0.5")
    assert reconstructed_receipt["fx_rate"] == Decimal("25")
    assert reconstructed_receipt["input_mint"] == constants.WSOL_MINT_ADDRESS


@pytest.mark.asyncio
async def test_reconstruct_position_from_intent_metric_failure_does_not_flag_manual() -> (
    None
):
    mgr, db_core, db, _, _, metrics = _make_manager()
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    mgr.reconstruct_buy_from_chain = AsyncMock(
        return_value={
            "tx_sig": "SIG123",
            "price_usd": Decimal("1.5"),
            "qty_out": Decimal("10.0"),
        }
    )
    db.clear_stale_claim = AsyncMock(return_value=Decimal("0"))
    db.insert_open_position = AsyncMock(return_value=PositionCreated(position_id=123))
    mgr.trade_logger.log_buy = AsyncMock()
    db.clear_claims_and_mark_processed = AsyncMock()
    db.update_intent_reconciled = AsyncMock()
    db.update_intent_manual_reconciliation = AsyncMock()
    metrics.increment_positions_recovered = AsyncMock(
        side_effect=RuntimeError("metric down")
    )

    intent = {
        "intent_id": 7,
        "pool_address": "poolX",
        "token_address": "mintX",
        "amount_usd": Decimal("25"),
        "tx_signature": "SIG123",
        "settlement_mint": constants.USD1_MINT_ADDRESS,
    }
    claim = {"pool_address": "poolX", "claimed_by": "worker1"}

    await mgr._reconstruct_position_from_intent(intent, claim)

    db.clear_stale_claim.assert_awaited_once_with(session, "poolX")
    db.insert_open_position.assert_awaited_once()
    mgr.trade_logger.log_buy.assert_awaited_once()
    db.clear_claims_and_mark_processed.assert_awaited_once_with(session, ["poolX"])
    db.update_intent_reconciled.assert_awaited_once_with(session, 7)
    metrics.increment_positions_recovered.assert_awaited_once()
    db.update_intent_manual_reconciliation.assert_not_awaited()


@pytest.mark.asyncio
async def test_reconstruct_position_from_intent_missing_stable_context_flags_manual() -> (
    None
):
    mgr, _, _, _, _, _ = _make_manager()
    mgr.config.ENABLED_STABLE_SETTLEMENT_MINTS = (
        constants.USDC_MINT_ADDRESS,
        constants.USD1_MINT_ADDRESS,
    )
    mgr.reconstruct_buy_from_chain = AsyncMock(
        return_value={
            "tx_sig": "SIG123",
            "price_usd": Decimal("1.5"),
            "qty_out": Decimal("10.0"),
        }
    )
    mgr.flag_for_manual_reconciliation = AsyncMock()

    intent = {
        "intent_id": 17,
        "pool_address": "pool_missing_context",
        "token_address": "mint_missing_context",
        "amount_usd": Decimal("25"),
        "tx_signature": "SIG123",
    }
    claim = {"pool_address": "pool_missing_context", "claimed_by": "worker1"}

    result = await mgr._reconstruct_position_from_intent(intent, claim)

    assert result is False
    mgr.flag_for_manual_reconciliation.assert_awaited_once_with(
        intent,
        "reconstruction missing settlement_mint after chain analysis",
    )


@pytest.mark.asyncio
async def test_reconstruct_position_from_intent_reconstruction_failed_flags_manual() -> (
    None
):
    mgr, _, _, _, _, _ = _make_manager()
    mgr.reconstruct_buy_from_chain = AsyncMock(return_value=None)
    mgr.flag_for_manual_reconciliation = AsyncMock()

    intent = {
        "intent_id": 7,
        "pool_address": "poolX",
        "token_address": "mintX",
        "amount_usd": Decimal("25"),
        "tx_signature": "SIG123",
    }
    claim = {"pool_address": "poolX", "claimed_by": "worker1"}

    await mgr._reconstruct_position_from_intent(intent, claim)

    mgr.flag_for_manual_reconciliation.assert_awaited_once_with(
        intent, "reconstruction_failed"
    )


@pytest.mark.asyncio
async def test_reconstruct_position_from_intent_db_error_flags_manual(
    caplog: pytest.LogCaptureFixture,
) -> None:
    mgr, db_core, db, _, _, _ = _make_manager()
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    mgr.reconstruct_buy_from_chain = AsyncMock(
        return_value={
            "tx_sig": "SIG123",
            "price_usd": Decimal("1.5"),
            "qty_out": Decimal("10.0"),
        }
    )
    db.clear_stale_claim = AsyncMock(return_value=Decimal("0"))
    db.insert_open_position = AsyncMock(side_effect=RuntimeError("insert failed"))
    mgr.flag_for_manual_reconciliation = AsyncMock()

    intent = {
        "intent_id": 7,
        "pool_address": "poolX",
        "token_address": "mintX",
        "amount_usd": Decimal("25"),
        "tx_signature": "SIG123",
    }
    claim = {"pool_address": "poolX", "claimed_by": "worker1"}

    caplog.set_level(logging.ERROR, logger="RecoveryManager")
    await mgr._reconstruct_position_from_intent(intent, claim)

    assert "Failed to reconstruct position" in caplog.text
    mgr.flag_for_manual_reconciliation.assert_awaited_once_with(intent, "insert failed")


@pytest.mark.asyncio
async def test_reconstruct_position_from_intent_duplicate_position_replay_flags_manual() -> (
    None
):
    mgr, db_core, db, _, _, metrics = _make_manager()
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)

    mgr.reconstruct_buy_from_chain = AsyncMock(
        return_value={
            "tx_sig": "SIG123",
            "price_usd": Decimal("1.5"),
            "qty_out": Decimal("10.0"),
        }
    )
    db.clear_stale_claim = AsyncMock(return_value=Decimal("0"))
    db.insert_open_position = AsyncMock(
        return_value=PositionExists(
            code="duplicate_tx_sig",
            message="duplicate replay",
        )
    )
    mgr.trade_logger.log_buy = AsyncMock()
    db.clear_claims_and_mark_processed = AsyncMock()
    db.update_intent_reconciled = AsyncMock()
    db.update_intent_manual_reconciliation = AsyncMock()
    metrics.increment_positions_recovered = AsyncMock()

    intent = {
        "intent_id": 7,
        "pool_address": "poolX",
        "token_address": "mintX",
        "amount_usd": Decimal("25"),
        "tx_signature": "SIG123",
    }
    claim = {"pool_address": "poolX", "claimed_by": "worker1"}

    await mgr._reconstruct_position_from_intent(intent, claim)

    db.clear_stale_claim.assert_awaited_once_with(session, "poolX")
    db.insert_open_position.assert_awaited_once()
    mgr.trade_logger.log_buy.assert_not_awaited()
    db.clear_claims_and_mark_processed.assert_not_awaited()
    db.update_intent_reconciled.assert_not_awaited()
    metrics.increment_positions_recovered.assert_not_awaited()
    db_core.transaction_session.assert_called_once()
    db.update_intent_manual_reconciliation.assert_awaited_once()
    reason = db.update_intent_manual_reconciliation.await_args.args[2]
    assert "duplicate" in reason.lower()
    assert db.update_intent_manual_reconciliation.await_args.args == (
        session,
        7,
        reason,
        "SIG123",
    )


@pytest.mark.asyncio
async def test_flag_for_manual_reconciliation_persists_reason_and_logs_critical(
    caplog: pytest.LogCaptureFixture,
) -> None:
    mgr, db_core, db, _, _, _ = _make_manager()
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)
    db.update_intent_manual_reconciliation = AsyncMock(return_value=None)

    intent = {"intent_id": 1, "pool_address": "poolX", "tx_signature": "SIG123"}

    caplog.set_level(logging.CRITICAL, logger="RecoveryManager")
    await mgr.flag_for_manual_reconciliation(intent, reason="needs_review")

    db.update_intent_manual_reconciliation.assert_awaited_once_with(
        session,
        1,
        "needs_review",
        "SIG123",
    )
    assert "MANUAL RECONCILIATION REQUIRED" in caplog.text


@pytest.mark.asyncio
async def test_flag_for_manual_reconciliation_db_error_is_swallowed_and_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    mgr, db_core, db, _, _, _ = _make_manager()
    session = MagicMock(name="session")
    db_core.transaction_session.return_value = _async_cm(session)
    db.update_intent_manual_reconciliation = AsyncMock(
        side_effect=RuntimeError("db down")
    )

    caplog.set_level(logging.ERROR, logger="RecoveryManager")
    await mgr.flag_for_manual_reconciliation(
        {"intent_id": 1, "pool_address": "poolX", "tx_signature": "SIG123"},
        reason="needs_review",
    )
    assert "Failed to flag for manual reconciliation" in caplog.text


# ---------------------------------------------------------------------------
# Raw JSON-RPC fallback for getTransaction (Phase 3 reconstruction durability)
# ---------------------------------------------------------------------------


class _StubRpcPool:
    """Minimal RPC pool stub exposing the surface the raw-HTTP fallback needs."""

    def __init__(self, endpoints: list[str]) -> None:
        self._endpoints = list(endpoints)

    def __len__(self) -> int:
        return len(self._endpoints)

    def get_endpoint_at_index(self, idx: int) -> str:
        return self._endpoints[idx]


class _DummyHttpResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self._payload


class _DummyHttpClient:
    """Async-context-managed httpx.AsyncClient stand-in.

    ``payload_by_endpoint`` lets a single fixture serve different responses
    per endpoint (or raise) so we can exercise the fall-through-on-failure
    path across multiple RPC endpoints.
    """

    def __init__(self, payload_by_endpoint: dict[str, Any]) -> None:
        self._payload_by_endpoint = payload_by_endpoint
        self.post_calls: list[str] = []

    async def __aenter__(self) -> "_DummyHttpClient":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    async def post(self, endpoint: str, json: dict[str, Any]) -> _DummyHttpResponse:
        self.post_calls.append(endpoint)
        outcome = self._payload_by_endpoint.get(endpoint)
        if isinstance(outcome, Exception):
            raise outcome
        if outcome is None:
            return _DummyHttpResponse({"jsonrpc": "2.0", "id": 1, "result": None})
        return _DummyHttpResponse(outcome)


def _wsol_buy_raw_rpc_payload(
    *,
    wallet: str,
    pool: str,
    output_mint: str,
    qty_out_atomic: int,
    output_decimals: int = 6,
    pre_lamports: int = 100_000_000,
    post_lamports: int = 88_000_000,
    fee: int = 5000,
    slot: int = 415466400,
    block_time: int = 1777081112,
    pool_wsol_pre_lamports: int = 87_514_711_102,
    pool_wsol_post_lamports: int = 87_525_670_390,
    include_pool_wsol_balances: bool = True,
) -> dict[str, Any]:
    """Build a JSON-RPC `getTransaction` result body that mirrors the
    Pumpswap WSOL buy pattern: trader has no WSOL pre/post token balance
    entries (wrap+swap+unwrap), but the pool's WSOL token balance gains
    approximately the swap input amount, the trader's native lamport
    balance drops by approximately that same amount plus token-ATA rent
    overhang, and a token balance entry appears only post-tx for the
    bought mint.
    """
    pre_token_balances: list[dict[str, Any]] = []
    post_token_balances: list[dict[str, Any]] = [
        {
            "accountIndex": 0,
            "mint": output_mint,
            "owner": wallet,
            "uiTokenAmount": {
                "amount": str(qty_out_atomic),
                "decimals": output_decimals,
            },
        },
    ]
    if include_pool_wsol_balances:
        pre_token_balances.append(
            {
                "accountIndex": 2,
                "mint": constants.WSOL_MINT_ADDRESS,
                "owner": pool,
                "uiTokenAmount": {
                    "amount": str(pool_wsol_pre_lamports),
                    "decimals": 9,
                },
            }
        )
        post_token_balances.append(
            {
                "accountIndex": 2,
                "mint": constants.WSOL_MINT_ADDRESS,
                "owner": pool,
                "uiTokenAmount": {
                    "amount": str(pool_wsol_post_lamports),
                    "decimals": 9,
                },
            }
        )
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "slot": slot,
            "blockTime": block_time,
            "transaction": {
                "message": {
                    "accountKeys": [wallet, "fee_collector", pool],
                },
            },
            "meta": {
                "err": None,
                "fee": fee,
                "preBalances": [pre_lamports, 0, 0],
                "postBalances": [post_lamports, 0, 0],
                "preTokenBalances": pre_token_balances,
                "postTokenBalances": post_token_balances,
            },
        },
    }


def _wsol_sell_raw_rpc_payload(
    *,
    wallet: str,
    pool: str,
    input_mint: str,
    input_decimals: int = 6,
    pre_input_atomic: int = 2_000_000,
    post_input_atomic: int = 500_000,
    pre_lamports: int = 100_000_000_000,
    post_lamports: int = 105_979_995_000,
    fee: int = 5_000,
    slot: int = 415466500,
    block_time: int = 1777082112,
    pool_wsol_pre_lamports: int = 87_514_711_102,
    pool_wsol_post_lamports: int = 81_514_711_102,
    fee_wsol_pre_lamports: int = 0,
    fee_wsol_post_lamports: int = 20_000_000,
    include_non_wallet_wsol_balances: bool = True,
) -> dict[str, Any]:
    """Build a JSON-RPC result body for a transient-WSOL direct sell."""
    pre_token_balances: list[dict[str, Any]] = [
        {
            "accountIndex": 0,
            "mint": input_mint,
            "owner": wallet,
            "uiTokenAmount": {
                "amount": str(pre_input_atomic),
                "decimals": input_decimals,
            },
        }
    ]
    post_token_balances: list[dict[str, Any]] = [
        {
            "accountIndex": 0,
            "mint": input_mint,
            "owner": wallet,
            "uiTokenAmount": {
                "amount": str(post_input_atomic),
                "decimals": input_decimals,
            },
        }
    ]
    if include_non_wallet_wsol_balances:
        pre_token_balances.extend(
            [
                {
                    "accountIndex": 2,
                    "mint": constants.WSOL_MINT_ADDRESS,
                    "owner": pool,
                    "uiTokenAmount": {
                        "amount": str(pool_wsol_pre_lamports),
                        "decimals": 9,
                    },
                },
                {
                    "accountIndex": 1,
                    "mint": constants.WSOL_MINT_ADDRESS,
                    "owner": "fee_collector",
                    "uiTokenAmount": {
                        "amount": str(fee_wsol_pre_lamports),
                        "decimals": 9,
                    },
                },
            ]
        )
        post_token_balances.extend(
            [
                {
                    "accountIndex": 2,
                    "mint": constants.WSOL_MINT_ADDRESS,
                    "owner": pool,
                    "uiTokenAmount": {
                        "amount": str(pool_wsol_post_lamports),
                        "decimals": 9,
                    },
                },
                {
                    "accountIndex": 1,
                    "mint": constants.WSOL_MINT_ADDRESS,
                    "owner": "fee_collector",
                    "uiTokenAmount": {
                        "amount": str(fee_wsol_post_lamports),
                        "decimals": 9,
                    },
                },
            ]
        )
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "slot": slot,
            "blockTime": block_time,
            "transaction": {
                "message": {
                    "accountKeys": [wallet, "fee_collector", pool],
                },
            },
            "meta": {
                "err": None,
                "fee": fee,
                "preBalances": [pre_lamports, 0, 0],
                "postBalances": [post_lamports, 0, 0],
                "preTokenBalances": pre_token_balances,
                "postTokenBalances": post_token_balances,
            },
        },
    }


@pytest.mark.asyncio
async def test_reconstruct_recovers_meta_via_raw_rpc_when_solders_meta_is_none(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """When solders surfaces value with meta=None, the raw JSON-RPC
    fallback recovers a full meta dict and reconstruction proceeds."""
    mgr, _, _, _, executor, _ = _make_manager()

    class _Wallet:
        @staticmethod
        def pubkey() -> str:
            return "WALLET_TRADER"

    executor.wallet = _Wallet()
    executor._rpc_pool = _StubRpcPool(["http://primary"])

    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(
        return_value={"value": {"meta": None, "slot": 1, "blockTime": 2}}
    )
    executor.rpc_client = rpc_client

    payload = _wsol_buy_raw_rpc_payload(
        wallet="WALLET_TRADER",
        pool="POOL_AMM",
        output_mint="MINT_OUT",
        qty_out_atomic=25_768_104_182,
        pre_lamports=100_000_000,
        post_lamports=88_926_337,
        fee=5_000,
    )
    dummy_client = _DummyHttpClient({"http://primary": payload})

    def _factory(*args, **kwargs):
        return dummy_client

    monkeypatch.setattr(manager_module.httpx, "AsyncClient", _factory)

    caplog.set_level(logging.INFO, logger="RecoveryManager")
    result = await mgr.reconstruct_buy_from_chain_detailed(
        "SIG_RAW",
        "MINT_OUT",
        settlement_mint=constants.WSOL_MINT_ADDRESS,
    )

    assert result.failure_reason is None
    receipt = result.receipt
    assert receipt is not None
    assert receipt["tx_sig"] == "SIG_RAW"
    assert receipt["input_mint"] == constants.WSOL_MINT_ADDRESS
    assert receipt["output_mint"] == "MINT_OUT"
    assert receipt["qty_out"] == Decimal("25768.104182")
    # qty_in derived from native-lamport delta: pre - post - fee
    expected_qty_in = (Decimal(100_000_000) - Decimal(88_926_337) - Decimal(5000)) / (
        Decimal(10) ** 9
    )
    assert receipt["qty_in"] == expected_qty_in
    assert receipt["fee_lamports"] == 5_000
    assert receipt["fill_actualized"] is True
    assert "raw JSON-RPC fallback recovered meta" in caplog.text
    assert dummy_client.post_calls == ["http://primary"]


@pytest.mark.asyncio
async def test_reconstruct_recovers_meta_via_raw_rpc_when_solders_returns_no_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When solders returns ``value=None``, the raw JSON-RPC fallback is
    consulted before any Helius enhanced fallback."""
    mgr, _, _, _, executor, _ = _make_manager()

    class _Wallet:
        @staticmethod
        def pubkey() -> str:
            return "WALLET_TRADER"

    executor.wallet = _Wallet()
    executor._rpc_pool = _StubRpcPool(["http://primary"])

    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(return_value={"value": None})
    executor.rpc_client = rpc_client

    payload = _wsol_buy_raw_rpc_payload(
        wallet="WALLET_TRADER",
        pool="POOL_AMM",
        output_mint="MINT_OUT",
        qty_out_atomic=25_768_104_182,
    )
    dummy_client = _DummyHttpClient({"http://primary": payload})
    monkeypatch.setattr(
        manager_module.httpx, "AsyncClient", lambda *a, **k: dummy_client
    )

    result = await mgr.reconstruct_buy_from_chain_detailed(
        "SIG_FALLBACK",
        "MINT_OUT",
        settlement_mint=constants.WSOL_MINT_ADDRESS,
    )
    assert result.receipt is not None
    assert result.failure_reason is None


@pytest.mark.asyncio
async def test_reconstruct_raw_rpc_iterates_until_first_endpoint_with_meta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The raw-HTTP helper falls through endpoints until one returns meta."""
    mgr, _, _, _, executor, _ = _make_manager()

    class _Wallet:
        @staticmethod
        def pubkey() -> str:
            return "WALLET_TRADER"

    executor.wallet = _Wallet()
    executor._rpc_pool = _StubRpcPool(
        ["http://broken-1", "http://no-meta", "http://good"]
    )

    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(return_value={"value": None})
    executor.rpc_client = rpc_client

    good_payload = _wsol_buy_raw_rpc_payload(
        wallet="WALLET_TRADER",
        pool="POOL_AMM",
        output_mint="MINT_OUT",
        qty_out_atomic=25_768_104_182,
    )
    payload_by_endpoint = {
        "http://broken-1": RuntimeError("connection refused"),
        "http://no-meta": {"jsonrpc": "2.0", "id": 1, "result": None},
        "http://good": good_payload,
    }
    dummy_client = _DummyHttpClient(payload_by_endpoint)
    monkeypatch.setattr(
        manager_module.httpx, "AsyncClient", lambda *a, **k: dummy_client
    )

    result = await mgr.reconstruct_buy_from_chain_detailed(
        "SIG_FALLTHROUGH",
        "MINT_OUT",
        settlement_mint=constants.WSOL_MINT_ADDRESS,
    )
    assert result.receipt is not None
    assert dummy_client.post_calls == [
        "http://broken-1",
        "http://no-meta",
        "http://good",
    ]


@pytest.mark.asyncio
async def test_reconstruct_wsol_qty_in_from_native_lamport_delta_when_token_delta_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """For Pumpswap-style wrap+swap+unwrap WSOL buys the trader has zero
    pre/post WSOL token-balance entries, so qty_in must be recovered from
    the native-lamport delta minus tx fee.
    """
    mgr, _, _, _, executor, _ = _make_manager()

    class _Wallet:
        @staticmethod
        def pubkey() -> str:
            return "WALLET_TRADER"

    executor.wallet = _Wallet()
    executor._rpc_pool = _StubRpcPool(["http://primary"])

    # The solders client returns a structurally-complete dict that mirrors
    # the same shape we'd receive over raw HTTP; this avoids the raw fallback
    # path for this test and proves the native-SOL fallback fires entirely
    # within the primary path.
    payload = _wsol_buy_raw_rpc_payload(
        wallet="WALLET_TRADER",
        pool="POOL_AMM",
        output_mint="MINT_OUT",
        qty_out_atomic=25_768_104_182,
        pre_lamports=100_000_000,
        post_lamports=88_926_337,
        fee=5_000,
    )
    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(return_value={"value": payload["result"]})
    executor.rpc_client = rpc_client

    result = await mgr.reconstruct_buy_from_chain_detailed(
        "SIG_NATIVE",
        "MINT_OUT",
        settlement_mint=constants.WSOL_MINT_ADDRESS,
    )

    assert result.failure_reason is None
    receipt = result.receipt
    assert receipt is not None
    expected_qty_in = (Decimal(100_000_000) - Decimal(88_926_337) - Decimal(5000)) / (
        Decimal(10) ** 9
    )
    assert receipt["qty_in"] == expected_qty_in
    assert receipt["qty_out"] == Decimal("25768.104182")
    assert receipt["input_mint"] == constants.WSOL_MINT_ADDRESS


@pytest.mark.asyncio
async def test_reconstruct_wsol_qty_in_native_fallback_skips_when_native_delta_non_positive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the wallet's native-lamport delta is non-positive after subtracting
    the tx fee (e.g. a refund or anomaly), the WSOL native-SOL fallback bows
    out cleanly and the existing settlement-mint-not-observed reason is
    returned rather than silently using a bogus value.
    """
    mgr, _, _, _, executor, _ = _make_manager()

    class _Wallet:
        @staticmethod
        def pubkey() -> str:
            return "WALLET_TRADER"

    executor.wallet = _Wallet()
    executor._rpc_pool = _StubRpcPool(["http://primary"])

    payload = _wsol_buy_raw_rpc_payload(
        wallet="WALLET_TRADER",
        pool="POOL_AMM",
        output_mint="MINT_OUT",
        qty_out_atomic=25_768_104_182,
        pre_lamports=100_000_000,
        post_lamports=100_000_000,  # wallet didn't move native SOL on net
        fee=5_000,
    )
    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(return_value={"value": payload["result"]})
    executor.rpc_client = rpc_client

    result = await mgr.reconstruct_buy_from_chain_detailed(
        "SIG_NEUTRAL_NATIVE",
        "MINT_OUT",
        settlement_mint=constants.WSOL_MINT_ADDRESS,
    )
    assert result.receipt is None
    assert result.failure_reason is not None
    assert "settlement mint" in result.failure_reason


@pytest.mark.asyncio
async def test_reconstruct_wsol_native_fallback_rejected_when_no_pool_gain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If no non-wallet WSOL token-balance entries gain WSOL in the tx,
    the native-lamport fallback can't be validated and the reconstruction
    refuses to credit the receipt with a (potentially noisy) qty_in.
    """
    mgr, _, _, _, executor, _ = _make_manager()

    class _Wallet:
        @staticmethod
        def pubkey() -> str:
            return "WALLET_TRADER"

    executor.wallet = _Wallet()
    executor._rpc_pool = _StubRpcPool(["http://primary"])

    # Pool WSOL balance entries omitted — no observable pool gain to validate
    # the native-lamport delta against, so the fallback must bow out.
    payload = _wsol_buy_raw_rpc_payload(
        wallet="WALLET_TRADER",
        pool="POOL_AMM",
        output_mint="MINT_OUT",
        qty_out_atomic=25_768_104_182,
        include_pool_wsol_balances=False,
    )
    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(return_value={"value": payload["result"]})
    executor.rpc_client = rpc_client

    result = await mgr.reconstruct_buy_from_chain_detailed(
        "SIG_NO_POOL_GAIN",
        "MINT_OUT",
        settlement_mint=constants.WSOL_MINT_ADDRESS,
    )
    assert result.receipt is None
    assert result.failure_reason is not None
    assert "settlement mint" in result.failure_reason


@pytest.mark.asyncio
async def test_reconstruct_wsol_native_fallback_rejected_when_ratio_out_of_bounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the wallet's native-lamport delta is wildly larger than the
    pool's observed WSOL gain, the validation rejects the fallback. This
    guards against unrelated SOL outflows in the same tx silently inflating
    qty_in (e.g., a bundled tip transfer or rent payment for unrelated
    accounts).
    """
    mgr, _, _, _, executor, _ = _make_manager()

    class _Wallet:
        @staticmethod
        def pubkey() -> str:
            return "WALLET_TRADER"

    executor.wallet = _Wallet()
    executor._rpc_pool = _StubRpcPool(["http://primary"])

    # Trader spent ~0.5 SOL but pool only gained ~0.011 SOL — ratio ~ 45,
    # far above the 1.50 upper bound. The fallback must reject this rather
    # than book a noisy qty_in.
    payload = _wsol_buy_raw_rpc_payload(
        wallet="WALLET_TRADER",
        pool="POOL_AMM",
        output_mint="MINT_OUT",
        qty_out_atomic=25_768_104_182,
        pre_lamports=600_000_000,
        post_lamports=100_000_000,
        fee=5_000,
        pool_wsol_pre_lamports=87_514_711_102,
        pool_wsol_post_lamports=87_525_670_390,
    )
    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(return_value={"value": payload["result"]})
    executor.rpc_client = rpc_client

    result = await mgr.reconstruct_buy_from_chain_detailed(
        "SIG_RATIO_OUT_OF_BOUNDS",
        "MINT_OUT",
        settlement_mint=constants.WSOL_MINT_ADDRESS,
    )
    assert result.receipt is None
    assert result.failure_reason is not None


@pytest.mark.asyncio
async def test_reconstruct_wsol_native_fallback_marks_fx_estimated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When the WSOL native-lamport fallback fires (and is validated),
    the receipt is flagged so downstream WSOL accounting normalization
    treats the back-solved fx_rate as estimated rather than exact.
    """
    mgr, _, _, _, executor, _ = _make_manager()

    class _Wallet:
        @staticmethod
        def pubkey() -> str:
            return "WALLET_TRADER"

    executor.wallet = _Wallet()
    executor._rpc_pool = _StubRpcPool(["http://primary"])

    payload = _wsol_buy_raw_rpc_payload(
        wallet="WALLET_TRADER",
        pool="POOL_AMM",
        output_mint="MINT_OUT",
        qty_out_atomic=25_768_104_182,
    )
    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(return_value={"value": payload["result"]})
    executor.rpc_client = rpc_client

    result = await mgr.reconstruct_buy_from_chain_detailed(
        "SIG_FX_ESTIMATED",
        "MINT_OUT",
        settlement_mint=constants.WSOL_MINT_ADDRESS,
    )
    assert result.failure_reason is None
    receipt = result.receipt
    assert receipt is not None
    assert receipt.get("fx_estimated") is True
    assert receipt.get("qty_in_source") == "native_lamport_delta"


@pytest.mark.asyncio
async def test_reconstruct_sell_recovers_wsol_qty_out_from_non_wallet_loss() -> None:
    """Direct token->WSOL sells should recover qty_out from non-wallet WSOL loss."""
    mgr, _, _, _, executor, _ = _make_manager()

    class _Wallet:
        @staticmethod
        def pubkey() -> str:
            return "WALLET_TRADER"

    executor.wallet = _Wallet()

    payload = _wsol_sell_raw_rpc_payload(
        wallet="WALLET_TRADER",
        pool="POOL_AMM",
        input_mint="MINT_IN",
    )
    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(return_value={"value": payload["result"]})
    executor.rpc_client = rpc_client

    result = await mgr.reconstruct_sell_from_chain_detailed(
        "1111111111111111111111111111111111111111111111111111111111111111",
        input_mint="MINT_IN",
        output_mint=constants.WSOL_MINT_ADDRESS,
    )

    assert result.failure_reason is None
    receipt = result.receipt
    assert receipt is not None
    assert receipt["qty_in"] == Decimal("1.5")
    assert receipt["qty_out"] == Decimal("5.98")
    assert receipt["price_usd"] == Decimal("5.98") / Decimal("1.5")
    assert receipt["fill_actualized"] is True
    assert receipt["qty_out_source"] == "non_wallet_wsol_net_loss"


@pytest.mark.asyncio
async def test_reconstruct_sell_recovers_wsol_qty_out_via_raw_rpc_when_rpc_returns_no_value(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """WSOL sell actualization should mirror the buy-side raw-RPC fallback."""
    mgr, _, _, _, executor, _ = _make_manager()

    class _Wallet:
        @staticmethod
        def pubkey() -> str:
            return "WALLET_TRADER"

    executor.wallet = _Wallet()
    executor._rpc_pool = _StubRpcPool(["http://primary"])

    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(return_value={"value": None})
    executor.rpc_client = rpc_client

    payload = _wsol_sell_raw_rpc_payload(
        wallet="WALLET_TRADER",
        pool="POOL_AMM",
        input_mint="MINT_IN",
    )
    dummy_client = _DummyHttpClient({"http://primary": payload})
    monkeypatch.setattr(
        manager_module.httpx, "AsyncClient", lambda *a, **k: dummy_client
    )

    caplog.set_level(logging.INFO, logger="RecoveryManager")
    result = await mgr.reconstruct_sell_from_chain_detailed(
        "1111111111111111111111111111111111111111111111111111111111111111",
        input_mint="MINT_IN",
        output_mint=constants.WSOL_MINT_ADDRESS,
    )

    assert result.failure_reason is None
    receipt = result.receipt
    assert receipt is not None
    assert receipt["qty_in"] == Decimal("1.5")
    assert receipt["qty_out"] == Decimal("5.98")
    assert receipt["fill_actualized"] is True
    assert "raw JSON-RPC fallback recovered meta" in caplog.text
    assert dummy_client.post_calls == ["http://primary"]


@pytest.mark.asyncio
async def test_reconstruct_sell_wsol_fallback_requires_non_wallet_loss() -> None:
    """WSOL sell actualization should fail closed when no non-wallet loss is visible."""
    mgr, _, _, _, executor, _ = _make_manager()

    class _Wallet:
        @staticmethod
        def pubkey() -> str:
            return "WALLET_TRADER"

    executor.wallet = _Wallet()

    payload = _wsol_sell_raw_rpc_payload(
        wallet="WALLET_TRADER",
        pool="POOL_AMM",
        input_mint="MINT_IN",
        include_non_wallet_wsol_balances=False,
    )
    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(return_value={"value": payload["result"]})
    executor.rpc_client = rpc_client

    result = await mgr.reconstruct_sell_from_chain_detailed(
        "1111111111111111111111111111111111111111111111111111111111111111",
        input_mint="MINT_IN",
        output_mint=constants.WSOL_MINT_ADDRESS,
    )

    assert result.receipt is None
    assert result.failure_reason == "output token delta missing"


@pytest.mark.asyncio
async def test_reconstruct_sell_wsol_fallback_rejects_noisy_native_gain() -> None:
    """WSOL sell actualization should reject native-gain deltas that exceed the guard band."""
    mgr, _, _, _, executor, _ = _make_manager()

    class _Wallet:
        @staticmethod
        def pubkey() -> str:
            return "WALLET_TRADER"

    executor.wallet = _Wallet()

    payload = _wsol_sell_raw_rpc_payload(
        wallet="WALLET_TRADER",
        pool="POOL_AMM",
        input_mint="MINT_IN",
        pre_lamports=100_000_000_000,
        post_lamports=114_999_995_000,
    )
    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(return_value={"value": payload["result"]})
    executor.rpc_client = rpc_client

    result = await mgr.reconstruct_sell_from_chain_detailed(
        "1111111111111111111111111111111111111111111111111111111111111111",
        input_mint="MINT_IN",
        output_mint=constants.WSOL_MINT_ADDRESS,
    )

    assert result.receipt is None
    assert result.failure_reason == "output token delta missing"


@pytest.mark.asyncio
async def test_reconstruct_falls_back_to_helius_when_raw_rpc_returns_no_meta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When solders returns no value AND raw-HTTP fallback also yields nothing,
    the existing Helius-enhanced last-resort path still fires."""
    mgr, _, _, _, executor, _ = _make_manager()
    mgr.config.HELIUS_API_KEY = "test-helius-key"

    class _Wallet:
        @staticmethod
        def pubkey() -> str:
            return "WALLET_1"

    executor.wallet = _Wallet()
    executor._rpc_pool = _StubRpcPool(["http://primary"])

    rpc_client = AsyncMock()
    rpc_client.get_transaction = AsyncMock(return_value={"value": None})
    executor.rpc_client = rpc_client

    dummy_client = _DummyHttpClient(
        {"http://primary": {"jsonrpc": "2.0", "id": 1, "result": None}}
    )
    monkeypatch.setattr(
        manager_module.httpx, "AsyncClient", lambda *a, **k: dummy_client
    )

    parsed_transactions = [
        {
            "fee": 123,
            "slot": 414920945,
            "timestamp": 1776865212,
            "feePayer": "WALLET_1",
            "transactionError": None,
            "tokenTransfers": [
                {
                    "fromUserAccount": "pool",
                    "toUserAccount": "WALLET_1",
                    "mint": "MINT_OUT",
                    "tokenAmount": 150.5,
                },
                {
                    "fromUserAccount": "WALLET_1",
                    "toUserAccount": "pool",
                    "mint": constants.WSOL_MINT_ADDRESS,
                    "tokenAmount": 0.05,
                },
            ],
        }
    ]
    helius_client = AsyncMock()
    helius_client.get_parsed_transactions = AsyncMock(return_value=parsed_transactions)
    helius_cm = MagicMock()
    helius_cm.__aenter__ = AsyncMock(return_value=helius_client)
    helius_cm.__aexit__ = AsyncMock(return_value=None)
    monkeypatch.setattr(
        manager_module, "HeliusClient", MagicMock(return_value=helius_cm)
    )

    result = await mgr.reconstruct_buy_from_chain_detailed(
        "SIG_HELIUS_FALLBACK",
        "MINT_OUT",
        settlement_mint=constants.WSOL_MINT_ADDRESS,
    )
    assert result.receipt is not None
    assert result.failure_reason is None
    helius_client.get_parsed_transactions.assert_awaited_once_with(
        ["SIG_HELIUS_FALLBACK"], commitment="confirmed"
    )
