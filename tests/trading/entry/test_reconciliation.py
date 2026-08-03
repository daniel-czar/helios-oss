"""Unit tests for `helios.trading.entry.reconciliation.ReconciliationHandler`."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import pytest

from helios.config import AppConfig
from helios.constants import (
    USDC_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
    USDT_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)
from helios.database.core import DbCore
from helios.database.exceptions import QueryError
from helios.database.trading import TradingDataAccess
from helios.trading.bankroll import BankrollManager
from helios.trading.entry.reconciliation import ReconciliationHandler
from helios.trading.logger import ExecutedTradesLogger
from helios.trading.metrics import TradingMetricsManager
from helios.trading.recovery.manager import BuyReconstructionResult, RecoveryManager
from helios.trading.registry import OpenPositionRegistry
from helios.trading.result_types import (
    PositionCreateFailed,
    PositionCreated,
    PositionExists,
    ReservationCommitFailed,
    ReservationCommitted,
    ReservationRolledBack,
)


def _async_cm(session: Any) -> MagicMock:
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=None)
    return cm


class _recording_async_cm:
    def __init__(self, session: Any) -> None:
        self.session = session
        self.exit_args: tuple[Any, Any, Any] | None = None

    async def __aenter__(self) -> Any:
        return self.session

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self.exit_args = (exc_type, exc, tb)
        return False


@dataclass(frozen=True)
class Harness:
    handler: ReconciliationHandler
    db_core: DbCore
    session: Any
    db: TradingDataAccess
    bankroll: BankrollManager
    registry: OpenPositionRegistry
    trade_logger: ExecutedTradesLogger
    metrics: TradingMetricsManager
    recovery: RecoveryManager


@pytest.fixture
def harness(mocker, mock_app_config: AppConfig) -> Harness:
    """Build a ReconciliationHandler with autospecced dependencies and patched DAL."""
    db_core = create_autospec(DbCore, instance=True, spec_set=True)
    session = MagicMock()
    # C2 hardening: reconcile_batch issues per-row SAVEPOINT/RELEASE/ROLLBACK
    # SQL directly against the session, so the test session must be awaitable.
    # Tests that need to assert savepoint behavior override this with a
    # tighter side_effect/spec.
    session.execute = AsyncMock(return_value=None)
    db_core.transaction_session.return_value = _async_cm(session)

    db = create_autospec(TradingDataAccess, instance=True, spec_set=True)
    db.update_security_result = AsyncMock(return_value=None)
    db.mark_prediction_blocked = AsyncMock(return_value=None)
    db.clear_claims_and_mark_processed = AsyncMock(return_value=None)
    db.clear_claims_and_mark_failed = AsyncMock(return_value=None)
    db.set_pipeline_boost_flag = AsyncMock(return_value=None)
    mocker.patch(
        "helios.trading.entry.reconciliation.TradingDataAccess", return_value=db
    )

    bankroll = create_autospec(BankrollManager, instance=True, spec_set=True)
    bankroll.commit_reservation = AsyncMock(
        return_value=ReservationCommitted(new_balance=Decimal("900.00"))
    )
    bankroll.rollback_reservation = AsyncMock(
        return_value=ReservationRolledBack(reservation_id=123)
    )

    registry = create_autospec(OpenPositionRegistry, instance=True, spec_set=True)
    registry.create_position = AsyncMock(return_value=PositionCreated(position_id=123))

    trade_logger = create_autospec(ExecutedTradesLogger, instance=True, spec_set=True)
    trade_logger.log_buy = AsyncMock(return_value=None)
    # Default to fee-exclusive cost (== reserved) so tests that don't care
    # about fee folding keep their existing expectations. Tests
    # that verify fee-inclusive bookkeeping override this per-call.
    trade_logger.compute_buy_actual_cost_usd = AsyncMock(
        side_effect=lambda _receipt, reserved_amount_usd: reserved_amount_usd
    )

    metrics = create_autospec(TradingMetricsManager, instance=True, spec_set=True)

    recovery = create_autospec(RecoveryManager, instance=True, spec_set=True)
    recovery.reconstruct_buy_from_chain = AsyncMock(return_value=None)
    recovery.reconstruct_buy_from_chain_detailed = AsyncMock(
        return_value=BuyReconstructionResult(
            receipt=None,
            failure_reason="transaction not found",
        )
    )
    recovery.flag_for_manual_reconciliation = AsyncMock(return_value=None)

    handler = ReconciliationHandler(
        config=mock_app_config,
        db_core=db_core,
        bankroll=bankroll,
        registry=registry,
        trade_logger=trade_logger,
        metrics=metrics,
        recovery_manager=recovery,
    )

    return Harness(
        handler=handler,
        db_core=db_core,
        session=session,
        db=db,
        bankroll=bankroll,
        registry=registry,
        trade_logger=trade_logger,
        metrics=metrics,
        recovery=recovery,
    )


def _prediction(
    *, pool_address: str = "pool_1", quote_mint: str | None = USDC_MINT_ADDRESS
) -> dict[str, Any]:
    prediction: dict[str, Any] = {
        "pool_address": pool_address,
        "main_token_address": "mint_1",
    }
    if quote_mint is not None:
        prediction["quote_mint"] = quote_mint
    return prediction


class TestReconcileBatchControlFlow:
    @pytest.mark.asyncio
    async def test_reconcile_batch_skips_critical_failure_leaves_claims_intact(
        self, harness: Harness
    ) -> None:
        """Does not clear claims for critical failures (reaper/recovery owns them)."""
        await harness.handler.reconcile_batch(
            [
                {
                    "pool_address": "pool_1",
                    "prediction": _prediction(pool_address="pool_1"),
                    "critical_failure": True,
                }
            ]
        )

        harness.db.update_security_result.assert_not_awaited()
        harness.db.clear_claims_and_mark_processed.assert_not_awaited()
        harness.db.clear_claims_and_mark_failed.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_reconcile_batch_critical_failure_logger_failure_still_skips_result(
        self, harness: Harness
    ) -> None:
        """Skip/continue behavior must survive warning-logger failures."""
        with patch.object(
            harness.handler.logger, "warning", side_effect=RuntimeError("logger down")
        ):
            await harness.handler.reconcile_batch(
                [
                    {
                        "pool_address": "pool_critical",
                        "prediction": _prediction(pool_address="pool_critical"),
                        "critical_failure": True,
                    }
                ]
            )

        harness.db.update_security_result.assert_not_awaited()
        harness.db.clear_claims_and_mark_processed.assert_not_awaited()
        harness.db.clear_claims_and_mark_failed.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_reconcile_batch_security_block_persists_security_and_marks_blocked(
        self, harness: Harness
    ) -> None:
        """Persists security results and blocks prediction when block_reason is set."""
        result = {
            "pool_address": "pool_blocked",
            "prediction": _prediction(pool_address="pool_blocked"),
            "security_result": {"safe": False},
            "block_reason": "freeze_authority",
        }

        await harness.handler.reconcile_batch([result])

        harness.db.update_security_result.assert_awaited_once_with(
            pool_address="pool_blocked",
            security_check_result={"safe": False},
            security_check_status="blocked",
            session=harness.session,
        )
        harness.db.mark_prediction_blocked.assert_awaited_once_with(
            harness.session, "pool_blocked", "freeze_authority"
        )
        harness.db.clear_claims_and_mark_failed.assert_awaited_once_with(
            harness.session, ["pool_blocked"]
        )
        harness.db.clear_claims_and_mark_processed.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_reconcile_batch_permanent_failure_rolls_back_and_blocks(
        self, harness: Harness
    ) -> None:
        """Refunds reservation and blocks on permanent failures."""
        result = {
            "pool_address": "pool_perm",
            "prediction": _prediction(pool_address="pool_perm"),
            "permanent_failure": True,
            "permanent_reason": "dust_trade",
            "reservation_id": 999,
        }

        await harness.handler.reconcile_batch([result])

        harness.bankroll.rollback_reservation.assert_awaited_once_with(
            reservation_id=999,
            notes="Permanent failure: dust_trade",
            session=harness.session,
        )
        harness.db.mark_prediction_blocked.assert_awaited_once_with(
            harness.session, "pool_perm", "dust_trade"
        )
        harness.db.clear_claims_and_mark_failed.assert_awaited_once_with(
            harness.session, ["pool_perm"]
        )

    @pytest.mark.asyncio
    async def test_reconcile_batch_execution_failure_rolls_back_if_not_already_rolled_back(
        self, harness: Harness
    ) -> None:
        """Phase-3 safety rollback triggers when Phase-2 didn't roll back reservation."""
        result = {
            "pool_address": "pool_fail",
            "prediction": _prediction(pool_address="pool_fail"),
            "reservation_succeeded": True,
            "reservation_id": 123,
            "reservation_rolled_back": False,
        }

        await harness.handler.reconcile_batch([result])

        harness.bankroll.rollback_reservation.assert_awaited_once_with(
            reservation_id=123,
            notes="Execution failed - Phase 3 rollback",
            session=harness.session,
        )
        harness.db.clear_claims_and_mark_failed.assert_awaited_once_with(
            harness.session, ["pool_fail"]
        )

    @pytest.mark.asyncio
    async def test_reconcile_batch_skipped_result_is_marked_failed_and_claims_cleared(
        self, harness: Harness
    ) -> None:
        """Results that aren't blocked/permanent/executed are treated as failed/skipped."""
        await harness.handler.reconcile_batch(
            [
                {
                    "pool_address": "pool_skipped",
                    "prediction": _prediction(pool_address="pool_skipped"),
                }
            ]
        )

        harness.db.clear_claims_and_mark_failed.assert_awaited_once_with(
            harness.session, ["pool_skipped"]
        )


