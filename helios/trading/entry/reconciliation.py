# helios/trading/entry/reconciliation.py
"""Phase 3 (Reconciliation) handling for trading results."""

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import logging
from typing import Any, cast

from helios.config import AppConfig
from helios.constants import (
    OPEN_POSITION_STATE_FLOOR_ENABLED,
    POSITION_BOOST_TTL_MINUTES,
    USDC_MINT_ADDRESS,
    WSOL_ADDRESS,
    WSOL_MINT_ADDRESS,
)
from helios.database.core import DbCore
from helios.database.trading import TradingDataAccess
from helios.trading.bankroll import BankrollManager
from helios.trading.fx_accounting import (
    ReceiptNormalizationError,
    apply_legacy_wsol_trade_size_context,
    is_wsol_buy_receipt,
    normalize_wsol_buy_receipt,
)
from helios.trading.logger import ExecutedTradesLogger
from helios.trading.metrics import TradingMetricsManager
from helios.trading.recovery.manager import RecoveryManager
from helios.trading.registry import OpenPositionRegistry
from helios.trading.result_types import (
    PositionCreateFailed,
    PositionCreated,
    PositionExists,
    ReservationCommitted,
    ReservationRolledBack,
)
from helios.trading.schemas.processing import ProcessingResult


def _log_best_effort(
    log_call: Callable[..., object], message: str, *args: object, **kwargs: object
) -> None:
    try:
        log_call(message, *args, **kwargs)
    except Exception:
        pass


