# helios/trading/bankroll.py
import logging
import time
from collections.abc import Callable
from decimal import Decimal
from typing import Dict, Any, Optional

from helios.config import AppConfig
from helios.constants import BANKROLL_CACHE_TTL_SECONDS
from helios.database.trading import TradingDataAccess
from helios.database.exceptions import QueryError
from helios.trading.live_buy_capital import LiveBuyCapitalProvider
from helios.trading.result_types import (
    CommitReservationResult,
    ReservationCommitFailed,
    ReservationCommitted,
    ReservationCreated,
    ReservationRejected,
    ReservationResult,
    ReservationRollbackFailed,
    ReservationRolledBack,
    RevenueBooked,
    RevenueBookingFailed,
    RevenueResult,
    RollbackReservationResult,
    SettlementBooked,
    SettlementFailed,
    SettlementResult,
)


class BankrollManager:
    """Manages trading capital with ledger-based Two-Phase Reservation Protocol.

    This class implements a ledger-based reservation system that tracks individual
    capital reservations through their lifecycle (PENDING → COMMITTED/ROLLED_BACK).
    This ensures accurate bankroll accounting even in the face of crashes or
    execution failures.

    The Two-Phase Protocol:
    1. Reserve capital (creates PENDING reservation)
    2. Execute trade
    3a. On success: Commit reservation (PENDING → COMMITTED, deduct from balance)
    3b. On failure: Rollback reservation (PENDING → ROLLED_BACK)
    """

    def __init__(
        self,
        db_handler: TradingDataAccess,
        config: AppConfig,
        live_buy_capital_provider: LiveBuyCapitalProvider | None = None,
    ):
        """Initialize bankroll manager with database access and configuration.

        Args:
            db_handler: An instance of TradingDataAccess for data access.
            config: The application configuration object.
        """
        self.db = db_handler
        self.config = config
        self.live_buy_capital_provider = live_buy_capital_provider
        self.logger = logging.getLogger(self.__class__.__name__)
        self._cache: Dict[str, Any] = {"balance": None, "timestamp": 0}

    def _log_best_effort(
        self,
        log_method: Callable[..., object],
        message: str,
        *args: object,
        **kwargs: object,
    ) -> None:
        """Emit a log message without letting logger failures alter behavior."""
        try:
            log_method(message, *args, **kwargs)
        except Exception:
            pass

    def _invalidate_cache(self) -> None:
        """Invalidates the in-memory cache for the bankroll balance."""
        self._log_best_effort(self.logger.debug, "Bankroll cache invalidated.")
        self._cache = {"balance": None, "timestamp": 0}

    def set_live_buy_capital_provider(
        self, provider: LiveBuyCapitalProvider | None
    ) -> None:
        """Update the live-buy capital provider after runtime wiring."""
        self.live_buy_capital_provider = provider

    def _live_buy_capital_source(self) -> str:
        """Return the active BUY-capital source mode."""
        return str(getattr(self.config, "LIVE_BUY_CAPITAL_SOURCE", "ledger")).lower()

    async def get_available_capital(self) -> Decimal:
        """Get currently available capital for trading (total balance).

        Uses a short-lived cache to reduce database load. This value represents
        the total available capital, not accounting for any reservations.

        Returns:
            The current total capital as a Decimal.
        """
        if time.time() - self._cache["timestamp"] < BANKROLL_CACHE_TTL_SECONDS:
            if self._cache["balance"] is not None:
                self._log_best_effort(
                    self.logger.debug, "Returning cached bankroll balance."
                )
                return self._cache["balance"]
        self._log_best_effort(
            self.logger.debug, "Bankroll cache stale or empty; fetching from DB."
        )
        try:
            balance = await self.db.get_bankroll_balance()
            if balance is not None:
                self._cache = {"balance": balance, "timestamp": time.time()}
                return balance
            else:
                self._log_best_effort(
                    self.logger.error,
                    "Failed to fetch bankroll balance, record not found.",
                )
                return Decimal("0")
        except QueryError as e:
            self._log_best_effort(
                self.logger.error,
                "Could not fetch bankroll balance due to DB error: %s",
                e,
            )
            return Decimal("0")

    async def get_available_capital_with_reservations(self) -> Decimal:
        """Get available capital accounting for PENDING reservations.

        Returns:
            Available capital = (balance - min_reserve) - sum(PENDING reservations)
        """
        balance = await self.get_available_capital()
        pending_total = await self.db.get_pending_reservations_total()
        min_reserve = self.config.MIN_RESERVE_CAPITAL_USD

        available = balance - min_reserve - pending_total
        return max(Decimal("0"), available)

    async def reserve_capital_atomic(
        self,
        amount_usd: Decimal,
        prediction_pool_address: str,
        session: Optional[Any] = None,
    ) -> ReservationResult:
        """Create a PENDING capital reservation for the Two-Phase Protocol.

        This creates a ledger entry tracking this specific reservation. The capital
        is not yet deducted from the balance - that happens at commit time.

        Args:
            amount_usd: Amount to reserve in USD
            prediction_pool_address: The prediction this reservation is for
            session: Optional database session

        Returns:
            ReservationResult with an explicit success or rejection variant
        """
        self._log_best_effort(
            self.logger.info,
            f"Creating reservation for ${amount_usd:.2f} for {prediction_pool_address}",
        )

        try:
            if self._live_buy_capital_source() == "wallet_reconciled":
                if self.live_buy_capital_provider is None:
                    self._log_best_effort(
                        self.logger.error,
                        "wallet_reconciled mode requested without live-buy capital provider",
                    )
                    return ReservationRejected(
                        code="capital_snapshot_unavailable",
                        message="Live BUY capital snapshot unavailable",
                    )

                snapshot = (
                    await self.live_buy_capital_provider.get_wallet_reconciled_snapshot()
                )
                if snapshot.is_degraded or snapshot.deployable_capital_usd is None:
                    self._log_best_effort(
                        self.logger.warning,
                        "Rejecting reservation for %s: wallet-reconciled capital snapshot unavailable (%s)",
                        prediction_pool_address,
                        snapshot.degraded_reason or "unknown",
                    )
                    return ReservationRejected(
                        code="capital_snapshot_unavailable",
                        message=(
                            "Live BUY capital snapshot unavailable"
                            if snapshot.degraded_reason is None
                            else (
                                "Live BUY capital snapshot unavailable: "
                                f"{snapshot.degraded_reason}"
                            )
                        ),
                    )

                available = snapshot.deployable_capital_usd
            else:
                # Check if we have sufficient available capital
                available = await self.get_available_capital_with_reservations()

            if available < amount_usd:
                self._log_best_effort(
                    self.logger.warning,
                    f"Insufficient capital: ${available:.2f} available, ${amount_usd:.2f} requested",
                )
                return ReservationRejected(
                    code="insufficient_capital",
                    message=f"Insufficient capital: {available} < {amount_usd}",
                )

            # Create the PENDING reservation
            reservation_id = await self.db.create_capital_reservation(
                prediction_pool_address=prediction_pool_address,
                amount_usd=amount_usd,
                session=session,
            )

            if reservation_id is not None:
                self._log_best_effort(
                    self.logger.info,
                    f"Created reservation {reservation_id} for ${amount_usd:.2f}",
                )
                return ReservationCreated(
                    reservation_id=reservation_id,
                    amount_usd=amount_usd,
                )

            return ReservationRejected(
                code="duplicate_pending_reservation",
                message="Failed to create reservation (possible duplicate)",
            )

        except QueryError as e:
            self._log_best_effort(
                self.logger.error, "Could not create reservation: %s", e
            )
            return ReservationRejected(code="db_error", message=str(e))

    async def rollback_reservation(
        self,
        reservation_id: int,
        notes: Optional[str] = None,
        session: Optional[Any] = None,
    ) -> RollbackReservationResult:
        """Rollback a PENDING reservation, returning capital to available pool.

        This changes the reservation status from PENDING to ROLLED_BACK. The capital
        was never deducted, so no balance change is needed.

        Args:
            reservation_id: The ID of the reservation to rollback
            notes: Optional notes about why the rollback occurred
            session: Optional database session

        Returns:
            RollbackReservationResult describing the explicit outcome
        """
        self._log_best_effort(
            self.logger.info, f"Rolling back reservation {reservation_id}: {notes}"
        )

        try:
            success = await self.db.rollback_capital_reservation(
                reservation_id=reservation_id, notes=notes, session=session
            )

            if success:
                self._log_best_effort(
                    self.logger.info,
                    f"Successfully rolled back reservation {reservation_id}",
                )
                return ReservationRolledBack(reservation_id=reservation_id)

            self._log_best_effort(
                self.logger.warning,
                f"Could not rollback reservation {reservation_id} (may not be PENDING)",
            )
            return ReservationRollbackFailed(
                code="not_pending",
                message=(
                    f"Could not rollback reservation {reservation_id} "
                    "(may not be PENDING)"
                ),
            )

        except QueryError as e:
            self._log_best_effort(
                self.logger.error, "Error rolling back reservation: %s", e
            )
            return ReservationRollbackFailed(code="db_error", message=str(e))

    async def commit_reservation(
        self,
        reservation_id: int,
        actual_cost_usd: Optional[Decimal] = None,
        session: Optional[Any] = None,
    ) -> CommitReservationResult:
        """Commit a PENDING reservation, actually deducting capital from balance.

        This changes the reservation status from PENDING to COMMITTED and atomically
        deducts the amount from the trading_bankroll balance.

        Args:
            reservation_id: The ID of the reservation to commit
            actual_cost_usd: Actual cost if different from reserved (defaults to reserved amount)
            session: Optional database session

        Returns:
            CommitReservationResult describing the explicit outcome
        """
        self._log_best_effort(
            self.logger.info, f"Committing reservation {reservation_id}"
        )

        try:
            new_balance = await self.db.commit_capital_reservation(
                reservation_id=reservation_id,
                actual_cost_usd=actual_cost_usd,
                min_reserve=self.config.MIN_RESERVE_CAPITAL_USD,
                session=session,
            )

            if new_balance is not None:
                self._invalidate_cache()
                self._log_best_effort(
                    self.logger.info,
                    f"Successfully committed reservation {reservation_id}. "
                    f"New balance: ${new_balance:.2f}",
                )
                return ReservationCommitted(new_balance=new_balance)

            self._log_best_effort(
                self.logger.warning,
                f"Could not commit reservation {reservation_id} (may not be PENDING)",
            )
            return ReservationCommitFailed(
                code="precondition_failed",
                message=(
                    f"Could not commit reservation {reservation_id} "
                    "(may not be PENDING)"
                ),
            )

        except QueryError as e:
            self._log_best_effort(
                self.logger.error, "Error committing reservation: %s", e
            )
            return ReservationCommitFailed(code="db_error", message=str(e))

    async def book_revenue(
        self, amount_usd: Decimal, session: Optional[Any] = None
    ) -> RevenueResult:
        """Book revenue from a successful trade (e.g., SELL proceeds).

        This directly increments the bankroll balance. Used for recording
        income from trades.

        Args:
            amount_usd: Revenue amount in USD
            session: Optional database session

        Returns:
            RevenueResult describing the explicit outcome
        """
        self._log_best_effort(self.logger.info, f"Booking revenue of ${amount_usd:.2f}")

        try:
            new_balance = await self.db.book_revenue_atomic(
                amount_usd=amount_usd, session=session
            )

            if new_balance is not None:
                self._invalidate_cache()
                self._log_best_effort(
                    self.logger.info, f"Revenue booked. New balance: ${new_balance:.2f}"
                )
                return RevenueBooked(new_balance=new_balance)

            return RevenueBookingFailed(
                code="write_rejected",
                message="Revenue write returned no balance row",
            )

        except QueryError as e:
            self._log_best_effort(self.logger.error, "Error booking revenue: %s", e)
            return RevenueBookingFailed(code="db_error", message=str(e))

    # Legacy method - kept for backward compatibility but deprecated
    async def reserve_capital(
        self, amount_usd: Decimal, session: Optional[Any] = None
    ) -> bool:
        """DEPRECATED: Use reserve_capital_atomic with Two-Phase Protocol instead."""
        self._log_best_effort(
            self.logger.warning, "Using deprecated reserve_capital method"
        )
        # For backward compat, use a dummy prediction address
        result = await self.reserve_capital_atomic(
            amount_usd=amount_usd,
            prediction_pool_address="LEGACY_RESERVATION",
            session=session,
        )
        return isinstance(result, ReservationCreated)

    async def commit_trade_settlement(
        self, amount_usd: Decimal, session: Optional[Any] = None
    ) -> SettlementResult:
        """DEPRECATED: Use book_revenue for SELL proceeds, commit_reservation for BUY costs."""
        self._log_best_effort(
            self.logger.warning, "Using deprecated commit_trade_settlement method"
        )
        if amount_usd > 0:
            revenue_result = await self.book_revenue(amount_usd, session)
            if isinstance(revenue_result, RevenueBooked):
                return SettlementBooked(new_balance=revenue_result.new_balance)

            return SettlementFailed(
                code=revenue_result.code,
                message=revenue_result.message,
            )

        self._log_best_effort(
            self.logger.error,
            "Negative settlement without reservation - this shouldn't happen",
        )
        return SettlementFailed(
            code="non_positive_amount",
            message=(
                "Settlement amount must be positive when using the deprecated "
                "commit_trade_settlement wrapper"
            ),
        )