class TestHandleSuccessPaths:
    @pytest.mark.asyncio
    async def test_reconcile_batch_success_uses_reserved_amount_fallback_when_trade_size_missing(
        self, harness: Harness
    ) -> None:
        """Uses `reserved_amount` as the settlement size when `trade_size` is absent."""
        result = {
            "pool_address": "pool_reserved_amount",
            "prediction": _prediction(pool_address="pool_reserved_amount"),
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx_reserved",
                "price_usd": "1.50",
                "qty_out": "3.25",
            },
            "reservation_id": 17,
            "reserved_amount": Decimal("77.77"),
        }

        await harness.handler.reconcile_batch([result])

        harness.bankroll.commit_reservation.assert_awaited_once_with(
            reservation_id=17,
            actual_cost_usd=Decimal("77.77"),
            session=harness.session,
        )
        harness.trade_logger.log_buy.assert_awaited_once_with(
            {
                "tx_sig": "tx_reserved",
                "price_usd": "1.50",
                "qty_out": "3.25",
                "output_mint": "mint_1",
                "input_mint": USDC_MINT_ADDRESS,
                "pool_address": "pool_reserved_amount",
            },
            123,
            Decimal("77.77"),
            session=harness.session,
        )
        harness.db.clear_claims_and_mark_processed.assert_awaited_once_with(
            harness.session, ["pool_reserved_amount"]
        )

    @pytest.mark.asyncio
    async def test_reconcile_batch_passes_route_specific_exit_metadata(
        self, harness: Harness
    ) -> None:
        """Phase 3 forwards only resolved exit metadata to the registry."""

        prediction = _prediction(pool_address="pool_route_exit")
        prediction.update(
            {
                "exit_policy_id": "model_a_exit_v1",
                "exit_policy_version": "1.0.0",
                "exit_target_multiple": 3.5,
                "exit_max_hold_seconds": 7200,
            }
        )
        result = {
            "pool_address": "pool_route_exit",
            "prediction": prediction,
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx_route_exit",
                "price_usd": "1.50",
                "qty_out": "3.25",
            },
            "trade_size": Decimal("77.77"),
        }

        await harness.handler.reconcile_batch([result])

        harness.registry.create_position.assert_awaited_once()
        kwargs = harness.registry.create_position.await_args.kwargs
        assert kwargs["exit_policy_id"] == "model_a_exit_v1"
        assert kwargs["exit_policy_version"] == "1.0.0"
        assert kwargs["exit_target_multiple"] == 3.5
        assert kwargs["exit_max_hold_seconds"] == 7200
        harness.db.clear_claims_and_mark_processed.assert_awaited_once_with(
            harness.session, ["pool_route_exit"]
        )

    @pytest.mark.asyncio
    async def test_reconcile_batch_success_commit_failure_isolates_row_via_savepoint(
        self, harness: Harness
    ) -> None:
        """Commit failures fail closed via per-row savepoint without aborting the batch.

        Pre-C2: the explicit `raise RuntimeError` for a non-Committed reservation
        propagated out of `reconcile_batch` and rolled back the whole batch. After
        C2 hardening, the failure is isolated to its own savepoint and the outer
        transaction commits cleanly with no entry for this row's claim cleanup —
        the claim stays in_flight for the reaper.
        """
        recording_cm = _recording_async_cm(harness.session)
        harness.db_core.transaction_session.return_value = recording_cm
        harness.bankroll.commit_reservation.return_value = ReservationCommitFailed(
            code="precondition_failed",
            message="not pending",
        )

        result = {
            "pool_address": "pool_ok",
            "prediction": _prediction(pool_address="pool_ok"),
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx1",
                "price_usd": "1.23",
                "qty_out": "4.56",
            },
            "reservation_id": 7,
            "trade_size": Decimal("100.00"),
        }

        # No raise — the bad row's RuntimeError is rolled back to its savepoint
        await harness.handler.reconcile_batch([result])

        harness.registry.create_position.assert_awaited_once()
        harness.bankroll.commit_reservation.assert_awaited_once_with(
            reservation_id=7,
            actual_cost_usd=Decimal("100.00"),
            session=harness.session,
        )
        harness.trade_logger.log_buy.assert_not_awaited()
        harness.db.set_pipeline_boost_flag.assert_not_awaited()
        # Bad row's claim is in NEITHER cleanup list — stays in_flight for reaper
        harness.db.clear_claims_and_mark_processed.assert_not_awaited()
        harness.db.clear_claims_and_mark_failed.assert_not_awaited()
        # Outer batch transaction commits cleanly (no exception propagated)
        assert recording_cm.exit_args is not None
        assert recording_cm.exit_args[0] is None

    @pytest.mark.asyncio
    async def test_reconcile_batch_success_commit_failure_isolates_via_savepoint_leaves_claim_uncleared(
        self, harness: Harness
    ) -> None:
        """A non-Committed reservation result is isolated via savepoint, claim left for reaper.

        Companion to the test above — covers the same surface with a different
        pool identity and explicitly verifies the claim stays in_flight (not
        cleared as failed) so the reaper can recover it via on-chain
        verification.
        """
        recording_cm = _recording_async_cm(harness.session)
        harness.db_core.transaction_session.return_value = recording_cm
        harness.bankroll.commit_reservation.return_value = ReservationCommitFailed(
            code="precondition_failed",
            message="not pending",
        )

        result = {
            "pool_address": "pool_commit_false",
            "prediction": _prediction(pool_address="pool_commit_false"),
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx_commit_false",
                "price_usd": "1.23",
                "qty_out": "4.56",
            },
            "reservation_id": 7,
            "trade_size": Decimal("100.00"),
        }

        await harness.handler.reconcile_batch([result])

        harness.registry.create_position.assert_awaited_once()
        harness.bankroll.commit_reservation.assert_awaited_once_with(
            reservation_id=7,
            actual_cost_usd=Decimal("100.00"),
            session=harness.session,
        )
        harness.trade_logger.log_buy.assert_not_awaited()
        harness.db.clear_claims_and_mark_processed.assert_not_awaited()
        harness.db.clear_claims_and_mark_failed.assert_not_awaited()
        harness.db.set_pipeline_boost_flag.assert_not_awaited()
        assert recording_cm.exit_args is not None
        assert recording_cm.exit_args[0] is None

    @pytest.mark.asyncio
    async def test_handle_success_falls_back_when_registry_rejects_session_kwarg(
        self, harness: Harness
    ) -> None:
        """Uses the no-session call if registry.create_position raises TypeError."""
        harness.registry.create_position.side_effect = [
            TypeError("no session"),
            PositionCreated(position_id=456),
        ]

        result = {
            "pool_address": "pool_fallback",
            "prediction": _prediction(pool_address="pool_fallback"),
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx2",
                "price_usd": Decimal("1.0"),
                "qty_out": Decimal("2.0"),
            },
            "trade_size": Decimal("10.00"),
        }

        await harness.handler.reconcile_batch([result])

        assert harness.registry.create_position.await_count == 2
        first_call = harness.registry.create_position.await_args_list[0].kwargs
        second_call = harness.registry.create_position.await_args_list[1].kwargs
        assert "session" in first_call
        assert "session" not in second_call

        harness.trade_logger.log_buy.assert_awaited()
        harness.db.clear_claims_and_mark_processed.assert_awaited_once_with(
            harness.session, ["pool_fallback"]
        )

    @pytest.mark.asyncio
    async def test_reconcile_batch_success_commit_success_marks_processed(
        self, harness: Harness
    ) -> None:
        """Successful commit path logs and clears claims as processed."""
        result = {
            "pool_address": "pool_commit_ok",
            "prediction": _prediction(pool_address="pool_commit_ok"),
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx_commit",
                "price_usd": "1.00",
                "qty_out": "2.00",
            },
            "reservation_id": 42,
            "trade_size": Decimal("12.34"),
        }

        await harness.handler.reconcile_batch([result])

        harness.bankroll.commit_reservation.assert_awaited_once_with(
            reservation_id=42,
            actual_cost_usd=Decimal("12.34"),
            session=harness.session,
        )
        harness.db.clear_claims_and_mark_processed.assert_awaited_once_with(
            harness.session, ["pool_commit_ok"]
        )

    @pytest.mark.asyncio
    async def test_reconcile_batch_success_commits_fee_inclusive_cost(
        self, harness: Harness
    ) -> None:
        """Fee-inclusive actual_cost must be passed to commit_reservation."""
        harness.trade_logger.compute_buy_actual_cost_usd = AsyncMock(
            return_value=Decimal("12.34567")
        )
        result = {
            "pool_address": "pool_fee_inclusive",
            "prediction": _prediction(pool_address="pool_fee_inclusive"),
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx_fee_inclusive",
                "price_usd": "1.00",
                "qty_out": "2.00",
                "qty_in": "12.30",
                "fee_lamports": 5000,
            },
            "reservation_id": 77,
            "trade_size": Decimal("12.30"),
        }

        await harness.handler.reconcile_batch([result])

        harness.trade_logger.compute_buy_actual_cost_usd.assert_awaited_once()
        _receipt_arg, reserved_arg = (
            harness.trade_logger.compute_buy_actual_cost_usd.await_args.args
        )
        assert reserved_arg == Decimal("12.30")
        harness.bankroll.commit_reservation.assert_awaited_once_with(
            reservation_id=77,
            actual_cost_usd=Decimal("12.34567"),
            session=harness.session,
        )

    @pytest.mark.asyncio
    async def test_reconcile_batch_success_marks_intent_reconciled(
        self, harness: Harness
    ) -> None:
        """Successful BUY reconciliation must mark the execution intent reconciled.

        Previously, the normal success path never called
        update_intent_reconciled, so completed trades kept their stable-rail
        lock indefinitely.
        """
        result = {
            "pool_address": "pool_intent_recon",
            "prediction": _prediction(pool_address="pool_intent_recon"),
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx_intent_recon",
                "price_usd": "1.00",
                "qty_out": "2.00",
            },
            "reservation_id": 43,
            "intent_id": "intent_success_1",
            "trade_size": Decimal("10.00"),
        }

        await harness.handler.reconcile_batch([result])

        harness.db.update_intent_reconciled.assert_awaited_once_with(
            harness.session, "intent_success_1"
        )
        harness.db.clear_claims_and_mark_processed.assert_awaited_once_with(
            harness.session, ["pool_intent_recon"]
        )

    @pytest.mark.asyncio
    async def test_reconcile_batch_success_without_intent_id_skips_reconcile_update(
        self, harness: Harness
    ) -> None:
        """Legacy success paths with no intent_id must not call update_intent_reconciled."""
        result = {
            "pool_address": "pool_no_intent",
            "prediction": _prediction(pool_address="pool_no_intent"),
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx_no_intent",
                "price_usd": "1.00",
                "qty_out": "2.00",
            },
            "reservation_id": 44,
            "trade_size": Decimal("5.00"),
        }

        await harness.handler.reconcile_batch([result])

        harness.db.update_intent_reconciled.assert_not_awaited()
        harness.db.clear_claims_and_mark_processed.assert_awaited_once_with(
            harness.session, ["pool_no_intent"]
        )

    @pytest.mark.asyncio
    async def test_reconcile_batch_incomplete_receipt_logger_failures_still_reconstruct_and_mark_processed(
        self, harness: Harness
    ) -> None:
        """Best-effort logger guards must not block incomplete-receipt recovery."""
        harness.recovery.reconstruct_buy_from_chain_detailed.return_value = (
            BuyReconstructionResult(
                receipt={
                    "tx_sig": "tx_reconstructed",
                    "price_usd": "1.25",
                    "qty_out": "3.50",
                },
                failure_reason=None,
            )
        )

        result = {
            "pool_address": "pool_reconstructed",
            "prediction": _prediction(pool_address="pool_reconstructed"),
            "execution_success": True,
            "execution_receipt": {},
            "tx_signature": "tx_reconstructed",
            "reservation_id": 61,
            "trade_size": Decimal("22.22"),
        }

        with (
            patch.object(
                harness.handler.logger,
                "critical",
                side_effect=RuntimeError("logger down"),
            ),
            patch.object(
                harness.handler.logger, "info", side_effect=RuntimeError("logger down")
            ),
            patch.object(
                harness.handler.logger, "debug", side_effect=RuntimeError("logger down")
            ),
        ):
            await harness.handler.reconcile_batch([result])

        harness.recovery.reconstruct_buy_from_chain_detailed.assert_awaited_once_with(
            "tx_reconstructed",
            "mint_1",
            settlement_mint=USDC_MINT_ADDRESS,
        )
        harness.bankroll.commit_reservation.assert_awaited_once_with(
            reservation_id=61,
            actual_cost_usd=Decimal("22.22"),
            session=harness.session,
        )
        harness.trade_logger.log_buy.assert_awaited_once()
        harness.db.clear_claims_and_mark_processed.assert_awaited_once_with(
            harness.session, ["pool_reconstructed"]
        )

    @pytest.mark.asyncio
    async def test_reconcile_batch_success_position_creation_failure_flags_manual_and_leaves_claim(
        self, harness: Harness
    ) -> None:
        """A confirmed BUY with local position db_error stays fail-closed for recovery."""
        harness.registry.create_position.return_value = PositionCreateFailed(
            code="db_error",
            message="db down",
        )

        result = {
            "pool_address": "pool_pos_fail",
            "prediction": _prediction(pool_address="pool_pos_fail"),
            "intent_id": "intent_pos_fail",
            "tx_signature": "tx3",
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx3",
                "price_usd": "1.00",
                "qty_out": "1.00",
            },
            "reservation_id": 8,
            "trade_size": Decimal("25.00"),
        }

        await harness.handler.reconcile_batch([result])

        harness.bankroll.commit_reservation.assert_not_awaited()
        harness.bankroll.rollback_reservation.assert_not_awaited()
        harness.recovery.flag_for_manual_reconciliation.assert_awaited_once()
        reason = harness.recovery.flag_for_manual_reconciliation.await_args.args[1]
        assert "db_error" in reason
        harness.trade_logger.log_buy.assert_not_awaited()
        harness.db.clear_claims_and_mark_failed.assert_not_awaited()
        harness.db.clear_claims_and_mark_processed.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_reconcile_batch_success_duplicate_position_flags_manual_without_refund(
        self, harness: Harness
    ) -> None:
        """A no-insert after real execution should stay fail-closed, not refund capital."""
        harness.registry.create_position.return_value = PositionExists(
            code="duplicate_tx_sig",
            message="duplicate tx signature",
        )

        result = {
            "pool_address": "pool_pos_duplicate",
            "prediction": _prediction(pool_address="pool_pos_duplicate"),
            "intent_id": "intent_duplicate",
            "tx_signature": "tx_duplicate",
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx_duplicate",
                "price_usd": "1.00",
                "qty_out": "1.00",
            },
            "reservation_id": 18,
            "trade_size": Decimal("25.00"),
        }

        await harness.handler.reconcile_batch([result])

        harness.bankroll.commit_reservation.assert_not_awaited()
        harness.bankroll.rollback_reservation.assert_not_awaited()
        harness.trade_logger.log_buy.assert_not_awaited()
        harness.db.clear_claims_and_mark_failed.assert_not_awaited()
        harness.db.clear_claims_and_mark_processed.assert_not_awaited()
        harness.recovery.flag_for_manual_reconciliation.assert_awaited_once()
        reason = harness.recovery.flag_for_manual_reconciliation.await_args.args[1]
        assert "duplicate" in reason.lower() or "position" in reason.lower()
        assert harness.recovery.flag_for_manual_reconciliation.await_args.args[0] == {
            "intent_id": "intent_duplicate",
            "pool_address": "pool_pos_duplicate",
            "tx_signature": "tx_duplicate",
        }

    @pytest.mark.asyncio
    async def test_reconcile_batch_success_log_failure_isolates_via_savepoint_leaves_claim_uncleared(
        self, harness: Harness
    ) -> None:
        """A post-position log_buy failure is isolated via savepoint.

        Pre-C2: log_buy raising would propagate out of reconcile_batch and roll
        back the whole batch (position, commit_reservation, intent_reconciled,
        boost flag, plus any sibling rows). After C2 hardening, the QueryError
        is rolled back to this row's savepoint and the outer transaction
        commits cleanly with no entry for this row's claim cleanup.
        """
        recording_cm = _recording_async_cm(harness.session)
        harness.db_core.transaction_session.return_value = recording_cm
        harness.trade_logger.log_buy.side_effect = QueryError("trade insert failed")

        result = {
            "pool_address": "pool_log_fail",
            "prediction": _prediction(pool_address="pool_log_fail"),
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx_log_fail",
                "price_usd": "1.00",
                "qty_out": "2.00",
            },
            "reservation_id": 55,
            "trade_size": Decimal("42.00"),
        }

        await harness.handler.reconcile_batch([result])

        assert (
            harness.registry.create_position.await_args.kwargs["session"]
            is harness.session
        )
        harness.bankroll.commit_reservation.assert_awaited_once_with(
            reservation_id=55,
            actual_cost_usd=Decimal("42.00"),
            session=harness.session,
        )
        assert (
            harness.trade_logger.log_buy.await_args.kwargs["session"] is harness.session
        )
        # Bad row's claim is left for the reaper — neither cleanup runs
        harness.db.clear_claims_and_mark_processed.assert_not_awaited()
        harness.db.clear_claims_and_mark_failed.assert_not_awaited()
        harness.db.set_pipeline_boost_flag.assert_not_awaited()
        assert recording_cm.exit_args is not None
        assert recording_cm.exit_args[0] is None

    @pytest.mark.asyncio
    async def test_reconcile_batch_success_boost_failure_is_best_effort_row_still_processed(
        self, harness: Harness
    ) -> None:
        """A boost-flag persistence failure must NOT roll back the row's BUY.

        M2 hardening: boost flag is a pipeline-observability concern (signals
        the pipeline service to collect data more frequently). It is wrapped
        in a nested savepoint inside `_handle_success` so a failure rolls
        back to the boost savepoint only — the row's confirmed
        position/commit/log/intent_reconciled writes survive and the row
        finalizes as processed.

        Pre-M2 (C2-only) behavior was: boost failure isolated the row but
        rolled back the whole row, leaving the claim for the reaper. The
        right shape is to keep the confirmed BUY durable and just lose the
        observability flag.
        """
        recording_cm = _recording_async_cm(harness.session)
        harness.db_core.transaction_session.return_value = recording_cm
        harness.db.set_pipeline_boost_flag.side_effect = QueryError(
            "boost write failed"
        )

        result = {
            "pool_address": "pool_boost_fail",
            "prediction": _prediction(pool_address="pool_boost_fail"),
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx_boost_fail",
                "price_usd": "1.00",
                "qty_out": "2.00",
            },
            "reservation_id": 56,
            "trade_size": Decimal("43.00"),
        }

        await harness.handler.reconcile_batch([result])

        harness.bankroll.commit_reservation.assert_awaited_once_with(
            reservation_id=56,
            actual_cost_usd=Decimal("43.00"),
            session=harness.session,
        )
        harness.trade_logger.log_buy.assert_awaited_once()
        harness.db.set_pipeline_boost_flag.assert_awaited_once()
        # M2: row finalizes as processed despite boost failure
        harness.db.clear_claims_and_mark_processed.assert_awaited_once_with(
            harness.session, ["pool_boost_fail"]
        )
        harness.db.clear_claims_and_mark_failed.assert_not_awaited()
        # Outer batch transaction commits cleanly
        assert recording_cm.exit_args is not None
        assert recording_cm.exit_args[0] is None

    @pytest.mark.asyncio
    async def test_reconcile_batch_success_processed_clear_failure_aborts_transaction(
        self, harness: Harness
    ) -> None:
        """A final claim-clear failure still aborts the BUY reconciliation transaction."""
        recording_cm = _recording_async_cm(harness.session)
        harness.db_core.transaction_session.return_value = recording_cm
        harness.db.clear_claims_and_mark_processed.side_effect = QueryError(
            "claim clear failed"
        )

        result = {
            "pool_address": "pool_claim_clear_fail",
            "prediction": _prediction(pool_address="pool_claim_clear_fail"),
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx_claim_clear_fail",
                "price_usd": "1.00",
                "qty_out": "2.00",
            },
            "reservation_id": 57,
            "trade_size": Decimal("44.00"),
        }

        with pytest.raises(QueryError, match="claim clear failed"):
            await harness.handler.reconcile_batch([result])

        harness.bankroll.commit_reservation.assert_awaited_once_with(
            reservation_id=57,
            actual_cost_usd=Decimal("44.00"),
            session=harness.session,
        )
        harness.trade_logger.log_buy.assert_awaited_once()
        harness.db.set_pipeline_boost_flag.assert_awaited_once()
        harness.db.clear_claims_and_mark_processed.assert_awaited_once_with(
            harness.session, ["pool_claim_clear_fail"]
        )
        assert recording_cm.exit_args is not None
        assert recording_cm.exit_args[0] is QueryError


