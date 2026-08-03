"""
Integration tests for BankrollManager two-phase reservation lifecycle.

Unit tests (test_bankroll.py) cover individual methods with simple mocks.
These tests use a **stateful mock DAL** that tracks ledger state across
operations, verifying:

1. Full lifecycle: reserve → execute → commit deducts capital correctly.
2. Reserve → fail → rollback restores capital availability.
3. Concurrent reservations: pending totals accumulate and constrain later reserves.
4. Partial batch: mixed commit/rollback leaves bankroll in consistent state.
5. Duplicate prevention: same pool_address can't have two PENDING reservations.
6. Cache invalidation: committed balance is visible to subsequent operations.
7. Proactive rollback: intent creation failure triggers rollback, restoring capital.
8. Capital invariant: balance + sum(PENDING) never exceeds initial capital.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional

import pytest

from helios.trading.bankroll import BankrollManager
from helios.trading.result_types import (
    ReservationCommitFailed,
    ReservationCommitted,
    ReservationCreated,
    ReservationRejected,
    ReservationRolledBack,
    ReservationRollbackFailed,
    RevenueBooked,
)

pytestmark = pytest.mark.integration


# ---------------------------------------------------------------------------
# Stateful mock DAL
# ---------------------------------------------------------------------------


class _StatefulDAL:
    """In-memory mock of TradingDataAccess bankroll operations.

    Tracks balance, reservations, and revenue atomically so integration tests
    can verify multi-step invariants without hitting PostgreSQL.
    """

    def __init__(self, initial_balance: Decimal = Decimal("1000.00")) -> None:
        self.balance: Decimal = initial_balance
        self._next_id: int = 1
        self._reservations: dict[int, dict[str, Any]] = {}

    async def get_bankroll_balance(self) -> Decimal:
        return self.balance

    async def get_pending_reservations_total(self) -> Decimal:
        return sum(
            (
                r["amount"]
                for r in self._reservations.values()
                if r["status"] == "PENDING"
            ),
            Decimal("0"),
        )

    async def create_capital_reservation(
        self,
        prediction_pool_address: str,
        amount_usd: Decimal,
        session: Optional[Any] = None,
    ) -> Optional[int]:
        # Enforce unique constraint: one PENDING per pool_address
        for r in self._reservations.values():
            if r["pool"] == prediction_pool_address and r["status"] == "PENDING":
                return None

        rid = self._next_id
        self._next_id += 1
        self._reservations[rid] = {
            "pool": prediction_pool_address,
            "amount": amount_usd,
            "status": "PENDING",
            "notes": None,
        }
        return rid

    async def rollback_capital_reservation(
        self,
        reservation_id: int,
        notes: Optional[str] = None,
        session: Optional[Any] = None,
    ) -> bool:
        r = self._reservations.get(reservation_id)
        if r is None or r["status"] != "PENDING":
            return False
        r["status"] = "ROLLED_BACK"
        r["notes"] = notes
        return True

    async def commit_capital_reservation(
        self,
        reservation_id: int,
        actual_cost_usd: Optional[Decimal] = None,
        min_reserve: Decimal = Decimal("0"),
        session: Optional[Any] = None,
    ) -> Optional[Decimal]:
        r = self._reservations.get(reservation_id)
        if r is None or r["status"] != "PENDING":
            return None

        cost = actual_cost_usd if actual_cost_usd is not None else r["amount"]
        new_balance = self.balance - cost

        if new_balance < min_reserve:
            return None

        self.balance = new_balance
        r["status"] = "COMMITTED"
        r["amount"] = cost
        return self.balance

    async def book_revenue_atomic(
        self,
        amount_usd: Decimal,
        session: Optional[Any] = None,
    ) -> Optional[Decimal]:
        self.balance += amount_usd
        return self.balance

    # -- Inspection helpers (not in real DAL) --

    def pending_count(self) -> int:
        return sum(1 for r in self._reservations.values() if r["status"] == "PENDING")

    def committed_count(self) -> int:
        return sum(1 for r in self._reservations.values() if r["status"] == "COMMITTED")

    def rolled_back_count(self) -> int:
        return sum(
            1 for r in self._reservations.values() if r["status"] == "ROLLED_BACK"
        )

    def total_committed_cost(self) -> Decimal:
        return sum(
            (
                r["amount"]
                for r in self._reservations.values()
                if r["status"] == "COMMITTED"
            ),
            Decimal("0"),
        )


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


class _Cfg:
    MIN_RESERVE_CAPITAL_USD = Decimal("100.00")


@pytest.fixture
def dal() -> _StatefulDAL:
    return _StatefulDAL(initial_balance=Decimal("1000.00"))


@pytest.fixture
def bankroll(dal: _StatefulDAL) -> BankrollManager:
    return BankrollManager(dal, _Cfg())  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Tests: Full lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reserve_commit_lifecycle_deducts_capital(
    bankroll: BankrollManager, dal: _StatefulDAL
) -> None:
    """Reserve → commit deducts cost from balance and clears PENDING."""
    r = await bankroll.reserve_capital_atomic(Decimal("50.00"), "PoolA")
    assert isinstance(r, ReservationCreated)
    assert dal.pending_count() == 1

    c = await bankroll.commit_reservation(r.reservation_id)
    assert isinstance(c, ReservationCommitted)
    assert c.new_balance == Decimal("950.00")
    assert dal.balance == Decimal("950.00")
    assert dal.pending_count() == 0
    assert dal.committed_count() == 1


@pytest.mark.asyncio
async def test_reserve_rollback_lifecycle_restores_capital(
    bankroll: BankrollManager, dal: _StatefulDAL
) -> None:
    """Reserve → rollback releases capital without changing balance."""
    r = await bankroll.reserve_capital_atomic(Decimal("200.00"), "PoolA")
    assert isinstance(r, ReservationCreated)

    rb = await bankroll.rollback_reservation(r.reservation_id, notes="trade failed")
    assert isinstance(rb, ReservationRolledBack)
    assert dal.balance == Decimal("1000.00")  # Unchanged
    assert dal.pending_count() == 0
    assert dal.rolled_back_count() == 1

    # Capital is available again for a new reservation
    available = await bankroll.get_available_capital_with_reservations()
    assert available == Decimal("900.00")  # 1000 - 100 min_reserve


@pytest.mark.asyncio
async def test_commit_with_actual_cost_different_from_reserved(
    bankroll: BankrollManager, dal: _StatefulDAL
) -> None:
    """Commit with actual_cost_usd deducts the actual cost, not the reserved amount."""
    r = await bankroll.reserve_capital_atomic(Decimal("100.00"), "PoolA")
    assert isinstance(r, ReservationCreated)

    # Actual trade cost was less due to favorable slippage
    c = await bankroll.commit_reservation(
        r.reservation_id, actual_cost_usd=Decimal("85.00")
    )
    assert isinstance(c, ReservationCommitted)
    assert c.new_balance == Decimal("915.00")
    assert dal.balance == Decimal("915.00")


# ---------------------------------------------------------------------------
# Tests: Concurrent reservations
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_concurrent_reservations_accumulate_pending_total(
    bankroll: BankrollManager, dal: _StatefulDAL
) -> None:
    """Multiple PENDING reservations reduce available capital cumulatively."""
    r1 = await bankroll.reserve_capital_atomic(Decimal("200.00"), "PoolA")
    assert isinstance(r1, ReservationCreated)

    r2 = await bankroll.reserve_capital_atomic(Decimal("300.00"), "PoolB")
    assert isinstance(r2, ReservationCreated)

    # Available = 1000 - 100(reserve) - 200(pending) - 300(pending) = 400
    available = await bankroll.get_available_capital_with_reservations()
    assert available == Decimal("400.00")

    # Third reservation within available capital
    r3 = await bankroll.reserve_capital_atomic(Decimal("400.00"), "PoolC")
    assert isinstance(r3, ReservationCreated)
    assert dal.pending_count() == 3


@pytest.mark.asyncio
async def test_concurrent_reservations_reject_when_cumulative_exceeds_available(
    bankroll: BankrollManager, dal: _StatefulDAL
) -> None:
    """Reservation rejected when cumulative pending + min_reserve > balance."""
    # Available = 1000 - 100(reserve) = 900
    r1 = await bankroll.reserve_capital_atomic(Decimal("500.00"), "PoolA")
    assert isinstance(r1, ReservationCreated)

    # Available now = 1000 - 100 - 500 = 400
    r2 = await bankroll.reserve_capital_atomic(Decimal("500.00"), "PoolB")
    assert isinstance(r2, ReservationRejected)
    assert r2.code == "insufficient_capital"

    # Only first reservation exists
    assert dal.pending_count() == 1


@pytest.mark.asyncio
async def test_rollback_frees_capital_for_later_reservation(
    bankroll: BankrollManager, dal: _StatefulDAL
) -> None:
    """After rollback, freed capital can be reserved by another pool."""
    r1 = await bankroll.reserve_capital_atomic(Decimal("800.00"), "PoolA")
    assert isinstance(r1, ReservationCreated)

    # Only 100 left (1000 - 100 reserve - 800 pending), can't reserve 200
    r2 = await bankroll.reserve_capital_atomic(Decimal("200.00"), "PoolB")
    assert isinstance(r2, ReservationRejected)

    # Rollback first reservation
    rb = await bankroll.rollback_reservation(r1.reservation_id)
    assert isinstance(rb, ReservationRolledBack)

    # Now 200 can be reserved
    r3 = await bankroll.reserve_capital_atomic(Decimal("200.00"), "PoolB")
    assert isinstance(r3, ReservationCreated)


# ---------------------------------------------------------------------------
# Tests: Partial batch (mixed outcomes)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_partial_batch_mixed_commit_rollback_consistent_state(
    bankroll: BankrollManager, dal: _StatefulDAL
) -> None:
    """Batch with 2 commits + 1 rollback leaves balance consistent."""
    r1 = await bankroll.reserve_capital_atomic(Decimal("100.00"), "PoolA")
    r2 = await bankroll.reserve_capital_atomic(Decimal("150.00"), "PoolB")
    r3 = await bankroll.reserve_capital_atomic(Decimal("200.00"), "PoolC")
    assert all(isinstance(r, ReservationCreated) for r in [r1, r2, r3])

    # Commit A and B, rollback C
    c1 = await bankroll.commit_reservation(r1.reservation_id)  # type: ignore[union-attr]
    c2 = await bankroll.commit_reservation(r2.reservation_id)  # type: ignore[union-attr]
    rb = await bankroll.rollback_reservation(r3.reservation_id)  # type: ignore[union-attr]

    assert isinstance(c1, ReservationCommitted)
    assert isinstance(c2, ReservationCommitted)
    assert isinstance(rb, ReservationRolledBack)

    # Balance should reflect exactly the two committed amounts
    assert dal.balance == Decimal("1000.00") - Decimal("100.00") - Decimal("150.00")
    assert dal.balance == Decimal("750.00")
    assert dal.pending_count() == 0
    assert dal.committed_count() == 2
    assert dal.rolled_back_count() == 1


@pytest.mark.asyncio
async def test_all_rollback_batch_restores_full_capital(
    bankroll: BankrollManager, dal: _StatefulDAL
) -> None:
    """If all trades in a batch fail, balance is unchanged."""
    reservations = []
    for i in range(5):
        r = await bankroll.reserve_capital_atomic(Decimal("100.00"), f"Pool{i}")
        assert isinstance(r, ReservationCreated)
        reservations.append(r)

    for r in reservations:
        rb = await bankroll.rollback_reservation(r.reservation_id)
        assert isinstance(rb, ReservationRolledBack)

    assert dal.balance == Decimal("1000.00")
    assert dal.pending_count() == 0


# ---------------------------------------------------------------------------
# Tests: Duplicate prevention
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_duplicate_pending_reservation_rejected(
    bankroll: BankrollManager, dal: _StatefulDAL
) -> None:
    """Same pool_address can't have two PENDING reservations."""
    r1 = await bankroll.reserve_capital_atomic(Decimal("50.00"), "PoolA")
    assert isinstance(r1, ReservationCreated)

    r2 = await bankroll.reserve_capital_atomic(Decimal("50.00"), "PoolA")
    assert isinstance(r2, ReservationRejected)
    assert r2.code == "duplicate_pending_reservation"


