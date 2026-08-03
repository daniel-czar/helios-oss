"""
Integration tests for TradingWorker startup safety reconciliation.

These tests exercise the safety-critical "halt on ambiguity" behavior in
`TradingWorker._reconcile_stuck_reservations_on_startup()` using mocked DB/RPC.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest

from helios.constants import INTENT_RECONCILIATION_TIMEOUT_SECONDS, USD1_MINT_ADDRESS
from helios.database.trading import TradingDataAccess
from helios.trading.engine import DecisionAndRiskEngine
from helios.trading.logger import ExecutedTradesLogger
from helios.trading.metrics import TradingMetricsManager
from helios.trading.registry import OpenPositionRegistry
from helios.trading.result_types import (
    ReservationRollbackFailed,
    ReservationRolledBack,
)
from helios.trading.worker import TradingWorker

pytestmark = pytest.mark.integration


class _Cfg:
    TRADING_ENABLED = True
    SECURITY_CHECK_ENABLED = False
    ENABLE_SOL_INPUT = False
    SOLANA_RPC_ENDPOINTS = ["https://rpc.invalid"]

    MIN_RESERVE_CAPITAL_USD = 0
    MIN_TRADE_SIZE_USD = 10
    MAX_TRADE_SIZE_USD = 100
    FIXED_TRADE_SIZE_USD = 0
    RISK_PCT = 0
    MIN_LIQ_USD = 1000
    SKIP_LIQUIDITY_FRESHNESS_CHECK = False


def _make_worker(
    mock_db_core: Any,
    trading_dao: TradingDataAccess,
) -> tuple[TradingWorker, Any, Any]:
    bankroll = MagicMock()
    bankroll.get_available_capital = AsyncMock(return_value=1000)
    bankroll.rollback_reservation = AsyncMock(
        return_value=ReservationRolledBack(reservation_id=1)
    )

    executor = MagicMock()
    registry = create_autospec(OpenPositionRegistry, instance=True, spec_set=True)
    trade_logger = create_autospec(ExecutedTradesLogger, instance=True, spec_set=True)
    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
    metrics.increment_system_halt = AsyncMock(return_value=None)

    engine = DecisionAndRiskEngine(trading_dao, bankroll, _Cfg())

    worker = TradingWorker(
        _Cfg(),
        mock_db_core,
        engine,
        executor,
        registry,
        bankroll,
        trade_logger,
        price_oracle=None,
        metrics=metrics,
    )
    worker.db = trading_dao

    return worker, bankroll, metrics


VALID_SIGNATURE = "1111111111111111111111111111111111111111111111111111111111111111"


def _assert_signature_status_lookup(
    mock: AsyncMock,
    expected_signature: str,
    *,
    expected_kwargs: dict[str, Any] | None = None,
) -> None:
    """Assert the lookup used the expected signature value regardless of payload type."""
    assert mock.await_count == 1
    awaited_call = mock.await_args_list[0]
    signatures = awaited_call.args[0]
    assert len(signatures) == 1
    assert str(signatures[0]) == expected_signature
    if expected_kwargs is not None:
        assert awaited_call.kwargs == expected_kwargs


@pytest.mark.asyncio
async def test_startup_reconciliation_halts_on_confirmed_success_without_position(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Confirmed successful tx + missing position triggers a halt (-1)."""
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        return_value=[
            {
                "id": 1,
                "prediction_pool_address": "pool_ambiguous",
                "pending_tx_sig": "REAL_SIG",
            }
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(return_value=[])

    class _FakeRpc:
        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)

        async def get_signature_statuses(self, _sigs: list[str]):
            return SimpleNamespace(
                value=[SimpleNamespace(err=None, confirmation_status="confirmed")]
            )

    # Patch the exact module globals used by the bound method to avoid
    # sys.modules reload/isolation issues across the wider test suite.
    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )
    worker, bankroll, _metrics = _make_worker(mock_db_core, trading_dao)

    result = await worker._reconcile_stuck_reservations_on_startup()

    assert result == -1
    bankroll.rollback_reservation.assert_not_awaited()


