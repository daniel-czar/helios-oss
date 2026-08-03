"""
Test cases for the Two-Phase Reservation Protocol ledger operations.
Covers TC-0.2: BankrollManager Ledger Operations
"""

import pytest
from decimal import Decimal
from unittest.mock import AsyncMock, create_autospec

from helios.trading.bankroll import BankrollManager
from helios.config import AppConfig
from helios.database.trading import TradingDataAccess
from helios.trading.result_types import (
    ReservationCommitted,
    ReservationCreated,
    ReservationRejected,
    ReservationRolledBack,
    ReservationRollbackFailed,
    RevenueBooked,
)


@pytest.fixture
def config_with_min_reserve(mock_app_config: AppConfig) -> AppConfig:
    """AppConfig with an explicit minimum reserve for deterministic tests."""
    mock_app_config.MIN_RESERVE_CAPITAL_USD = Decimal("10.0")
    return mock_app_config


@pytest.fixture
def db_handler():
    """Autospecced TradingDataAccess with async methods used by BankrollManager."""
    db = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    db.get_bankroll_balance = AsyncMock()
    db.get_pending_reservations_total = AsyncMock()
    db.create_capital_reservation = AsyncMock()
    db.rollback_capital_reservation = AsyncMock()
    db.commit_capital_reservation = AsyncMock()
    db.book_revenue_atomic = AsyncMock()
    return db


@pytest.fixture
def bankroll_manager(
    config_with_min_reserve: AppConfig, db_handler: TradingDataAccess
) -> BankrollManager:
    """Create BankrollManager instance."""
    return BankrollManager(db_handler, config_with_min_reserve)