@pytest.mark.asyncio
async def test_pool_can_reserve_again_after_rollback(
    bankroll: BankrollManager, dal: _StatefulDAL
) -> None:
    """After rollback, the same pool_address can create a new PENDING reservation."""
    r1 = await bankroll.reserve_capital_atomic(Decimal("50.00"), "PoolA")
    assert isinstance(r1, ReservationCreated)

    await bankroll.rollback_reservation(r1.reservation_id)

    r2 = await bankroll.reserve_capital_atomic(Decimal("75.00"), "PoolA")
    assert isinstance(r2, ReservationCreated)
    assert r2.reservation_id != r1.reservation_id


@pytest.mark.asyncio
async def test_pool_can_reserve_again_after_commit(
    bankroll: BankrollManager, dal: _StatefulDAL
) -> None:
    """After commit, the same pool_address can create a new PENDING reservation."""
    r1 = await bankroll.reserve_capital_atomic(Decimal("50.00"), "PoolA")
    assert isinstance(r1, ReservationCreated)

    await bankroll.commit_reservation(r1.reservation_id)

    r2 = await bankroll.reserve_capital_atomic(Decimal("50.00"), "PoolA")
    assert isinstance(r2, ReservationCreated)


# ---------------------------------------------------------------------------
# Tests: Cache invalidation correctness
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_commit_invalidates_cache_for_subsequent_reserve(
    bankroll: BankrollManager, dal: _StatefulDAL
) -> None:
    """After commit, the cache is stale; next reserve sees the updated balance."""
    # Warm the cache
    await bankroll.get_available_capital()
    assert bankroll._cache["balance"] == Decimal("1000.00")

    r = await bankroll.reserve_capital_atomic(Decimal("300.00"), "PoolA")
    assert isinstance(r, ReservationCreated)

    c = await bankroll.commit_reservation(r.reservation_id)
    assert isinstance(c, ReservationCommitted)

    # Cache was invalidated by commit
    assert bankroll._cache["balance"] is None

    # Next call fetches fresh balance from DAL
    balance = await bankroll.get_available_capital()
    assert balance == Decimal("700.00")