@pytest.mark.asyncio
async def test_startup_reconciliation_falls_back_to_later_rpc_endpoint_before_rollback(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A primary RPC failure should not halt startup when a later endpoint can classify the tx."""
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        return_value=[
            {
                "id": 2,
                "prediction_pool_address": "pool_rpc_fallback",
                "pending_tx_sig": VALID_SIGNATURE,
            }
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(return_value=[])
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)

    class _FakeRpc:
        instances: list["_FakeRpc"] = []

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            if len(_FakeRpc.instances) == 0:
                self.get_signature_statuses = AsyncMock(
                    side_effect=RuntimeError("primary rpc down")
                )
            else:
                self.get_signature_statuses = AsyncMock(
                    return_value=SimpleNamespace(
                        value=[SimpleNamespace(err={"InstructionError": [0, "Custom"]})]
                    )
                )
            _FakeRpc.instances.append(self)

    monkeypatch.setattr(
        _Cfg,
        "SOLANA_RPC_ENDPOINTS",
        ["https://rpc-primary.invalid", "https://rpc-secondary.invalid"],
    )
    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )
    worker, bankroll, _metrics = _make_worker(mock_db_core, trading_dao)

    result = await worker._reconcile_stuck_reservations_on_startup()

    assert result == 1
    assert len(_FakeRpc.instances) == 2
    _assert_signature_status_lookup(
        _FakeRpc.instances[0].get_signature_statuses,
        VALID_SIGNATURE,
        expected_kwargs={"search_transaction_history": True},
    )
    _assert_signature_status_lookup(
        _FakeRpc.instances[1].get_signature_statuses,
        VALID_SIGNATURE,
        expected_kwargs={"search_transaction_history": True},
    )
    bankroll.rollback_reservation.assert_awaited_once_with(
        reservation_id=2, notes="STARTUP_RECONCILIATION"
    )
    trading_dao.clear_claims_and_mark_failed.assert_awaited_once()
    for rpc_client in _FakeRpc.instances:
        rpc_client.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_startup_reconciliation_falls_back_when_primary_rpc_response_is_unknown(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A history-lagged primary RPC should not block a later definitive failure response."""
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        return_value=[
            {
                "id": 3,
                "prediction_pool_address": "pool_rpc_unknown_then_failed",
                "pending_tx_sig": VALID_SIGNATURE,
            }
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(return_value=[])
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)

    class _FakeRpc:
        instances: list["_FakeRpc"] = []

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            if len(_FakeRpc.instances) == 0:
                self.get_signature_statuses = AsyncMock(
                    return_value=SimpleNamespace(value=[])
                )
            else:
                self.get_signature_statuses = AsyncMock(
                    return_value=SimpleNamespace(
                        value=[SimpleNamespace(err={"InstructionError": [0, "Custom"]})]
                    )
                )
            _FakeRpc.instances.append(self)

    monkeypatch.setattr(
        _Cfg,
        "SOLANA_RPC_ENDPOINTS",
        ["https://rpc-primary.invalid", "https://rpc-secondary.invalid"],
    )
    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )
    worker, bankroll, _metrics = _make_worker(mock_db_core, trading_dao)

    result = await worker._reconcile_stuck_reservations_on_startup()

    assert result == 1
    assert len(_FakeRpc.instances) == 2
    _assert_signature_status_lookup(
        _FakeRpc.instances[0].get_signature_statuses,
        VALID_SIGNATURE,
        expected_kwargs={"search_transaction_history": True},
    )
    _assert_signature_status_lookup(
        _FakeRpc.instances[1].get_signature_statuses,
        VALID_SIGNATURE,
        expected_kwargs={"search_transaction_history": True},
    )
    bankroll.rollback_reservation.assert_awaited_once_with(
        reservation_id=3, notes="STARTUP_RECONCILIATION"
    )
    trading_dao.clear_claims_and_mark_failed.assert_awaited_once()
    for rpc_client in _FakeRpc.instances:
        rpc_client.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_startup_reconciliation_reconstructs_confirmed_success_using_persisted_settlement_mint(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Confirmed startup trades reconstruct when one intent cleanly anchors the rail."""
    stale_created_at = datetime.now(timezone.utc) - timedelta(
        seconds=INTENT_RECONCILIATION_TIMEOUT_SECONDS + 5
    )
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        return_value=[
            {
                "id": 12,
                "prediction_pool_address": "pool_startup_usd1",
                "pending_tx_sig": "REAL_SIG_STARTUP_USD1",
            }
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(
        return_value=[
            {
                "intent_id": "intent_startup_usd1",
                "pool_address": "pool_startup_usd1",
                "token_address": "mint_startup_usd1",
                "amount_usd": 25,
                "settlement_mint": USD1_MINT_ADDRESS,
                "tx_signature": None,
                "created_at": datetime.now(timezone.utc),
            },
            {
                "intent_id": "intent_startup_usd1_stale_sibling",
                "pool_address": "pool_startup_usd1",
                "token_address": "mint_startup_usd1",
                "amount_usd": 25,
                "settlement_mint": USD1_MINT_ADDRESS,
                "tx_signature": None,
                "created_at": stale_created_at,
            },
        ]
    )
    trading_dao.update_intent_executed = AsyncMock(return_value=None)

    class _FakeRpc:
        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)

        async def get_signature_statuses(self, _sigs: list[str]):
            return SimpleNamespace(
                value=[SimpleNamespace(err=None, confirmation_status="confirmed")]
            )

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )
    worker, bankroll, _metrics = _make_worker(mock_db_core, trading_dao)
    worker.recovery_manager._reconstruct_position_from_intent = AsyncMock(  # type: ignore[method-assign]
        return_value=True
    )

    result = await worker._reconcile_stuck_reservations_on_startup()

    assert result == 0
    trading_dao.update_intent_executed.assert_awaited_once_with(
        "intent_startup_usd1",
        "REAL_SIG_STARTUP_USD1",
    )
    worker.recovery_manager._reconstruct_position_from_intent.assert_awaited_once()  # type: ignore[attr-defined]
    reconstructed_intent = (
        worker.recovery_manager._reconstruct_position_from_intent.await_args.args[0]
    )  # type: ignore[attr-defined]
    assert reconstructed_intent["settlement_mint"] == USD1_MINT_ADDRESS
    assert reconstructed_intent["tx_signature"] == "REAL_SIG_STARTUP_USD1"
    assert worker.recovery_manager._reconstruct_position_from_intent.await_args.kwargs[
        "sibling_intent_ids_to_fail"
    ] == ["intent_startup_usd1_stale_sibling"]
    bankroll.rollback_reservation.assert_not_awaited()


@pytest.mark.asyncio
async def test_startup_reconciliation_halts_on_unconfirmed_present_status(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A present-but-unconfirmed status must remain ambiguous at startup."""
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        return_value=[
            {
                "id": 14,
                "prediction_pool_address": "pool_unconfirmed",
                "pending_tx_sig": "REAL_SIG_UNCONFIRMED",
            }
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(return_value=[])

    class _FakeRpc:
        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)

        async def get_signature_statuses(
            self, _sigs: list[str], **_kwargs: Any
        ) -> SimpleNamespace:
            return SimpleNamespace(
                value=[
                    SimpleNamespace(
                        err=None,
                        confirmation_status="processed",
                        confirmations=0,
                    )
                ]
            )

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )
    worker, bankroll, _metrics = _make_worker(mock_db_core, trading_dao)

    result = await worker._reconcile_stuck_reservations_on_startup()

    assert result == -1
    bankroll.rollback_reservation.assert_not_awaited()


