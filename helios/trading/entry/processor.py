# helios/trading/entry/processor.py
"""Phase 2 (Decision and Execution) processing for BUY predictions."""

from dataclasses import dataclass, field
from decimal import Decimal
import inspect
import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from helios.config import AppConfig
from helios.constants import (
    USDC_MINT_ADDRESS,
    USDT_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
    WSOL_ADDRESS,
    WSOL_MINT_ADDRESS,
)
from helios.database.core import DbCore
from helios.database.trading import TradingDataAccess
from helios.trading.bankroll import BankrollManager
from helios.trading.common.execution_handler import TradeExecutionHandler
from helios.trading.engine import DecisionAndRiskEngine
from helios.trading.entry.screening import TradeScreener
from helios.trading.executor import (
    DustTradeError,
    PermanentProgramError,
    SlippageOnchainError,
    TransactionConfirmationTimeoutError,
    TransactionFailedError,
)
from helios.trading.inventory import build_spendable_rail_inventory
from helios.trading.metrics import TradingMetricsManager
from helios.trading.price_oracle import SolUsdQuote
from helios.trading.registry import (
    RouteSpecificExitMetadataError,
    parse_route_specific_exit_metadata,
)
from helios.trading.result_types import ReservationCreated, ReservationRolledBack
from helios.trading.schemas.prediction_signal import PredictionSignal
from helios.trading.schemas.processing import ProcessingResult
from helios.trading.wallet import (
    FreshSolBalanceUnavailableError,
    FreshWalletBalancesUnavailableError,
    WalletBalanceCache,
)


@dataclass
class _ObservedTxSignatureState:
    """Tracks whether a post-send tx signature is durable enough for recovery."""

    tx_signature: str | None = None
    pending_tx_sig_persisted: bool = False
    intent_tx_sig_persisted: bool = False
    errors: list[str] = field(default_factory=list)