class TestBoostFlagBestEffort:
    """M2 hardening — `set_pipeline_boost_flag` is a pipeline-observability
    concern and must not be load-bearing for trade durability.

    With C2 per-row savepoints already landed, a boost-flag write failure
    isolates the row but still rolls back the row's confirmed BUY (position,
    commit, log, intent_reconciled). M2 wraps the boost write in a nested
    savepoint so a failure is rolled back to the boost savepoint only — the
    row's other writes remain durable and the row finalizes as processed.
    """

    @pytest.mark.asyncio
    async def test_reconcile_batch_boost_flag_failure_does_not_roll_back_confirmed_buy(
        self, harness: Harness
    ) -> None:
        """A `set_pipeline_boost_flag` failure must NOT roll back the row's
        confirmed position/commit/log/intent_reconciled writes.

        Pre-M2 (C2-only): the boost failure was rolled back to the per-row
        savepoint along with everything else, leaving the claim in_flight for
        the reaper.

        Post-M2: a nested savepoint around the boost write absorbs the
        failure; the row's confirmed BUY commits durably and the prediction
        is marked processed. The boost flag is simply absent in
        pipeline_state — the pipeline service falls back to its default
        sampling cadence.
        """
        harness.session.execute = AsyncMock(return_value=None)
        harness.db.set_pipeline_boost_flag.side_effect = QueryError(
            "boost write failed"
        )

        result = {
            "pool_address": "pool_boost_best_effort",
            "prediction": _prediction(pool_address="pool_boost_best_effort"),
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx_boost_best_effort",
                "price_usd": "1.00",
                "qty_out": "2.00",
            },
            "reservation_id": 56,
            "intent_id": "intent_boost_best_effort",
            "trade_size": Decimal("43.00"),
        }

        await harness.handler.reconcile_batch([result])

        # All confirmed-BUY writes were attempted and survived the boost failure
        harness.bankroll.commit_reservation.assert_awaited_once_with(
            reservation_id=56,
            actual_cost_usd=Decimal("43.00"),
            session=harness.session,
        )
        harness.trade_logger.log_buy.assert_awaited_once()
        harness.db.update_intent_reconciled.assert_awaited_once_with(
            harness.session, "intent_boost_best_effort"
        )
        harness.db.set_pipeline_boost_flag.assert_awaited_once()
        # Row finalizes as processed — claim cleared, no reaper involvement
        harness.db.clear_claims_and_mark_processed.assert_awaited_once_with(
            harness.session, ["pool_boost_best_effort"]
        )
        harness.db.clear_claims_and_mark_failed.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_reconcile_batch_boost_flag_failure_uses_nested_savepoint(
        self, harness: Harness
    ) -> None:
        """Mechanism guard: the boost write is wrapped in a nested SAVEPOINT
        so its failure is rolled back to that savepoint without aborting the
        per-row savepoint.

        The row's outer SAVEPOINT phase3_row_0 must still receive RELEASE
        (not ROLLBACK TO) — proving the row's other writes survived.
        """
        harness.session.execute = AsyncMock(return_value=None)
        harness.db.set_pipeline_boost_flag.side_effect = QueryError(
            "boost write failed"
        )

        result = {
            "pool_address": "pool_boost_nested",
            "prediction": _prediction(pool_address="pool_boost_nested"),
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx_boost_nested",
                "price_usd": "1.00",
                "qty_out": "2.00",
            },
            "reservation_id": 57,
            "trade_size": Decimal("10.00"),
        }

        await harness.handler.reconcile_batch([result])

        sp_sql = [
            call_args.args[0]
            for call_args in harness.session.execute.await_args_list
            if call_args.args
            and isinstance(call_args.args[0], str)
            and "SAVEPOINT" in call_args.args[0].upper()
        ]
        # A nested savepoint was opened for the boost write
        assert any("SAVEPOINT phase3_boost_flag" in s for s in sp_sql), sp_sql
        # The boost savepoint was rolled back (boost failed)
        assert any(
            "ROLLBACK TO SAVEPOINT phase3_boost_flag" in s for s in sp_sql
        ), sp_sql
        # The outer per-row savepoint was RELEASEd (row succeeded)
        assert any("RELEASE SAVEPOINT phase3_row_0" in s for s in sp_sql), sp_sql
        # The outer per-row savepoint was NOT rolled back
        assert not any(
            "ROLLBACK TO SAVEPOINT phase3_row_0" in s for s in sp_sql
        ), sp_sql

    @pytest.mark.asyncio
    async def test_reconcile_batch_boost_flag_failure_increments_metric(
        self, harness: Harness
    ) -> None:
        """The boost-flag failure path must emit a Prometheus counter so ops
        can alarm on sustained boost-write outages.

        Without this, the only signal of a sustained boost outage is a
        WARNING log line — operators would need to grep logs proactively to
        catch a degradation that silently hurts retraining-collection
        coverage and Exit Model data quality.
        """
        harness.session.execute = AsyncMock(return_value=None)
        harness.db.set_pipeline_boost_flag.side_effect = QueryError(
            "boost write failed"
        )
        harness.metrics.increment_boost_flag_write_failed = AsyncMock(return_value=None)

        result = {
            "pool_address": "pool_boost_metric",
            "prediction": _prediction(pool_address="pool_boost_metric"),
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx_boost_metric",
                "price_usd": "1.00",
                "qty_out": "2.00",
            },
            "reservation_id": 91,
            "trade_size": Decimal("10.00"),
        }

        await harness.handler.reconcile_batch([result])

        harness.metrics.increment_boost_flag_write_failed.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_reconcile_batch_boost_flag_success_does_not_increment_metric(
        self, harness: Harness
    ) -> None:
        """The boost-flag success path must NOT increment the failure metric."""
        harness.session.execute = AsyncMock(return_value=None)
        harness.metrics.increment_boost_flag_write_failed = AsyncMock(return_value=None)

        result = {
            "pool_address": "pool_boost_ok",
            "prediction": _prediction(pool_address="pool_boost_ok"),
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx_boost_ok",
                "price_usd": "1.00",
                "qty_out": "2.00",
            },
            "reservation_id": 92,
            "trade_size": Decimal("10.00"),
        }

        await harness.handler.reconcile_batch([result])

        harness.metrics.increment_boost_flag_write_failed.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_reconcile_batch_boost_flag_success_does_not_open_nested_savepoint_when_floor_disabled(
        self, harness: Harness
    ) -> None:
        """When `OPEN_POSITION_STATE_FLOOR_ENABLED` is False, the boost branch
        is skipped entirely — no nested savepoint should be issued."""
        harness.session.execute = AsyncMock(return_value=None)
        with patch(
            "helios.trading.entry.reconciliation.OPEN_POSITION_STATE_FLOOR_ENABLED",
            False,
        ):
            result = {
                "pool_address": "pool_floor_disabled",
                "prediction": _prediction(pool_address="pool_floor_disabled"),
                "execution_success": True,
                "execution_receipt": {
                    "tx_sig": "tx_floor_disabled",
                    "price_usd": "1.00",
                    "qty_out": "2.00",
                },
                "reservation_id": 58,
                "trade_size": Decimal("10.00"),
            }
            await harness.handler.reconcile_batch([result])

        sp_sql = [
            call_args.args[0]
            for call_args in harness.session.execute.await_args_list
            if call_args.args
            and isinstance(call_args.args[0], str)
            and "SAVEPOINT" in call_args.args[0].upper()
        ]
        # No nested boost savepoint when floor is disabled
        assert not any("phase3_boost_flag" in s for s in sp_sql), sp_sql
        harness.db.set_pipeline_boost_flag.assert_not_awaited()


