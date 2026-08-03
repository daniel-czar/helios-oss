"""Pure bankroll drift detector helpers for Phase B anomaly classification."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal, TypeAlias

from helios.database.trading import BankrollDriftRuntimeContext
from helios.trading.capital_reconciliation import BankrollReconciliationSnapshot


BankrollDriftState: TypeAlias = Literal[
    "healthy",
    "degraded",
    "transitional",
    "candidate",
    "anomalous",
]

ALL_BANKROLL_DRIFT_STATES: tuple[BankrollDriftState, ...] = (
    "healthy",
    "degraded",
    "transitional",
    "candidate",
    "anomalous",
)


@dataclass(frozen=True)
class BankrollDriftEvaluation:
    """Stateful detector result derived from the latest reconciliation interval."""

    state: BankrollDriftState
    reason: str | None
    breach_streak: int
    has_business_impact: bool
    confirmed_wallet_capital_mismatch_skip_delta: int
    pending_capital_reservation_count: int | None
    unreconciled_trade_intent_count: int | None
    unreconciled_maintenance_intent_count: int | None


def _is_drift_threshold_breached(
    *,
    snapshot: BankrollReconciliationSnapshot,
    abs_warn_usd: Decimal,
    ratio_warn: Decimal,
) -> bool:
    """Return whether the raw reconciliation snapshot breaches drift thresholds."""
    drift_usd = snapshot.drift_usd
    drift_ratio = snapshot.drift_ratio
    if drift_usd is None:
        return False
    if abs(drift_usd) >= abs_warn_usd:
        return True
    if drift_ratio is None:
        return False
    return abs(drift_ratio) >= ratio_warn


def evaluate_bankroll_drift(
    *,
    snapshot: BankrollReconciliationSnapshot,
    runtime_context: BankrollDriftRuntimeContext | None,
    confirmed_wallet_capital_mismatch_skip_delta: int,
    current_breach_streak: int,
    previous_state: BankrollDriftState | None,
    abs_warn_usd: Decimal,
    ratio_warn: Decimal,
    consecutive_breach_threshold: int,
    mismatch_skip_escalation_threshold: int,
) -> BankrollDriftEvaluation:
    """Classify the latest bankroll drift interval into an operator-facing state."""
    has_business_impact = confirmed_wallet_capital_mismatch_skip_delta > 0

    if snapshot.is_degraded:
        return BankrollDriftEvaluation(
            state="degraded",
            reason=snapshot.degraded_reason or "reconciliation_degraded",
            breach_streak=0,
            has_business_impact=has_business_impact,
            confirmed_wallet_capital_mismatch_skip_delta=(
                confirmed_wallet_capital_mismatch_skip_delta
            ),
            pending_capital_reservation_count=(
                runtime_context.pending_capital_reservation_count
                if runtime_context is not None
                else None
            ),
            unreconciled_trade_intent_count=(
                runtime_context.unreconciled_trade_intent_count
                if runtime_context is not None
                else None
            ),
            unreconciled_maintenance_intent_count=(
                runtime_context.unreconciled_maintenance_intent_count
                if runtime_context is not None
                else None
            ),
        )

    if runtime_context is None:
        return BankrollDriftEvaluation(
            state="degraded",
            reason="runtime_context_unavailable",
            breach_streak=0,
            has_business_impact=has_business_impact,
            confirmed_wallet_capital_mismatch_skip_delta=(
                confirmed_wallet_capital_mismatch_skip_delta
            ),
            pending_capital_reservation_count=None,
            unreconciled_trade_intent_count=None,
            unreconciled_maintenance_intent_count=None,
        )

    if (
        runtime_context.pending_capital_reservation_count > 0
        or runtime_context.unreconciled_trade_intent_count > 0
        or runtime_context.unreconciled_maintenance_intent_count > 0
    ):
        return BankrollDriftEvaluation(
            state="transitional",
            reason="unsettled_commitments_present",
            breach_streak=0,
            has_business_impact=has_business_impact,
            confirmed_wallet_capital_mismatch_skip_delta=(
                confirmed_wallet_capital_mismatch_skip_delta
            ),
            pending_capital_reservation_count=(
                runtime_context.pending_capital_reservation_count
            ),
            unreconciled_trade_intent_count=(
                runtime_context.unreconciled_trade_intent_count
            ),
            unreconciled_maintenance_intent_count=(
                runtime_context.unreconciled_maintenance_intent_count
            ),
        )

    is_drift_breached = _is_drift_threshold_breached(
        snapshot=snapshot,
        abs_warn_usd=abs_warn_usd,
        ratio_warn=ratio_warn,
    )
    if (
        confirmed_wallet_capital_mismatch_skip_delta
        >= mismatch_skip_escalation_threshold
    ):
        mismatch_breach_streak = current_breach_streak + 1 if is_drift_breached else 0
        mismatch_reason = (
            "confirmed_mismatch_impact_persisting"
            if previous_state == "anomalous"
            else "confirmed_mismatch_impact"
        )
        return BankrollDriftEvaluation(
            state="anomalous",
            reason=mismatch_reason,
            breach_streak=mismatch_breach_streak,
            has_business_impact=has_business_impact,
            confirmed_wallet_capital_mismatch_skip_delta=(
                confirmed_wallet_capital_mismatch_skip_delta
            ),
            pending_capital_reservation_count=(
                runtime_context.pending_capital_reservation_count
            ),
            unreconciled_trade_intent_count=(
                runtime_context.unreconciled_trade_intent_count
            ),
            unreconciled_maintenance_intent_count=(
                runtime_context.unreconciled_maintenance_intent_count
            ),
        )

    if is_drift_breached:
        next_breach_streak = current_breach_streak + 1
        if next_breach_streak >= consecutive_breach_threshold:
            drift_reason = (
                "sustained_drift_breach_persisting"
                if previous_state == "anomalous"
                else "sustained_drift_breach"
            )
            return BankrollDriftEvaluation(
                state="anomalous",
                reason=drift_reason,
                breach_streak=next_breach_streak,
                has_business_impact=has_business_impact,
                confirmed_wallet_capital_mismatch_skip_delta=(
                    confirmed_wallet_capital_mismatch_skip_delta
                ),
                pending_capital_reservation_count=(
                    runtime_context.pending_capital_reservation_count
                ),
                unreconciled_trade_intent_count=(
                    runtime_context.unreconciled_trade_intent_count
                ),
                unreconciled_maintenance_intent_count=(
                    runtime_context.unreconciled_maintenance_intent_count
                ),
            )

        return BankrollDriftEvaluation(
            state="candidate",
            reason="drift_threshold_breach",
            breach_streak=next_breach_streak,
            has_business_impact=has_business_impact,
            confirmed_wallet_capital_mismatch_skip_delta=(
                confirmed_wallet_capital_mismatch_skip_delta
            ),
            pending_capital_reservation_count=(
                runtime_context.pending_capital_reservation_count
            ),
            unreconciled_trade_intent_count=(
                runtime_context.unreconciled_trade_intent_count
            ),
            unreconciled_maintenance_intent_count=(
                runtime_context.unreconciled_maintenance_intent_count
            ),
        )

    return BankrollDriftEvaluation(
        state="healthy",
        reason="drift_cleared",
        breach_streak=0,
        has_business_impact=has_business_impact,
        confirmed_wallet_capital_mismatch_skip_delta=(
            confirmed_wallet_capital_mismatch_skip_delta
        ),
        pending_capital_reservation_count=(
            runtime_context.pending_capital_reservation_count
        ),
        unreconciled_trade_intent_count=(
            runtime_context.unreconciled_trade_intent_count
        ),
        unreconciled_maintenance_intent_count=(
            runtime_context.unreconciled_maintenance_intent_count
        ),
    )


def should_emit_bankroll_drift_warning(
    *,
    evaluation: BankrollDriftEvaluation,
    previous_state: BankrollDriftState | None,
    last_warning_at: datetime | None,
    now: datetime,
    cooldown_seconds: int,
) -> bool:
    """Return whether the worker should emit a warning for this interval."""
    if evaluation.state != "anomalous":
        return False
    if previous_state != "anomalous":
        return True
    if last_warning_at is None:
        return True
    elapsed_seconds = (now - last_warning_at).total_seconds()
    return elapsed_seconds >= cooldown_seconds