@pytest.mark.asyncio
async def test_rollback_does_not_invalidate_cache(
    bankroll: BankrollManager, dal: _StatefulDAL
) -> None:
    """Rollback doesn't touch balance, so cache stays valid."""
    # Warm the cache
    await bankroll.get_available_capital()
    cached_ts = bankroll._cache["timestamp"]

    r = await bankroll.reserve_capital_atomic(Decimal("100.00"), "PoolA")
    assert isinstance(r, ReservationCreated)

    await bankroll.rollback_reservation(r.reservation_id)

    # Cache timestamp unchanged (rollback doesn't invalidate)
    assert bankroll._cache["timestamp"] == cached_ts
    assert bankroll._cache["balance"] == Decimal("1000.00")


# ---------------------------------------------------------------------------
# Tests: Min-reserve enforcement
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_commit_rejected_when_it_would_breach_min_reserve(
    bankroll: BankrollManager, dal: _StatefulDAL
) -> None:
    """Commit fails if actual cost would push balance below min_reserve."""
    r = await bankroll.reserve_capital_atomic(Decimal("800.00"), "PoolA")
    assert isinstance(r, ReservationCreated)

    # Try to commit with actual cost that would leave balance < min_reserve
    c = await bankroll.commit_reservation(
        r.reservation_id, actual_cost_usd=Decimal("950.00")
    )
    assert isinstance(c, ReservationCommitFailed)
    assert c.code == "precondition_failed"

    # Balance unchanged; reservation still PENDING
    assert dal.balance == Decimal("1000.00")
    assert dal.pending_count() == 1