class TestPerRowSavepointIsolation:
    """C2 hardening — Phase 3 per-row isolation via PostgreSQL savepoints.

    Regression guard: previously, a single late-raising side-effect inside
    `_handle_success` (e.g. `set_pipeline_boost_flag`, `log_buy`,
    `commit_reservation`, the explicit `raise RuntimeError` on a non-Committed
    reservation) would tear down the entire `reconcile_batch` transaction —
    rolling back already-confirmed sibling rows in the same batch and forcing
    the reaper to rescue all of them via stale-claim verification.

    After C2 hardening, each row body is wrapped in `SAVEPOINT phase3_row_<i>`
    so that one bad row's failure is rolled back to that savepoint only,
    preserving sibling writes and letting the batch transaction commit
    durably.
    """

    @pytest.mark.asyncio
    async def test_reconcile_batch_late_failure_in_one_row_does_not_poison_confirmed_siblings(
        self, harness: Harness
    ) -> None:
        """A late raise on row 1 must not roll back row 0's confirmed BUY.

        Two-row batch: row 0 (`pool_good`) succeeds end-to-end. Row 1
        (`pool_bad`) raises in `log_buy` (a load-bearing late side-effect:
        the executed_trades row is required for trade durability). Pre-C2
        this raise propagated and rolled back row 0's position, reservation
        commit, trade log, intent reconcile, and boost flag. After per-row
        savepoint isolation, row 0's writes survive and reach
        `clear_claims_and_mark_processed` durably.

        Note: `set_pipeline_boost_flag` is no longer suitable for testing the
        outer per-row isolation because the M2 nested-savepoint best-effort
        wrapper absorbs boost failures without surfacing them to the per-row
        savepoint scope. `log_buy` is the canonical load-bearing late
        side-effect for C2 isolation tests.
        """
        # The per-row SAVEPOINT/RELEASE/ROLLBACK SQL is awaited on session.execute,
        # so the test session must be awaitable for that path.
        harness.session.execute = AsyncMock(return_value=None)
        harness.trade_logger.log_buy.side_effect = [
            None,  # row 0 succeeds
            QueryError("trade insert failed"),  # row 1 raises late
        ]

        results = [
            {
                "pool_address": "pool_good",
                "prediction": _prediction(pool_address="pool_good"),
                "execution_success": True,
                "execution_receipt": {
                    "tx_sig": "tx_good",
                    "price_usd": "1.00",
                    "qty_out": "2.00",
                },
                "reservation_id": 1,
                "trade_size": Decimal("10.00"),
            },
            {
                "pool_address": "pool_bad",
                "prediction": _prediction(pool_address="pool_bad"),
                "execution_success": True,
                "execution_receipt": {
                    "tx_sig": "tx_bad",
                    "price_usd": "1.00",
                    "qty_out": "2.00",
                },
                "reservation_id": 2,
                "trade_size": Decimal("10.00"),
            },
        ]

        # The bad row's failure is isolated — reconcile_batch must not raise.
        await harness.handler.reconcile_batch(results)

        # Row 0's confirmed BUY survived the sibling failure
        harness.db.clear_claims_and_mark_processed.assert_awaited_once_with(
            harness.session, ["pool_good"]
        )
        # Row 1's claim is NOT cleared as failed — it stays in_flight=TRUE so
        # the reaper can recover it via on-chain verification (matches the
        # prior batch-poisoning failure mode for the bad row, but without
        # contagion).
        for call_args in harness.db.clear_claims_and_mark_failed.await_args_list:
            assert "pool_bad" not in call_args.args[1], (
                "pool_bad must not be in failed cleanup; got " f"{call_args.args[1]}"
            )
        # Both rows had reconciliation attempted (loop continued past row 1)
        assert harness.bankroll.commit_reservation.await_count == 2

    @pytest.mark.asyncio
    async def test_reconcile_batch_isolated_late_failure_leaves_claim_for_recovery(
        self, harness: Harness
    ) -> None:
        """A row that fails late must leave its own claim in_flight for the reaper.

        Single-row batch where `log_buy` raises after the
        position/commit writes already happened. After savepoint rollback,
        no DB-side breadcrumb survives for this row — the reaper owns
        recovery via on-chain verification, exactly as today's
        batch-poisoning case ends up — but reconcile_batch must not propagate
        the exception out of the batch.

        Uses `log_buy` rather than `set_pipeline_boost_flag` because the M2
        nested-savepoint best-effort wrapper now absorbs boost failures
        (intentionally — boost flag is observability, not load-bearing).
        """
        harness.session.execute = AsyncMock(return_value=None)
        harness.trade_logger.log_buy.side_effect = QueryError("trade insert failed")

        result = {
            "pool_address": "pool_isolated",
            "prediction": _prediction(pool_address="pool_isolated"),
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx_isolated",
                "price_usd": "1.00",
                "qty_out": "2.00",
            },
            "reservation_id": 99,
            "trade_size": Decimal("10.00"),
        }

        await harness.handler.reconcile_batch([result])

        # No cleanup runs — claim stays in_flight=TRUE for the reaper
        harness.db.clear_claims_and_mark_processed.assert_not_awaited()
        harness.db.clear_claims_and_mark_failed.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_reconcile_batch_uses_per_row_savepoints_with_release_on_success(
        self, harness: Harness
    ) -> None:
        """Each row gets a SAVEPOINT and a RELEASE SAVEPOINT on success.

        Mechanism guard: per-row isolation must be implemented via PostgreSQL
        savepoints, not just a Python try/except (which cannot recover the
        transaction from PostgreSQL's aborted-statement state).
        """
        harness.session.execute = AsyncMock(return_value=None)

        results = [
            {
                "pool_address": "pool_a",
                "prediction": _prediction(pool_address="pool_a"),
                "execution_success": True,
                "execution_receipt": {
                    "tx_sig": "tx_a",
                    "price_usd": "1.00",
                    "qty_out": "2.00",
                },
                "trade_size": Decimal("5.00"),
            },
            {
                "pool_address": "pool_b",
                "prediction": _prediction(pool_address="pool_b"),
                "execution_success": True,
                "execution_receipt": {
                    "tx_sig": "tx_b",
                    "price_usd": "1.00",
                    "qty_out": "2.00",
                },
                "trade_size": Decimal("5.00"),
            },
        ]
        await harness.handler.reconcile_batch(results)

        sp_sql = [
            call_args.args[0]
            for call_args in harness.session.execute.await_args_list
            if call_args.args
            and isinstance(call_args.args[0], str)
            and "SAVEPOINT" in call_args.args[0].upper()
        ]
        assert any("SAVEPOINT phase3_row_0" in s for s in sp_sql), sp_sql
        assert any("RELEASE SAVEPOINT phase3_row_0" in s for s in sp_sql), sp_sql
        assert any("SAVEPOINT phase3_row_1" in s for s in sp_sql), sp_sql
        assert any("RELEASE SAVEPOINT phase3_row_1" in s for s in sp_sql), sp_sql

    @pytest.mark.asyncio
    async def test_reconcile_batch_rolls_back_to_savepoint_on_late_row_failure(
        self, harness: Harness
    ) -> None:
        """A row that raises late triggers ROLLBACK TO SAVEPOINT, not a tx abort.

        Mechanism guard: PostgreSQL savepoint rollback is the only primitive
        that recovers from the aborted-statement state without aborting the
        outer transaction. A naive try/except cannot continue executing SQL.

        Uses `log_buy` (load-bearing) to trigger the outer per-row savepoint
        rollback; `set_pipeline_boost_flag` is now M2 best-effort and would
        not surface as an outer-row failure.
        """
        harness.session.execute = AsyncMock(return_value=None)
        harness.trade_logger.log_buy.side_effect = QueryError("trade insert failed")

        result = {
            "pool_address": "pool_rollback",
            "prediction": _prediction(pool_address="pool_rollback"),
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx_rollback",
                "price_usd": "1.00",
                "qty_out": "2.00",
            },
            "reservation_id": 5,
            "trade_size": Decimal("10.00"),
        }

        await harness.handler.reconcile_batch([result])

        sp_sql = [
            call_args.args[0]
            for call_args in harness.session.execute.await_args_list
            if call_args.args
            and isinstance(call_args.args[0], str)
            and "SAVEPOINT" in call_args.args[0].upper()
        ]
        assert any("ROLLBACK TO SAVEPOINT phase3_row_0" in s for s in sp_sql), sp_sql

    @pytest.mark.asyncio
    async def test_reconcile_batch_release_savepoint_failure_does_not_silently_clear_claim(
        self, harness: Harness
    ) -> None:
        """If RELEASE SAVEPOINT itself fails after a successful row, the row's
        Python cleanup-list state must be rolled back too — otherwise the
        finalize block would mark the prediction processed=TRUE even though
        the DB writes were rolled back, silently leaking capital and hiding
        the claim from the reaper.

        Reviewer-found regression guard (convergent HIGH from both reviewers):
        snapshot+restore of `successful_pools`/`failed_pools`/`blocked_pools`
        on the except path keeps Python state symmetric with the savepoint
        rollback.
        """
        # Sequence (with M2 nested boost-flag savepoints):
        #   call 0: SAVEPOINT phase3_row_0           -> ok
        #   call 1: SAVEPOINT phase3_boost_flag      -> ok
        #   call 2: RELEASE SAVEPOINT phase3_boost_flag -> ok
        #   call 3: RELEASE SAVEPOINT phase3_row_0   -> RAISES
        #   call 4: ROLLBACK TO SAVEPOINT phase3_row_0 -> ok
        #   call 5: RELEASE SAVEPOINT phase3_row_0   -> ok
        harness.session.execute = AsyncMock(
            side_effect=[
                None,
                None,
                None,
                RuntimeError("RELEASE failed transiently"),
                None,
                None,
            ]
        )

        result = {
            "pool_address": "pool_release_fail",
            "prediction": _prediction(pool_address="pool_release_fail"),
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx_release_fail",
                "price_usd": "1.00",
                "qty_out": "2.00",
            },
            "reservation_id": 71,
            "trade_size": Decimal("10.00"),
        }

        await harness.handler.reconcile_batch([result])

        # _handle_success ran successfully and would have appended to
        # successful_pools, but the snapshot+restore must have removed it
        # before finalize ran. The bad row's claim must NOT be in either
        # cleanup list — it stays in_flight=TRUE for the reaper.
        harness.db.clear_claims_and_mark_processed.assert_not_awaited()
        harness.db.clear_claims_and_mark_failed.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_reconcile_batch_release_failure_does_not_poison_confirmed_sibling(
        self, harness: Harness
    ) -> None:
        """A RELEASE SAVEPOINT failure on row 1 must not retroactively touch row 0.

        Two-row batch where row 0 succeeds end-to-end (outer + nested boost
        SAVEPOINT/RELEASE all succeed) and row 1's outer RELEASE raises
        after a successful handler.
        """
        # Sequence (with M2 nested boost-flag savepoints inside each row):
        #   call 0: SAVEPOINT phase3_row_0           -> ok
        #   call 1: SAVEPOINT phase3_boost_flag      -> ok (row 0 boost)
        #   call 2: RELEASE SAVEPOINT phase3_boost_flag -> ok
        #   call 3: RELEASE SAVEPOINT phase3_row_0   -> ok
        #   call 4: SAVEPOINT phase3_row_1           -> ok
        #   call 5: SAVEPOINT phase3_boost_flag      -> ok (row 1 boost)
        #   call 6: RELEASE SAVEPOINT phase3_boost_flag -> ok
        #   call 7: RELEASE SAVEPOINT phase3_row_1   -> RAISES
        #   call 8: ROLLBACK TO SAVEPOINT phase3_row_1 -> ok
        #   call 9: RELEASE SAVEPOINT phase3_row_1   -> ok
        harness.session.execute = AsyncMock(
            side_effect=[
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                RuntimeError("release failed"),
                None,
                None,
            ]
        )

        results = [
            {
                "pool_address": "pool_good",
                "prediction": _prediction(pool_address="pool_good"),
                "execution_success": True,
                "execution_receipt": {
                    "tx_sig": "tx_good",
                    "price_usd": "1.00",
                    "qty_out": "2.00",
                },
                "reservation_id": 1,
                "trade_size": Decimal("10.00"),
            },
            {
                "pool_address": "pool_release_fail",
                "prediction": _prediction(pool_address="pool_release_fail"),
                "execution_success": True,
                "execution_receipt": {
                    "tx_sig": "tx_release_fail",
                    "price_usd": "1.00",
                    "qty_out": "2.00",
                },
                "reservation_id": 2,
                "trade_size": Decimal("10.00"),
            },
        ]

        await harness.handler.reconcile_batch(results)

        # Only row 0's pool ends up in clear_claims_and_mark_processed
        harness.db.clear_claims_and_mark_processed.assert_awaited_once_with(
            harness.session, ["pool_good"]
        )
        # Row 1's pool must not be in any failed cleanup either
        for call_args in harness.db.clear_claims_and_mark_failed.await_args_list:
            assert "pool_release_fail" not in call_args.args[1]

    @pytest.mark.asyncio
    async def test_reconcile_batch_savepoint_rollback_failure_aborts_outer_transaction(
        self, harness: Harness
    ) -> None:
        """If ROLLBACK TO SAVEPOINT itself fails (broken connection), abort the batch.

        Failure-mode guard: the savepoint pattern only works while the DB
        connection is healthy. If the rollback SQL itself raises (broken
        connection, server crash mid-batch), there is no recovery path —
        propagate so the outer transaction aborts and the reaper picks up
        every claim. No worse than today's poisoning case.
        """
        # First call: SAVEPOINT phase3_row_0 — succeeds.
        # Second call: ROLLBACK TO SAVEPOINT phase3_row_0 — connection broken.
        harness.session.execute = AsyncMock(
            side_effect=[None, RuntimeError("connection broken")]
        )
        harness.db.set_pipeline_boost_flag.side_effect = QueryError(
            "boost write failed"
        )
        recording_cm = _recording_async_cm(harness.session)
        harness.db_core.transaction_session.return_value = recording_cm

        result = {
            "pool_address": "pool_rollback_fail",
            "prediction": _prediction(pool_address="pool_rollback_fail"),
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx_rollback_fail",
                "price_usd": "1.00",
                "qty_out": "2.00",
            },
            "reservation_id": 11,
            "trade_size": Decimal("10.00"),
        }

        # Outer transaction must abort — the rollback failure is unrecoverable
        with pytest.raises(Exception):
            await harness.handler.reconcile_batch([result])
        assert recording_cm.exit_args is not None
        assert recording_cm.exit_args[0] is not None