class ReconciliationHandler:
    """Handles Phase 3 (Reconciliation) of processing results in an atomic transaction.

    This class is responsible for:
    - Persisting security check results
    - Handling blocked/failed/successful outcomes
    - Creating positions for successful trades
    - Refunding capital for failed trades
    - Managing boost flags for the pipeline state floor
    - Clearing claims and marking predictions as processed/failed/blocked
    """

    def __init__(
        self,
        config: AppConfig,
        db_core: DbCore,
        bankroll: BankrollManager,
        registry: OpenPositionRegistry,
        trade_logger: ExecutedTradesLogger,
        metrics: TradingMetricsManager,
        recovery_manager: RecoveryManager,
    ):
        self.config = config
        self.db_core = db_core
        self.db = TradingDataAccess(db_core)
        self.bankroll = bankroll
        self.registry = registry
        self.trade_logger = trade_logger
        self.metrics = metrics
        self.recovery_manager = recovery_manager
        self.logger = logging.getLogger(self.__class__.__name__)

    @staticmethod
    def _receipt_lookup(receipt: object, key: str) -> Any | None:
        """Read a receipt field from either a mapping or an object-like stub."""
        if isinstance(receipt, dict):
            return receipt.get(key)

        getter = getattr(receipt, "__getitem__", None)
        if callable(getter):
            try:
                return getter(key)
            except Exception:
                pass

        return getattr(receipt, key, None)

    @classmethod
    def _receipt_for_logging(cls, receipt: object, pool_address: str) -> dict[str, Any]:
        """Normalize receipt-like objects to the dict shape expected by the logger."""
        if isinstance(receipt, dict):
            payload = dict(receipt)
        else:
            payload = {}
            for key in (
                "tx_sig",
                "price_usd",
                "qty_in",
                "qty_out",
                "fee_lamports",
                "fee_usd",
                "fee_estimated",
                "fx_rate",
                "fx_estimated",
                "slippage_bps",
                "slot",
                "block_time",
                "input_mint",
                "output_mint",
            ):
                value = cls._receipt_lookup(receipt, key)
                if value is not None:
                    payload[key] = value

        payload["pool_address"] = pool_address
        return payload

    def _is_accepted_settlement_mint(self, mint: object) -> bool:
        """Return True when ``mint`` is a rail the runtime may use for settlement.

        Reconstructed receipts can carry an ``input_mint`` pulled directly from
        on-chain state. Before persisting it as position identity, validate
        against the enabled rails (or WSOL when SOL input is enabled) so
        unsupported stables cannot leak into ``open_positions``.
        """
        if not isinstance(mint, str) or not mint:
            return False
        if mint in (WSOL_ADDRESS, WSOL_MINT_ADDRESS):
            return bool(getattr(self.config, "ENABLE_SOL_INPUT", False))
        enabled_stable_mints = tuple(
            str(m)
            for m in getattr(
                self.config,
                "ENABLED_STABLE_SETTLEMENT_MINTS",
                (USDC_MINT_ADDRESS,),
            )
        )
        return mint in enabled_stable_mints

    def _resolve_result_settlement_mint(self, result: ProcessingResult) -> str | None:
        """Return the best-known settlement rail for a processed BUY result."""
        settlement_mint = result.get("settlement_mint")
        if isinstance(settlement_mint, str):
            return settlement_mint

        quote_mint = result["prediction"].get("quote_mint")
        if (
            isinstance(quote_mint, str)
            and quote_mint in (WSOL_ADDRESS, WSOL_MINT_ADDRESS)
            and getattr(self.config, "ENABLE_SOL_INPUT", False)
        ):
            return WSOL_MINT_ADDRESS
        enabled_stable_mints = tuple(
            str(mint)
            for mint in getattr(
                self.config,
                "ENABLED_STABLE_SETTLEMENT_MINTS",
                (USDC_MINT_ADDRESS,),
            )
        )
        if isinstance(quote_mint, str):
            # Only accept quote_mints that are an enabled
            # settlement rail. Unvalidated known-but-not-enabled mints (e.g.
            # USDT when only USDC/USD1 are enabled) must force manual
            # reconciliation rather than being persisted as settlement identity.
            if quote_mint in enabled_stable_mints:
                return quote_mint
            return None
        if len(enabled_stable_mints) == 1:
            return enabled_stable_mints[0]
        return None

    def _apply_receipt_mint_defaults(
        self, result: ProcessingResult, receipt: dict[str, Any]
    ) -> dict[str, Any]:
        """Backfill mint fields so later persistence uses the resolved rail contract."""
        payload = dict(receipt)
        payload.setdefault("output_mint", result["prediction"]["main_token_address"])
        settlement_mint = self._resolve_result_settlement_mint(result)
        if settlement_mint is not None:
            payload.setdefault("input_mint", settlement_mint)
        return payload

    def _fx_aware_accounting_enabled(self) -> bool:
        """Return whether Phase 3 WSOL accounting normalization is enabled."""
        return bool(
            getattr(self.config, "SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING", False)
        )

    @staticmethod
    def _trade_size_usd_from_result(result: ProcessingResult) -> Decimal | None:
        """Return the best-known reserved USD size for normalization fallback."""
        trade_size = result.get("trade_size") or result.get("reserved_amount")
        if trade_size is None:
            return None
        try:
            return Decimal(str(trade_size))
        except Exception:
            return None

    def _normalize_buy_receipt_for_accounting(
        self,
        result: ProcessingResult,
        receipt: dict[str, Any],
        *,
        allow_trade_size_fallback: bool,
    ) -> dict[str, Any]:
        """Normalize WSOL BUY receipts when Phase 3 accounting is enabled."""
        payload = dict(receipt)
        if not is_wsol_buy_receipt(payload):
            return payload
        if not self._fx_aware_accounting_enabled():
            if not allow_trade_size_fallback:
                return payload
            return apply_legacy_wsol_trade_size_context(
                payload,
                trade_size_usd=self._trade_size_usd_from_result(result),
            )
        return normalize_wsol_buy_receipt(
            payload,
            trade_size_usd=self._trade_size_usd_from_result(result),
            allow_trade_size_fallback=allow_trade_size_fallback,
        )

    def _receipt_requires_actualized_buy_reconstruction(
        self, result: ProcessingResult, receipt: dict[str, Any]
    ) -> bool:
        """Return True when a BUY receipt is still carrying quoted fill data."""
        expected_output_mint = result["prediction"].get("main_token_address")
        return (
            receipt.get("fill_actualized") is False
            and isinstance(expected_output_mint, str)
            and receipt.get("output_mint") == expected_output_mint
        )

    async def reconcile_batch(self, results: list[ProcessingResult]) -> None:
        """Atomically reconciles the results of Phase 2.

        Args:
            results: List of ProcessingResult from Phase 2 processing
        """
        successful_pools: list[str] = []
        failed_pools: list[str] = []
        blocked_pools: list[str] = []

        # Start the reconciliation transaction
        async with self.db_core.transaction_session() as session:
            for index, result in enumerate(results):
                # Skip critical failures (leave claim for the RecoveryManager/Reaper)
                if result.get("critical_failure"):
                    _log_best_effort(
                        self.logger.warning,
                        f"Skipping reconciliation for {result['pool_address']} "
                        f"due to critical failure in Phase 2.",
                    )
                    continue

                # C2 hardening: per-row PostgreSQL savepoint. A late raise inside
                # any handler (e.g. set_pipeline_boost_flag, log_buy, the explicit
                # RuntimeError on a non-Committed reservation) used to tear down
                # the whole batch, rolling back already-confirmed sibling rows.
                # ROLLBACK TO SAVEPOINT recovers the per-row writes (and the
                # PostgreSQL aborted-statement state) without poisoning siblings.
                #
                # We snapshot the cleanup-list lengths *before* the savepoint and
                # restore them on rollback so Python state stays symmetric with
                # the DB rollback. Without this, a transient `RELEASE SAVEPOINT`
                # failure could leave the row's pool in `successful_pools` after
                # its writes were rolled back, causing `clear_claims_and_mark_*`
                # to silently process a non-existent trade — leaking capital and
                # hiding it from the reaper (in_flight=FALSE).
                savepoint_name = f"phase3_row_{index}"
                successful_len_before = len(successful_pools)
                failed_len_before = len(failed_pools)
                blocked_len_before = len(blocked_pools)
                await session.execute(f"SAVEPOINT {savepoint_name}")
                try:
                    # Persist security results if available
                    security_result = result.get("security_result")
                    if security_result is not None:
                        await self.db.update_security_result(
                            pool_address=result["pool_address"],
                            security_check_result=security_result,
                            security_check_status=(
                                "blocked" if result.get("block_reason") else "completed"
                            ),
                            session=session,
                        )

                    # Handle outcomes
                    if result.get("block_reason"):
                        await self._handle_block(result, session, blocked_pools)
                    elif result.get("permanent_failure"):
                        await self._handle_permanent_failure(
                            result, session, blocked_pools
                        )
                    elif result.get("execution_success"):
                        await self._handle_success(
                            result, session, successful_pools, failed_pools
                        )
                    elif result.get("reservation_succeeded"):
                        # Failed execution, but capital was reserved
                        await self._handle_execution_failure(
                            result, session, failed_pools
                        )
                    else:
                        # Skipped (e.g., low score, dry run) or decision failure
                        failed_pools.append(result["pool_address"])

                    await session.execute(f"RELEASE SAVEPOINT {savepoint_name}")
                except Exception as exc:
                    # Log first — the original exception may be lost if the
                    # subsequent rollback SQL also raises (broken connection).
                    _log_best_effort(
                        self.logger.critical,
                        "[Phase 3] Row %s isolated via savepoint after %s: %s; "
                        "claim left in_flight for reaper recovery",
                        result["pool_address"],
                        type(exc).__name__,
                        exc,
                    )
                    # Restore Python cleanup-list state so it stays symmetric
                    # with the DB-level savepoint rollback. Handlers that
                    # appended before the raise (or after a now-rolled-back
                    # success path on RELEASE failure) must not contribute to
                    # the finalize block's clear_claims_and_mark_* calls.
                    del successful_pools[successful_len_before:]
                    del failed_pools[failed_len_before:]
                    del blocked_pools[blocked_len_before:]
                    # Roll back this row's DB writes. If ROLLBACK TO SAVEPOINT
                    # itself fails (broken connection / dead session) there is
                    # no in-transaction recovery — the exception propagates and
                    # the outer transaction aborts. The reaper then picks up
                    # every claim, no worse than today's batch-poisoning case.
                    await session.execute(f"ROLLBACK TO SAVEPOINT {savepoint_name}")
                    await session.execute(f"RELEASE SAVEPOINT {savepoint_name}")
                    continue

            # Finalize: Clear claims and mark final status in DB
            if successful_pools:
                await self.db.clear_claims_and_mark_processed(session, successful_pools)
            if failed_pools:
                await self.db.clear_claims_and_mark_failed(session, failed_pools)
            if blocked_pools:
                # Blocked ones are already marked by handlers, just ensure claims are cleared
                await self.db.clear_claims_and_mark_failed(session, blocked_pools)

            _log_best_effort(
                self.logger.info,
                f"[Phase 3] Complete: {len(successful_pools)} succeeded, "
                f"{len(failed_pools)} failed, {len(blocked_pools)} blocked. "
                f"Transaction committed.",
            )

    # --- Outcome Handlers ---

    async def _handle_block(
        self, result: ProcessingResult, session: Any, blocked_pools: list[str]
    ) -> None:
        """Handle security blocks."""
        block_reason = result.get("block_reason")
        if block_reason is None:
            _log_best_effort(
                self.logger.error,
                "Missing block_reason for blocked pool %s",
                result["pool_address"],
            )
            return
        await self.db.mark_prediction_blocked(
            session, result["pool_address"], block_reason
        )
        blocked_pools.append(result["pool_address"])

    async def _handle_permanent_failure(
        self, result: ProcessingResult, session: Any, blocked_pools: list[str]
    ) -> None:
        """Handle permanent failures (e.g., Dust, Program Error). Refund and block."""
        permanent_reason = result.get("permanent_reason") or "permanent_failure"
        # Roll back capital reservation if present
        reservation_id = result.get("reservation_id")
        if reservation_id is not None:
            rollback_result = await self.bankroll.rollback_reservation(
                reservation_id=reservation_id,
                notes=f"Permanent failure: {permanent_reason}",
                session=session,
            )
            if isinstance(rollback_result, ReservationRolledBack):
                _log_best_effort(
                    self.logger.info,
                    "Rolled back reservation %s due to permanent failure: %s",
                    reservation_id,
                    permanent_reason,
                )
            else:
                _log_best_effort(
                    self.logger.warning,
                    "Could not roll back reservation %s during permanent failure "
                    "handling: %s",
                    reservation_id,
                    rollback_result.message,
                )

        # Block prediction
        await self.db.mark_prediction_blocked(
            session, result["pool_address"], permanent_reason
        )
        blocked_pools.append(result["pool_address"])

    async def _handle_execution_failure(
        self, result: ProcessingResult, session: Any, failed_pools: list[str]
    ) -> None:
        """Handle execution failures (non-permanent). Rollback reservation.

        Note: If execution failed, the reservation should already be rolled back
        in Phase 2. This is a safety check for any edge cases.
        """
        reservation_id = result.get("reservation_id")
        if reservation_id is not None and not result.get(
            "reservation_rolled_back", False
        ):
            # Reservation wasn't rolled back in Phase 2 - do it now
            rollback_result = await self.bankroll.rollback_reservation(
                reservation_id=reservation_id,
                notes="Execution failed - Phase 3 rollback",
                session=session,
            )
            if isinstance(rollback_result, ReservationRolledBack):
                _log_best_effort(
                    self.logger.info,
                    f"Rolled back reservation {reservation_id} "
                    f"for {result['pool_address']} in reconciliation",
                )
            else:
                _log_best_effort(
                    self.logger.warning,
                    "Phase-3 rollback did not resolve reservation %s for %s: %s",
                    reservation_id,
                    result["pool_address"],
                    rollback_result.message,
                )
        failed_pools.append(result["pool_address"])

    async def _handle_success(
        self,
        result: ProcessingResult,
        session: Any,
        successful_pools: list[str],
        failed_pools: list[str],
    ) -> None:
        """Handle successful execution: Create position, log trade, manage boost."""
        receipt = result.get("execution_receipt") or {}
        pool_address = result["pool_address"]
        prediction = result["prediction"]

        # 1. Validate Receipt and Handle Potential Reconstruction
        validated_receipt = await self._validate_or_reconstruct_receipt(result, receipt)

        if not validated_receipt:
            # Reconstruction failed or receipt critically incomplete.
            # The recovery manager has already been notified.
            # We skip reconciliation (leave claim for reaper).
            return

        # 2. Extract finalized quantities
        try:
            entry_price_raw = self._receipt_lookup(validated_receipt, "price_usd")
            entry_qty_raw = self._receipt_lookup(validated_receipt, "qty_out")
            tx_sig = self._receipt_lookup(validated_receipt, "tx_sig")
            if entry_price_raw is None or entry_qty_raw is None or tx_sig is None:
                _log_best_effort(
                    self.logger.error,
                    "Validated receipt for %s is missing required fields",
                    pool_address,
                )
                return

            entry_price_usd = Decimal(str(entry_price_raw)).quantize(Decimal("1e-8"))
            entry_qty = Decimal(str(entry_qty_raw)).quantize(Decimal("1e-12"))
        except Exception as e:
            _log_best_effort(
                self.logger.error,
                f"Failed to process validated receipt quantities for {pool_address}: {e}",
            )
            return

        trade_size = result.get("trade_size") or result.get("reserved_amount")
        if trade_size is None:
            _log_best_effort(
                self.logger.critical,
                "Successful trade for %s missing trade_size/reserved_amount",
                pool_address,
            )
            return

        # The receipt's input_mint may have been populated from
        # on-chain state during reconstruction — validate it against the
        # enabled settlement rails before persisting it as position identity.
        receipt_input_mint = self._receipt_lookup(validated_receipt, "input_mint")
        if self._is_accepted_settlement_mint(receipt_input_mint):
            resolved_settlement_mint = receipt_input_mint
        else:
            resolved_settlement_mint = self._resolve_result_settlement_mint(result)
        if resolved_settlement_mint is None:
            _log_best_effort(
                self.logger.critical,
                "Cannot determine settlement_mint for %s; leaving claim for recovery",
                pool_address,
            )
            intent_id = result.get("intent_id")
            if intent_id is not None:
                await self.recovery_manager.flag_for_manual_reconciliation(
                    {
                        "intent_id": intent_id,
                        "pool_address": pool_address,
                        "tx_signature": tx_sig,
                    },
                    "settlement_mint could not be resolved from receipt or prediction context",
                )
            return

        # 3. Create Open Position
        try:
            # Try with session first (for transactional consistency)
            try:
                position_result = await self.registry.create_position(
                    pool_address=pool_address,
                    token_mint_address=prediction["main_token_address"],
                    tx_sig_entry=tx_sig,
                    entry_price_usd=entry_price_usd,
                    entry_qty=entry_qty,
                    settlement_mint=resolved_settlement_mint,
                    exit_policy_id=prediction.get("exit_policy_id"),
                    exit_policy_version=prediction.get("exit_policy_version"),
                    exit_target_multiple=prediction.get("exit_target_multiple"),
                    exit_max_hold_seconds=prediction.get("exit_max_hold_seconds"),
                    session=session,
                )
            except TypeError:
                # Fallback without session for older registry versions
                position_result = await self.registry.create_position(
                    pool_address=pool_address,
                    token_mint_address=prediction["main_token_address"],
                    tx_sig_entry=tx_sig,
                    entry_price_usd=entry_price_usd,
                    entry_qty=entry_qty,
                    settlement_mint=resolved_settlement_mint,
                    exit_policy_id=prediction.get("exit_policy_id"),
                    exit_policy_version=prediction.get("exit_policy_version"),
                    exit_target_multiple=prediction.get("exit_target_multiple"),
                    exit_max_hold_seconds=prediction.get("exit_max_hold_seconds"),
                )
        except Exception as e:
            _log_best_effort(
                self.logger.error,
                f"Failed to create position for pool {pool_address}: {e}",
            )
            position_result = PositionCreateFailed(code="db_error", message=str(e))

        if not isinstance(
            position_result,
            (PositionCreated, PositionExists, PositionCreateFailed),
        ):
            _log_best_effort(
                self.logger.error,
                "Unexpected position result type %s for %s; leaving claim for "
                "manual reconciliation",
                type(position_result).__name__,
                pool_address,
            )
            position_result = PositionCreateFailed(
                code="db_error",
                message=(
                    "Unexpected position result type after confirmed execution: "
                    f"{type(position_result).__name__}"
                ),
            )

        # 4. Finalize Success or Handle Position Persistence Ambiguity
        if isinstance(position_result, PositionCreated):
            # Two-Phase Protocol: Commit the reservation for successful trade.
            # The committed cost basis must include the BUY
            # fee so bankroll and realized PnL stay USD-accurate.
            reservation_id = result.get("reservation_id")
            if reservation_id is not None:
                receipt_for_cost = (
                    validated_receipt
                    if isinstance(validated_receipt, dict)
                    else self._receipt_for_logging(validated_receipt, pool_address)
                )
                actual_cost_usd = await self.trade_logger.compute_buy_actual_cost_usd(
                    receipt_for_cost, trade_size
                )
                commit_result = await self.bankroll.commit_reservation(
                    reservation_id=reservation_id,
                    actual_cost_usd=actual_cost_usd,
                    session=session,
                )
                if not isinstance(commit_result, ReservationCommitted):
                    raise RuntimeError(
                        f"Failed to commit reservation {reservation_id} "
                        f"for {pool_address}"
                    )

                _log_best_effort(
                    self.logger.info,
                    f"Committed reservation {reservation_id} " f"for {pool_address}",
                )

            receipt_for_logging = (
                self._receipt_for_logging(validated_receipt, pool_address)
                if isinstance(validated_receipt, dict)
                else cast(Any, validated_receipt)
            )

            await self.trade_logger.log_buy(
                receipt_for_logging,
                position_result.position_id,
                trade_size,
                session=session,
            )

            # Mark the execution intent as reconciled so its
            # stable-rail lock is released. Legacy paths may not carry an
            # intent_id, so guard the call.
            intent_id = result.get("intent_id")
            if intent_id is not None:
                await self.db.update_intent_reconciled(session, intent_id)

            # FEAT-103: Set boost flag.
            #
            # M2 hardening: the boost flag is a pipeline-observability concern
            # (signals the pipeline service to collect data more frequently
            # for this pool). It must not be load-bearing for trade
            # durability. We wrap the write in a nested savepoint so a boost
            # failure rolls back to that savepoint only — the row's confirmed
            # position/commit/log/intent_reconciled writes remain durable and
            # the row continues to successful_pools. The pool simply will not
            # be boosted in pipeline_state (the pipeline falls back to its
            # default sampling cadence).
            if OPEN_POSITION_STATE_FLOOR_ENABLED:
                boost_until = datetime.now(timezone.utc) + timedelta(
                    minutes=POSITION_BOOST_TTL_MINUTES
                )
                boost_savepoint = "phase3_boost_flag"
                # RELEASE happens unconditionally below. Either the boost
                # write succeeded (savepoint still active and ready to be
                # released) or we rolled back to the savepoint (still active
                # and ready to be released). This avoids a benign success-
                # path RELEASE failure cascading into a ROLLBACK TO against
                # an already-released savepoint, which would error out and
                # drag the row's confirmed BUY through the outer C2 rollback.
                await session.execute(f"SAVEPOINT {boost_savepoint}")
                try:
                    await self.db.set_pipeline_boost_flag(
                        pool_address, boost_until, session=session
                    )
                    _log_best_effort(
                        self.logger.debug,
                        f"Set boost flag for {pool_address} until {boost_until}",
                    )
                except Exception as boost_exc:
                    # Best-effort: roll back the boost write only and continue.
                    # If ROLLBACK TO SAVEPOINT itself fails (broken connection)
                    # the exception propagates and is caught by the outer
                    # per-row savepoint handler in reconcile_batch.
                    await session.execute(f"ROLLBACK TO SAVEPOINT {boost_savepoint}")
                    _log_best_effort(
                        self.logger.warning,
                        "[Phase 3] Boost flag write failed for %s: %s; trade "
                        "is durable but pool will revert to default sampling "
                        "cadence and may transition INACTIVE on its normal "
                        "lifecycle schedule despite an open position",
                        pool_address,
                        boost_exc,
                    )
                    # Emit a Prometheus counter so ops can alarm on sustained
                    # boost-write outages without grepping logs. Best-effort:
                    # never let the metric path mutate trade outcomes.
                    try:
                        await self.metrics.increment_boost_flag_write_failed()
                    except Exception:
                        pass
                await session.execute(f"RELEASE SAVEPOINT {boost_savepoint}")

            successful_pools.append(pool_address)
        else:
            intent_id = result.get("intent_id")
            position_issue_reason = (
                "position creation returned "
                f"{position_result.code} after confirmed execution"
            )
            if position_result.message:
                position_issue_reason = (
                    f"{position_issue_reason}: {position_result.message}"
                )

            if intent_id is not None:
                await self.recovery_manager.flag_for_manual_reconciliation(
                    {
                        "intent_id": intent_id,
                        "pool_address": pool_address,
                        "tx_signature": tx_sig,
                    },
                    position_issue_reason,
                    session=session,
                )
                _log_best_effort(
                    self.logger.critical,
                    "Manual reconciliation required for %s after confirmed execution "
                    "produced %s",
                    pool_address,
                    position_result.code,
                )
                return

            _log_best_effort(
                self.logger.critical,
                "Confirmed execution for %s produced %s and no intent_id; leaving "
                "claim untouched for recovery (%s)",
                pool_address,
                position_result.code,
                position_issue_reason,
            )

    async def _validate_or_reconstruct_receipt(
        self, result: ProcessingResult, receipt: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Ensures the receipt is complete, attempting on-chain reconstruction if necessary."""
        pool_address = result["pool_address"]

        payload = self._apply_receipt_mint_defaults(result, receipt)

        # Check for required fields
        has_price = "price_usd" in payload
        has_qty = "qty_out" in payload
        has_sig = "tx_sig" in receipt or result.get("tx_signature") is not None

        if (
            has_price
            and has_qty
            and has_sig
            and "input_mint" in payload
            and "output_mint" in payload
            and not self._receipt_requires_actualized_buy_reconstruction(
                result, payload
            )
        ):
            try:
                return self._normalize_buy_receipt_for_accounting(
                    result,
                    payload,
                    allow_trade_size_fallback=False,
                )
            except ReceiptNormalizationError:
                pass

        # CRITICAL: Incomplete receipt detected
        _log_best_effort(
            self.logger.critical,
            f"INCOMPLETE RECEIPT: Pool {pool_address}. Attempting on-chain reconstruction.",
        )

        # Determine the transaction signature
        tx_sig = receipt.get("tx_sig") or result.get("tx_signature") or "MISSING_TX"

        if tx_sig == "MISSING_TX":
            # Cannot reconstruct without a signature. Flag for manual review.
            intent_id = result.get("intent_id")
            if intent_id is not None:
                intent = {
                    "intent_id": intent_id,
                    "pool_address": pool_address,
                    "tx_signature": tx_sig,
                }
                await self.recovery_manager.flag_for_manual_reconciliation(
                    intent, "Missing receipt fields and tx_signature"
                )
            return None

        settlement_mint = self._resolve_result_settlement_mint(result)

        # Attempt reconstruction using the RecoveryManager
        reconstruction_failure_reason: str | None = None
        try:
            if settlement_mint is not None:
                reconstruction = (
                    await self.recovery_manager.reconstruct_buy_from_chain_detailed(
                        tx_sig,
                        result["prediction"]["main_token_address"],
                        settlement_mint=settlement_mint,
                    )
                )
            else:
                reconstruction = (
                    await self.recovery_manager.reconstruct_buy_from_chain_detailed(
                        tx_sig,
                        result["prediction"]["main_token_address"],
                    )
                )
            reconstructed = reconstruction.receipt
            reconstruction_failure_reason = reconstruction.failure_reason
        except Exception as e:
            _log_best_effort(
                self.logger.error,
                f"Reconstruction attempt failed for {pool_address}: {e}",
            )
            reconstructed = None
            detail = str(e).strip()
            reconstruction_failure_reason = (
                detail if detail else f"unexpected error: {type(e).__name__}"
            )

        if reconstructed:
            _log_best_effort(
                self.logger.info,
                f"Successfully reconstructed receipt for {pool_address}.",
            )
            merged_reconstructed = dict(payload)
            merged_reconstructed.update(reconstructed)
            reconstructed_payload = self._apply_receipt_mint_defaults(
                result, merged_reconstructed
            )
            normalized_payload: dict[str, Any] | None
            try:
                normalized_payload = self._normalize_buy_receipt_for_accounting(
                    result,
                    reconstructed_payload,
                    allow_trade_size_fallback=True,
                )
            except ReceiptNormalizationError as exc:
                reconstruction_failure_reason = str(exc)
                normalized_payload = None
            if (
                isinstance(normalized_payload, dict)
                and "input_mint" in normalized_payload
                and "output_mint" in normalized_payload
            ):
                normalized_payload["fill_actualized"] = True
                return normalized_payload

            intent_id = result.get("intent_id")
            if intent_id is not None:
                intent = {
                    "intent_id": intent_id,
                    "pool_address": pool_address,
                    "tx_signature": tx_sig,
                }
                manual_reason = "Reconstructed receipt missing settlement mint context"
                if reconstruction_failure_reason:
                    manual_reason = (
                        "Reconstructed receipt failed Phase 3 normalization: "
                        f"{reconstruction_failure_reason}"
                    )
                await self.recovery_manager.flag_for_manual_reconciliation(
                    intent,
                    manual_reason,
                )
            _log_best_effort(
                self.logger.critical,
                "Reconstructed receipt for %s is not safe to persist after "
                "reconstruction. Leaving claim for manual reconciliation. "
                "Reason: %s",
                pool_address,
                reconstruction_failure_reason or "missing settlement mint context",
            )
            return None
        else:
            # Reconstruction failed. Flag for manual review.
            intent_id = result.get("intent_id")
            if intent_id is not None:
                intent = {
                    "intent_id": intent_id,
                    "pool_address": pool_address,
                    "tx_signature": tx_sig,
                }
                manual_reason = "Missing receipt fields, reconstruction failed"
                if reconstruction_failure_reason:
                    manual_reason = f"{manual_reason}: {reconstruction_failure_reason}"
                await self.recovery_manager.flag_for_manual_reconciliation(
                    intent, manual_reason
                )
            _log_best_effort(
                self.logger.critical,
                "Could not reconstruct receipt for %s. Leaving claim for reaper. "
                "Reason: %s",
                pool_address,
                reconstruction_failure_reason or "unknown",
            )
            return None
