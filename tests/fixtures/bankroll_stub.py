from __future__ import annotations

from decimal import Decimal
from typing import Any

from unittest.mock import MagicMock
from helios.trading.result_types import (
    ReservationCommitted,
    ReservationCreated,
    ReservationRolledBack,
)


class BankrollStub:
    """Test stub for the trading bankroll implementing the two-phase protocol.

    This stub:
    - Tracks an in-memory USD balance.
    - Creates typed reservation result objects from `reserve_capital_atomic`.
    - Optionally calls `dao.persist_capital_reservation(...)` to mirror legacy behavior.
    - Records commits and rollbacks for assertions.
    """

    def __init__(
        self, dao: MagicMock, cfg: Any, initial_balance: Decimal = Decimal("1000.0")
    ):
        self.dao = dao
        self.cfg = cfg
        self.balance = initial_balance
        self._next_reservation_id = 1
        self.commit_calls: list[tuple[int, Decimal | None]] = []
        self.rollback_calls: list[tuple[int, str | None]] = []

    async def get_available_capital(self) -> Decimal:
        return self.balance

    async def get_available_capital_with_reservations(self) -> Decimal:
        # Tests ignore pending reservations and just return the current balance.
        return self.balance

    async def reserve_capital_atomic(
        self,
        amount_usd: Decimal,
        prediction_pool_address: str,
        session: Any | None = None,
    ):
        reservation_id = self._next_reservation_id
        self._next_reservation_id += 1

        # Mirror persist_capital_reservation usage where available.
        if hasattr(self.dao, "persist_capital_reservation"):
            try:
                await self.dao.persist_capital_reservation(
                    session, prediction_pool_address, amount_usd
                )
            except TypeError:
                await self.dao.persist_capital_reservation(
                    session, prediction_pool_address
                )

        return ReservationCreated(
            reservation_id=reservation_id,
            amount_usd=amount_usd,
        )

    async def commit_reservation(
        self,
        reservation_id: int,
        actual_cost_usd: Decimal | None = None,
        session: Any | None = None,
    ) -> ReservationCommitted:
        self.commit_calls.append((reservation_id, actual_cost_usd))
        if actual_cost_usd is not None:
            self.balance -= actual_cost_usd
        return ReservationCommitted(new_balance=self.balance)

    async def rollback_reservation(
        self,
        reservation_id: int,
        notes: str | None = None,
        session: Any | None = None,
    ) -> ReservationRolledBack:
        self.rollback_calls.append((reservation_id, notes))
        return ReservationRolledBack(reservation_id=reservation_id)