class TestReceiptReconstruction:
    @pytest.mark.asyncio
    async def test_validate_or_reconstruct_receipt_missing_sig_flags_manual_and_returns_none(
        self, harness: Harness
    ) -> None:
        """Flags for manual reconciliation if neither receipt nor result provides a signature."""
        result = {
            "pool_address": "pool_missing_sig",
            "prediction": _prediction(),
            "intent_id": "intent_1",
        }
        receipt: dict[str, Any] = {"price_usd": "1.0"}  # missing qty_out + tx_sig

        reconstructed = await harness.handler._validate_or_reconstruct_receipt(
            result, receipt
        )

        assert reconstructed is None
        harness.recovery.flag_for_manual_reconciliation.assert_awaited_once_with(
            {
                "intent_id": "intent_1",
                "pool_address": "pool_missing_sig",
                "tx_signature": "MISSING_TX",
            },
            "Missing receipt fields and tx_signature",
        )

    @pytest.mark.asyncio
    async def test_validate_or_reconstruct_receipt_reconstruction_exception_flags_manual(
        self, harness: Harness
    ) -> None:
        """Exceptions during reconstruction are treated as reconstruction failures."""
        harness.recovery.reconstruct_buy_from_chain_detailed.side_effect = RuntimeError(
            "rpc failure"
        )

        result = {
            "pool_address": "pool_recon_exc",
            "prediction": _prediction(pool_address="pool_recon_exc"),
            "intent_id": "intent_exc",
            "tx_signature": "tx_exc",
        }
        receipt: dict[str, Any] = {
            "tx_sig": "tx_exc"
        }  # missing price_usd/qty_out forces reconstruction

        reconstructed = await harness.handler._validate_or_reconstruct_receipt(
            result, receipt
        )

        assert reconstructed is None
        harness.recovery.flag_for_manual_reconciliation.assert_awaited_once_with(
            {
                "intent_id": "intent_exc",
                "pool_address": "pool_recon_exc",
                "tx_signature": "tx_exc",
            },
            "Missing receipt fields, reconstruction failed: rpc failure",
        )

    @pytest.mark.asyncio
    async def test_reconcile_batch_incomplete_receipt_reconstruction_failure_leaves_claim_uncleared(
        self, harness: Harness
    ) -> None:
        """If receipt can't be reconstructed, reconciliation returns early and claims stay uncleared."""
        harness.recovery.reconstruct_buy_from_chain_detailed.return_value = (
            BuyReconstructionResult(
                receipt=None,
                failure_reason="ambiguous stable deltas",
            )
        )

        result = {
            "pool_address": "pool_recon_fail",
            "prediction": _prediction(pool_address="pool_recon_fail"),
            "execution_success": True,
            "execution_receipt": {"tx_sig": "tx_missing_fields"},
            "tx_signature": "tx_missing_fields",
            "intent_id": "intent_2",
            "trade_size": Decimal("1.00"),
        }

        await harness.handler.reconcile_batch([result])

        harness.recovery.flag_for_manual_reconciliation.assert_awaited_once()
        harness.db.clear_claims_and_mark_processed.assert_not_awaited()
        harness.db.clear_claims_and_mark_failed.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_reconcile_batch_incomplete_receipt_reconstruction_success_uses_reconstructed_receipt(
        self, harness: Harness
    ) -> None:
        """Uses on-chain reconstruction result when receipt is incomplete."""
        harness.recovery.reconstruct_buy_from_chain_detailed.return_value = (
            BuyReconstructionResult(
                receipt={
                    "tx_sig": "tx_recon",
                    "price_usd": "2.0",
                    "qty_out": "3.0",
                },
                failure_reason=None,
            )
        )

        result = {
            "pool_address": "pool_recon_ok",
            "prediction": _prediction(pool_address="pool_recon_ok"),
            "execution_success": True,
            "execution_receipt": {"tx_sig": "tx_recon"},
            "tx_signature": "tx_recon",
            "trade_size": Decimal("5.00"),
        }

        await harness.handler.reconcile_batch([result])

        harness.recovery.reconstruct_buy_from_chain_detailed.assert_awaited_once_with(
            "tx_recon",
            "mint_1",
            settlement_mint=USDC_MINT_ADDRESS,
        )
        harness.trade_logger.log_buy.assert_awaited_once()
        logged_receipt = harness.trade_logger.log_buy.await_args.args[0]
        assert logged_receipt["tx_sig"] == "tx_recon"
        assert logged_receipt["pool_address"] == "pool_recon_ok"

    @pytest.mark.asyncio
    async def test_reconcile_batch_missing_settlement_mint_flags_manual_and_skips_position_creation(
        self, harness: Harness
    ) -> None:
        """Confirmed BUYs must fail closed when no settlement rail can be resolved."""
        harness.handler.config.ENABLE_USD1_SETTLEMENT = True
        harness.handler.config.ENABLED_STABLE_SETTLEMENT_MINTS = (
            USDC_MINT_ADDRESS,
            USD1_MINT_ADDRESS,
        )

        result = {
            "pool_address": "pool_missing_settlement",
            "prediction": _prediction(
                pool_address="pool_missing_settlement", quote_mint=None
            ),
            "intent_id": "intent_missing_settlement",
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx_missing_settlement",
                "price_usd": "1.00",
                "qty_out": "2.00",
                "input_mint": None,
                "output_mint": "mint_1",
            },
            "tx_signature": "tx_missing_settlement",
            "trade_size": Decimal("25.00"),
        }

        await harness.handler.reconcile_batch([result])

        harness.registry.create_position.assert_not_awaited()
        harness.bankroll.commit_reservation.assert_not_awaited()
        harness.trade_logger.log_buy.assert_not_awaited()
        harness.db.clear_claims_and_mark_processed.assert_not_awaited()
        harness.recovery.flag_for_manual_reconciliation.assert_awaited_once_with(
            {
                "intent_id": "intent_missing_settlement",
                "pool_address": "pool_missing_settlement",
                "tx_signature": "tx_missing_settlement",
            },
            "settlement_mint could not be resolved from receipt or prediction context",
        )

    @pytest.mark.asyncio
    async def test_reconcile_batch_reconstruction_prefers_persisted_settlement_mint(
        self, harness: Harness
    ) -> None:
        """Incomplete-receipt reconstruction should use the stored rail over quote fallback."""
        harness.recovery.reconstruct_buy_from_chain_detailed.return_value = (
            BuyReconstructionResult(
                receipt={
                    "tx_sig": "tx_usd1_recon",
                    "price_usd": "2.0",
                    "qty_out": "3.0",
                },
                failure_reason=None,
            )
        )

        result = {
            "pool_address": "pool_recon_usd1",
            "prediction": {
                **_prediction(pool_address="pool_recon_usd1"),
                "quote_mint": USDC_MINT_ADDRESS,
            },
            "settlement_mint": USD1_MINT_ADDRESS,
            "execution_success": True,
            "execution_receipt": {"tx_sig": "tx_usd1_recon"},
            "tx_signature": "tx_usd1_recon",
            "trade_size": Decimal("5.00"),
        }

        await harness.handler.reconcile_batch([result])

        harness.recovery.reconstruct_buy_from_chain_detailed.assert_awaited_once_with(
            "tx_usd1_recon",
            "mint_1",
            settlement_mint=USD1_MINT_ADDRESS,
        )
        logged_receipt = harness.trade_logger.log_buy.await_args.args[0]
        assert logged_receipt["input_mint"] == USD1_MINT_ADDRESS
        assert harness.registry.create_position.await_args.kwargs[
            "settlement_mint"
        ] == (USD1_MINT_ADDRESS)

    @pytest.mark.asyncio
    async def test_reconcile_batch_reconstruction_normalizes_sol_pricing_from_trade_size(
        self, harness: Harness
    ) -> None:
        """WSOL-funded reconstruction should derive USD pricing from the known trade size."""
        harness.handler.config.SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING = True
        harness.recovery.reconstruct_buy_from_chain_detailed.return_value = (
            BuyReconstructionResult(
                receipt={
                    "tx_sig": "tx_sol_recon",
                    "price_usd": "0.02",
                    "qty_in": "2.0",
                    "qty_out": "100.0",
                    "input_mint": WSOL_MINT_ADDRESS,
                },
                failure_reason=None,
            )
        )

        result = {
            "pool_address": "pool_recon_sol",
            "prediction": _prediction(pool_address="pool_recon_sol"),
            "settlement_mint": WSOL_MINT_ADDRESS,
            "execution_success": True,
            "execution_receipt": {"tx_sig": "tx_sol_recon"},
            "tx_signature": "tx_sol_recon",
            "trade_size": Decimal("50.00"),
        }

        await harness.handler.reconcile_batch([result])

        logged_receipt = harness.trade_logger.log_buy.await_args.args[0]
        assert logged_receipt["input_mint"] == WSOL_MINT_ADDRESS
        assert logged_receipt["price_usd"] == Decimal("0.5")
        assert logged_receipt["fx_rate"] == Decimal("25")
        assert harness.registry.create_position.await_args.kwargs[
            "entry_price_usd"
        ] == Decimal("0.50000000")

    @pytest.mark.asyncio
    async def test_reconcile_batch_reconstruction_preserves_legacy_wsol_trade_size_normalization_when_flag_off(
        self, harness: Harness
    ) -> None:
        """Flag-off reconciliation should preserve the pre-Phase-3 WSOL fallback."""
        harness.recovery.reconstruct_buy_from_chain_detailed.return_value = (
            BuyReconstructionResult(
                receipt={
                    "tx_sig": "tx_sol_recon_legacy",
                    "price_usd": "0.02",
                    "qty_in": "2.0",
                    "qty_out": "100.0",
                    "input_mint": WSOL_MINT_ADDRESS,
                },
                failure_reason=None,
            )
        )

        result = {
            "pool_address": "pool_recon_sol_legacy",
            "prediction": _prediction(pool_address="pool_recon_sol_legacy"),
            "settlement_mint": WSOL_MINT_ADDRESS,
            "execution_success": True,
            "execution_receipt": {"tx_sig": "tx_sol_recon_legacy"},
            "tx_signature": "tx_sol_recon_legacy",
            "trade_size": Decimal("50.00"),
        }

        await harness.handler.reconcile_batch([result])

        logged_receipt = harness.trade_logger.log_buy.await_args.args[0]
        assert logged_receipt["input_mint"] == WSOL_MINT_ADDRESS
        assert logged_receipt["price_usd"] == Decimal("0.5")
        assert logged_receipt["fx_rate"] == Decimal("25")
        assert harness.registry.create_position.await_args.kwargs[
            "entry_price_usd"
        ] == Decimal("0.50000000")

    @pytest.mark.asyncio
    async def test_validate_or_reconstruct_receipt_quoted_wsol_receipt_reconstructs_before_persist(
        self, harness: Harness
    ) -> None:
        """Quoted WSOL BUY fills must reconstruct before Phase 3 persistence."""
        harness.handler.config.SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING = True
        harness.recovery.reconstruct_buy_from_chain_detailed.return_value = (
            BuyReconstructionResult(
                receipt={
                    "tx_sig": "tx_sol_actualized",
                    "price_usd": "0.02",
                    "qty_in": "2.0",
                    "qty_out": "100.0",
                    "input_mint": WSOL_MINT_ADDRESS,
                    "output_mint": "mint_1",
                    "fx_rate": "25.0",
                },
                failure_reason=None,
            )
        )

        result = {
            "pool_address": "pool_sol_actualized",
            "prediction": _prediction(pool_address="pool_sol_actualized"),
            "settlement_mint": WSOL_MINT_ADDRESS,
            "intent_id": "intent_sol_actualized",
            "tx_signature": "tx_sol_actualized",
            "trade_size": Decimal("50.00"),
        }
        receipt = {
            "tx_sig": "tx_sol_actualized",
            "price_usd": "0.4166666667",
            "qty_in": "2.0",
            "qty_out": "120.0",
            "input_mint": WSOL_MINT_ADDRESS,
            "output_mint": "mint_1",
            "fx_rate": "25.0",
            "fill_actualized": False,
        }

        reconstructed = await harness.handler._validate_or_reconstruct_receipt(
            result, receipt
        )

        assert reconstructed is not None
        assert reconstructed["price_usd"] == Decimal("0.5")
        assert reconstructed["fx_rate"] == Decimal("25")
        harness.recovery.reconstruct_buy_from_chain_detailed.assert_awaited_once_with(
            "tx_sol_actualized",
            "mint_1",
            settlement_mint=WSOL_MINT_ADDRESS,
        )

    @pytest.mark.asyncio
    async def test_validate_or_reconstruct_receipt_quoted_usd1_receipt_reconstructs_before_persist(
        self, harness: Harness
    ) -> None:
        """Quoted USD1 BUY fills must reconstruct before Phase 3 persistence."""
        harness.recovery.reconstruct_buy_from_chain_detailed.return_value = (
            BuyReconstructionResult(
                receipt={
                    "tx_sig": "tx_usd1_actualized",
                    "price_usd": "1.0",
                    "qty_in": "10.0",
                    "qty_out": "100.0",
                    "input_mint": USD1_MINT_ADDRESS,
                    "output_mint": "mint_1",
                },
                failure_reason=None,
            )
        )

        result = {
            "pool_address": "pool_usd1_actualized",
            "prediction": _prediction(
                pool_address="pool_usd1_actualized",
                quote_mint=USD1_MINT_ADDRESS,
            ),
            "settlement_mint": USD1_MINT_ADDRESS,
            "intent_id": "intent_usd1_actualized",
            "tx_signature": "tx_usd1_actualized",
            "trade_size": Decimal("10.00"),
        }
        receipt = {
            "tx_sig": "tx_usd1_actualized",
            "price_usd": "0.9",
            "qty_in": "10.0",
            "qty_out": "120.0",
            "input_mint": USD1_MINT_ADDRESS,
            "output_mint": "mint_1",
            "fill_actualized": False,
        }

        reconstructed = await harness.handler._validate_or_reconstruct_receipt(
            result, receipt
        )

        assert reconstructed is not None
        assert reconstructed["qty_out"] == "100.0"
        assert reconstructed["fill_actualized"] is True
        harness.recovery.reconstruct_buy_from_chain_detailed.assert_awaited_once_with(
            "tx_usd1_actualized",
            "mint_1",
            settlement_mint=USD1_MINT_ADDRESS,
        )

    @pytest.mark.asyncio
    async def test_validate_or_reconstruct_receipt_reconstructed_wsol_reuses_original_fx_metadata(
        self, harness: Harness
    ) -> None:
        """Reconstructed WSOL BUY fills should preserve the execution receipt FX rate."""
        harness.handler.config.SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING = True
        harness.recovery.reconstruct_buy_from_chain_detailed.return_value = (
            BuyReconstructionResult(
                receipt={
                    "tx_sig": "tx_sol_actualized_from_enhanced",
                    "price_usd": "0.019",
                    "qty_in": "1.9",
                    "qty_out": "100.0",
                    "input_mint": WSOL_MINT_ADDRESS,
                    "output_mint": "mint_1",
                    "fill_actualized": True,
                },
                failure_reason=None,
            )
        )

        result = {
            "pool_address": "pool_sol_actualized_from_enhanced",
            "prediction": _prediction(pool_address="pool_sol_actualized_from_enhanced"),
            "settlement_mint": WSOL_MINT_ADDRESS,
            "intent_id": "intent_sol_actualized_from_enhanced",
            "tx_signature": "tx_sol_actualized_from_enhanced",
            "trade_size": Decimal("50.00"),
        }
        receipt = {
            "tx_sig": "tx_sol_actualized_from_enhanced",
            "price_usd": "0.4166666667",
            "qty_in": "2.0",
            "qty_out": "120.0",
            "input_mint": WSOL_MINT_ADDRESS,
            "output_mint": "mint_1",
            "fx_rate": "25.0",
            "fx_estimated": False,
            "fill_actualized": False,
        }

        reconstructed = await harness.handler._validate_or_reconstruct_receipt(
            result, receipt
        )

        assert reconstructed is not None
        assert reconstructed["qty_in"] == "1.9"
        assert reconstructed["qty_out"] == "100.0"
        assert reconstructed["fx_rate"] == Decimal("25")
        assert reconstructed["price_usd"] == Decimal("0.475")
        assert reconstructed["fill_actualized"] is True

    @pytest.mark.asyncio
    async def test_validate_or_reconstruct_receipt_normalization_failure_flags_manual_with_real_reason(
        self, harness: Harness
    ) -> None:
        """Phase 3 normalization failures should surface their true manual reason."""
        harness.handler.config.SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING = True
        harness.recovery.reconstruct_buy_from_chain_detailed.return_value = (
            BuyReconstructionResult(
                receipt={
                    "tx_sig": "tx_sol_bad_recon",
                    "price_usd": "0.02",
                    "qty_out": "100.0",
                    "input_mint": WSOL_MINT_ADDRESS,
                    "output_mint": "mint_1",
                },
                failure_reason=None,
            )
        )

        result = {
            "pool_address": "pool_sol_bad_recon",
            "prediction": _prediction(pool_address="pool_sol_bad_recon"),
            "settlement_mint": WSOL_MINT_ADDRESS,
            "intent_id": "intent_sol_bad_recon",
            "tx_signature": "tx_sol_bad_recon",
        }

        reconstructed = await harness.handler._validate_or_reconstruct_receipt(
            result, {"tx_sig": "tx_sol_bad_recon"}
        )

        assert reconstructed is None
        harness.recovery.flag_for_manual_reconciliation.assert_awaited_once_with(
            {
                "intent_id": "intent_sol_bad_recon",
                "pool_address": "pool_sol_bad_recon",
                "tx_signature": "tx_sol_bad_recon",
            },
            "Reconstructed receipt failed Phase 3 normalization: "
            "WSOL BUY receipt missing trade_size_usd fallback for normalization",
        )