class TestReservationLedger:
    """Test suite for TC-0.2: BankrollManager Ledger Operations."""

    @pytest.mark.asyncio
    async def test_reserve_capital_atomic_sufficient_balance(
        self, bankroll_manager, db_handler
    ):
        """TC-0.2.1: reserve_capital_atomic() with sufficient balance."""
        # Setup
        db_handler.get_bankroll_balance.return_value = Decimal("100.0")
        db_handler.get_pending_reservations_total.return_value = Decimal("0")
        db_handler.create_capital_reservation.return_value = 123  # reservation_id

        # Execute
        result = await bankroll_manager.reserve_capital_atomic(
            amount_usd=Decimal("50.0"), prediction_pool_address="pool_123"
        )

        # Assert
        assert result == ReservationCreated(
            reservation_id=123,
            amount_usd=Decimal("50.0"),
        )
        db_handler.create_capital_reservation.assert_awaited_once_with(
            prediction_pool_address="pool_123", amount_usd=Decimal("50.0"), session=None
        )

    @pytest.mark.asyncio
    async def test_reserve_capital_atomic_insufficient_balance(
        self, bankroll_manager, db_handler
    ):
        """TC-0.2.2: reserve_capital_atomic() with insufficient balance."""
        # Setup
        db_handler.get_bankroll_balance.return_value = Decimal("20.0")
        db_handler.get_pending_reservations_total.return_value = Decimal("5.0")
        # Available = 20 - 10 (min_reserve) - 5 (pending) = 5

        # Execute
        result = await bankroll_manager.reserve_capital_atomic(
            amount_usd=Decimal("10.0"),  # Requesting more than available
            prediction_pool_address="pool_123",
        )

        # Assert
        assert isinstance(result, ReservationRejected)
        assert result.code == "insufficient_capital"
        assert "Insufficient capital" in (result.message or "")
        db_handler.create_capital_reservation.assert_not_called()

    @pytest.mark.asyncio
    async def test_reserve_capital_atomic_respects_min_reserve(
        self, bankroll_manager, db_handler
    ):
        """TC-0.2.3: reserve_capital_atomic() respects min_reserve."""
        # Setup
        db_handler.get_bankroll_balance.return_value = Decimal("15.0")
        db_handler.get_pending_reservations_total.return_value = Decimal("0")
        # Available = 15 - 10 (min_reserve) = 5

        # Execute
        result = await bankroll_manager.reserve_capital_atomic(
            amount_usd=Decimal("6.0"),  # Would breach min_reserve
            prediction_pool_address="pool_123",
        )

        # Assert
        assert isinstance(result, ReservationRejected)
        assert result.code == "insufficient_capital"
        assert "Insufficient capital" in (result.message or "")

    @pytest.mark.asyncio
    async def test_reserve_capital_atomic_duplicate_prediction(
        self, bankroll_manager, db_handler
    ):
        """TC-0.2.4: reserve_capital_atomic() duplicate prediction."""
        # Setup
        db_handler.get_bankroll_balance.return_value = Decimal("100.0")
        db_handler.get_pending_reservations_total.return_value = Decimal("0")
        db_handler.create_capital_reservation.return_value = None  # Indicates duplicate

        # Execute
        result = await bankroll_manager.reserve_capital_atomic(
            amount_usd=Decimal("50.0"), prediction_pool_address="pool_123"
        )

        # Assert
        assert isinstance(result, ReservationRejected)
        assert result.code == "duplicate_pending_reservation"
        assert "duplicate" in (result.message or "").lower()

    @pytest.mark.asyncio
    async def test_rollback_reservation_pending(self, bankroll_manager, db_handler):
        """TC-0.2.5: rollback_reservation() on PENDING."""
        # Setup
        db_handler.rollback_capital_reservation.return_value = True

        # Execute
        result = await bankroll_manager.rollback_reservation(
            reservation_id=123, notes="Test rollback"
        )

        # Assert
        assert result == ReservationRolledBack(reservation_id=123)
        db_handler.rollback_capital_reservation.assert_awaited_once_with(
            reservation_id=123, notes="Test rollback", session=None
        )

    @pytest.mark.asyncio
    async def test_rollback_reservation_already_committed(
        self, bankroll_manager, db_handler
    ):
        """TC-0.2.6: rollback_reservation() on already COMMITTED."""
        # Setup
        db_handler.rollback_capital_reservation.return_value = False

        # Execute
        result = await bankroll_manager.rollback_reservation(
            reservation_id=123, notes="Test rollback"
        )

        # Assert
        assert isinstance(result, ReservationRollbackFailed)
        assert result.code == "not_pending"

    @pytest.mark.asyncio
    async def test_commit_reservation_pending(self, bankroll_manager, db_handler):
        """TC-0.2.8: commit_reservation() on PENDING."""
        # Setup
        db_handler.commit_capital_reservation.return_value = Decimal(
            "75.0"
        )  # New balance

        # Execute
        result = await bankroll_manager.commit_reservation(
            reservation_id=123, actual_cost_usd=Decimal("25.0")
        )

        # Assert
        assert result == ReservationCommitted(new_balance=Decimal("75.0"))
        db_handler.commit_capital_reservation.assert_awaited_once_with(
            reservation_id=123,
            actual_cost_usd=Decimal("25.0"),
            min_reserve=Decimal("10.0"),
            session=None,
        )

    @pytest.mark.asyncio
    async def test_commit_reservation_non_pending(self, bankroll_manager, db_handler):
        """TC-0.2.9: commit_reservation() on non-PENDING."""
        # Setup
        db_handler.commit_capital_reservation.return_value = None

        # Execute
        result = await bankroll_manager.commit_reservation(
            reservation_id=123, actual_cost_usd=Decimal("25.0")
        )

        # Assert
        assert result.code == "precondition_failed"

    @pytest.mark.asyncio
    async def test_book_revenue(self, bankroll_manager, db_handler):
        """TC-0.2.10: book_revenue()."""
        # Setup
        db_handler.book_revenue_atomic.return_value = Decimal("150.0")  # New balance

        # Execute
        result = await bankroll_manager.book_revenue(amount_usd=Decimal("50.0"))

        # Assert
        assert result == RevenueBooked(new_balance=Decimal("150.0"))
        db_handler.book_revenue_atomic.assert_awaited_once_with(
            amount_usd=Decimal("50.0"), session=None
        )

    @pytest.mark.asyncio
    async def test_available_balance_calculation(self, bankroll_manager, db_handler):
        """TC-0.2.11: Available balance calculation."""
        # Setup
        db_handler.get_bankroll_balance.return_value = Decimal("100.0")
        db_handler.get_pending_reservations_total.return_value = Decimal("20.0")

        # Execute
        available = await bankroll_manager.get_available_capital_with_reservations()

        # Assert
        # Available = 100 - 10 (min_reserve) - 20 (pending) = 70
        assert available == Decimal("70.0")

    @pytest.mark.asyncio
    async def test_concurrent_reservations(self, bankroll_manager, db_handler):
        """TC-0.2.12: Concurrent reservations."""
        # Setup
        db_handler.get_bankroll_balance.return_value = Decimal("100.0")

        # First reservation
        db_handler.get_pending_reservations_total.return_value = Decimal("0")
        db_handler.create_capital_reservation.return_value = 123

        result1 = await bankroll_manager.reserve_capital_atomic(
            amount_usd=Decimal("30.0"), prediction_pool_address="pool_123"
        )

        # Second reservation (different pool)
        db_handler.get_pending_reservations_total.return_value = Decimal("30.0")
        db_handler.create_capital_reservation.return_value = 124

        result2 = await bankroll_manager.reserve_capital_atomic(
            amount_usd=Decimal("40.0"), prediction_pool_address="pool_456"
        )

        # Assert both succeeded
        assert result1 == ReservationCreated(
            reservation_id=123,
            amount_usd=Decimal("30.0"),
        )
        assert result2 == ReservationCreated(
            reservation_id=124,
            amount_usd=Decimal("40.0"),
        )

        # Third reservation would exceed available
        db_handler.get_pending_reservations_total.return_value = Decimal("70.0")

        result3 = await bankroll_manager.reserve_capital_atomic(
            amount_usd=Decimal("25.0"),  # Would need 95 total, but only 90 available
            prediction_pool_address="pool_789",
        )

        assert isinstance(result3, ReservationRejected)
        assert result3.code == "insufficient_capital"
        assert "Insufficient capital" in (result3.message or "")