@pytest.mark.asyncio
async def test_startup_reconciliation_auto_rolls_back_without_real_signature(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reservations without a real signature are safe to auto-rollback."""
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        return_value=[
            {
                "id": 7,
                "prediction_pool_address": "pool_safe",
                "pending_tx_sig": "pending_deadbeef",
            }
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(return_value=[])
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)

    class _FakeRpc:
        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )
    worker, bankroll, _metrics = _make_worker(mock_db_core, trading_dao)

    result = await worker._reconcile_stuck_reservations_on_startup()

    assert result == 1
    bankroll.rollback_reservation.assert_awaited_once()
    trading_dao.clear_claims_and_mark_failed.assert_awaited_once()


@pytest.mark.asyncio
async def test_startup_reconciliation_auto_rolls_back_when_intents_only_have_synthetic_signatures(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fresh non-durable intents halt startup reconciliation until timeout expires."""
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        return_value=[
            {
                "id": 8,
                "prediction_pool_address": "pool_safe_with_intents",
                "pending_tx_sig": "pending_deadbeef",
            }
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(
        return_value=[
            {
                "intent_id": "intent_fresh",
                "tx_signature": None,
                "created_at": datetime.now(timezone.utc),
            },
            {
                "intent_id": "intent_pending",
                "tx_signature": "pending_cafebabe",
                "created_at": datetime.now(timezone.utc),
            },
        ]
    )
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)
    trading_dao.update_intent_failed = AsyncMock(return_value=None)

    class _FakeRpc:
        last: "_FakeRpc | None" = None

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            self.get_signature_statuses = AsyncMock()
            _FakeRpc.last = self

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )
    worker, bankroll, _metrics = _make_worker(mock_db_core, trading_dao)

    result = await worker._reconcile_stuck_reservations_on_startup()

    assert result == -1
    bankroll.rollback_reservation.assert_not_awaited()
    trading_dao.get_unreconciled_intents_for_claim.assert_awaited_once_with(
        "pool_safe_with_intents"
    )
    trading_dao.clear_claims_and_mark_failed.assert_not_awaited()
    trading_dao.update_intent_failed.assert_not_awaited()
    assert _FakeRpc.last is not None
    _FakeRpc.last.get_signature_statuses.assert_not_awaited()
    _FakeRpc.last.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_startup_reconciliation_expires_missing_signature_intents_before_rollback(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Expired non-durable intents are marked failed, then the reservation is rolled back."""
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    old_created = datetime.now(timezone.utc) - timedelta(
        seconds=INTENT_RECONCILIATION_TIMEOUT_SECONDS + 5
    )
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        return_value=[
            {
                "id": 12,
                "prediction_pool_address": "pool_expired_intent",
                "pending_tx_sig": "pending_deadbeef",
            }
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(
        return_value=[
            {
                "intent_id": "intent_expired",
                "tx_signature": None,
                "created_at": old_created,
            }
        ]
    )
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)
    trading_dao.update_intent_failed = AsyncMock(return_value=None)

    class _FakeRpc:
        last: "_FakeRpc | None" = None

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            self.get_signature_statuses = AsyncMock()
            _FakeRpc.last = self

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )
    worker, bankroll, _metrics = _make_worker(mock_db_core, trading_dao)

    result = await worker._reconcile_stuck_reservations_on_startup()

    assert result == 1
    bankroll.rollback_reservation.assert_awaited_once()
    trading_dao.update_intent_failed.assert_awaited_once_with("intent_expired")
    trading_dao.clear_claims_and_mark_failed.assert_awaited_once()
    assert _FakeRpc.last is not None
    _FakeRpc.last.get_signature_statuses.assert_not_awaited()
    _FakeRpc.last.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_startup_reconciliation_halts_if_claim_cleanup_fails_after_safe_rollback(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Startup should halt if post-rollback claim cleanup fails."""
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    old_created = datetime.now(timezone.utc) - timedelta(
        seconds=INTENT_RECONCILIATION_TIMEOUT_SECONDS + 5
    )
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        return_value=[
            {
                "id": 13,
                "prediction_pool_address": "pool_cleanup_failure",
                "pending_tx_sig": "pending_deadbeef",
            }
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(
        return_value=[
            {
                "intent_id": "intent_cleanup_failure",
                "tx_signature": None,
                "created_at": old_created,
            }
        ]
    )
    trading_dao.update_intent_failed = AsyncMock(return_value=None)
    trading_dao.clear_claims_and_mark_failed = AsyncMock(
        side_effect=RuntimeError("claim cleanup down")
    )
    trading_dao.clear_claim_after_reservation_rollback = AsyncMock(return_value=None)

    class _FakeRpc:
        last: "_FakeRpc | None" = None

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            self.get_signature_statuses = AsyncMock()
            _FakeRpc.last = self

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )
    worker, bankroll, _metrics = _make_worker(mock_db_core, trading_dao)

    result = await worker._reconcile_stuck_reservations_on_startup()

    assert result == -1
    trading_dao.update_intent_failed.assert_awaited_once_with("intent_cleanup_failure")
    bankroll.rollback_reservation.assert_awaited_once_with(
        reservation_id=13, notes="STARTUP_RECONCILIATION"
    )
    trading_dao.clear_claims_and_mark_failed.assert_awaited_once_with(
        mock_db_core.transaction_session.return_value.__aenter__.return_value,
        ["pool_cleanup_failure"],
    )
    trading_dao.clear_claim_after_reservation_rollback.assert_awaited_once_with(
        mock_db_core.transaction_session.return_value.__aenter__.return_value,
        "pool_cleanup_failure",
    )
    assert _FakeRpc.last is not None
    _FakeRpc.last.get_signature_statuses.assert_not_awaited()
    _FakeRpc.last.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_startup_reconciliation_keeps_earlier_safe_rollback_before_later_halt(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Earlier safe rollback should survive when a later reservation halts startup."""
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    old_created = datetime.now(timezone.utc) - timedelta(
        seconds=INTENT_RECONCILIATION_TIMEOUT_SECONDS + 5
    )
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        return_value=[
            {
                "id": 21,
                "prediction_pool_address": "pool_startup_safe_first",
                "pending_tx_sig": "pending_deadbeef",
            },
            {
                "id": 22,
                "prediction_pool_address": "pool_startup_halt_second",
                "pending_tx_sig": "REAL_SIG_SECOND",
            },
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(
        side_effect=[
            [
                {
                    "intent_id": 201,
                    "tx_signature": None,
                    "created_at": old_created,
                }
            ],
            [
                {
                    "intent_id": 202,
                    "tx_signature": "REAL_SIG_SECOND",
                    "created_at": datetime.now(timezone.utc),
                }
            ],
        ]
    )
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)
    trading_dao.update_intent_failed = AsyncMock(return_value=None)

    class _FakeRpc:
        last: "_FakeRpc | None" = None

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            self.get_signature_statuses = AsyncMock(
                return_value=SimpleNamespace(
                    value=[SimpleNamespace(err=None, confirmation_status="confirmed")]
                )
            )
            _FakeRpc.last = self

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )
    worker, bankroll, _metrics = _make_worker(mock_db_core, trading_dao)

    result = await worker._reconcile_stuck_reservations_on_startup()

    assert result == -1
    assert [
        awaited_call.args[0]
        for awaited_call in trading_dao.get_unreconciled_intents_for_claim.await_args_list
    ] == [
        "pool_startup_safe_first",
        "pool_startup_halt_second",
    ]
    trading_dao.update_intent_failed.assert_awaited_once_with(201)
    bankroll.rollback_reservation.assert_awaited_once_with(
        reservation_id=21, notes="STARTUP_RECONCILIATION"
    )
    trading_dao.clear_claims_and_mark_failed.assert_awaited_once_with(
        mock_db_core.transaction_session.return_value.__aenter__.return_value,
        ["pool_startup_safe_first"],
    )
    assert _FakeRpc.last is not None
    _assert_signature_status_lookup(
        _FakeRpc.last.get_signature_statuses,
        "REAL_SIG_SECOND",
        expected_kwargs={"search_transaction_history": True},
    )
    _FakeRpc.last.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_startup_reconciliation_keeps_earlier_safe_rollback_before_later_rpc_halt(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Earlier safe rollback should survive when a later RPC verification error halts startup."""
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    old_created = datetime.now(timezone.utc) - timedelta(
        seconds=INTENT_RECONCILIATION_TIMEOUT_SECONDS + 5
    )
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        return_value=[
            {
                "id": 31,
                "prediction_pool_address": "pool_startup_safe_before_rpc_halt",
                "pending_tx_sig": "pending_deadbeef",
            },
            {
                "id": 32,
                "prediction_pool_address": "pool_startup_rpc_halt_second",
                "pending_tx_sig": "REAL_SIG_RPC_ERROR",
            },
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(
        side_effect=[
            [
                {
                    "intent_id": 301,
                    "tx_signature": None,
                    "created_at": old_created,
                }
            ],
            [],
        ]
    )
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)
    trading_dao.update_intent_failed = AsyncMock(return_value=None)

    class _FakeRpc:
        last: "_FakeRpc | None" = None

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            self.get_signature_statuses = AsyncMock(
                side_effect=RuntimeError("rpc down")
            )
            _FakeRpc.last = self

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )
    worker, bankroll, _metrics = _make_worker(mock_db_core, trading_dao)

    result = await worker._reconcile_stuck_reservations_on_startup()

    assert result == -1
    assert [
        awaited_call.args[0]
        for awaited_call in trading_dao.get_unreconciled_intents_for_claim.await_args_list
    ] == [
        "pool_startup_safe_before_rpc_halt",
        "pool_startup_rpc_halt_second",
    ]
    trading_dao.update_intent_failed.assert_awaited_once_with(301)
    bankroll.rollback_reservation.assert_awaited_once_with(
        reservation_id=31, notes="STARTUP_RECONCILIATION"
    )
    trading_dao.clear_claims_and_mark_failed.assert_awaited_once_with(
        mock_db_core.transaction_session.return_value.__aenter__.return_value,
        ["pool_startup_safe_before_rpc_halt"],
    )
    assert _FakeRpc.last is not None
    _assert_signature_status_lookup(
        _FakeRpc.last.get_signature_statuses,
        "REAL_SIG_RPC_ERROR",
        expected_kwargs={"search_transaction_history": True},
    )
    _FakeRpc.last.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_startup_reconciliation_halts_on_multiple_real_signatures_without_rpc_lookup(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Multiple durable signatures should halt before any on-chain lookup occurs."""
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        return_value=[
            {
                "id": 41,
                "prediction_pool_address": "pool_multi_real_sigs",
                "pending_tx_sig": "REAL_SIG_PRIMARY",
            }
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(
        return_value=[
            {"intent_id": 401, "tx_signature": "REAL_SIG_SECONDARY"},
            {"intent_id": 402, "tx_signature": "pending_cafebabe"},
        ]
    )

    class _FakeRpc:
        last: "_FakeRpc | None" = None

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            self.get_signature_statuses = AsyncMock()
            _FakeRpc.last = self

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )
    worker, bankroll, _metrics = _make_worker(mock_db_core, trading_dao)

    result = await worker._reconcile_stuck_reservations_on_startup()

    assert result == -1
    bankroll.rollback_reservation.assert_not_awaited()
    trading_dao.get_unreconciled_intents_for_claim.assert_awaited_once_with(
        "pool_multi_real_sigs"
    )
    assert _FakeRpc.last is not None
    _FakeRpc.last.get_signature_statuses.assert_not_awaited()
    _FakeRpc.last.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_startup_reconciliation_continues_after_failed_rollback_to_later_safe_reservation(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One rollback failure should not prevent later safe rollback work in the same pass."""
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    old_created = datetime.now(timezone.utc) - timedelta(
        seconds=INTENT_RECONCILIATION_TIMEOUT_SECONDS + 5
    )
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        return_value=[
            {
                "id": 51,
                "prediction_pool_address": "pool_failed_rollback_first",
                "pending_tx_sig": "pending_deadbeef",
            },
            {
                "id": 52,
                "prediction_pool_address": "pool_safe_second",
                "pending_tx_sig": "pending_deadbeef",
            },
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(
        side_effect=[
            [],
            [
                {
                    "intent_id": 501,
                    "tx_signature": None,
                    "created_at": old_created,
                }
            ],
        ]
    )
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)
    trading_dao.update_intent_failed = AsyncMock(return_value=None)

    class _FakeRpc:
        last: "_FakeRpc | None" = None

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            self.get_signature_statuses = AsyncMock()
            _FakeRpc.last = self

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )
    worker, bankroll, _metrics = _make_worker(mock_db_core, trading_dao)
    bankroll.rollback_reservation = AsyncMock(
        side_effect=[
            ReservationRollbackFailed(
                code="not_pending",
                message="not pending",
            ),
            ReservationRolledBack(reservation_id=52),
        ]
    )

    result = await worker._reconcile_stuck_reservations_on_startup()

    assert result == 1
    assert [
        awaited_call.args[0]
        for awaited_call in trading_dao.get_unreconciled_intents_for_claim.await_args_list
    ] == [
        "pool_failed_rollback_first",
        "pool_safe_second",
    ]
    assert [
        awaited_call.kwargs["reservation_id"]
        for awaited_call in bankroll.rollback_reservation.await_args_list
    ] == [
        51,
        52,
    ]
    trading_dao.update_intent_failed.assert_awaited_once_with(501)
    trading_dao.clear_claims_and_mark_failed.assert_awaited_once_with(
        mock_db_core.transaction_session.return_value.__aenter__.return_value,
        ["pool_safe_second"],
    )
    assert _FakeRpc.last is not None
    _FakeRpc.last.get_signature_statuses.assert_not_awaited()
    _FakeRpc.last.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_startup_reconciliation_keeps_earlier_safe_rollback_before_later_intent_lookup_halt(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Earlier safe rollback should survive when a later intent lookup raises unexpectedly."""
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    old_created = datetime.now(timezone.utc) - timedelta(
        seconds=INTENT_RECONCILIATION_TIMEOUT_SECONDS + 5
    )
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        return_value=[
            {
                "id": 61,
                "prediction_pool_address": "pool_startup_safe_before_intent_halt",
                "pending_tx_sig": "pending_deadbeef",
            },
            {
                "id": 62,
                "prediction_pool_address": "pool_startup_intent_lookup_halt",
                "pending_tx_sig": "pending_deadbeef",
            },
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(
        side_effect=[
            [
                {
                    "intent_id": 701,
                    "tx_signature": None,
                    "created_at": old_created,
                }
            ],
            RuntimeError("intent query down"),
        ]
    )
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)
    trading_dao.update_intent_failed = AsyncMock(return_value=None)

    class _FakeRpc:
        last: "_FakeRpc | None" = None

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            self.get_signature_statuses = AsyncMock()
            _FakeRpc.last = self

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )
    worker, bankroll, _metrics = _make_worker(mock_db_core, trading_dao)

    result = await worker._reconcile_stuck_reservations_on_startup()

    assert result == -1
    assert [
        awaited_call.args[0]
        for awaited_call in trading_dao.get_unreconciled_intents_for_claim.await_args_list
    ] == [
        "pool_startup_safe_before_intent_halt",
        "pool_startup_intent_lookup_halt",
    ]
    trading_dao.update_intent_failed.assert_awaited_once_with(701)
    bankroll.rollback_reservation.assert_awaited_once_with(
        reservation_id=61, notes="STARTUP_RECONCILIATION"
    )
    trading_dao.clear_claims_and_mark_failed.assert_awaited_once_with(
        mock_db_core.transaction_session.return_value.__aenter__.return_value,
        ["pool_startup_safe_before_intent_halt"],
    )
    assert _FakeRpc.last is not None
    _FakeRpc.last.get_signature_statuses.assert_not_awaited()
    _FakeRpc.last.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_startup_reconciliation_uses_real_intent_signature_when_pending_marker_is_synthetic(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fresh synthetic sibling keeps startup in halt mode even if one real intent signature exists."""
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        return_value=[
            {
                "id": 11,
                "prediction_pool_address": "pool_real_intent_sig",
                "pending_tx_sig": "pending_deadbeef",
            }
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(
        return_value=[
            {"intent_id": 200, "tx_signature": "REAL_SIG_FROM_INTENT"},
            {"intent_id": 201, "tx_signature": "pending_cafebabe"},
        ]
    )

    class _FakeRpc:
        last: "_FakeRpc | None" = None

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            self.get_signature_statuses = AsyncMock(
                return_value=SimpleNamespace(
                    value=[SimpleNamespace(err=None, confirmation_status="confirmed")]
                )
            )
            _FakeRpc.last = self

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )
    worker, bankroll, _metrics = _make_worker(mock_db_core, trading_dao)

    result = await worker._reconcile_stuck_reservations_on_startup()

    assert result == -1
    bankroll.rollback_reservation.assert_not_awaited()
    trading_dao.get_unreconciled_intents_for_claim.assert_awaited_once_with(
        "pool_real_intent_sig"
    )
    assert _FakeRpc.last is not None
    _assert_signature_status_lookup(
        _FakeRpc.last.get_signature_statuses,
        "REAL_SIG_FROM_INTENT",
        expected_kwargs={"search_transaction_history": True},
    )
    _FakeRpc.last.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_startup_reconciliation_halts_confirmed_failed_real_signature_with_fresh_sibling(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fresh non-durable sibling keeps confirmed-failure startup recovery ambiguous."""
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        return_value=[
            {
                "id": 12,
                "prediction_pool_address": "pool_failed_real_with_sibling",
                "pending_tx_sig": "pending_deadbeef",
            }
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(
        return_value=[
            {
                "intent_id": 210,
                "tx_signature": "REAL_SIG_FAILED_FROM_INTENT",
                "created_at": datetime.now(timezone.utc),
            },
            {
                "intent_id": 211,
                "tx_signature": "pending_cafebabe",
                "created_at": datetime.now(timezone.utc),
            },
        ]
    )
    trading_dao.update_intent_failed = AsyncMock(return_value=None)
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)

    class _FakeRpc:
        last: "_FakeRpc | None" = None

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            self.get_signature_statuses = AsyncMock(
                return_value=SimpleNamespace(
                    value=[SimpleNamespace(err={"InstructionError": [0, "Custom"]})]
                )
            )
            _FakeRpc.last = self

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )
    worker, bankroll, _metrics = _make_worker(mock_db_core, trading_dao)

    result = await worker._reconcile_stuck_reservations_on_startup()

    assert result == -1
    assert _FakeRpc.last is not None
    _assert_signature_status_lookup(
        _FakeRpc.last.get_signature_statuses,
        "REAL_SIG_FAILED_FROM_INTENT",
        expected_kwargs={"search_transaction_history": True},
    )
    trading_dao.update_intent_failed.assert_not_awaited()
    bankroll.rollback_reservation.assert_not_awaited()
    trading_dao.clear_claims_and_mark_failed.assert_not_awaited()
    _FakeRpc.last.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_startup_reconciliation_auto_rolls_back_on_confirmed_failure_status(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Confirmed failed tx status is safe to auto-rollback and must release intent locks."""
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        return_value=[
            {
                "id": 9,
                "prediction_pool_address": "pool_failed_tx",
                "pending_tx_sig": VALID_SIGNATURE,
            }
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(
        return_value=[
            {
                "intent_id": 902,
                "tx_signature": "pending_recover_marker",
                "created_at": datetime.now(timezone.utc),
            }
        ]
    )
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)
    trading_dao.update_intent_failed = AsyncMock(return_value=None)

    class _FakeRpc:
        attempted_signatures: list[object] = []

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)

        async def get_signature_statuses(
            self, _sigs: list[object], **_kwargs: Any
        ) -> SimpleNamespace:
            _FakeRpc.attempted_signatures.append(_sigs[0])
            if isinstance(_sigs[0], str):
                raise TypeError(
                    "argument 'signatures': 'str' object cannot be converted to 'Signature'"
                )
            return SimpleNamespace(
                value=[SimpleNamespace(err={"InstructionError": [0, "Custom"]})]
            )

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )
    worker, bankroll, _metrics = _make_worker(mock_db_core, trading_dao)

    result = await worker._reconcile_stuck_reservations_on_startup()

    assert result == 1
    assert len(_FakeRpc.attempted_signatures) == 1
    assert not isinstance(_FakeRpc.attempted_signatures[0], str)
    assert str(_FakeRpc.attempted_signatures[0]) == VALID_SIGNATURE
    trading_dao.update_intent_failed.assert_awaited_once_with(902)
    bankroll.rollback_reservation.assert_awaited_once()
    trading_dao.clear_claims_and_mark_failed.assert_awaited_once()


@pytest.mark.asyncio
async def test_startup_reconciliation_halts_on_rpc_exception(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RPC errors while verifying signature status halt the system (fail-safe)."""
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        return_value=[
            {
                "id": 10,
                "prediction_pool_address": "pool_rpc_error",
                "pending_tx_sig": "REAL_SIG",
            }
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(return_value=[])

    class _FakeRpc:
        last: "_FakeRpc | None" = None

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            _FakeRpc.last = self

        async def get_signature_statuses(self, _sigs: list[str]):
            raise RuntimeError("rpc down")

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )
    worker, bankroll, _metrics = _make_worker(mock_db_core, trading_dao)

    result = await worker._reconcile_stuck_reservations_on_startup()

    assert result == -1
    bankroll.rollback_reservation.assert_not_awaited()
    assert _FakeRpc.last is not None
    _FakeRpc.last.close.assert_awaited_once()
