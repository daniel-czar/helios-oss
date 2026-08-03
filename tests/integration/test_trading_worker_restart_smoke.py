"""Integration smoke tests for TradingWorker restart idempotency.

These tests exercise the real startup reconciliation path through `run()` across
multiple fresh worker instances to prove restart behavior stays stable:
- Safe unknown-send state is recovered once and becomes a no-op on the next start
- Ambiguous executed state halts consistently and never auto-rolls back
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest

from helios.constants import INTENT_RECONCILIATION_TIMEOUT_SECONDS
from helios.database.trading import TradingDataAccess
from helios.trading.engine import DecisionAndRiskEngine
from helios.trading.logger import ExecutedTradesLogger
from helios.trading.metrics import TradingMetricsManager
from helios.trading.registry import OpenPositionRegistry
from helios.trading.result_types import ReservationRolledBack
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
    bankroll: Any,
    metrics: TradingMetricsManager,
) -> TradingWorker:
    executor = MagicMock()
    registry = create_autospec(OpenPositionRegistry, instance=True, spec_set=True)
    trade_logger = create_autospec(ExecutedTradesLogger, instance=True, spec_set=True)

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
        shutdown_event=asyncio.Event(),
        wallet_cache=None,
    )
    worker.db = trading_dao
    return worker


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
async def test_worker_restart_smoke_safe_recovery_is_idempotent(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A safe synthetic pending marker is auto-recovered once across two startups."""
    old_created = datetime.now(timezone.utc) - timedelta(
        seconds=INTENT_RECONCILIATION_TIMEOUT_SECONDS + 5
    )

    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        side_effect=[
            [
                {
                    "id": 41,
                    "prediction_pool_address": "pool_restart_safe",
                    "pending_tx_sig": "pending_deadbeef",
                }
            ],
            [],
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(
        return_value=[
            {"intent_id": 1, "tx_signature": None, "created_at": old_created},
            {
                "intent_id": 2,
                "tx_signature": "pending_cafebabe",
                "created_at": old_created,
            },
        ]
    )
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)
    trading_dao.update_intent_failed = AsyncMock(return_value=None)

    bankroll = MagicMock()
    bankroll.get_available_capital = AsyncMock(return_value=1000)
    bankroll.rollback_reservation = AsyncMock(
        return_value=ReservationRolledBack(reservation_id=41)
    )

    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
    metrics.increment_system_halt = AsyncMock(return_value=None)

    class _FakeRpc:
        instances: list["_FakeRpc"] = []

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            self.get_signature_statuses = AsyncMock()
            _FakeRpc.instances.append(self)

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )

    worker_one = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    worker_one.shutdown_event.set()
    await worker_one.run()

    worker_two = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    worker_two.shutdown_event.set()
    await worker_two.run()

    assert trading_dao.get_pending_reservations_without_positions.await_count == 2
    trading_dao.get_unreconciled_intents_for_claim.assert_awaited_once_with(
        "pool_restart_safe"
    )
    assert [
        call.args[0] for call in trading_dao.update_intent_failed.await_args_list
    ] == [
        1,
        2,
    ]
    bankroll.rollback_reservation.assert_awaited_once_with(
        reservation_id=41, notes="STARTUP_RECONCILIATION"
    )
    trading_dao.clear_claims_and_mark_failed.assert_awaited_once()
    metrics.increment_system_halt.assert_not_awaited()
    assert len(_FakeRpc.instances) == 1
    for rpc_client in _FakeRpc.instances:
        rpc_client.get_signature_statuses.assert_not_awaited()
        rpc_client.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_worker_restart_smoke_ambiguous_state_halts_consistently(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An ambiguous confirmed-success state remains halt-only across restarts."""
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        side_effect=[
            [
                {
                    "id": 77,
                    "prediction_pool_address": "pool_restart_ambiguous",
                    "pending_tx_sig": "pending_deadbeef",
                }
            ],
            [
                {
                    "id": 77,
                    "prediction_pool_address": "pool_restart_ambiguous",
                    "pending_tx_sig": "pending_deadbeef",
                }
            ],
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(
        return_value=[{"intent_id": 9, "tx_signature": VALID_SIGNATURE}]
    )
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)

    bankroll = MagicMock()
    bankroll.get_available_capital = AsyncMock(return_value=1000)
    bankroll.rollback_reservation = AsyncMock(
        return_value=ReservationRolledBack(reservation_id=77)
    )

    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
    metrics.increment_system_halt = AsyncMock(return_value=None)

    class _FakeRpc:
        instances: list["_FakeRpc"] = []

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            self.get_signature_statuses = AsyncMock(
                side_effect=self._get_signature_statuses
            )
            _FakeRpc.instances.append(self)

        async def _get_signature_statuses(
            self, _sigs: list[object], **_kwargs: Any
        ) -> SimpleNamespace:
            if isinstance(_sigs[0], str):
                raise TypeError(
                    "argument 'signatures': 'str' object cannot be converted to 'Signature'"
                )
            return SimpleNamespace(
                value=[SimpleNamespace(err=None, confirmation_status="confirmed")]
            )

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )

    worker_one = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    await worker_one.run()

    worker_two = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    await worker_two.run()

    assert trading_dao.get_pending_reservations_without_positions.await_count == 2
    assert trading_dao.get_unreconciled_intents_for_claim.await_count == 2
    bankroll.rollback_reservation.assert_not_awaited()
    trading_dao.clear_claims_and_mark_failed.assert_not_awaited()
    assert metrics.increment_system_halt.await_count == 2
    for rpc_client in _FakeRpc.instances:
        _assert_signature_status_lookup(
            rpc_client.get_signature_statuses,
            VALID_SIGNATURE,
            expected_kwargs={"search_transaction_history": True},
        )
        rpc_client.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_worker_restart_smoke_ambiguous_state_halt_survives_metric_failure(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An ambiguous startup halt should still hold when halt metrics fail."""
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        side_effect=[
            [
                {
                    "id": 78,
                    "prediction_pool_address": "pool_restart_ambiguous_metric_failure",
                    "pending_tx_sig": "pending_deadbeef",
                }
            ],
            [
                {
                    "id": 78,
                    "prediction_pool_address": "pool_restart_ambiguous_metric_failure",
                    "pending_tx_sig": "pending_deadbeef",
                }
            ],
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(
        return_value=[{"intent_id": 19, "tx_signature": "REAL_SIG_RESTART_METRIC"}]
    )
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)

    bankroll = MagicMock()
    bankroll.get_available_capital = AsyncMock(return_value=1000)
    bankroll.rollback_reservation = AsyncMock(
        return_value=ReservationRolledBack(reservation_id=88)
    )

    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
    metrics.increment_system_halt = AsyncMock(side_effect=RuntimeError("metrics down"))

    class _FakeRpc:
        instances: list["_FakeRpc"] = []

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            self.get_signature_statuses = AsyncMock(
                return_value=SimpleNamespace(
                    value=[SimpleNamespace(err=None, confirmation_status="confirmed")]
                )
            )
            _FakeRpc.instances.append(self)

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )

    worker_one = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    await worker_one.run()

    worker_two = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    await worker_two.run()

    assert trading_dao.get_pending_reservations_without_positions.await_count == 2
    assert trading_dao.get_unreconciled_intents_for_claim.await_count == 2
    bankroll.rollback_reservation.assert_not_awaited()
    trading_dao.clear_claims_and_mark_failed.assert_not_awaited()
    assert metrics.increment_system_halt.await_count == 2
    for rpc_client in _FakeRpc.instances:
        _assert_signature_status_lookup(
            rpc_client.get_signature_statuses,
            "REAL_SIG_RESTART_METRIC",
            expected_kwargs={"search_transaction_history": True},
        )
        rpc_client.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_worker_restart_smoke_fresh_missing_signature_halts_then_expires_to_safe_rollback(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fresh pending-marker ambiguity should halt first, then roll back after timeout."""
    old_created = datetime.now(timezone.utc) - timedelta(
        seconds=INTENT_RECONCILIATION_TIMEOUT_SECONDS + 5
    )

    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        side_effect=[
            [
                {
                    "id": 88,
                    "prediction_pool_address": "pool_restart_timeout",
                    "pending_tx_sig": "pending_deadbeef",
                }
            ],
            [
                {
                    "id": 88,
                    "prediction_pool_address": "pool_restart_timeout",
                    "pending_tx_sig": "pending_deadbeef",
                }
            ],
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(
        side_effect=[
            [
                {
                    "intent_id": 301,
                    "tx_signature": None,
                    "created_at": datetime.now(timezone.utc),
                }
            ],
            [
                {
                    "intent_id": 301,
                    "tx_signature": None,
                    "created_at": old_created,
                }
            ],
        ]
    )
    trading_dao.update_intent_failed = AsyncMock(return_value=None)
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)

    bankroll = MagicMock()
    bankroll.get_available_capital = AsyncMock(return_value=1000)
    bankroll.rollback_reservation = AsyncMock(
        return_value=ReservationRolledBack(reservation_id=101)
    )

    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
    metrics.increment_system_halt = AsyncMock(return_value=None)

    class _FakeRpc:
        instances: list["_FakeRpc"] = []

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            self.get_signature_statuses = AsyncMock()
            _FakeRpc.instances.append(self)

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )

    worker_one = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    await worker_one.run()

    worker_two = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    worker_two.shutdown_event.set()
    await worker_two.run()

    assert trading_dao.get_pending_reservations_without_positions.await_count == 2
    assert trading_dao.get_unreconciled_intents_for_claim.await_count == 2
    metrics.increment_system_halt.assert_awaited_once_with(
        reason="RECONCILIATION_AMBIGUOUS"
    )
    trading_dao.update_intent_failed.assert_awaited_once_with(301)
    bankroll.rollback_reservation.assert_awaited_once_with(
        reservation_id=88, notes="STARTUP_RECONCILIATION"
    )
    trading_dao.clear_claims_and_mark_failed.assert_awaited_once()
    assert len(_FakeRpc.instances) == 2
    for rpc_client in _FakeRpc.instances:
        rpc_client.get_signature_statuses.assert_not_awaited()
        rpc_client.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_worker_restart_smoke_metric_failure_on_first_halt_does_not_block_later_timeout_rollback(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed halt metric on the first startup should not block later safe timeout recovery."""
    old_created = datetime.now(timezone.utc) - timedelta(
        seconds=INTENT_RECONCILIATION_TIMEOUT_SECONDS + 5
    )

    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        side_effect=[
            [
                {
                    "id": 89,
                    "prediction_pool_address": "pool_restart_timeout_metric_failure",
                    "pending_tx_sig": "pending_deadbeef",
                }
            ],
            [
                {
                    "id": 89,
                    "prediction_pool_address": "pool_restart_timeout_metric_failure",
                    "pending_tx_sig": "pending_deadbeef",
                }
            ],
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(
        side_effect=[
            [
                {
                    "intent_id": 302,
                    "tx_signature": None,
                    "created_at": datetime.now(timezone.utc),
                }
            ],
            [
                {
                    "intent_id": 302,
                    "tx_signature": None,
                    "created_at": old_created,
                }
            ],
        ]
    )
    trading_dao.update_intent_failed = AsyncMock(return_value=None)
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)

    bankroll = MagicMock()
    bankroll.get_available_capital = AsyncMock(return_value=1000)
    bankroll.rollback_reservation = AsyncMock(
        return_value=ReservationRolledBack(reservation_id=102)
    )

    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
    metrics.increment_system_halt = AsyncMock(side_effect=RuntimeError("metrics down"))

    class _FakeRpc:
        instances: list["_FakeRpc"] = []

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            self.get_signature_statuses = AsyncMock()
            _FakeRpc.instances.append(self)

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )

    worker_one = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    await worker_one.run()

    worker_two = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    worker_two.shutdown_event.set()
    await worker_two.run()

    assert trading_dao.get_pending_reservations_without_positions.await_count == 2
    assert trading_dao.get_unreconciled_intents_for_claim.await_count == 2
    metrics.increment_system_halt.assert_awaited_once_with(
        reason="RECONCILIATION_AMBIGUOUS"
    )
    trading_dao.update_intent_failed.assert_awaited_once_with(302)
    bankroll.rollback_reservation.assert_awaited_once_with(
        reservation_id=89, notes="STARTUP_RECONCILIATION"
    )
    trading_dao.clear_claims_and_mark_failed.assert_awaited_once()
    assert len(_FakeRpc.instances) == 2
    for rpc_client in _FakeRpc.instances:
        rpc_client.get_signature_statuses.assert_not_awaited()
        rpc_client.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_worker_restart_smoke_safe_rollback_persists_before_later_ambiguous_halt(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A safe earlier rollback should stick even when a later reservation halts startup."""
    old_created = datetime.now(timezone.utc) - timedelta(
        seconds=INTENT_RECONCILIATION_TIMEOUT_SECONDS + 5
    )

    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        side_effect=[
            [
                {
                    "id": 91,
                    "prediction_pool_address": "pool_restart_safe_then_halt",
                    "pending_tx_sig": "pending_deadbeef",
                },
                {
                    "id": 92,
                    "prediction_pool_address": "pool_restart_ambiguous_then_halt",
                    "pending_tx_sig": "pending_deadbeef",
                },
            ],
            [
                {
                    "id": 92,
                    "prediction_pool_address": "pool_restart_ambiguous_then_halt",
                    "pending_tx_sig": "pending_deadbeef",
                }
            ],
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(
        side_effect=[
            [
                {
                    "intent_id": 401,
                    "tx_signature": None,
                    "created_at": old_created,
                }
            ],
            [{"intent_id": 402, "tx_signature": "REAL_SIG_RESTART_MIXED"}],
            [{"intent_id": 402, "tx_signature": "REAL_SIG_RESTART_MIXED"}],
        ]
    )
    trading_dao.update_intent_failed = AsyncMock(return_value=None)
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)

    bankroll = MagicMock()
    bankroll.get_available_capital = AsyncMock(return_value=1000)
    bankroll.rollback_reservation = AsyncMock(
        return_value=ReservationRolledBack(reservation_id=103)
    )

    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
    metrics.increment_system_halt = AsyncMock(return_value=None)

    class _FakeRpc:
        instances: list["_FakeRpc"] = []

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            self.get_signature_statuses = AsyncMock(
                return_value=SimpleNamespace(
                    value=[SimpleNamespace(err=None, confirmation_status="confirmed")]
                )
            )
            _FakeRpc.instances.append(self)

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )

    worker_one = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    worker_one.shutdown_event.set()
    await worker_one.run()

    worker_two = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    worker_two.shutdown_event.set()
    await worker_two.run()

    assert trading_dao.get_pending_reservations_without_positions.await_count == 2
    assert [
        call.args[0]
        for call in trading_dao.get_unreconciled_intents_for_claim.await_args_list
    ] == [
        "pool_restart_safe_then_halt",
        "pool_restart_ambiguous_then_halt",
        "pool_restart_ambiguous_then_halt",
    ]
    trading_dao.update_intent_failed.assert_awaited_once_with(401)
    bankroll.rollback_reservation.assert_awaited_once_with(
        reservation_id=91, notes="STARTUP_RECONCILIATION"
    )
    assert trading_dao.clear_claims_and_mark_failed.await_count == 1
    assert trading_dao.clear_claims_and_mark_failed.await_args.args[1] == [
        "pool_restart_safe_then_halt"
    ]
    assert metrics.increment_system_halt.await_count == 2
    assert len(_FakeRpc.instances) == 2
    for rpc_client in _FakeRpc.instances:
        _assert_signature_status_lookup(
            rpc_client.get_signature_statuses,
            "REAL_SIG_RESTART_MIXED",
            expected_kwargs={"search_transaction_history": True},
        )
        rpc_client.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_worker_restart_smoke_safe_rollback_persists_before_later_rpc_halt(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A safe earlier rollback should stick even when later restarts halt on RPC verification."""
    old_created = datetime.now(timezone.utc) - timedelta(
        seconds=INTENT_RECONCILIATION_TIMEOUT_SECONDS + 5
    )

    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        side_effect=[
            [
                {
                    "id": 101,
                    "prediction_pool_address": "pool_restart_safe_then_rpc_halt",
                    "pending_tx_sig": "pending_deadbeef",
                },
                {
                    "id": 102,
                    "prediction_pool_address": "pool_restart_rpc_halt_then_repeat",
                    "pending_tx_sig": "REAL_SIG_RPC_REPEAT",
                },
            ],
            [
                {
                    "id": 102,
                    "prediction_pool_address": "pool_restart_rpc_halt_then_repeat",
                    "pending_tx_sig": "REAL_SIG_RPC_REPEAT",
                }
            ],
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(
        side_effect=[
            [
                {
                    "intent_id": 601,
                    "tx_signature": None,
                    "created_at": old_created,
                }
            ],
            [],
            [],
        ]
    )
    trading_dao.update_intent_failed = AsyncMock(return_value=None)
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)

    bankroll = MagicMock()
    bankroll.get_available_capital = AsyncMock(return_value=1000)
    bankroll.rollback_reservation = AsyncMock(
        return_value=ReservationRolledBack(reservation_id=104)
    )

    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
    metrics.increment_system_halt = AsyncMock(return_value=None)

    class _FakeRpc:
        instances: list["_FakeRpc"] = []

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            self.get_signature_statuses = AsyncMock(
                side_effect=RuntimeError("rpc down")
            )
            _FakeRpc.instances.append(self)

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )

    worker_one = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    worker_one.shutdown_event.set()
    await worker_one.run()

    worker_two = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    worker_two.shutdown_event.set()
    await worker_two.run()

    assert trading_dao.get_pending_reservations_without_positions.await_count == 2
    assert [
        call.args[0]
        for call in trading_dao.get_unreconciled_intents_for_claim.await_args_list
    ] == [
        "pool_restart_safe_then_rpc_halt",
        "pool_restart_rpc_halt_then_repeat",
        "pool_restart_rpc_halt_then_repeat",
    ]
    trading_dao.update_intent_failed.assert_awaited_once_with(601)
    bankroll.rollback_reservation.assert_awaited_once_with(
        reservation_id=101, notes="STARTUP_RECONCILIATION"
    )
    assert trading_dao.clear_claims_and_mark_failed.await_count == 1
    assert trading_dao.clear_claims_and_mark_failed.await_args.args[1] == [
        "pool_restart_safe_then_rpc_halt"
    ]
    assert metrics.increment_system_halt.await_count == 2
    assert len(_FakeRpc.instances) == 2
    for rpc_client in _FakeRpc.instances:
        _assert_signature_status_lookup(
            rpc_client.get_signature_statuses,
            "REAL_SIG_RPC_REPEAT",
            expected_kwargs={"search_transaction_history": True},
        )
        rpc_client.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_worker_restart_smoke_multiple_real_signatures_halt_consistently_without_rpc_lookup(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Multiple real signatures should keep halting across restarts without any RPC lookup."""
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        side_effect=[
            [
                {
                    "id": 111,
                    "prediction_pool_address": "pool_restart_multi_real",
                    "pending_tx_sig": "REAL_SIG_PRIMARY",
                }
            ],
            [
                {
                    "id": 111,
                    "prediction_pool_address": "pool_restart_multi_real",
                    "pending_tx_sig": "REAL_SIG_PRIMARY",
                }
            ],
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(
        return_value=[
            {"intent_id": 901, "tx_signature": "REAL_SIG_SECONDARY"},
            {"intent_id": 902, "tx_signature": "pending_cafebabe"},
        ]
    )
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)

    bankroll = MagicMock()
    bankroll.get_available_capital = AsyncMock(return_value=1000)
    bankroll.rollback_reservation = AsyncMock(
        return_value=ReservationRolledBack(reservation_id=105)
    )

    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
    metrics.increment_system_halt = AsyncMock(return_value=None)

    class _FakeRpc:
        instances: list["_FakeRpc"] = []

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            self.get_signature_statuses = AsyncMock()
            _FakeRpc.instances.append(self)

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )

    worker_one = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    await worker_one.run()

    worker_two = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    await worker_two.run()

    assert trading_dao.get_pending_reservations_without_positions.await_count == 2
    assert trading_dao.get_unreconciled_intents_for_claim.await_count == 2
    bankroll.rollback_reservation.assert_not_awaited()
    trading_dao.clear_claims_and_mark_failed.assert_not_awaited()
    assert metrics.increment_system_halt.await_count == 2
    assert len(_FakeRpc.instances) == 2
    for rpc_client in _FakeRpc.instances:
        rpc_client.get_signature_statuses.assert_not_awaited()
        rpc_client.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_worker_restart_smoke_multiple_real_signatures_halt_survives_metric_failure(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A multi-signature startup halt should survive observability failure without RPC lookup."""
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        side_effect=[
            [
                {
                    "id": 112,
                    "prediction_pool_address": "pool_restart_multi_real_metric_failure",
                    "pending_tx_sig": "REAL_SIG_PRIMARY",
                }
            ],
            [
                {
                    "id": 112,
                    "prediction_pool_address": "pool_restart_multi_real_metric_failure",
                    "pending_tx_sig": "REAL_SIG_PRIMARY",
                }
            ],
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(
        return_value=[
            {"intent_id": 903, "tx_signature": "REAL_SIG_SECONDARY"},
            {"intent_id": 904, "tx_signature": "pending_cafebabe"},
        ]
    )
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)

    bankroll = MagicMock()
    bankroll.get_available_capital = AsyncMock(return_value=1000)
    bankroll.rollback_reservation = AsyncMock(
        return_value=ReservationRolledBack(reservation_id=106)
    )

    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
    metrics.increment_system_halt = AsyncMock(side_effect=RuntimeError("metrics down"))

    class _FakeRpc:
        instances: list["_FakeRpc"] = []

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            self.get_signature_statuses = AsyncMock()
            _FakeRpc.instances.append(self)

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )

    worker_one = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    await worker_one.run()

    worker_two = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    await worker_two.run()

    assert trading_dao.get_pending_reservations_without_positions.await_count == 2
    assert trading_dao.get_unreconciled_intents_for_claim.await_count == 2
    bankroll.rollback_reservation.assert_not_awaited()
    trading_dao.clear_claims_and_mark_failed.assert_not_awaited()
    assert metrics.increment_system_halt.await_count == 2
    assert len(_FakeRpc.instances) == 2
    for rpc_client in _FakeRpc.instances:
        rpc_client.get_signature_statuses.assert_not_awaited()
        rpc_client.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_worker_restart_smoke_safe_rollback_persists_before_later_intent_lookup_halt(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A safe earlier rollback should stick even when later restarts halt on intent lookup failure."""
    old_created = datetime.now(timezone.utc) - timedelta(
        seconds=INTENT_RECONCILIATION_TIMEOUT_SECONDS + 5
    )

    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        side_effect=[
            [
                {
                    "id": 121,
                    "prediction_pool_address": "pool_restart_safe_before_intent_halt",
                    "pending_tx_sig": "pending_deadbeef",
                },
                {
                    "id": 122,
                    "prediction_pool_address": "pool_restart_intent_lookup_halt",
                    "pending_tx_sig": "pending_deadbeef",
                },
            ],
            [
                {
                    "id": 122,
                    "prediction_pool_address": "pool_restart_intent_lookup_halt",
                    "pending_tx_sig": "pending_deadbeef",
                }
            ],
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock(
        side_effect=[
            [
                {
                    "intent_id": 801,
                    "tx_signature": None,
                    "created_at": old_created,
                }
            ],
            RuntimeError("intent query down"),
            RuntimeError("intent query down"),
        ]
    )
    trading_dao.update_intent_failed = AsyncMock(return_value=None)
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)

    bankroll = MagicMock()
    bankroll.get_available_capital = AsyncMock(return_value=1000)
    bankroll.rollback_reservation = AsyncMock(
        return_value=ReservationRolledBack(reservation_id=107)
    )

    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
    metrics.increment_system_halt = AsyncMock(return_value=None)

    class _FakeRpc:
        instances: list["_FakeRpc"] = []

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            self.get_signature_statuses = AsyncMock()
            _FakeRpc.instances.append(self)

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )

    worker_one = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    await worker_one.run()

    worker_two = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    await worker_two.run()

    assert trading_dao.get_pending_reservations_without_positions.await_count == 2
    assert [
        call.args[0]
        for call in trading_dao.get_unreconciled_intents_for_claim.await_args_list
    ] == [
        "pool_restart_safe_before_intent_halt",
        "pool_restart_intent_lookup_halt",
        "pool_restart_intent_lookup_halt",
    ]
    trading_dao.update_intent_failed.assert_awaited_once_with(801)
    bankroll.rollback_reservation.assert_awaited_once_with(
        reservation_id=121, notes="STARTUP_RECONCILIATION"
    )
    assert trading_dao.clear_claims_and_mark_failed.await_count == 1
    assert trading_dao.clear_claims_and_mark_failed.await_args.args[1] == [
        "pool_restart_safe_before_intent_halt"
    ]
    assert metrics.increment_system_halt.await_count == 2
    assert len(_FakeRpc.instances) == 2
    for rpc_client in _FakeRpc.instances:
        rpc_client.get_signature_statuses.assert_not_awaited()
        rpc_client.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_worker_restart_smoke_top_level_startup_db_error_halts_consistently_without_rpc_client(
    mock_db_core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A top-level startup DB failure should halt both restarts before any RPC client exists."""
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        side_effect=[
            RuntimeError("startup db down"),
            RuntimeError("startup db down"),
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock()
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)

    bankroll = MagicMock()
    bankroll.get_available_capital = AsyncMock(return_value=1000)
    bankroll.rollback_reservation = AsyncMock(
        return_value=ReservationRolledBack(reservation_id=108)
    )

    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
    metrics.increment_system_halt = AsyncMock(return_value=None)

    class _FakeRpc:
        instances: list["_FakeRpc"] = []

        def __init__(self, _url: str):
            self.close = AsyncMock(return_value=None)
            self.get_signature_statuses = AsyncMock()
            _FakeRpc.instances.append(self)

    monkeypatch.setitem(
        TradingWorker._reconcile_stuck_reservations_on_startup.__globals__,
        "SolanaAsyncClient",
        _FakeRpc,
    )

    worker_one = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    await worker_one.run()

    worker_two = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    await worker_two.run()

    assert trading_dao.get_pending_reservations_without_positions.await_count == 2
    trading_dao.get_unreconciled_intents_for_claim.assert_not_awaited()
    bankroll.rollback_reservation.assert_not_awaited()
    trading_dao.clear_claims_and_mark_failed.assert_not_awaited()
    assert metrics.increment_system_halt.await_count == 2
    assert _FakeRpc.instances == []


@pytest.mark.asyncio
async def test_worker_restart_smoke_top_level_startup_db_error_halt_survives_metric_failure(
    mock_db_core: Any,
) -> None:
    """A top-level startup DB halt should still hold when system-halt metrics fail."""
    trading_dao = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    trading_dao.get_pending_reservations_without_positions = AsyncMock(
        side_effect=[
            RuntimeError("startup db down"),
            RuntimeError("startup db down"),
        ]
    )
    trading_dao.get_unreconciled_intents_for_claim = AsyncMock()
    trading_dao.clear_claims_and_mark_failed = AsyncMock(return_value=None)

    bankroll = MagicMock()
    bankroll.get_available_capital = AsyncMock(return_value=1000)
    bankroll.rollback_reservation = AsyncMock(
        return_value=ReservationRolledBack(reservation_id=109)
    )

    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)
    metrics.increment_system_halt = AsyncMock(side_effect=RuntimeError("metrics down"))

    worker_one = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    await worker_one.run()

    worker_two = _make_worker(mock_db_core, trading_dao, bankroll, metrics)
    await worker_two.run()

    assert trading_dao.get_pending_reservations_without_positions.await_count == 2
    trading_dao.get_unreconciled_intents_for_claim.assert_not_awaited()
    bankroll.rollback_reservation.assert_not_awaited()
    trading_dao.clear_claims_and_mark_failed.assert_not_awaited()
    assert metrics.increment_system_halt.await_count == 2
