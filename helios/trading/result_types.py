"""Discriminated result types for critical trading write operations."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, TypeAlias

ReservationRejectCode: TypeAlias = Literal[
    "insufficient_capital",
    "capital_snapshot_unavailable",
    "duplicate_pending_reservation",
    "db_error",
]
CommitFailureCode: TypeAlias = Literal["precondition_failed", "db_error"]
RollbackFailureCode: TypeAlias = Literal["not_pending", "db_error"]
RevenueFailureCode: TypeAlias = Literal["write_rejected", "db_error"]
SettlementFailureCode: TypeAlias = Literal[
    "non_positive_amount",
    "write_rejected",
    "db_error",
]
PositionExistsCode: TypeAlias = Literal[
    "duplicate_tx_sig",
    "active_position_conflict",
]
PositionFailureCode: TypeAlias = Literal["db_error", "invalid_exit_metadata"]


@dataclass(frozen=True, slots=True)
class ReservationCreated:
    """A pending capital reservation was created successfully."""

    reservation_id: int
    amount_usd: Decimal


@dataclass(frozen=True, slots=True)
class ReservationRejected:
    """A capital reservation was not created."""

    code: ReservationRejectCode
    message: str | None = None


ReservationResult: TypeAlias = ReservationCreated | ReservationRejected


@dataclass(frozen=True, slots=True)
class ReservationCommitted:
    """A pending reservation was committed and capital was deducted."""

    new_balance: Decimal


@dataclass(frozen=True, slots=True)
class ReservationCommitFailed:
    """A reservation commit did not succeed."""

    code: CommitFailureCode
    message: str | None = None


CommitReservationResult: TypeAlias = ReservationCommitted | ReservationCommitFailed


@dataclass(frozen=True, slots=True)
class ReservationRolledBack:
    """A pending reservation was rolled back successfully."""

    reservation_id: int


@dataclass(frozen=True, slots=True)
class ReservationRollbackFailed:
    """A reservation rollback did not succeed."""

    code: RollbackFailureCode
    message: str | None = None


RollbackReservationResult: TypeAlias = ReservationRolledBack | ReservationRollbackFailed


@dataclass(frozen=True, slots=True)
class RevenueBooked:
    """Revenue was recorded successfully."""

    new_balance: Decimal


@dataclass(frozen=True, slots=True)
class RevenueBookingFailed:
    """Revenue booking did not succeed."""

    code: RevenueFailureCode
    message: str | None = None


RevenueResult: TypeAlias = RevenueBooked | RevenueBookingFailed


@dataclass(frozen=True, slots=True)
class SettlementBooked:
    """A settlement write completed successfully."""

    new_balance: Decimal


@dataclass(frozen=True, slots=True)
class SettlementFailed:
    """A settlement write did not succeed."""

    code: SettlementFailureCode
    message: str | None = None


SettlementResult: TypeAlias = SettlementBooked | SettlementFailed


@dataclass(frozen=True, slots=True)
class PositionCreated:
    """An open position row was inserted successfully."""

    position_id: int


@dataclass(frozen=True, slots=True)
class PositionExists:
    """A position insert no-op'd due to an existing durable record or conflict."""

    code: PositionExistsCode
    message: str | None = None


@dataclass(frozen=True, slots=True)
class PositionCreateFailed:
    """A position insert failed before creating a durable open position."""

    code: PositionFailureCode
    message: str | None = None


PositionResult: TypeAlias = PositionCreated | PositionExists | PositionCreateFailed


__all__ = [
    "CommitReservationResult",
    "CommitFailureCode",
    "PositionCreated",
    "PositionCreateFailed",
    "PositionExists",
    "PositionExistsCode",
    "PositionFailureCode",
    "PositionResult",
    "ReservationCommitFailed",
    "ReservationCommitted",
    "ReservationCreated",
    "ReservationRejectCode",
    "ReservationRejected",
    "ReservationResult",
    "ReservationRollbackFailed",
    "ReservationRolledBack",
    "RevenueBooked",
    "RevenueBookingFailed",
    "RevenueFailureCode",
    "RevenueResult",
    "RollbackFailureCode",
    "RollbackReservationResult",
    "SettlementBooked",
    "SettlementFailed",
    "SettlementFailureCode",
    "SettlementResult",
]
