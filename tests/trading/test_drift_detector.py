"""Unit tests for the pure Phase B bankroll drift detector helpers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from helios.database.trading import BankrollDriftRuntimeContext
from helios.trading.capital_reconciliation import BankrollReconciliationSnapshot
from helios.trading.drift_detector import (
    evaluate_bankroll_drift,
    should_emit_bankroll_drift_warning,
)


def _runtime_context(
    *,
    pending: int = 0,
    trade: int = 0,
    maintenance: int = 0,
) -> BankrollDriftRuntimeContext:
    return BankrollDriftRuntimeContext(
        pending_capital_reservation_count=pending,
        unreconciled_trade_intent_count=trade,
        unreconciled_maintenance_intent_count=maintenance,
    )


def _snapshot(
    *,
    drift_usd: Decimal | None,
    drift_ratio: Decimal | None,
    degraded_reason: str | None = None,
) -> BankrollReconciliationSnapshot:
    return BankrollReconciliationSnapshot(
        collected_at=datetime(2026, 4, 20, 12, 0, tzinfo=timezone.utc),
        ledger_bankroll_usd=Decimal("120"),
        wallet_breakdown=None,
        drift_usd=drift_usd,
        drift_ratio=drift_ratio,
        degraded_reason=degraded_reason,
    )


def test_evaluate_bankroll_drift_returns_degraded_for_snapshot_degradation() -> None:
    evaluation = evaluate_bankroll_drift(
        snapshot=_snapshot(
            drift_usd=None,
            drift_ratio=None,
            degraded_reason="wallet_snapshot_unavailable:test",
        ),
        runtime_context=_runtime_context(),
        confirmed_wallet_capital_mismatch_skip_delta=1,
        current_breach_streak=2,
        previous_state="candidate",
        abs_warn_usd=Decimal("10"),
        ratio_warn=Decimal("0.1"),
        consecutive_breach_threshold=3,
        mismatch_skip_escalation_threshold=1,
    )

    assert evaluation.state == "degraded"
    assert evaluation.reason == "wallet_snapshot_unavailable:test"
    assert evaluation.breach_streak == 0
    assert evaluation.has_business_impact is True


def test_evaluate_bankroll_drift_returns_transitional_for_unsettled_commitments() -> (
    None
):
    evaluation = evaluate_bankroll_drift(
        snapshot=_snapshot(
            drift_usd=Decimal("25"),
            drift_ratio=Decimal("0.2"),
        ),
        runtime_context=_runtime_context(pending=1),
        confirmed_wallet_capital_mismatch_skip_delta=0,
        current_breach_streak=2,
        previous_state="candidate",
        abs_warn_usd=Decimal("10"),
        ratio_warn=Decimal("0.1"),
        consecutive_breach_threshold=3,
        mismatch_skip_escalation_threshold=1,
    )

    assert evaluation.state == "transitional"
    assert evaluation.reason == "unsettled_commitments_present"
    assert evaluation.breach_streak == 0


def test_evaluate_bankroll_drift_returns_candidate_before_sustained_threshold() -> None:
    evaluation = evaluate_bankroll_drift(
        snapshot=_snapshot(
            drift_usd=Decimal("15"),
            drift_ratio=Decimal("0.2"),
        ),
        runtime_context=_runtime_context(),
        confirmed_wallet_capital_mismatch_skip_delta=0,
        current_breach_streak=1,
        previous_state="candidate",
        abs_warn_usd=Decimal("10"),
        ratio_warn=Decimal("0.1"),
        consecutive_breach_threshold=3,
        mismatch_skip_escalation_threshold=1,
    )

    assert evaluation.state == "candidate"
    assert evaluation.reason == "drift_threshold_breach"
    assert evaluation.breach_streak == 2


def test_evaluate_bankroll_drift_returns_anomalous_for_sustained_breach() -> None:
    evaluation = evaluate_bankroll_drift(
        snapshot=_snapshot(
            drift_usd=Decimal("15"),
            drift_ratio=Decimal("0.2"),
        ),
        runtime_context=_runtime_context(),
        confirmed_wallet_capital_mismatch_skip_delta=0,
        current_breach_streak=2,
        previous_state="candidate",
        abs_warn_usd=Decimal("10"),
        ratio_warn=Decimal("0.1"),
        consecutive_breach_threshold=3,
        mismatch_skip_escalation_threshold=1,
    )

    assert evaluation.state == "anomalous"
    assert evaluation.reason == "sustained_drift_breach"
    assert evaluation.breach_streak == 3


def test_evaluate_bankroll_drift_short_circuits_for_confirmed_mismatch_impact() -> None:
    evaluation = evaluate_bankroll_drift(
        snapshot=_snapshot(
            drift_usd=Decimal("0"),
            drift_ratio=Decimal("0"),
        ),
        runtime_context=_runtime_context(),
        confirmed_wallet_capital_mismatch_skip_delta=2,
        current_breach_streak=0,
        previous_state=None,
        abs_warn_usd=Decimal("10"),
        ratio_warn=Decimal("0.1"),
        consecutive_breach_threshold=3,
        mismatch_skip_escalation_threshold=2,
    )

    assert evaluation.state == "anomalous"
    assert evaluation.reason == "confirmed_mismatch_impact"
    assert evaluation.breach_streak == 0
    assert evaluation.has_business_impact is True


def test_mismatch_only_anomaly_does_not_advance_raw_drift_breach_streak() -> None:
    mismatch_evaluation = evaluate_bankroll_drift(
        snapshot=_snapshot(
            drift_usd=Decimal("0"),
            drift_ratio=Decimal("0"),
        ),
        runtime_context=_runtime_context(),
        confirmed_wallet_capital_mismatch_skip_delta=1,
        current_breach_streak=0,
        previous_state=None,
        abs_warn_usd=Decimal("10"),
        ratio_warn=Decimal("0.1"),
        consecutive_breach_threshold=3,
        mismatch_skip_escalation_threshold=1,
    )

    first_raw_drift_evaluation = evaluate_bankroll_drift(
        snapshot=_snapshot(
            drift_usd=Decimal("15"),
            drift_ratio=Decimal("0.2"),
        ),
        runtime_context=_runtime_context(),
        confirmed_wallet_capital_mismatch_skip_delta=0,
        current_breach_streak=mismatch_evaluation.breach_streak,
        previous_state=mismatch_evaluation.state,
        abs_warn_usd=Decimal("10"),
        ratio_warn=Decimal("0.1"),
        consecutive_breach_threshold=3,
        mismatch_skip_escalation_threshold=1,
    )

    second_raw_drift_evaluation = evaluate_bankroll_drift(
        snapshot=_snapshot(
            drift_usd=Decimal("15"),
            drift_ratio=Decimal("0.2"),
        ),
        runtime_context=_runtime_context(),
        confirmed_wallet_capital_mismatch_skip_delta=0,
        current_breach_streak=first_raw_drift_evaluation.breach_streak,
        previous_state=first_raw_drift_evaluation.state,
        abs_warn_usd=Decimal("10"),
        ratio_warn=Decimal("0.1"),
        consecutive_breach_threshold=3,
        mismatch_skip_escalation_threshold=1,
    )

    third_raw_drift_evaluation = evaluate_bankroll_drift(
        snapshot=_snapshot(
            drift_usd=Decimal("15"),
            drift_ratio=Decimal("0.2"),
        ),
        runtime_context=_runtime_context(),
        confirmed_wallet_capital_mismatch_skip_delta=0,
        current_breach_streak=second_raw_drift_evaluation.breach_streak,
        previous_state=second_raw_drift_evaluation.state,
        abs_warn_usd=Decimal("10"),
        ratio_warn=Decimal("0.1"),
        consecutive_breach_threshold=3,
        mismatch_skip_escalation_threshold=1,
    )

    assert mismatch_evaluation.state == "anomalous"
    assert mismatch_evaluation.breach_streak == 0
    assert first_raw_drift_evaluation.state == "candidate"
    assert first_raw_drift_evaluation.breach_streak == 1
    assert second_raw_drift_evaluation.state == "candidate"
    assert second_raw_drift_evaluation.breach_streak == 2
    assert third_raw_drift_evaluation.state == "anomalous"
    assert third_raw_drift_evaluation.reason == "sustained_drift_breach"
    assert third_raw_drift_evaluation.breach_streak == 3


def test_evaluate_bankroll_drift_returns_healthy_when_drift_clears() -> None:
    evaluation = evaluate_bankroll_drift(
        snapshot=_snapshot(
            drift_usd=Decimal("2"),
            drift_ratio=Decimal("0.01"),
        ),
        runtime_context=_runtime_context(),
        confirmed_wallet_capital_mismatch_skip_delta=0,
        current_breach_streak=4,
        previous_state="anomalous",
        abs_warn_usd=Decimal("10"),
        ratio_warn=Decimal("0.1"),
        consecutive_breach_threshold=3,
        mismatch_skip_escalation_threshold=1,
    )

    assert evaluation.state == "healthy"
    assert evaluation.reason == "drift_cleared"
    assert evaluation.breach_streak == 0


def test_should_emit_bankroll_drift_warning_respects_reentry_and_cooldown() -> None:
    evaluation = evaluate_bankroll_drift(
        snapshot=_snapshot(
            drift_usd=Decimal("15"),
            drift_ratio=Decimal("0.2"),
        ),
        runtime_context=_runtime_context(),
        confirmed_wallet_capital_mismatch_skip_delta=0,
        current_breach_streak=2,
        previous_state="candidate",
        abs_warn_usd=Decimal("10"),
        ratio_warn=Decimal("0.1"),
        consecutive_breach_threshold=3,
        mismatch_skip_escalation_threshold=1,
    )
    now = datetime(2026, 4, 20, 12, 0, tzinfo=timezone.utc)

    assert (
        should_emit_bankroll_drift_warning(
            evaluation=evaluation,
            previous_state="candidate",
            last_warning_at=now,
            now=now,
            cooldown_seconds=1800,
        )
        is True
    )
    assert (
        should_emit_bankroll_drift_warning(
            evaluation=evaluation,
            previous_state="anomalous",
            last_warning_at=now,
            now=now + timedelta(seconds=60),
            cooldown_seconds=1800,
        )
        is False
    )
    assert (
        should_emit_bankroll_drift_warning(
            evaluation=evaluation,
            previous_state="anomalous",
            last_warning_at=now,
            now=now + timedelta(seconds=1800),
            cooldown_seconds=1800,
        )
        is True
    )