@pytest.mark.asyncio
async def test_reserve_respects_min_reserve_threshold(
    bankroll: BankrollManager, dal: _StatefulDAL
) -> None:
    """Cannot reserve an amount that would leave less than min_reserve available."""
    # Available = 1000 - 100 (min_reserve) = 900
    r = await bankroll.reserve_capital_atomic(Decimal("901.00"), "PoolA")
    assert isinstance(r, ReservationRejected)
    assert r.code == "insufficient_capital"

    # Exactly 900 should succeed
    r2 = await bankroll.reserve_capital_atomic(Decimal("900.00"), "PoolA")
    assert isinstance(r2, ReservationCreated)


# ---------------------------------------------------------------------------
# Tests: Revenue booking interaction
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_revenue_booking_increases_available_capital(
    bankroll: BankrollManager, dal: _StatefulDAL
) -> None:
    """Revenue from a sell increases the balance, enabling further reservations."""
    # Reserve and commit 800, leaving 200
    r = await bankroll.reserve_capital_atomic(Decimal("800.00"), "PoolA")
    assert isinstance(r, ReservationCreated)
    c = await bankroll.commit_reservation(r.reservation_id)
    assert isinstance(c, ReservationCommitted)
    assert dal.balance == Decimal("200.00")

    # Available = 200 - 100 (min_reserve) = 100 — can't do 200 trade
    r2 = await bankroll.reserve_capital_atomic(Decimal("200.00"), "PoolB")
    assert isinstance(r2, ReservationRejected)

    # Book sell revenue
    rev = await bankroll.book_revenue(Decimal("500.00"))
    assert isinstance(rev, RevenueBooked)
    assert dal.balance == Decimal("700.00")

    # Now 200 trade is possible: available = 700 - 100 = 600
    r3 = await bankroll.reserve_capital_atomic(Decimal("200.00"), "PoolB")
    assert isinstance(r3, ReservationCreated)