class TestReceiptTypesAndExtraction:
    @pytest.mark.asyncio
    async def test_handle_success_accepts_object_like_receipt_and_uses_attr_tx_sig(
        self, harness: Harness
    ) -> None:
        """Supports receipt-like objects (mapping + tx_sig attribute) for backwards compatibility."""

        class ReceiptObj:
            tx_sig = "tx_obj"

            def __getitem__(self, key: str) -> Any:
                if key == "price_usd":
                    return "1.0"
                if key == "qty_out":
                    return "2.0"
                raise KeyError(key)

        receipt_obj = ReceiptObj()
        harness.handler._validate_or_reconstruct_receipt = AsyncMock(
            return_value=receipt_obj
        )  # type: ignore[method-assign]

        successful: list[str] = []
        failed: list[str] = []
        await harness.handler._handle_success(
            {
                "pool_address": "pool_obj",
                "prediction": _prediction(pool_address="pool_obj"),
                "execution_receipt": {
                    "tx_sig": "ignored",
                    "price_usd": "0",
                    "qty_out": "0",
                },
                "trade_size": Decimal("1.00"),
            },
            harness.session,
            successful,
            failed,
        )

        assert successful == ["pool_obj"]
        harness.registry.create_position.assert_awaited_once()
        assert (
            harness.registry.create_position.await_args.kwargs["tx_sig_entry"]
            == "tx_obj"
        )
        harness.trade_logger.log_buy.assert_awaited_once()
        assert harness.trade_logger.log_buy.await_args.args[0] is receipt_obj

    @pytest.mark.asyncio
    async def test_handle_success_bad_validated_receipt_stops_before_side_effects(
        self, harness: Harness
    ) -> None:
        """If validated receipt is malformed, handler logs error and returns early."""
        harness.handler._validate_or_reconstruct_receipt = AsyncMock(
            return_value={"tx_sig": "tx_bad", "qty_out": "1.0"}  # missing price_usd
        )  # type: ignore[method-assign]

        successful: list[str] = []
        failed: list[str] = []
        await harness.handler._handle_success(
            {
                "pool_address": "pool_bad_receipt",
                "prediction": _prediction(pool_address="pool_bad_receipt"),
                "execution_receipt": {"tx_sig": "tx_bad"},
                "trade_size": Decimal("1.00"),
            },
            harness.session,
            successful,
            failed,
        )

        assert successful == []
        assert failed == []
        harness.registry.create_position.assert_not_awaited()
        harness.trade_logger.log_buy.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_handle_success_unparsable_numeric_receipt_stops_before_side_effects(
        self, harness: Harness
    ) -> None:
        """If receipt numerics cannot be parsed, handler returns before mutating state."""
        harness.handler._validate_or_reconstruct_receipt = AsyncMock(
            return_value={
                "tx_sig": "tx_bad_numeric",
                "price_usd": "not-a-decimal",
                "qty_out": "1.0",
            }
        )  # type: ignore[method-assign]

        successful: list[str] = []
        failed: list[str] = []
        await harness.handler._handle_success(
            {
                "pool_address": "pool_bad_numeric",
                "prediction": _prediction(pool_address="pool_bad_numeric"),
                "execution_receipt": {"tx_sig": "tx_bad_numeric"},
                "trade_size": Decimal("1.00"),
            },
            harness.session,
            successful,
            failed,
        )

        assert successful == []
        assert failed == []
        harness.registry.create_position.assert_not_awaited()
        harness.trade_logger.log_buy.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_handle_success_missing_trade_size_does_not_create_partial_position(
        self, harness: Harness
    ) -> None:
        """A successful result missing settlement size should fail before position creation."""
        successful: list[str] = []
        failed: list[str] = []

        await harness.handler._handle_success(
            {
                "pool_address": "pool_missing_size",
                "prediction": _prediction(pool_address="pool_missing_size"),
                "execution_receipt": {
                    "tx_sig": "tx_missing_size",
                    "price_usd": "1.25",
                    "qty_out": "2.50",
                },
                "reservation_id": 88,
            },
            harness.session,
            successful,
            failed,
        )

        assert successful == []
        assert failed == []
        harness.registry.create_position.assert_not_awaited()
        harness.bankroll.commit_reservation.assert_not_awaited()
        harness.trade_logger.log_buy.assert_not_awaited()


