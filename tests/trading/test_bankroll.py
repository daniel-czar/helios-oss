"""
Unit tests for `helios.trading.bankroll.BankrollManager`.

Modernized to match current Helios architecture and testing standards:
- Uses DAL-level mocks (`TradingDataAccess`) and `AsyncMock`
- Uses `Decimal` for all USD amounts
- Avoids mocking constants; imports `BANKROLL_CACHE_TTL_SECONDS` directly
"""

from __future__ import annotations

import time
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest

from helios.constants import BANKROLL_CACHE_TTL_SECONDS
from helios.database.exceptions import QueryError
from helios.database.trading import TradingDataAccess
from helios.trading.bankroll import BankrollManager
from helios.trading.live_buy_capital import (
    LiveBuyCapitalProvider,
    LiveBuyCapitalSnapshot,
)
from helios.trading.result_types import (
    ReservationCommitFailed,
    ReservationCommitted,
    ReservationCreated,
    ReservationRejected,
    ReservationRolledBack,
    ReservationRollbackFailed,
    RevenueBooked,
    RevenueBookingFailed,
    SettlementBooked,
    SettlementFailed,
)


@pytest.fixture
def config_with_min_reserve(mock_app_config: MagicMock) -> MagicMock:
    """Provide AppConfig mock with the attributes used by BankrollManager."""
    mock_app_config.MIN_RESERVE_CAPITAL_USD = Decimal("100.00")
    return mock_app_config


@pytest.fixture
def trading_dal() -> AsyncMock:
    """Mock TradingDataAccess with the methods used by BankrollManager."""
    dal = AsyncMock(spec=TradingDataAccess)
    dal.get_bankroll_balance = AsyncMock(return_value=Decimal("1000.00"))
    dal.get_pending_reservations_total = AsyncMock(return_value=Decimal("0"))
    dal.create_capital_reservation = AsyncMock(return_value=1)
    dal.rollback_capital_reservation = AsyncMock(return_value=True)
    dal.commit_capital_reservation = AsyncMock(return_value=Decimal("950.00"))
    dal.book_revenue_atomic = AsyncMock(return_value=Decimal("1050.00"))
    return dal


@pytest.fixture
def bankroll_manager(
    trading_dal: AsyncMock, config_with_min_reserve: MagicMock
) -> BankrollManager:
    """Create BankrollManager instance with mocked DAL and config."""
    return BankrollManager(trading_dal, config_with_min_reserve)


class TestCache:
    def test_init_initializes_empty_cache(
        self, trading_dal: AsyncMock, config_with_min_reserve: MagicMock
    ):
        """Initial cache uses `None` balance and `0` timestamp."""
        manager = BankrollManager(trading_dal, config_with_min_reserve)
        assert manager._cache == {"balance": None, "timestamp": 0}

    def test_invalidate_cache_resets_balance_and_timestamp(
        self, bankroll_manager: BankrollManager
    ):
        """Invalidation clears cached balance and resets timestamp."""
        bankroll_manager._cache = {"balance": Decimal("123.45"), "timestamp": 999.0}
        bankroll_manager._invalidate_cache()
        assert bankroll_manager._cache == {"balance": None, "timestamp": 0}

    def test_invalidate_cache_logger_failure_still_resets_balance_and_timestamp(
        self, bankroll_manager: BankrollManager
    ) -> None:
        """Logger failures must not override cache invalidation."""
        bankroll_manager._cache = {"balance": Decimal("123.45"), "timestamp": 999.0}
        bankroll_manager.logger = MagicMock()
        bankroll_manager.logger.debug.side_effect = RuntimeError("logger broken")

        bankroll_manager._invalidate_cache()

        assert bankroll_manager._cache == {"balance": None, "timestamp": 0}