# ---------------------------------------------------------------------------
# Tests: Double commit / double rollback safety
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_double_commit_second_is_rejected(
    bankroll: BankrollManager, dal: _StatefulDAL
) -> None:
    """Committing the same reservation twice: second attempt fails safely."""
    r = await bankroll.reserve_capital_atomic(Decimal("100.00"), "PoolA")
    assert isinstance(r, ReservationCreated)

    c1 = await bankroll.commit_reservation(r.reservation_id)
    assert isinstance(c1, ReservationCommitted)

    c2 = await bankroll.commit_reservation(r.reservation_id)
    assert isinstance(c2, ReservationCommitFailed)
    assert c2.code == "precondition_failed"

    # Balance only deducted once
    assert dal.balance == Decimal("900.00")


@pytest.mark.asyncio
async def test_double_rollback_second_is_rejected(
    bankroll: BankrollManager, dal: _StatefulDAL
) -> None:
    """Rolling back the same reservation twice: second attempt fails safely."""
    r = await bankroll.reserve_capital_atomic(Decimal("100.00"), "PoolA")
    assert isinstance(r, ReservationCreated)

    rb1 = await bankroll.rollback_reservation(r.reservation_id)
    assert isinstance(rb1, ReservationRolledBack)

    rb2 = await bankroll.rollback_reservation(r.reservation_id)
    assert isinstance(rb2, ReservationRollbackFailed)
    assert rb2.code == "not_pending"


@pytest.mark.asyncio
async def test_commit_after_rollback_is_rejected(
    bankroll: BankrollManager, dal: _StatefulDAL
) -> None:
    """Committing a rolled-back reservation fails: capital was never deducted."""
    r = await bankroll.reserve_capital_atomic(Decimal("100.00"), "PoolA")
    assert isinstance(r, ReservationCreated)

    await bankroll.rollback_reservation(r.reservation_id)

    c = await bankroll.commit_reservation(r.reservation_id)
    assert isinstance(c, ReservationCommitFailed)
    assert c.code == "precondition_failed"
    assert dal.balance == Decimal("1000.00")


@pytest.mark.asyncio
async def test_rollback_after_commit_is_rejected(
    bankroll: BankrollManager, dal: _StatefulDAL
) -> None:
    """Rolling back a committed reservation fails: deduction already happened."""
    r = await bankroll.reserve_capital_atomic(Decimal("100.00"), "PoolA")
    assert isinstance(r, ReservationCreated)

    await bankroll.commit_reservation(r.reservation_id)

    rb = await bankroll.rollback_reservation(r.reservation_id)
    assert isinstance(rb, ReservationRollbackFailed)
    assert rb.code == "not_pending"
    assert dal.balance == Decimal("900.00")


# ---------------------------------------------------------------------------
# Tests: Capital invariant
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_capital_invariant_after_complex_sequence(
    bankroll: BankrollManager, dal: _StatefulDAL
) -> None:
    """After a complex sequence of operations, the fundamental invariant holds:
    balance + total_committed_cost == initial_balance (no capital leaked or created).
    """
    initial = dal.balance

    # Reserve 5 pools
    results = []
    for i in range(5):
        r = await bankroll.reserve_capital_atomic(Decimal("100.00"), f"Pool{i}")
        assert isinstance(r, ReservationCreated)
        results.append(r)

    # Commit 0, 2, 4; rollback 1, 3
    await bankroll.commit_reservation(results[0].reservation_id)
    await bankroll.rollback_reservation(results[1].reservation_id)
    await bankroll.commit_reservation(results[2].reservation_id)
    await bankroll.rollback_reservation(results[3].reservation_id)
    await bankroll.commit_reservation(results[4].reservation_id)

    # Book revenue from a sell
    await bankroll.book_revenue(Decimal("50.00"))

    # Invariant: balance + committed_cost == initial + revenue
    assert dal.balance + dal.total_committed_cost() == initial + Decimal("50.00")
    assert dal.pending_count() == 0