class EntryProcessor:
    """Handles Phase 2 (Decision and Execution) for a single BUY prediction.

    This class encapsulates the logic for:
    1. ML Decision (should we buy?)
    2. Security Screening (is the token safe?)
    3. Capital Reservation (do we have funds?)
    4. Trade Execution (execute the buy on-chain)

    All of Phase 2 happens OUTSIDE database transactions to avoid long locks.
    """

    def __init__(
        self,
        config: AppConfig,
        db_core: DbCore,
        engine: DecisionAndRiskEngine,
        bankroll: BankrollManager,
        screener: TradeScreener,
        execution_handler: TradeExecutionHandler,
        metrics: TradingMetricsManager,
        wallet_cache: WalletBalanceCache | None = None,
        price_oracle: Any | None = None,
    ) -> None:
        self.config = config
        self.db_core = db_core
        self.db = TradingDataAccess(db_core)
        self.engine = engine
        self.bankroll = bankroll
        self.screener = screener
        self.execution_handler = execution_handler
        self.metrics = metrics
        self.wallet_cache = wallet_cache
        self.price_oracle = price_oracle
        self.logger = logging.getLogger(self.__class__.__name__)

    def _log_best_effort(
        self, method_name: str, message: object, *args: object, **kwargs: object
    ) -> None:
        """Keep logging failures from mutating processing outcomes."""
        log_method = getattr(self.logger, method_name)
        try:
            log_method(message, *args, **kwargs)
        except Exception:
            pass

    async def _maybe_get_sol_usd_quote(self) -> SolUsdQuote | None:
        """Return structured SOL/USD quote metadata when the oracle exposes it."""
        if self.price_oracle is None:
            return None
        quote_reader = getattr(self.price_oracle, "get_best_effort_sol_usd_quote", None)
        if quote_reader is None:
            return None
        try:
            maybe_quote = quote_reader()
        except Exception:
            return None
        if not inspect.isawaitable(maybe_quote):
            return None
        resolved_quote = await maybe_quote
        if isinstance(resolved_quote, SolUsdQuote):
            return resolved_quote
        return None

    async def process(
        self, prediction: PredictionSignal, worker_id: str
    ) -> ProcessingResult:
        """Processes a single prediction through Phase 2.

        Args:
            prediction: The prediction dict from predictions_outbox
            worker_id: The ID of the worker processing this prediction

        Returns:
            ProcessingResult containing the outcome of all Phase 2 steps
        """
        result = self._initialize_result(prediction, worker_id)

        try:
            # 1. ML Decision
            if not await self._decide(prediction, result):
                return result

            # 2. Security Check (Delegated to Screener)
            if not await self._screen(prediction, result):
                return result

            # 3. Dry Run Check
            if self.config.TRADING_DRY_RUN:
                trade_size = result.get("trade_size")
                trade_size_display = (
                    f"${trade_size:.2f}" if trade_size is not None else "unknown size"
                )
                self._log_best_effort(
                    "info",
                    f"[Phase 2] DRY RUN: Skipping BUY for {result['pool_address']} "
                    f"({trade_size_display}).",
                )
                result["should_process"] = False
                result["skip_reason"] = "dry_run"
                return result

            # 4. Route-specific exit metadata preflight
            if not await self._preflight_route_specific_exit_metadata(
                prediction, result
            ):
                return result

            # 5. Capital Reservation and Intent Creation
            if not await self._reserve_and_create_intent(prediction, result):
                return result

            # 6. Trade Execution (Delegated to ExecutionHandler)
            await self._execute_trade(prediction, result)

        except Exception as e:
            # Catch-all for unexpected errors during Phase 2 processing
            self._log_best_effort(
                "critical",
                f"Unexpected error during Phase 2 for {result['pool_address']}: {e}",
                exc_info=True,
            )
            result["critical_failure"] = True
            # If an intent was created, attempt to mark it failed
            intent_id = result.get("intent_id")
            if intent_id is not None:
                try:
                    await self.db.update_intent_failed(intent_id)
                except Exception as db_e:
                    self._log_best_effort(
                        "error",
                        f"Failed to mark intent failed during critical error handling: {db_e}",
                    )

        return result

    def _initialize_result(
        self, prediction: PredictionSignal, worker_id: str
    ) -> ProcessingResult:
        """Initializes the ProcessingResult TypedDict."""
        pool_address = prediction.get("pool_address")
        if not pool_address:
            raise ValueError("prediction missing required field: pool_address")

        return ProcessingResult(
            prediction=prediction,
            pool_address=pool_address,
            worker_id=worker_id,
            should_process=False,
            skip_reason=None,
            block_reason=None,
            security_result=None,
            trade_size=None,
            reservation_succeeded=False,
            reservation_id=None,
            reservation_rolled_back=None,
            reserved_amount=None,
            intent_id=None,
            settlement_mint=None,
            execution_success=False,
            execution_receipt=None,
            execution_error=None,
            tx_signature=None,
            entry_fx_rate=None,
            entry_fx_estimated=None,
            permanent_failure=False,
            permanent_reason=None,
            critical_failure=False,
        )

    def _is_sol_mint(self, mint_address: str) -> bool:
        """Check if the given mint address is WSOL (wrapped SOL)."""
        return mint_address in (WSOL_ADDRESS, WSOL_MINT_ADDRESS)

    def _enabled_stable_settlement_mints(self) -> tuple[str, ...]:
        """Return stable settlement rails enabled for the current runtime."""
        configured_mints = getattr(
            self.config,
            "ENABLED_STABLE_SETTLEMENT_MINTS",
            (USDC_MINT_ADDRESS,),
        )
        return tuple(str(mint) for mint in configured_mints)

    def _is_enabled_stable_settlement_mint(self, mint_address: object) -> bool:
        """Return whether the mint is an enabled stable settlement rail."""
        return (
            isinstance(mint_address, str)
            and mint_address in self._enabled_stable_settlement_mints()
        )

    @staticmethod
    def _is_known_stable_quote_mint(mint_address: object) -> bool:
        """Return whether the quote mint is a known stable rail candidate."""
        return isinstance(mint_address, str) and mint_address in {
            USDC_MINT_ADDRESS,
            USDT_MINT_ADDRESS,
            USD1_MINT_ADDRESS,
        }

    def _settlement_rail_label(self, settlement_mint: str) -> str:
        """Return a short operator-facing label for a settlement rail."""
        if settlement_mint == USDC_MINT_ADDRESS:
            return "USDC"
        if settlement_mint == USDT_MINT_ADDRESS:
            return "USDT"
        if settlement_mint == USD1_MINT_ADDRESS:
            return "USD1"
        if settlement_mint == WSOL_MINT_ADDRESS:
            return "SOL"
        return settlement_mint

    async def _record_wallet_capital_mismatch_skip(
        self,
        *,
        quote: str,
        reason: str,
    ) -> None:
        """Best-effort mismatch metric for wallet-side spendability vetoes."""
        try:
            await self.metrics.increment_wallet_capital_mismatch_skip(
                side="BUY",
                quote=quote,
                reason=reason,
            )
        except Exception:
            self._log_best_effort(
                "exception",
                "Failed to record wallet_capital_mismatch_skip metric",
            )

    async def _record_reservation_revalidation_reject(self, *, reason: str) -> None:
        """Best-effort metric for reservation-time revalidation rejects."""
        if getattr(self.config, "LIVE_BUY_CAPITAL_SOURCE", "ledger") != (
            "wallet_reconciled"
        ):
            return
        try:
            await self.metrics.increment_reservation_revalidation_reject(reason=reason)
        except Exception:
            self._log_best_effort(
                "exception",
                "Failed to record reservation_revalidation_reject metric",
            )

    @staticmethod
    def _has_real_tx_signature(tx_sig: object) -> bool:
        """Return True when a tx signature is durable enough for recovery."""
        return (
            isinstance(tx_sig, str)
            and tx_sig != ""
            and tx_sig != "unknown"
            and not tx_sig.startswith("pending_")
        )

    @staticmethod
    def _is_definitive_post_send_failure(exc: BaseException) -> bool:
        """Return True when a post-send exception already proves on-chain failure."""
        if isinstance(exc, TransactionConfirmationTimeoutError):
            return False
        return isinstance(
            exc,
            (TransactionFailedError, SlippageOnchainError, PermanentProgramError),
        )

    def _get_current_settlement_mint(self, prediction: PredictionSignal) -> str | None:
        """Return the settlement rail used by the current WS1/WS2-1 runtime.

        Fail closed for missing or unknown quote mints rather than silently
        normalizing to USDC. The caller treats a ``None`` return as
        ``UNSUPPORTED_SETTLEMENT_RUNTIME`` and skips the trade.
        """
        quote_mint = prediction.get("quote_mint")
        if (
            isinstance(quote_mint, str)
            and self._is_sol_mint(quote_mint)
            and self.config.ENABLE_SOL_INPUT
        ):
            return WSOL_MINT_ADDRESS
        if isinstance(quote_mint, str) and self._is_enabled_stable_settlement_mint(
            quote_mint
        ):
            return quote_mint
        return None

    async def _skip_unsupported_stable_quote_runtime(
        self, prediction: PredictionSignal, result: ProcessingResult
    ) -> bool:
        """Fail closed when a stable-quoted pool reaches trading without rail support."""
        quote_mint = prediction.get("quote_mint")
        if not self._is_known_stable_quote_mint(quote_mint):
            return False
        if self._is_enabled_stable_settlement_mint(quote_mint):
            return False
        if not isinstance(quote_mint, str):
            return False

        rail_label = self._settlement_rail_label(quote_mint)
        self._log_best_effort(
            "warning",
            "Skipping %s: quote rail %s is not enabled for settlement runtime",
            result["pool_address"],
            rail_label,
        )
        try:
            await self.metrics.increment_trade_skip(
                side="BUY",
                quote=rail_label,
                reason="UNSUPPORTED_SETTLEMENT_RUNTIME",
            )
        except Exception:
            self._log_best_effort("exception", "Failed to record trade_skip metric")
        result["should_process"] = False
        result["skip_reason"] = "UNSUPPORTED_SETTLEMENT_RUNTIME"
        return True

    async def _preflight_route_specific_exit_metadata(
        self, prediction: PredictionSignal, result: ProcessingResult
    ) -> bool:
        """Fail closed on malformed route-specific exits before BUY execution."""

        try:
            parse_route_specific_exit_metadata(prediction)
        except RouteSpecificExitMetadataError as exc:
            self._log_best_effort(
                "warning",
                "Skipping %s: invalid route-specific exit metadata: %s",
                result["pool_address"],
                exc,
            )
            try:
                await self.metrics.increment_trade_skip(
                    side="BUY",
                    quote="unknown",
                    reason="invalid_exit_metadata",
                )
            except Exception:
                self._log_best_effort("exception", "Failed to record trade_skip metric")
            result["should_process"] = False
            result["skip_reason"] = "invalid_exit_metadata"
            return False
        return True

    async def _mark_intent_failed_best_effort(self, result: ProcessingResult) -> None:
        """Mark the current execution intent as failed without altering control flow."""
        intent_id = result.get("intent_id")
        if intent_id is None:
            return
        try:
            await self.db.update_intent_failed(intent_id)
        except Exception as intent_err:
            self._log_best_effort(
                "error",
                "Failed to mark intent %s as failed: %s",
                intent_id,
                intent_err,
            )

    async def _decide(
        self, prediction: PredictionSignal, result: ProcessingResult
    ) -> bool:
        """Step 1: ML Decision."""
        decision = await self.engine.should_buy(prediction)
        if not decision.should_buy:
            result["skip_reason"] = decision.reason
            return False

        result["trade_size"] = decision.trade_size_usd
        return True

    async def _screen(
        self, prediction: PredictionSignal, result: ProcessingResult
    ) -> bool:
        """Step 2: Security Screening."""
        (
            security_passed,
            blocked_reason,
            security_json,
        ) = await self.screener.check_token_security(
            prediction["main_token_address"], prediction["pool_address"]
        )

        result["security_result"] = security_json

        if not security_passed:
            result["block_reason"] = blocked_reason
            self._log_best_effort(
                "warning",
                f"Security blocked {result['pool_address']}: {blocked_reason}",
            )
            try:
                await self.metrics.increment_sniffer_blocked()
            except Exception as metric_exc:
                self._log_best_effort(
                    "warning",
                    "Failed to record sniffer-blocked metric for %s: %s",
                    result["pool_address"],
                    metric_exc,
                )
            return False

        return True

    async def _reserve_and_create_intent(
        self, prediction: PredictionSignal, result: ProcessingResult
    ) -> bool:
        """Step 4: Reserve Capital using Two-Phase Protocol.

        This implements PHASE 1 of the Two-Phase Reservation Protocol:
        Creates a PENDING reservation that will be committed or rolled back
        based on trade execution outcome.
        """
        trade_size = result.get("trade_size")
        if trade_size is None:
            raise RuntimeError(
                f"Prediction {result['pool_address']} approved without trade_size"
            )

        if await self._skip_unsupported_stable_quote_runtime(prediction, result):
            return False

        # Two-Phase Protocol: Create PENDING reservation
        reservation = await self.bankroll.reserve_capital_atomic(
            amount_usd=trade_size,
            prediction_pool_address=prediction["pool_address"],
        )

        if isinstance(reservation, ReservationCreated):
            result["reservation_succeeded"] = True
            result["reservation_id"] = reservation.reservation_id
            result["reserved_amount"] = trade_size
            settlement_mint = self._get_current_settlement_mint(prediction)
            if settlement_mint is None:
                # Fail closed and roll the reservation back inline
                # so the bankroll is restored even if Phase 3 reconciliation is
                # aborted before it reaches _handle_execution_failure.
                if reservation.reservation_id is not None:
                    try:
                        rollback_result = await self.bankroll.rollback_reservation(
                            reservation_id=reservation.reservation_id,
                            notes="UNSUPPORTED_SETTLEMENT_RUNTIME",
                        )
                        if isinstance(rollback_result, ReservationRolledBack):
                            result["reservation_rolled_back"] = True
                        else:
                            self._log_best_effort(
                                "error",
                                "Reservation rollback unsuccessful for %s after "
                                "unsupported settlement runtime: %s",
                                reservation.reservation_id,
                                rollback_result.message,
                            )
                    except Exception as rb_exc:
                        self._log_best_effort(
                            "critical",
                            "Failed to rollback reservation %s after unsupported "
                            "settlement runtime: %s",
                            reservation.reservation_id,
                            rb_exc,
                        )
                result["should_process"] = False
                result["skip_reason"] = "UNSUPPORTED_SETTLEMENT_RUNTIME"
                return False
            result["settlement_mint"] = settlement_mint
            intent_id = (
                f"{result['worker_id']}_{result['pool_address']}_{uuid.uuid4().hex[:8]}"
            )
            result["intent_id"] = intent_id

            # Persist the intent before checking spendable rail inventory so
            # concurrent workers observe this pending rail lock instead of
            # overspending the same stable balance.
            try:
                async with self.db_core.transaction_session() as session:
                    await self.db.create_execution_intent(
                        intent_id=intent_id,
                        pool_address=prediction["pool_address"],
                        token_address=prediction["main_token_address"],
                        worker_id=result["worker_id"],
                        trade_type="BUY",
                        amount_usd=trade_size,
                        settlement_mint=settlement_mint,
                        intent_scope="trade",
                        session=session,
                    )
            except Exception as e:
                self._log_best_effort(
                    "error",
                    "Failed to create execution intent for %s: %s",
                    result["pool_address"],
                    e,
                )
                if reservation.reservation_id is not None:
                    try:
                        rollback_result = await self.bankroll.rollback_reservation(
                            reservation_id=reservation.reservation_id,
                            notes=f"INTENT_CREATION_FAILED: {str(e)[:200]}",
                        )
                        if isinstance(rollback_result, ReservationRolledBack):
                            result["reservation_rolled_back"] = True
                        else:
                            self._log_best_effort(
                                "error",
                                "Reservation rollback unsuccessful for %s after "
                                "intent creation failure: %s",
                                reservation.reservation_id,
                                rollback_result.message,
                            )
                    except Exception as rb_exc:
                        self._log_best_effort(
                            "critical",
                            "Failed to rollback reservation %s after intent creation "
                            "failure: %s",
                            reservation.reservation_id,
                            rb_exc,
                        )
                result["should_process"] = False
                result["skip_reason"] = "INTENT_CREATION_FAILED"
                return False

            if self._is_enabled_stable_settlement_mint(settlement_mint):
                has_inventory = await self._ensure_spendable_stable_inventory(
                    result=result,
                    settlement_mint=settlement_mint,
                    trade_size_usd=trade_size,
                )
                if not has_inventory:
                    return False

            self._log_best_effort(
                "info",
                "Created reservation %s for $%.2f on %s",
                reservation.reservation_id,
                trade_size,
                result["pool_address"],
            )
            return True

        result["should_process"] = False
        result["skip_reason"] = reservation.code
        await self._record_reservation_revalidation_reject(reason=reservation.code)
        self._log_best_effort(
            "warning",
            "Failed to reserve capital for %s: %s",
            result["pool_address"],
            reservation.message,
        )
        return False

    async def _ensure_spendable_stable_inventory(
        self,
        *,
        result: ProcessingResult,
        settlement_mint: str,
        trade_size_usd: Decimal,
    ) -> bool:
        """Fail closed when the matching stable rail lacks spendable inventory."""
        rail_label = self._settlement_rail_label(settlement_mint)
        if self.wallet_cache is None:
            self._log_best_effort(
                "warning",
                "Skipping %s: no wallet cache available for %s settlement checks",
                result["pool_address"],
                rail_label,
            )
            try:
                await self.metrics.increment_trade_skip(
                    side="BUY",
                    quote=rail_label,
                    reason=f"{rail_label}_INVENTORY_UNAVAILABLE",
                )
            except Exception:
                self._log_best_effort("exception", "Failed to record trade_skip metric")
            await self._record_wallet_capital_mismatch_skip(
                quote=rail_label,
                reason=f"{rail_label}_INVENTORY_UNAVAILABLE",
            )
            await self._rollback_and_skip(result, f"{rail_label}_INVENTORY_UNAVAILABLE")
            return False

        try:
            wallet_snapshot = await self.wallet_cache.get_fresh_balances()
        except FreshWalletBalancesUnavailableError as exc:
            self._log_best_effort(
                "warning",
                "Skipping %s: fresh %s inventory unavailable (%s)",
                result["pool_address"],
                rail_label,
                exc,
            )
            try:
                await self.metrics.increment_trade_skip(
                    side="BUY",
                    quote=rail_label,
                    reason=f"{rail_label}_INVENTORY_UNAVAILABLE",
                )
            except Exception:
                self._log_best_effort("exception", "Failed to record trade_skip metric")
            await self._record_wallet_capital_mismatch_skip(
                quote=rail_label,
                reason=f"{rail_label}_INVENTORY_UNAVAILABLE",
            )
            await self._rollback_and_skip(result, f"{rail_label}_INVENTORY_UNAVAILABLE")
            return False

        rail_locked_usd = await self.db.get_unreconciled_rail_locks(
            self._enabled_stable_settlement_mints(),
            intent_scopes=("trade", "maintenance"),
        )
        spendable_inventory = build_spendable_rail_inventory(
            wallet_snapshot,
            rail_locked_usd,
            Decimal(str(self.config.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD)),
        )
        matching_inventory = spendable_inventory.get(settlement_mint)
        if matching_inventory is None:
            self._log_best_effort(
                "warning",
                "Skipping %s: %s rail missing from spendable inventory snapshot",
                result["pool_address"],
                rail_label,
            )
            try:
                await self.metrics.increment_trade_skip(
                    side="BUY",
                    quote=rail_label,
                    reason=f"{rail_label}_INVENTORY_UNAVAILABLE",
                )
            except Exception:
                self._log_best_effort("exception", "Failed to record trade_skip metric")
            await self._record_wallet_capital_mismatch_skip(
                quote=rail_label,
                reason=f"{rail_label}_INVENTORY_UNAVAILABLE",
            )
            await self._rollback_and_skip(result, f"{rail_label}_INVENTORY_UNAVAILABLE")
            return False

        if matching_inventory.spendable_rail_balance_usd >= Decimal("0"):
            return True

        self._log_best_effort(
            "warning",
            "Skipping %s: insufficient spendable %s inventory after reserving rail lock (trade=%s, spendable_after_lock=%s, locked=%s, floor=%s)",
            result["pool_address"],
            rail_label,
            trade_size_usd,
            matching_inventory.spendable_rail_balance_usd,
            matching_inventory.rail_locked_usd,
            matching_inventory.operational_floor_usd,
        )
        reason = f"INSUFFICIENT_{rail_label}_SPENDABLE_INVENTORY"
        try:
            await self.metrics.increment_trade_skip(
                side="BUY",
                quote=rail_label,
                reason=reason,
            )
        except Exception:
            self._log_best_effort("exception", "Failed to record trade_skip metric")
        await self._record_wallet_capital_mismatch_skip(
            quote=rail_label,
            reason=reason,
        )
        await self._rollback_and_skip(result, reason)
        return False

    async def _execute_trade(
        self, prediction: PredictionSignal, result: ProcessingResult
    ) -> None:
        """Step 5: Execute Trade with Two-Phase Protocol.

        On success: Reservation will be committed in Phase 3 (reconciliation)
        On failure: Reservation is rolled back immediately here
        """
        self._log_best_effort(
            "info",
            f"[Phase 2] Executing BUY for {result['pool_address']} - NO LOCKS HELD",
        )

        observed_tx_state = _ObservedTxSignatureState()

        try:
            # Check if this is a SOL-quoted pool
            quote_mint = prediction.get("quote_mint")
            is_sol_quoted = quote_mint and self._is_sol_mint(quote_mint)

            # Prepare execution parameters based on quote currency
            if is_sol_quoted and self.config.ENABLE_SOL_INPUT:
                # SOL-quoted pool: Check price and inventory
                execution_params = await self._prepare_sol_execution(prediction, result)
                if not execution_params:
                    # SOL execution not possible (price unavailable or insufficient inventory)
                    # Rollback has already been handled in _prepare_sol_execution
                    return
            else:
                trade_size = result.get("trade_size")
                if trade_size is None:
                    raise RuntimeError(
                        f"Prediction {result['pool_address']} missing trade_size at execution"
                    )
                settlement_mint = self._get_current_settlement_mint(prediction)
                if settlement_mint is None:
                    raise RuntimeError(
                        "Unsupported stable settlement runtime reached execution"
                    )
                # Stable-quoted pools execute on the matching settlement rail.
                execution_params = {
                    "input_mint": settlement_mint,
                    "output_mint": prediction["main_token_address"],
                    "amount_usd": trade_size,
                    "is_sol_quoted": False,
                }

            # Record pending tx signature before execution (for reconciliation)
            pending_tx_sig = f"pending_{uuid.uuid4().hex}"
            await self.db.update_pending_tx_sig(
                pool_address=prediction["pool_address"],
                tx_sig=pending_tx_sig,
            )

            intent_id = result.get("intent_id")

            async def tx_sig_hook(tx_sig: str) -> None:
                if not self._has_real_tx_signature(tx_sig):
                    return

                observed_tx_state.tx_signature = tx_sig
                result["tx_signature"] = tx_sig

                try:
                    await self.db.update_pending_tx_sig(
                        pool_address=prediction["pool_address"],
                        tx_sig=tx_sig,
                    )
                    observed_tx_state.pending_tx_sig_persisted = True
                except Exception as pending_err:
                    observed_tx_state.errors.append(
                        f"pending_tx_sig update failed: {pending_err}"
                    )

                if intent_id is None:
                    observed_tx_state.errors.append(
                        f"Executed trade for {result['pool_address']} missing intent_id"
                    )
                    return

                try:
                    await self.db.update_intent_tx_signature(intent_id, tx_sig)
                    observed_tx_state.intent_tx_sig_persisted = True
                except Exception as intent_err:
                    observed_tx_state.errors.append(
                        f"intent tx_signature update failed: {intent_err}"
                    )

            # Execute the trade with appropriate currency
            if execution_params["is_sol_quoted"]:
                receipt = await self._execute_sol_buy(
                    prediction,
                    result,
                    execution_params,
                    tx_sig_hook=tx_sig_hook,
                )
            else:
                receipt = await self.execution_handler.execute_buy(
                    input_mint=execution_params["input_mint"],
                    output_mint=execution_params["output_mint"],
                    qty_usd=execution_params["amount_usd"],
                    context_id=result["pool_address"],
                    pool_address=result["pool_address"],
                    program_id=prediction.get("program_id"),
                    tx_sig_hook=tx_sig_hook,
                )

            result["execution_receipt"] = receipt
            tx_sig_raw = receipt.get("tx_sig")
            tx_sig = (
                tx_sig_raw
                if self._has_real_tx_signature(tx_sig_raw)
                else observed_tx_state.tx_signature
            )
            result["tx_signature"] = tx_sig

            post_send_errors: list[str] = []
            if tx_sig is None:
                post_send_errors.append("execution receipt missing real tx signature")
            else:
                if not observed_tx_state.pending_tx_sig_persisted:
                    try:
                        await self.db.update_pending_tx_sig(
                            pool_address=prediction["pool_address"],
                            tx_sig=tx_sig,
                        )
                        observed_tx_state.pending_tx_sig_persisted = True
                    except Exception as pending_err:
                        post_send_errors.append(
                            f"pending_tx_sig update failed: {pending_err}"
                        )

                if intent_id is None:
                    post_send_errors.append(
                        f"Executed trade for {result['pool_address']} missing intent_id"
                    )
                else:
                    try:
                        await self.db.update_intent_executed(intent_id, tx_sig)
                        observed_tx_state.intent_tx_sig_persisted = True
                    except Exception as intent_err:
                        post_send_errors.append(
                            f"intent execution update failed: {intent_err}"
                        )
                        # H1 fallback: update_intent_executed atomically writes
                        # tx_signature + status='executed'. On failure, the reaper
                        # cannot recover without intent.tx_signature. Best-effort
                        # flush the bare signature so the reaper has a breadcrumb.
                        # Status stays 'pending'; reaper still treats the claim as
                        # unreconciled and verifies on-chain.
                        if not observed_tx_state.intent_tx_sig_persisted:
                            try:
                                await self.db.update_intent_tx_signature(
                                    intent_id, tx_sig
                                )
                                observed_tx_state.intent_tx_sig_persisted = True
                                self._log_best_effort(
                                    "info",
                                    "Flushed observed tx %s to intent %s after "
                                    "update_intent_executed failed for %s",
                                    tx_sig,
                                    intent_id,
                                    result["pool_address"],
                                )
                            except Exception as fallback_err:
                                post_send_errors.append(
                                    "intent tx_signature fallback failed: "
                                    f"{fallback_err}"
                                )

            if post_send_errors:
                error_summary = "; ".join(post_send_errors)
                result["execution_error"] = error_summary
                result["critical_failure"] = True
                self._log_best_effort(
                    "critical",
                    "Post-send persistence failure for %s after tx %s: %s",
                    result["pool_address"],
                    tx_sig or "unknown",
                    error_summary,
                )
                try:
                    await self.metrics.increment_critical_errors(
                        "buy_post_send_persistence_failure"
                    )
                except Exception:
                    self._log_best_effort(
                        "exception",
                        "Failed to record buy post-send persistence failure metric",
                    )
                return

            if not execution_params["is_sol_quoted"] and self.wallet_cache is not None:
                self.wallet_cache.invalidate()

            result["execution_success"] = True
            self._log_best_effort("info", f"Trade executed: {tx_sig}")

        except Exception as e:
            observed_tx_sig = observed_tx_state.tx_signature
            if self._has_real_tx_signature(observed_tx_sig):
                observed_tx_sig_str = str(observed_tx_sig)
                result["tx_signature"] = observed_tx_sig_str

                if self._is_definitive_post_send_failure(e):
                    if not observed_tx_state.pending_tx_sig_persisted:
                        try:
                            await self.db.update_pending_tx_sig(
                                pool_address=prediction["pool_address"],
                                tx_sig=observed_tx_sig_str,
                            )
                            observed_tx_state.pending_tx_sig_persisted = True
                        except Exception as pending_err:
                            self._log_best_effort(
                                "warning",
                                "Failed to persist observed failed tx signature %s for %s: %s",
                                observed_tx_sig_str,
                                result["pool_address"],
                                pending_err,
                            )

                    intent_id = result.get("intent_id")
                    if (
                        intent_id is not None
                        and not observed_tx_state.intent_tx_sig_persisted
                    ):
                        try:
                            await self.db.update_intent_tx_signature(
                                intent_id, observed_tx_sig_str
                            )
                            observed_tx_state.intent_tx_sig_persisted = True
                        except Exception as intent_err:
                            self._log_best_effort(
                                "warning",
                                "Failed to persist observed failed intent signature %s for %s: %s",
                                observed_tx_sig_str,
                                result["pool_address"],
                                intent_err,
                            )

                    self._log_best_effort(
                        "warning",
                        "Observed tx %s for %s failed definitively after send: %s",
                        observed_tx_sig_str,
                        result["pool_address"],
                        e,
                    )
                else:
                    ambiguity_errors: list[str] = list(observed_tx_state.errors)

                    if not observed_tx_state.pending_tx_sig_persisted:
                        try:
                            await self.db.update_pending_tx_sig(
                                pool_address=prediction["pool_address"],
                                tx_sig=observed_tx_sig_str,
                            )
                            observed_tx_state.pending_tx_sig_persisted = True
                        except Exception as pending_err:
                            ambiguity_errors.append(
                                f"pending_tx_sig update failed: {pending_err}"
                            )

                    intent_id = result.get("intent_id")
                    if intent_id is None:
                        ambiguity_errors.append(
                            f"Executed trade for {result['pool_address']} missing intent_id"
                        )
                    elif not observed_tx_state.intent_tx_sig_persisted:
                        try:
                            await self.db.update_intent_tx_signature(
                                intent_id, observed_tx_sig_str
                            )
                            observed_tx_state.intent_tx_sig_persisted = True
                        except Exception as intent_err:
                            ambiguity_errors.append(
                                f"intent tx_signature update failed: {intent_err}"
                            )

                    error_summary = (
                        f"post-send failure after observed tx signature "
                        f"{observed_tx_sig}: {e}"
                    )
                    if ambiguity_errors:
                        error_summary = (
                            f"{error_summary}; {'; '.join(ambiguity_errors)}"
                        )

                    result["execution_error"] = error_summary
                    result["critical_failure"] = True
                    self._log_best_effort(
                        "critical",
                        "Post-send ambiguity for %s after tx %s: %s",
                        result["pool_address"],
                        observed_tx_sig_str,
                        error_summary,
                    )
                    try:
                        await self.metrics.increment_critical_errors(
                            "buy_post_send_ambiguous"
                        )
                    except Exception:
                        self._log_best_effort(
                            "exception",
                            "Failed to record buy post-send ambiguous metric",
                        )
                    return

            # Handle execution failure - ensure reservation rollback
            result["execution_error"] = str(e)

            reservation_id = result.get("reservation_id")
            if reservation_id is not None:
                try:
                    rollback_result = await self.bankroll.rollback_reservation(
                        reservation_id=reservation_id,
                        notes=f"Execution failed: {str(e)[:200]}",
                    )
                except Exception as rb_exc:
                    rollback_result = None
                    self._log_best_effort(
                        "error",
                        "Failed to rollback reservation %s after execution failure: %s",
                        reservation_id,
                        rb_exc,
                    )

                if isinstance(rollback_result, ReservationRolledBack):
                    self._log_best_effort(
                        "info",
                        "Rolled back reservation %s for %s",
                        reservation_id,
                        result["pool_address"],
                    )
                    result["reservation_rolled_back"] = True
                else:
                    self._log_best_effort(
                        "error",
                        "Rollback unsuccessful for reservation %s (pool %s)%s",
                        reservation_id,
                        result["pool_address"],
                        (
                            f": {rollback_result.message}"
                            if rollback_result is not None
                            else ""
                        ),
                    )

            # Mark intent as failed (best effort)
            await self._mark_intent_failed_best_effort(result)

            # Classify failure type
            if isinstance(e, PermanentProgramError):
                result["permanent_failure"] = True
                result["permanent_reason"] = f"program_error_{getattr(e, 'code', None)}"
                self._log_best_effort(
                    "warning", "Permanent error for %s: %s", result["pool_address"], e
                )
            elif isinstance(e, DustTradeError):
                result["permanent_failure"] = True
                result["permanent_reason"] = "dust_guard"
                self._log_best_effort(
                    "info", "Dust guard blocked %s: %s", result["pool_address"], e
                )

            self._log_best_effort(
                "error", "Trade failed for %s: %s", result["pool_address"], e
            )
            try:
                await self.metrics.increment_executor_errors(
                    error_type=str(type(e).__name__)
                )
            except Exception:
                self._log_best_effort(
                    "exception", "Failed to record executor error metric"
                )

    async def _prepare_sol_execution(
        self, prediction: PredictionSignal, result: ProcessingResult
    ) -> dict[str, Any] | None:
        """Prepare SOL trade execution parameters with price and inventory checks.

        Returns execution params if SOL trade is possible, None otherwise.
        Handles reservation rollback if execution not possible.
        """
        trade_size_usd = result.get("trade_size")
        if trade_size_usd is None:
            raise RuntimeError(
                f"Prediction {result['pool_address']} missing trade_size for SOL execution"
            )

        # 1. Get SOL price for sizing
        if not self.price_oracle:
            self._log_best_effort(
                "warning", "No price oracle available for SOL trading"
            )
            await self._rollback_and_skip(result, "PRICE_ORACLE_UNAVAILABLE")
            return None

        quote = await self._maybe_get_sol_usd_quote()
        sol_price = quote.price if quote is not None else None
        if sol_price is None and bool(
            getattr(self.config, "VALIDATION_HARNESS_MODE", False)
        ):
            sol_price = await self.price_oracle.get_best_effort_sol_usd()

        if sol_price is None:
            # Cannot size trade without price - must skip
            self._log_best_effort(
                "warning",
                f"Skipping SOL-quoted BUY for {result['pool_address']}: price unavailable",
            )
            try:
                await self.metrics.increment_trade_skip(
                    side="BUY", quote="SOL", reason="PRICE_UNAVAILABLE"
                )
            except Exception:
                self._log_best_effort("exception", "Failed to record trade_skip metric")
            await self._rollback_and_skip(result, "SOL_PRICE_UNAVAILABLE")
            return None

        # 2. Check price staleness
        source_age_seconds = quote.source_age_seconds if quote is not None else 0.0
        fx_estimated = source_age_seconds > 60  # Flag if >60s old

        if source_age_seconds > self.config.SOL_TRADE_PRICE_MAX_AGE_SECONDS:
            self._log_best_effort(
                "warning",
                f"Using stale SOL price ({source_age_seconds:.0f}s old) for {result['pool_address']}",
            )

        # 3. Convert USD to SOL lamports
        sol_amount = trade_size_usd / sol_price
        sol_lamports = int(sol_amount * Decimal(10**9))

        # 4. Check SOL inventory (including fee buffer)
        if not self.wallet_cache:
            self._log_best_effort(
                "warning", "No wallet cache available for SOL trading"
            )
            await self._rollback_and_skip(result, "WALLET_CACHE_UNAVAILABLE")
            return None

        try:
            available_sol = await self.wallet_cache.get_fresh_sol_balance()
        except FreshSolBalanceUnavailableError as exc:
            self._log_best_effort(
                "warning",
                "Skipping SOL-quoted BUY for %s: fresh SOL inventory unavailable (%s)",
                result["pool_address"],
                exc,
            )
            try:
                await self.metrics.increment_trade_skip(
                    side="BUY",
                    quote="SOL",
                    reason="INVENTORY_UNAVAILABLE",
                )
            except Exception:
                self._log_best_effort("exception", "Failed to record trade_skip metric")
            await self._record_wallet_capital_mismatch_skip(
                quote="SOL",
                reason="INVENTORY_UNAVAILABLE",
            )
            await self._rollback_and_skip(result, "SOL_INVENTORY_UNAVAILABLE")
            return None

        required_sol = sol_lamports + self.config.SOL_MIN_FEE_BUFFER_LAMPORTS

        if available_sol < required_sol:
            self._log_best_effort(
                "warning",
                f"Skipping SOL-quoted BUY for {result['pool_address']}: insufficient SOL "
                f"({available_sol} < {required_sol} lamports)",
            )
            try:
                await self.metrics.increment_trade_skip(
                    side="BUY",
                    quote="SOL",
                    reason="INSUFFICIENT_INVENTORY",
                )
            except Exception:
                self._log_best_effort("exception", "Failed to record trade_skip metric")
            await self._record_wallet_capital_mismatch_skip(
                quote="SOL",
                reason="INSUFFICIENT_INVENTORY",
            )
            await self._rollback_and_skip(result, "INSUFFICIENT_SOL_INVENTORY")
            return None

        has_maintenance_lock = getattr(
            self.db, "has_unreconciled_maintenance_lock", None
        )
        if callable(has_maintenance_lock):
            try:
                maintenance_lock_active = await has_maintenance_lock(WSOL_MINT_ADDRESS)
            except Exception as exc:
                self._log_best_effort(
                    "warning",
                    "Skipping SOL-quoted BUY for %s: unresolved maintenance state unavailable (%s)",
                    result["pool_address"],
                    exc,
                )
                try:
                    await self.metrics.increment_trade_skip(
                        side="BUY",
                        quote="SOL",
                        reason="INVENTORY_UNAVAILABLE",
                    )
                except Exception:
                    self._log_best_effort(
                        "exception", "Failed to record trade_skip metric"
                    )
                await self._record_wallet_capital_mismatch_skip(
                    quote="SOL",
                    reason="INVENTORY_UNAVAILABLE",
                )
                await self._rollback_and_skip(result, "SOL_INVENTORY_UNAVAILABLE")
                return None

            if maintenance_lock_active:
                self._log_best_effort(
                    "warning",
                    "Skipping SOL-quoted BUY for %s: unresolved SELL_SOL maintenance lock is still active",
                    result["pool_address"],
                )
                try:
                    await self.metrics.increment_trade_skip(
                        side="BUY",
                        quote="SOL",
                        reason="MAINTENANCE_LOCKED",
                    )
                except Exception:
                    self._log_best_effort(
                        "exception", "Failed to record trade_skip metric"
                    )
                await self._record_wallet_capital_mismatch_skip(
                    quote="SOL",
                    reason="MAINTENANCE_LOCKED",
                )
                await self._rollback_and_skip(result, "SOL_MAINTENANCE_LOCKED")
                return None

        # SOL trade is possible
        return {
            "input_mint": WSOL_MINT_ADDRESS,
            "output_mint": prediction["main_token_address"],
            "amount_usd": trade_size_usd,
            "amount_lamports": sol_lamports,
            "sol_price": sol_price,
            "fx_estimated": fx_estimated,
            "is_sol_quoted": True,
        }

    async def _rollback_and_skip(self, result: ProcessingResult, reason: str) -> None:
        """Rollback reservation and mark trade as skipped."""
        reservation_id = result.get("reservation_id")
        if reservation_id is not None:
            rollback_result = await self.bankroll.rollback_reservation(
                reservation_id=reservation_id,
                notes=reason,
            )
            if isinstance(rollback_result, ReservationRolledBack):
                result["reservation_rolled_back"] = True
            else:
                self._log_best_effort(
                    "warning",
                    "Rollback unsuccessful for reservation %s during SOL skip for %s: %s",
                    reservation_id,
                    result["pool_address"],
                    rollback_result.message,
                )

        await self._mark_intent_failed_best_effort(result)
        result["should_process"] = False
        result["skip_reason"] = reason

    async def _execute_sol_buy(
        self,
        prediction: PredictionSignal,
        result: ProcessingResult,
        params: dict[str, Any],
        tx_sig_hook: Callable[[str], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        """Execute a SOL-based buy trade."""
        self._log_best_effort(
            "info",
            f"Executing SOL buy for {result['pool_address']}: "
            f"{params['amount_lamports']} lamports @ ${params['sol_price']:.2f}/SOL",
        )

        # Store FX rate for P&L calculation and logging
        result["entry_fx_rate"] = params["sol_price"]
        result["entry_fx_estimated"] = params["fx_estimated"]

        program_id = prediction.get("program_id")
        if not program_id:
            raise ValueError(
                f"SOL buy for {result['pool_address']} requires program_id on prediction"
            )

        # Execute via direct-swap builders (WSOL → token) with centralized
        # slippage retry logic in TradeExecutionHandler.
        receipt = await self.execution_handler.execute_sol_buy(
            pool_address=result["pool_address"],
            program_id=program_id,
            output_mint=params["output_mint"],
            sol_lamports=params["amount_lamports"],
            sol_price_usd=params["sol_price"],
            fx_estimated=params["fx_estimated"],
            context_id=result["pool_address"],
            tx_sig_hook=tx_sig_hook,
        )

        # Attach FX metadata expected by ExecutedTradesLogger
        if receipt is not None:
            receipt = dict(receipt)
            receipt.setdefault("fx_rate", params["sol_price"])
            receipt.setdefault("fx_estimated", params["fx_estimated"])
            # Preserve pool context for logging if not already present
            receipt.setdefault("pool_address", result["pool_address"])
            result["execution_receipt"] = receipt

        # Invalidate wallet cache after trade
        if self.wallet_cache:
            self.wallet_cache.invalidate()

        return receipt