class TestGetAvailableCapital:
    @pytest.mark.asyncio
    async def test_get_available_capital_cache_hit_returns_cached_value(
        self,
        bankroll_manager: BankrollManager,
        trading_dal: AsyncMock,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """Returns cached balance when within `BANKROLL_CACHE_TTL_SECONDS` and balance is set."""
        now = 1000.0
        monkeypatch.setattr(time, "time", lambda: now)
        bankroll_manager._cache = {
            "balance": Decimal("500.00"),
            "timestamp": now - (BANKROLL_CACHE_TTL_SECONDS / 2),
        }

        result = await bankroll_manager.get_available_capital()

        assert result == Decimal("500.00")
        trading_dal.get_bankroll_balance.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_get_available_capital_cache_fresh_but_balance_none_fetches_db(
        self,
        bankroll_manager: BankrollManager,
        trading_dal: AsyncMock,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """Fetches from DB when cache is fresh but balance is `None`."""
        now = 1000.0
        monkeypatch.setattr(time, "time", lambda: now)
        bankroll_manager._cache = {
            "balance": None,
            "timestamp": now - (BANKROLL_CACHE_TTL_SECONDS / 2),
        }

        result = await bankroll_manager.get_available_capital()

        assert result == Decimal("1000.00")
        trading_dal.get_bankroll_balance.assert_awaited_once()
        assert bankroll_manager._cache["balance"] == Decimal("1000.00")
        assert bankroll_manager._cache["timestamp"] == now

    @pytest.mark.asyncio
    async def test_get_available_capital_cache_stale_fetches_db(
        self,
        bankroll_manager: BankrollManager,
        trading_dal: AsyncMock,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """Fetches from DB when cache age is >= TTL (boundary is stale)."""
        now = 1000.0
        monkeypatch.setattr(time, "time", lambda: now)
        bankroll_manager._cache = {
            "balance": Decimal("500.00"),
            "timestamp": now - BANKROLL_CACHE_TTL_SECONDS,
        }

        result = await bankroll_manager.get_available_capital()

        assert result == Decimal("1000.00")
        trading_dal.get_bankroll_balance.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_get_available_capital_db_returns_none_returns_zero_and_does_not_cache(
        self, bankroll_manager: BankrollManager, trading_dal: AsyncMock
    ):
        """Normalizes missing bankroll record to `Decimal('0')` without caching."""
        trading_dal.get_bankroll_balance = AsyncMock(return_value=None)

        result = await bankroll_manager.get_available_capital()

        assert result == Decimal("0")
        assert bankroll_manager._cache == {"balance": None, "timestamp": 0}

    @pytest.mark.asyncio
    async def test_get_available_capital_query_error_returns_zero_and_does_not_cache(
        self, bankroll_manager: BankrollManager, trading_dal: AsyncMock
    ):
        """Returns `Decimal('0')` on QueryError and leaves cache empty."""
        trading_dal.get_bankroll_balance = AsyncMock(side_effect=QueryError("db down"))

        result = await bankroll_manager.get_available_capital()

        assert result == Decimal("0")
        assert bankroll_manager._cache == {"balance": None, "timestamp": 0}


class TestGetAvailableCapitalWithReservations:
    @pytest.mark.asyncio
    async def test_get_available_capital_with_reservations_subtracts_min_reserve_and_pending(
        self,
        bankroll_manager: BankrollManager,
        trading_dal: AsyncMock,
        config_with_min_reserve: MagicMock,
    ):
        """Computes (balance - min_reserve - pending_total)."""
        config_with_min_reserve.MIN_RESERVE_CAPITAL_USD = Decimal("100.00")
        trading_dal.get_bankroll_balance = AsyncMock(return_value=Decimal("500.00"))
        trading_dal.get_pending_reservations_total = AsyncMock(
            return_value=Decimal("125.00")
        )

        available = await bankroll_manager.get_available_capital_with_reservations()

        assert available == Decimal("275.00")

    @pytest.mark.asyncio
    async def test_get_available_capital_with_reservations_clamps_negative_to_zero(
        self,
        bankroll_manager: BankrollManager,
        trading_dal: AsyncMock,
        config_with_min_reserve: MagicMock,
    ):
        """Clamps negative available capital to 0."""
        config_with_min_reserve.MIN_RESERVE_CAPITAL_USD = Decimal("100.00")
        trading_dal.get_bankroll_balance = AsyncMock(return_value=Decimal("50.00"))
        trading_dal.get_pending_reservations_total = AsyncMock(
            return_value=Decimal("0")
        )

        available = await bankroll_manager.get_available_capital_with_reservations()

        assert available == Decimal("0")


class TestReserveCapitalAtomic:
    @pytest.mark.asyncio
    async def test_reserve_capital_atomic_insufficient_available_returns_failure(
        self,
        bankroll_manager: BankrollManager,
        trading_dal: AsyncMock,
        config_with_min_reserve: MagicMock,
    ):
        """Rejects reservations when available capital (after min_reserve/pending) is too low."""
        config_with_min_reserve.MIN_RESERVE_CAPITAL_USD = Decimal("100.00")
        trading_dal.get_bankroll_balance = AsyncMock(return_value=Decimal("120.00"))
        trading_dal.get_pending_reservations_total = AsyncMock(
            return_value=Decimal("30.00")
        )
        # Available = 120 - 100 - 30 = -10 -> clamped to 0.

        result = await bankroll_manager.reserve_capital_atomic(
            Decimal("1.00"), prediction_pool_address="PoolA"
        )

        assert result == ReservationRejected(
            code="insufficient_capital",
            message="Insufficient capital: 0 < 1.00",
        )
        trading_dal.create_capital_reservation.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_reserve_capital_atomic_insufficient_logger_failure_still_rejects(
        self,
        bankroll_manager: BankrollManager,
        trading_dal: AsyncMock,
        config_with_min_reserve: MagicMock,
    ) -> None:
        """Logger failures must not override insufficient-capital rejection."""
        config_with_min_reserve.MIN_RESERVE_CAPITAL_USD = Decimal("100.00")
        trading_dal.get_bankroll_balance = AsyncMock(return_value=Decimal("120.00"))
        trading_dal.get_pending_reservations_total = AsyncMock(
            return_value=Decimal("30.00")
        )
        bankroll_manager.logger = MagicMock()
        bankroll_manager.logger.info.side_effect = RuntimeError("logger broken")
        bankroll_manager.logger.warning.side_effect = RuntimeError("logger broken")

        result = await bankroll_manager.reserve_capital_atomic(
            Decimal("1.00"), prediction_pool_address="PoolA"
        )

        assert result == ReservationRejected(
            code="insufficient_capital",
            message="Insufficient capital: 0 < 1.00",
        )
        trading_dal.create_capital_reservation.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_reserve_capital_atomic_success_creates_reservation_and_returns_id(
        self,
        bankroll_manager: BankrollManager,
        trading_dal: AsyncMock,
        config_with_min_reserve: MagicMock,
    ):
        """Creates a PENDING reservation via DAL and returns a successful ReservationResult."""
        config_with_min_reserve.MIN_RESERVE_CAPITAL_USD = Decimal("100.00")
        trading_dal.get_bankroll_balance = AsyncMock(return_value=Decimal("1000.00"))
        trading_dal.get_pending_reservations_total = AsyncMock(
            return_value=Decimal("0")
        )
        trading_dal.create_capital_reservation = AsyncMock(return_value=42)

        result = await bankroll_manager.reserve_capital_atomic(
            Decimal("50.00"), prediction_pool_address="PoolA", session="session1"
        )

        assert result == ReservationCreated(
            reservation_id=42,
            amount_usd=Decimal("50.00"),
        )
        trading_dal.create_capital_reservation.assert_awaited_once_with(
            prediction_pool_address="PoolA",
            amount_usd=Decimal("50.00"),
            session="session1",
        )

    @pytest.mark.asyncio
    async def test_reserve_capital_atomic_duplicate_returns_failure(
        self, bankroll_manager: BankrollManager, trading_dal: AsyncMock
    ):
        """Treats a falsey reservation id as failure (e.g., duplicate prediction)."""
        trading_dal.get_bankroll_balance = AsyncMock(return_value=Decimal("1000.00"))
        trading_dal.get_pending_reservations_total = AsyncMock(
            return_value=Decimal("0")
        )
        trading_dal.create_capital_reservation = AsyncMock(return_value=None)

        result = await bankroll_manager.reserve_capital_atomic(
            Decimal("50.00"), prediction_pool_address="PoolA"
        )

        assert isinstance(result, ReservationRejected)
        assert result.code == "duplicate_pending_reservation"
        assert "duplicate" in (result.message or "").lower()

    @pytest.mark.asyncio
    async def test_reserve_capital_atomic_query_error_returns_failure(
        self, bankroll_manager: BankrollManager, trading_dal: AsyncMock
    ):
        """Converts DAL QueryError to a failed ReservationResult with notes."""
        trading_dal.get_bankroll_balance = AsyncMock(return_value=Decimal("1000.00"))
        trading_dal.get_pending_reservations_total = AsyncMock(
            return_value=Decimal("0")
        )
        trading_dal.create_capital_reservation = AsyncMock(
            side_effect=QueryError("insert failed")
        )

        result = await bankroll_manager.reserve_capital_atomic(
            Decimal("50.00"), prediction_pool_address="PoolA"
        )

        assert result == ReservationRejected(code="db_error", message="insert failed")

    @pytest.mark.asyncio
    async def test_wallet_reconciled_reserve_capital_atomic_uses_deployable_snapshot(
        self,
        bankroll_manager: BankrollManager,
        trading_dal: AsyncMock,
        config_with_min_reserve: MagicMock,
    ) -> None:
        """Wallet-reconciled mode validates against deployable capital before insert."""
        config_with_min_reserve.LIVE_BUY_CAPITAL_SOURCE = "wallet_reconciled"
        provider = create_autospec(LiveBuyCapitalProvider, instance=True, spec_set=True)
        provider.get_wallet_reconciled_snapshot = AsyncMock(
            return_value=LiveBuyCapitalSnapshot(
                capital_source="wallet_reconciled",
                ledger_bankroll_usd=Decimal("100.00"),
                wallet_spendable_capital_usd=Decimal("300.00"),
                unbacked_pending_reservations_total_usd=Decimal("25.00"),
                reserve_policy_usd=Decimal("100.00"),
                deployable_capital_usd=Decimal("175.00"),
                is_degraded=False,
                degraded_reason=None,
            )
        )
        bankroll_manager.set_live_buy_capital_provider(provider)
        trading_dal.create_capital_reservation = AsyncMock(return_value=9)

        result = await bankroll_manager.reserve_capital_atomic(
            Decimal("50.00"), prediction_pool_address="PoolA"
        )

        assert result == ReservationCreated(
            reservation_id=9,
            amount_usd=Decimal("50.00"),
        )
        provider.get_wallet_reconciled_snapshot.assert_awaited_once()
        trading_dal.get_pending_reservations_total.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_wallet_reconciled_reserve_capital_atomic_rejects_degraded_snapshot(
        self,
        bankroll_manager: BankrollManager,
        trading_dal: AsyncMock,
        config_with_min_reserve: MagicMock,
    ) -> None:
        """Wallet-reconciled mode fails closed when the capital snapshot is degraded."""
        config_with_min_reserve.LIVE_BUY_CAPITAL_SOURCE = "wallet_reconciled"
        provider = create_autospec(LiveBuyCapitalProvider, instance=True, spec_set=True)
        provider.get_wallet_reconciled_snapshot = AsyncMock(
            return_value=LiveBuyCapitalSnapshot(
                capital_source="wallet_reconciled",
                ledger_bankroll_usd=Decimal("100.00"),
                wallet_spendable_capital_usd=None,
                unbacked_pending_reservations_total_usd=Decimal("0"),
                reserve_policy_usd=Decimal("100.00"),
                deployable_capital_usd=None,
                is_degraded=True,
                degraded_reason="wallet_spendable_capital_unavailable",
            )
        )
        bankroll_manager.set_live_buy_capital_provider(provider)

        result = await bankroll_manager.reserve_capital_atomic(
            Decimal("50.00"), prediction_pool_address="PoolA"
        )

        assert result == ReservationRejected(
            code="capital_snapshot_unavailable",
            message=(
                "Live BUY capital snapshot unavailable: "
                "wallet_spendable_capital_unavailable"
            ),
        )
        trading_dal.create_capital_reservation.assert_not_awaited()


class TestCommitAndRollback:
    @pytest.mark.asyncio
    async def test_rollback_reservation_success_propagates_session(
        self, bankroll_manager: BankrollManager, trading_dal: AsyncMock
    ):
        """Returns True/False from DAL rollback and forwards notes/session."""
        trading_dal.rollback_capital_reservation = AsyncMock(return_value=True)

        result = await bankroll_manager.rollback_reservation(
            123, notes="fail", session="s1"
        )

        assert result == ReservationRolledBack(reservation_id=123)
        trading_dal.rollback_capital_reservation.assert_awaited_once_with(
            reservation_id=123, notes="fail", session="s1"
        )

    @pytest.mark.asyncio
    async def test_rollback_reservation_returns_false_when_not_pending(
        self, bankroll_manager: BankrollManager, trading_dal: AsyncMock
    ):
        """Returns False when DAL indicates rollback did not occur (e.g., not PENDING)."""
        trading_dal.rollback_capital_reservation = AsyncMock(return_value=False)

        result = await bankroll_manager.rollback_reservation(
            123, notes="already committed", session="s1"
        )

        assert isinstance(result, ReservationRollbackFailed)
        assert result.code == "not_pending"
        trading_dal.rollback_capital_reservation.assert_awaited_once_with(
            reservation_id=123, notes="already committed", session="s1"
        )

    @pytest.mark.asyncio
    async def test_rollback_reservation_query_error_returns_false(
        self, bankroll_manager: BankrollManager, trading_dal: AsyncMock
    ):
        """Returns False on QueryError from DAL rollback."""
        trading_dal.rollback_capital_reservation = AsyncMock(
            side_effect=QueryError("db")
        )

        result = await bankroll_manager.rollback_reservation(123)

        assert result == ReservationRollbackFailed(code="db_error", message="db")

    @pytest.mark.asyncio
    async def test_commit_reservation_success_invalidates_cache_and_forwards_min_reserve(
        self,
        bankroll_manager: BankrollManager,
        trading_dal: AsyncMock,
        config_with_min_reserve: MagicMock,
    ):
        """On successful commit, invalidates cache and forwards min_reserve to DAL."""
        bankroll_manager._cache = {"balance": Decimal("100.00"), "timestamp": 1.0}
        config_with_min_reserve.MIN_RESERVE_CAPITAL_USD = Decimal("100.00")
        trading_dal.commit_capital_reservation = AsyncMock(
            return_value=Decimal("900.00")
        )

        result = await bankroll_manager.commit_reservation(
            7, actual_cost_usd=Decimal("50.00"), session="s1"
        )

        assert result == ReservationCommitted(new_balance=Decimal("900.00"))
        assert bankroll_manager._cache == {"balance": None, "timestamp": 0}
        trading_dal.commit_capital_reservation.assert_awaited_once_with(
            reservation_id=7,
            actual_cost_usd=Decimal("50.00"),
            min_reserve=Decimal("100.00"),
            session="s1",
        )

    @pytest.mark.asyncio
    async def test_commit_reservation_success_logger_failures_still_commits(
        self,
        bankroll_manager: BankrollManager,
        trading_dal: AsyncMock,
        config_with_min_reserve: MagicMock,
    ) -> None:
        """Logger failures must not override commit success or cache invalidation."""
        bankroll_manager._cache = {"balance": Decimal("100.00"), "timestamp": 1.0}
        config_with_min_reserve.MIN_RESERVE_CAPITAL_USD = Decimal("100.00")
        trading_dal.commit_capital_reservation = AsyncMock(
            return_value=Decimal("900.00")
        )
        bankroll_manager.logger = MagicMock()
        bankroll_manager.logger.info.side_effect = RuntimeError("logger broken")
        bankroll_manager.logger.debug.side_effect = RuntimeError("logger broken")

        result = await bankroll_manager.commit_reservation(
            7, actual_cost_usd=Decimal("50.00"), session="s1"
        )

        assert result == ReservationCommitted(new_balance=Decimal("900.00"))
        assert bankroll_manager._cache == {"balance": None, "timestamp": 0}

    @pytest.mark.asyncio
    async def test_commit_reservation_non_pending_returns_false_and_keeps_cache(
        self, bankroll_manager: BankrollManager, trading_dal: AsyncMock
    ):
        """Returns False when DAL indicates commit did not occur (None balance) and does not invalidate cache."""
        bankroll_manager._cache = {"balance": Decimal("100.00"), "timestamp": 1.0}
        trading_dal.commit_capital_reservation = AsyncMock(return_value=None)

        result = await bankroll_manager.commit_reservation(7)

        assert isinstance(result, ReservationCommitFailed)
        assert result.code == "precondition_failed"
        assert bankroll_manager._cache == {
            "balance": Decimal("100.00"),
            "timestamp": 1.0,
        }

    @pytest.mark.asyncio
    async def test_commit_reservation_query_error_returns_false_and_keeps_cache(
        self, bankroll_manager: BankrollManager, trading_dal: AsyncMock
    ):
        """Returns False on QueryError and does not invalidate cache."""
        bankroll_manager._cache = {"balance": Decimal("100.00"), "timestamp": 1.0}
        trading_dal.commit_capital_reservation = AsyncMock(side_effect=QueryError("db"))

        result = await bankroll_manager.commit_reservation(7)

        assert result == ReservationCommitFailed(code="db_error", message="db")
        assert bankroll_manager._cache == {
            "balance": Decimal("100.00"),
            "timestamp": 1.0,
        }


class TestRevenueAndDeprecatedMethods:
    @pytest.mark.asyncio
    async def test_book_revenue_success_invalidates_cache(
        self, bankroll_manager: BankrollManager, trading_dal: AsyncMock
    ):
        """On successful book_revenue, invalidates cache and returns new balance."""
        bankroll_manager._cache = {"balance": Decimal("100.00"), "timestamp": 1.0}
        trading_dal.book_revenue_atomic = AsyncMock(return_value=Decimal("150.00"))

        result = await bankroll_manager.book_revenue(Decimal("50.00"), session="s1")

        assert result == RevenueBooked(new_balance=Decimal("150.00"))
        assert bankroll_manager._cache == {"balance": None, "timestamp": 0}
        trading_dal.book_revenue_atomic.assert_awaited_once_with(
            amount_usd=Decimal("50.00"), session="s1"
        )

    @pytest.mark.asyncio
    async def test_book_revenue_failure_returns_none_and_keeps_cache(
        self, bankroll_manager: BankrollManager, trading_dal: AsyncMock
    ):
        """Does not invalidate cache when DAL returns None."""
        bankroll_manager._cache = {"balance": Decimal("100.00"), "timestamp": 1.0}
        trading_dal.book_revenue_atomic = AsyncMock(return_value=None)

        result = await bankroll_manager.book_revenue(Decimal("50.00"))

        assert result == RevenueBookingFailed(
            code="write_rejected",
            message="Revenue write returned no balance row",
        )
        assert bankroll_manager._cache == {
            "balance": Decimal("100.00"),
            "timestamp": 1.0,
        }

    @pytest.mark.asyncio
    async def test_book_revenue_query_error_returns_none_and_keeps_cache(
        self, bankroll_manager: BankrollManager, trading_dal: AsyncMock
    ):
        """Returns None on QueryError and does not invalidate cache."""
        bankroll_manager._cache = {"balance": Decimal("100.00"), "timestamp": 1.0}
        trading_dal.book_revenue_atomic = AsyncMock(side_effect=QueryError("db"))

        result = await bankroll_manager.book_revenue(Decimal("50.00"))

        assert result == RevenueBookingFailed(code="db_error", message="db")
        assert bankroll_manager._cache == {
            "balance": Decimal("100.00"),
            "timestamp": 1.0,
        }

    @pytest.mark.asyncio
    async def test_reserve_capital_deprecated_wraps_atomic_with_legacy_prediction_id(
        self, bankroll_manager: BankrollManager
    ):
        """Deprecated wrapper uses `prediction_pool_address='LEGACY_RESERVATION'` and returns bool."""
        bankroll_manager.reserve_capital_atomic = AsyncMock(  # type: ignore[method-assign]
            return_value=ReservationCreated(
                reservation_id=1,
                amount_usd=Decimal("1.00"),
            )
        )

        ok = await bankroll_manager.reserve_capital(Decimal("1.00"), session="s1")

        assert ok is True
        bankroll_manager.reserve_capital_atomic.assert_awaited_once_with(  # type: ignore[attr-defined]
            amount_usd=Decimal("1.00"),
            prediction_pool_address="LEGACY_RESERVATION",
            session="s1",
        )

    @pytest.mark.asyncio
    async def test_commit_trade_settlement_positive_calls_book_revenue(
        self, bankroll_manager: BankrollManager
    ):
        """Deprecated commit_trade_settlement routes positive amounts to book_revenue."""
        bankroll_manager.book_revenue = AsyncMock(  # type: ignore[method-assign]
            return_value=RevenueBooked(new_balance=Decimal("123.00"))
        )

        result = await bankroll_manager.commit_trade_settlement(
            Decimal("10.00"), session="s1"
        )

        assert result == SettlementBooked(new_balance=Decimal("123.00"))
        bankroll_manager.book_revenue.assert_awaited_once_with(Decimal("10.00"), "s1")  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_commit_trade_settlement_zero_or_negative_returns_failure(
        self, bankroll_manager: BankrollManager
    ):
        """Deprecated commit_trade_settlement rejects non-positive values (no reservation context)."""
        bankroll_manager.book_revenue = AsyncMock(  # type: ignore[method-assign]
            return_value=RevenueBooked(new_balance=Decimal("123.00"))
        )

        assert await bankroll_manager.commit_trade_settlement(
            Decimal("0")
        ) == SettlementFailed(
            code="non_positive_amount",
            message=(
                "Settlement amount must be positive when using the deprecated "
                "commit_trade_settlement wrapper"
            ),
        )
        assert await bankroll_manager.commit_trade_settlement(
            Decimal("-1.00")
        ) == SettlementFailed(
            code="non_positive_amount",
            message=(
                "Settlement amount must be positive when using the deprecated "
                "commit_trade_settlement wrapper"
            ),
        )
        bankroll_manager.book_revenue.assert_not_awaited()  # type: ignore[attr-defined]