class TestReceiptInputMintValidation:
    """Receipt input_mint must clear the enabled settlement allowlist."""

    @pytest.mark.asyncio
    async def test_handle_success_ignores_unsupported_receipt_input_mint(
        self, harness: Harness
    ) -> None:
        """A reconstructed receipt carrying USDT must not leak as settlement identity."""
        harness.handler.config.ENABLE_USD1_SETTLEMENT = True
        harness.handler.config.ENABLED_STABLE_SETTLEMENT_MINTS = (
            USDC_MINT_ADDRESS,
            USD1_MINT_ADDRESS,
        )
        result = {
            "pool_address": "pool_usdt_leak",
            "prediction": {
                **_prediction(pool_address="pool_usdt_leak"),
                "quote_mint": USDT_MINT_ADDRESS,
            },
            "intent_id": "intent_usdt_leak",
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx_usdt_leak",
                "price_usd": "1.00",
                "qty_out": "2.00",
                "input_mint": USDT_MINT_ADDRESS,
                "output_mint": "mint_1",
            },
            "trade_size": Decimal("5.00"),
        }

        await harness.handler.reconcile_batch([result])

        # USDT is not in ENABLED_STABLE_SETTLEMENT_MINTS; the receipt's
        # input_mint must be rejected and settlement resolution must fall
        # through to quote-context resolution (which also returns None here),
        # so the position is never created on an unsupported rail.
        harness.registry.create_position.assert_not_awaited()
        harness.recovery.flag_for_manual_reconciliation.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_handle_success_accepts_enabled_stable_receipt_input_mint(
        self, harness: Harness
    ) -> None:
        """An enabled stable rail in the receipt wins without further resolution."""
        harness.handler.config.ENABLE_USD1_SETTLEMENT = True
        harness.handler.config.ENABLED_STABLE_SETTLEMENT_MINTS = (
            USDC_MINT_ADDRESS,
            USD1_MINT_ADDRESS,
        )
        result = {
            "pool_address": "pool_usd1_ok",
            "prediction": {
                **_prediction(pool_address="pool_usd1_ok"),
                "quote_mint": USDT_MINT_ADDRESS,
            },
            "execution_success": True,
            "execution_receipt": {
                "tx_sig": "tx_usd1_ok",
                "price_usd": "1.00",
                "qty_out": "2.00",
                "input_mint": USD1_MINT_ADDRESS,
                "output_mint": "mint_1",
            },
            "trade_size": Decimal("5.00"),
        }

        await harness.handler.reconcile_batch([result])

        harness.registry.create_position.assert_awaited_once()
        assert (
            harness.registry.create_position.await_args.kwargs["settlement_mint"]
            == USD1_MINT_ADDRESS
        )


