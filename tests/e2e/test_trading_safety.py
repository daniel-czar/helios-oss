"""
Safety-focused integration tests for the Trading Service.

These tests are deterministic and avoid external dependencies (RPC/Jupiter/DB).
They validate critical safety contracts in the current architecture:
- Capital reservation respects minimum reserve + pending reservations
- Decision engine fails closed when at/below reserve
- Trade execution failures roll back reservations (refund capital path)
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest

from helios.config import AppConfig
from helios.database.trading import TradingDataAccess
from helios.trading.bankroll import BankrollManager
from helios.trading.engine import DecisionAndRiskEngine
from helios.trading.result_types import (
    ReservationCreated,
    ReservationRejected,
    ReservationRolledBack,
)


@dataclass
class _InMemoryReservationLedger:
    balance_usd: Decimal
    pending: dict[str, Decimal]
    next_id: int = 1


class _InMemoryTradingDal:
    """Minimal async DAL implementing the BankrollManager contract."""

    def __init__(self, ledger: _InMemoryReservationLedger) -> None:
        self._ledger = ledger
        self._lock = asyncio.Lock()
        self._pending_total_calls = 0
        self._first_reservation_created = asyncio.Event()
        self._id_to_pool: dict[int, str] = {}

    async def get_bankroll_balance(self) -> Optional[Decimal]:
        return self._ledger.balance_usd

    async def get_pending_reservations_total(self) -> Decimal:
        self._pending_total_calls += 1
        if self._pending_total_calls == 2:
            await self._first_reservation_created.wait()
        return sum(self._ledger.pending.values(), start=Decimal("0"))

    async def create_capital_reservation(
        self,
        *,
        prediction_pool_address: str,
        amount_usd: Decimal,
        session: Optional[Any] = None,
    ) -> Optional[int]:
        async with self._lock:
            if prediction_pool_address in self._ledger.pending:
                return None
            reservation_id = self._ledger.next_id
            self._ledger.next_id += 1
            self._ledger.pending[prediction_pool_address] = amount_usd
            self._id_to_pool[reservation_id] = prediction_pool_address
            if reservation_id == 1:
                self._first_reservation_created.set()
            return reservation_id

    async def rollback_capital_reservation(
        self,
        *,
        reservation_id: int,
        notes: Optional[str] = None,
        session: Optional[Any] = None,
    ) -> bool:
        async with self._lock:
            pool = self._id_to_pool.get(reservation_id)
            if not pool:
                return False
            self._ledger.pending.pop(pool, None)
            return True

    async def commit_capital_reservation(
        self,
        *,
        reservation_id: int,
        actual_cost_usd: Optional[Decimal],
        min_reserve: Decimal,
        session: Optional[Any] = None,
    ) -> Optional[Decimal]:
        return None

    async def book_revenue_atomic(
        self, *, amount_usd: Decimal, session: Optional[Any] = None
    ) -> Optional[Decimal]:
        return None


@pytest.fixture
def safety_config(mock_app_config: Any) -> AppConfig:
    """AppConfig tuned for deterministic safety checks."""
    mock_app_config.MIN_RESERVE_CAPITAL_USD = Decimal("100")
    mock_app_config.MIN_TRADE_SIZE_USD = Decimal("10")
    mock_app_config.TRADING_DRY_RUN = False
    mock_app_config.ENABLE_SOL_INPUT = False
    return mock_app_config


class TestTradingSafety:
    @pytest.mark.e2e
    @pytest.mark.asyncio
    async def test_concurrency_safety_prevents_overspending(
        self, safety_config: AppConfig
    ) -> None:
        """Concurrent reservations see pending totals and do not oversubscribe usable capital."""
        ledger = _InMemoryReservationLedger(balance_usd=Decimal("200"), pending={})
        dal = _InMemoryTradingDal(ledger)
        bankroll = BankrollManager(dal, safety_config)  # type: ignore[arg-type]

        # balance=200, reserve=100 => usable=100; first reserves 60, second should fail.
        t1 = asyncio.create_task(
            bankroll.reserve_capital_atomic(Decimal("60"), prediction_pool_address="P1")
        )
        t2 = asyncio.create_task(
            bankroll.reserve_capital_atomic(Decimal("60"), prediction_pool_address="P2")
        )
        r1, r2 = await asyncio.gather(t1, t2)

        successes = [r for r in (r1, r2) if isinstance(r, ReservationCreated)]
        failures = [r for r in (r1, r2) if isinstance(r, ReservationRejected)]

        assert len(successes) == 1
        assert len(failures) == 1
        assert sum(ledger.pending.values(), start=Decimal("0")) == Decimal("60")

    @pytest.mark.e2e
    @pytest.mark.asyncio
    async def test_minimum_reserve_is_strictly_enforced(
        self, safety_config: AppConfig
    ) -> None:
        """Decision engine rejects when bankroll is at/below reserve (fail-closed)."""
        bankroll = MagicMock(spec=BankrollManager)
        bankroll.get_available_capital = AsyncMock(return_value=Decimal("100"))

        trading_db = MagicMock(spec=TradingDataAccess)
        engine = DecisionAndRiskEngine(trading_db, bankroll, safety_config)

        decision = await engine.should_buy(
            {
                "pool_address": "P",
                "main_token_address": "TOKEN",
                "buy_prediction_set": [1],
                "buy_probability": 0.99,
            }
        )

        assert decision.should_buy is False
        assert decision.reason == "below_reserve_capital"

    @pytest.mark.e2e
    @pytest.mark.asyncio
    async def test_trade_failure_correctly_refunds_capital(
        self, safety_config: AppConfig
    ) -> None:
        """Rolling back a reservation restores available capital (Two-Phase Protocol)."""
        ledger = _InMemoryReservationLedger(balance_usd=Decimal("200"), pending={})
        dal = _InMemoryTradingDal(ledger)
        bankroll = BankrollManager(dal, safety_config)  # type: ignore[arg-type]

        reservation = await bankroll.reserve_capital_atomic(
            Decimal("50"), prediction_pool_address="P1"
        )
        assert reservation == ReservationCreated(
            reservation_id=1,
            amount_usd=Decimal("50"),
        )
        assert await bankroll.get_available_capital_with_reservations() == Decimal("50")

        assert await bankroll.rollback_reservation(
            reservation_id=1,
            notes="EXEC_FAILED",
        ) == ReservationRolledBack(reservation_id=1)
        assert await bankroll.get_available_capital_with_reservations() == Decimal(
            "100"
        )