class TestResolveResultSettlementMint:
    """Cover `_resolve_result_settlement_mint` validation behavior."""

    def test_returns_result_settlement_mint_when_set(self, harness: Harness) -> None:
        """Explicit result settlement_mint wins over any quote_mint fallback."""
        harness.handler.config.ENABLED_STABLE_SETTLEMENT_MINTS = (USDC_MINT_ADDRESS,)
        result: dict[str, Any] = {
            "settlement_mint": USD1_MINT_ADDRESS,
            "prediction": {
                **_prediction(),
                "quote_mint": USDT_MINT_ADDRESS,
            },
        }
        assert (
            harness.handler._resolve_result_settlement_mint(result) == USD1_MINT_ADDRESS
        )

    def test_returns_quote_mint_when_it_is_enabled_stable(
        self, harness: Harness
    ) -> None:
        """Enabled stable quote_mints are accepted as settlement rails."""
        harness.handler.config.ENABLED_STABLE_SETTLEMENT_MINTS = (
            USDC_MINT_ADDRESS,
            USD1_MINT_ADDRESS,
        )
        result: dict[str, Any] = {
            "prediction": {
                **_prediction(),
                "quote_mint": USD1_MINT_ADDRESS,
            },
        }
        assert (
            harness.handler._resolve_result_settlement_mint(result) == USD1_MINT_ADDRESS
        )

    def test_returns_none_when_quote_mint_is_known_but_not_enabled(
        self, harness: Harness
    ) -> None:
        """Known-but-not-enabled stables must force manual reconciliation.

        Previously, a USDT quote_mint could leak into the persisted settlement
        identity even when USDT was not an enabled settlement rail.
        """
        harness.handler.config.ENABLED_STABLE_SETTLEMENT_MINTS = (
            USDC_MINT_ADDRESS,
            USD1_MINT_ADDRESS,
        )
        result: dict[str, Any] = {
            "prediction": {
                **_prediction(),
                "quote_mint": USDT_MINT_ADDRESS,
            },
        }
        assert harness.handler._resolve_result_settlement_mint(result) is None

    def test_returns_none_when_quote_mint_is_unrecognized(
        self, harness: Harness
    ) -> None:
        """A fully unknown quote_mint must also force manual reconciliation."""
        harness.handler.config.ENABLED_STABLE_SETTLEMENT_MINTS = (USDC_MINT_ADDRESS,)
        result: dict[str, Any] = {
            "prediction": {
                **_prediction(),
                "quote_mint": "RandomUnknownMintAddress111111111111111",
            },
        }
        assert harness.handler._resolve_result_settlement_mint(result) is None

    def test_single_enabled_stable_fallback_still_fires_when_quote_mint_missing(
        self, harness: Harness
    ) -> None:
        """The single-stable fallback still applies when quote_mint is absent."""
        harness.handler.config.ENABLED_STABLE_SETTLEMENT_MINTS = (USDC_MINT_ADDRESS,)
        result: dict[str, Any] = {"prediction": _prediction(quote_mint=None)}
        assert (
            harness.handler._resolve_result_settlement_mint(result) == USDC_MINT_ADDRESS
        )

    def test_returns_sol_for_sol_quoted_when_enabled(self, harness: Harness) -> None:
        """WSOL quote remains supported when SOL input is enabled."""
        harness.handler.config.ENABLE_SOL_INPUT = True
        result: dict[str, Any] = {
            "prediction": {
                **_prediction(),
                "quote_mint": WSOL_MINT_ADDRESS,
            },
        }
        assert (
            harness.handler._resolve_result_settlement_mint(result) == WSOL_MINT_ADDRESS
        )
