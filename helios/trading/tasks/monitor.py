# helios/trading/tasks/monitor.py
"""Background task for monitoring open positions and executing exits."""

import asyncio
import inspect
import logging
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, Optional
from decimal import Decimal

from helios.config import AppConfig
from helios.database.core import DbCore
from helios.database.trading import TradingDataAccess
from helios.trading.registry import OpenPositionRegistry
from helios.trading.executor import JupiterExecutor
from helios.trading.logger import ExecutedTradesLogger
from helios.trading.metrics import TradingMetricsManager
from helios.pricing.price_resolver import PriceResolver

from helios.trading.common.execution_handler import TradeExecutionHandler
from helios.trading.inventory import stable_lamports_to_usd
from helios.trading.wallet import WalletBalanceSnapshot
from helios.constants import (
    LAMPORTS_PER_SOL,
    USDC_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
    ERROR_RETRY_BATCH_SIZE,
    LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS,
    MAX_EXIT_RETRIES,
    OPEN_POSITION_STATE_FLOOR_ENABLED,
    POSITION_CLOSE_GRACE_PERIOD_MINUTES,
    POSITION_STATUS_EXIT_AMBIGUOUS,
    PRICE_MONITOR_BATCH_SIZE,
    PRICE_MONITOR_TASK_SLEEP_SECONDS,
    STOP_LOSS_PCT,
    TRADING_ERROR_RETRY_INTERVAL_MINUTES,
    TRADING_PRICE_CACHE_TTL_SECONDS,
)


class PriceMonitorTask:
    """A background task that monitors open positions for exit conditions.

    This task is the primary mechanism for closing positions. It periodically:
    1. Fetches all open positions suitable for monitoring.
    2. Checks each position against exit conditions (take-profit, stop-loss,
       max hold time) using fresh price data.
    3. If an exit condition is met, it marks the position as 'PENDING_EXIT'.
    4. Executes the sell transaction for all 'PENDING_EXIT' positions.
    5. Includes a sweeper function to retry positions stuck in an 'ERROR' state.

    Implements the "Mark-then-Execute" pattern:
    - Mark phase: Within transaction, mark positions as PENDING_EXIT
    - Execute phase: Outside transaction, execute slow on-chain sells
    """

    def __init__(
        self,
        config: AppConfig,
        db_core: DbCore,
        registry: OpenPositionRegistry,
        executor: JupiterExecutor,
        trade_logger: ExecutedTradesLogger,
        metrics: TradingMetricsManager,
        price_resolver: Optional[PriceResolver] = None,
        shutdown_event: Optional[asyncio.Event] = None,
        wallet_cache: Any | None = None,
    ):
        """Initialize the price monitor task.

        Args:
            config: Application configuration
            db_core: Database core for queries and transactions
            registry: Position registry for status updates
            executor: Jupiter executor for sells
            trade_logger: Logger for executed trades
            metrics: Metrics manager
            price_resolver: Optional price resolver for pool-based pricing
            shutdown_event: Optional event to signal shutdown
            wallet_cache: Optional wallet cache for portfolio valuation cash-leg reads
        """
        self.config = config
        self.db_core = db_core
        self.db = TradingDataAccess(db_core)
        self.registry = registry
        self.executor = executor
        self.trade_logger = trade_logger
        self.metrics = metrics
        self.price_resolver = price_resolver
        self.shutdown_event = shutdown_event or asyncio.Event()
        self.wallet_cache = wallet_cache
        self.running = False
        self.logger = logging.getLogger(self.__class__.__name__)
        self._price_cache: Dict[str, tuple] = (
            {}
        )  # Pool -> (price, source_ts, cached_at)
        self._portfolio_metrics_next_run_at: Optional[datetime] = None
        self._portfolio_metrics_interval_seconds = max(
            1.0,
            float(
                getattr(
                    self.config,
                    "PROMETHEUS_PORTFOLIO_METRICS_INTERVAL_SECONDS",
                    30.0,
                )
            ),
        )

        # Initialize the centralized ExecutionHandler
        self.execution_handler = TradeExecutionHandler(config, executor)
        self.recovery_manager: Any | None = None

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

    def _log_best_effort(
        self,
        method_name: str,
        message: str,
        *args: Any,
        exc_info: Any | None = None,
    ) -> None:
        """Emit a log message without letting logger failures alter control flow."""

        try:
            method = getattr(self.logger, method_name)
            if exc_info is None:
                method(message, *args)
            else:
                method(message, *args, exc_info=exc_info)
        except Exception:
            pass

    async def _actualize_sell_receipt_if_needed(
        self,
        receipt: Any,
        *,
        input_mint: str,
        output_mint: str,
    ) -> Any:
        """Reconstruct direct-exit receipts that still carry quoted fill data."""
        if self._receipt_lookup(receipt, "fill_actualized") is not False:
            return receipt

        tx_sig = self._receipt_lookup(receipt, "tx_sig")
        if not isinstance(tx_sig, str) or not tx_sig:
            raise ValueError("Direct sell receipt missing tx_sig for actualization")

        recovery_manager = getattr(self, "recovery_manager", None)
        if recovery_manager is None:
            raise RuntimeError(
                "RecoveryManager unavailable for direct sell actualization"
            )

        reconstruction = await recovery_manager.reconstruct_sell_from_chain_detailed(
            tx_sig,
            input_mint=input_mint,
            output_mint=output_mint,
        )
        reconstructed_receipt = getattr(reconstruction, "receipt", None)
        if not isinstance(reconstructed_receipt, dict):
            failure_reason = getattr(reconstruction, "failure_reason", None)
            raise RuntimeError(
                "Direct sell actualization failed"
                + (f": {failure_reason}" if failure_reason else "")
            )

        merged_receipt = dict(receipt) if isinstance(receipt, dict) else {}
        merged_receipt.update(reconstructed_receipt)
        original_slippage_bps = self._receipt_lookup(receipt, "slippage_bps")
        if original_slippage_bps is not None:
            merged_receipt["slippage_bps"] = original_slippage_bps
        return merged_receipt

    @staticmethod
    def _coerce_wallet_snapshot(raw_balances: Any) -> WalletBalanceSnapshot:
        """Normalize legacy tuple-shaped mocks into a rail-aware snapshot."""
        if isinstance(raw_balances, WalletBalanceSnapshot):
            return raw_balances
        if isinstance(raw_balances, tuple) and len(raw_balances) == 2:
            usdc_lamports, sol_lamports = raw_balances
            return WalletBalanceSnapshot(
                sol_lamports=int(sol_lamports),
                stable_balances_lamports={USDC_MINT_ADDRESS: int(usdc_lamports)},
            )
        raise TypeError("Unsupported wallet balance snapshot payload")

    async def _record_portfolio_valuation_best_effort(self, **kwargs: Any) -> None:
        """Record portfolio valuation even when tests supply an async mock metrics sink."""
        try:
            record_portfolio_valuation: Any = getattr(
                self.metrics,
                "record_portfolio_valuation",
            )
            result = record_portfolio_valuation(**kwargs)
            if inspect.isawaitable(result):
                await result
        except Exception as exc:
            self._log_best_effort(
                "warning",
                "Failed to record portfolio valuation metrics: %s",
                exc,
            )

    async def _get_portfolio_sol_usd(self) -> Decimal | None:
        """Return the best-effort SOL/USD price available to the portfolio valuation path."""
        oracle = getattr(self.price_resolver, "oracle", None)
        if oracle is None or not hasattr(oracle, "get_best_effort_sol_usd"):
            return None
        try:
            return await oracle.get_best_effort_sol_usd()
        except Exception as exc:
            self._log_best_effort(
                "warning",
                "Portfolio SOL/USD lookup failed: %s",
                exc,
            )
            return None

    def _fx_aware_accounting_enabled(self) -> bool:
        """Return whether Phase 3 FX-aware SOL accounting is enabled."""
        return bool(
            getattr(self.config, "SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING", False)
        )

    @staticmethod
    def _coerce_positive_decimal(value: object) -> Decimal | None:
        """Return a positive Decimal when possible."""
        try:
            numeric_value = Decimal(str(value))
        except Exception:
            return None
        return numeric_value if numeric_value > Decimal("0") else None

    @classmethod
    def _normalize_sol_exit_price_usd(
        cls, receipt: dict[str, Any], fx_rate: Decimal
    ) -> Decimal | None:
        """Return USD/token price for token->WSOL exits when fill amounts are present."""

        qty_in = cls._coerce_positive_decimal(receipt.get("qty_in"))
        qty_out = cls._coerce_positive_decimal(receipt.get("qty_out"))
        if qty_in is None or qty_out is None:
            return None
        return (qty_out * fx_rate) / qty_in

    def _is_fx_aware_sol_exit_accounting_enabled(self) -> bool:
        """Return whether SOL-exit receipt normalization should be active."""

        return bool(
            getattr(self.config, "SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING", False)
        )

    async def _get_sol_exit_fx_metadata(
        self, position: dict[str, Any]
    ) -> tuple[Decimal | None, bool]:
        """Return ``(fx_rate, fx_estimated)`` for SOL exits."""
        if not self._fx_aware_accounting_enabled():
            raise RuntimeError(
                "SOL exit FX metadata requested while "
                "SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=false; "
                "ENABLE_SOL_INPUT must be disabled or the full SOL-quoted "
                "trading posture must be enabled."
            )

        oracle = getattr(self.price_resolver, "oracle", None)
        if oracle is not None and hasattr(oracle, "get_best_effort_sol_usd"):
            try:
                live_price = await oracle.get_best_effort_sol_usd()
            except Exception as exc:
                self._log_best_effort(
                    "warning",
                    "SELL SOL/USD lookup failed; falling back to estimated exit FX: %s",
                    exc,
                )
            else:
                fx_rate = self._coerce_positive_decimal(live_price)
                if fx_rate is not None:
                    return fx_rate, False

        if oracle is not None and hasattr(oracle, "get_sol_usd_display"):
            try:
                display_price = await oracle.get_sol_usd_display()
            except Exception as exc:
                self._log_best_effort(
                    "warning",
                    "SELL SOL/USD display fallback failed: %s",
                    exc,
                )
            else:
                fx_rate = self._coerce_positive_decimal(display_price)
                if fx_rate is not None:
                    return fx_rate, True

        fallback = getattr(
            self.config,
            "SOL_USD_FALLBACK_DISPLAY",
            getattr(self.config, "SOL_USD_FALLBACK", None),
        )
        return self._coerce_positive_decimal(fallback), True

    async def _maybe_refresh_portfolio_metrics(self) -> None:
        """Throttle and refresh best-effort portfolio metrics inside the always-on monitor loop."""
        now = datetime.now(timezone.utc)
        if (
            self._portfolio_metrics_next_run_at is not None
            and now < self._portfolio_metrics_next_run_at
        ):
            return

        self._portfolio_metrics_next_run_at = now + timedelta(
            seconds=self._portfolio_metrics_interval_seconds
        )
        try:
            await self._refresh_portfolio_metrics(updated_at=now)
        except Exception as exc:
            self._log_best_effort(
                "warning",
                "Portfolio valuation refresh failed: %s",
                exc,
            )
            await self._record_portfolio_valuation_best_effort(
                total_value_usd=None,
                wallet_cash_value_usd=None,
                open_positions_value_usd=None,
                open_positions_total=None,
                open_positions_priced=None,
                open_positions_unpriced=None,
                is_degraded=True,
                updated_at=now,
            )

    async def _refresh_portfolio_metrics(self, *, updated_at: datetime) -> None:
        """Compute and export a best-effort economic portfolio valuation snapshot."""
        open_positions: list[Dict[str, Any]] = (
            await self.db_core._execute_query_async(
                """
                SELECT *
                FROM open_positions
                WHERE status = 'OPEN'
                ORDER BY opened_ts ASC
                """,
                fetch="all",
            )
            or []
        )

        open_positions_value_usd = Decimal("0")
        open_positions_total = len(open_positions)
        open_positions_priced = 0
        open_positions_unpriced = 0

        for position in open_positions:
            try:
                entry_qty = Decimal(str(position["entry_qty"]))
                if entry_qty < Decimal("0"):
                    raise ValueError("negative entry_qty")
                current_price = await self._get_cached_price(position)
                if current_price is None:
                    open_positions_unpriced += 1
                    continue
                open_positions_value_usd += entry_qty * Decimal(str(current_price))
                open_positions_priced += 1
            except Exception:
                open_positions_unpriced += 1

        wallet_cash_value_usd: Decimal | None = None
        is_degraded = open_positions_unpriced > 0

        if self.wallet_cache is None:
            is_degraded = True
        else:
            try:
                balance_snapshot = self._coerce_wallet_snapshot(
                    await self.wallet_cache.get_balances()
                )
                stable_value_usd = sum(
                    (
                        stable_lamports_to_usd(settlement_mint, lamports)
                        for settlement_mint, lamports in balance_snapshot.stable_balances_lamports.items()
                    ),
                    Decimal("0"),
                )
                wallet_cash_value_usd = stable_value_usd
                if balance_snapshot.sol_lamports > 0:
                    sol_price = await self._get_portfolio_sol_usd()
                    if sol_price is None:
                        is_degraded = True
                    else:
                        wallet_cash_value_usd += (
                            Decimal(balance_snapshot.sol_lamports)
                            / Decimal(LAMPORTS_PER_SOL)
                        ) * sol_price
            except Exception as exc:
                is_degraded = True
                wallet_cash_value_usd = None
                self._log_best_effort(
                    "warning",
                    "Portfolio wallet cash valuation failed: %s",
                    exc,
                )

        total_value_usd: Decimal | None = None
        if wallet_cash_value_usd is not None:
            total_value_usd = wallet_cash_value_usd + open_positions_value_usd
        elif open_positions_total > 0:
            total_value_usd = open_positions_value_usd

        await self._record_portfolio_valuation_best_effort(
            total_value_usd=total_value_usd,
            wallet_cash_value_usd=wallet_cash_value_usd,
            open_positions_value_usd=open_positions_value_usd,
            open_positions_total=open_positions_total,
            open_positions_priced=open_positions_priced,
            open_positions_unpriced=open_positions_unpriced,
            is_degraded=is_degraded,
            updated_at=updated_at,
        )

    async def run(self) -> None:
        """Main monitoring loop with processing and error recovery."""
        self.running = True
        self._log_best_effort("info", "PriceMonitorTask started")

        while self.running and not self.shutdown_event.is_set():
            try:
                # Process normal positions
                await self._process_positions_with_lock()

                # Process error recovery (sweeper)
                await self._process_error_retries()

                # Refresh best-effort portfolio valuation metrics on a throttled cadence.
                await self._maybe_refresh_portfolio_metrics()

                # Interruptible sleep
                try:
                    await asyncio.wait_for(
                        self.shutdown_event.wait(),
                        timeout=PRICE_MONITOR_TASK_SLEEP_SECONDS,
                    )
                    break  # Shutdown signaled
                except asyncio.TimeoutError:
                    pass  # Normal timeout, continue

            except Exception as e:
                self._log_best_effort("error", f"Monitor error: {e}", exc_info=True)
                try:
                    await self.metrics.increment_critical_errors("monitor_error")
                except Exception as metric_exc:
                    self._log_best_effort(
                        "warning",
                        "Failed to record monitor_error metric: %s",
                        metric_exc,
                    )
                await asyncio.sleep(5)

        self._log_best_effort("info", "PriceMonitorTask shutting down gracefully")

    async def _process_positions_with_lock(self) -> None:
        """Process open positions using a database lock (The "Mark" phase).

        This method fetches a batch of open positions using `SELECT ... FOR UPDATE`,
        evaluates their exit conditions, and marks them as `PENDING_EXIT` all
        within a single transaction to ensure atomicity.
        """
        async with self.db_core.transaction_session() as session:
            positions = await self.db.get_and_lock_monitor_candidates(
                session, PRICE_MONITOR_BATCH_SIZE
            )

            for pos in positions:
                position_id = pos.get("id")

                try:
                    if position_id is None:
                        raise KeyError("id")
                    exit_reason = await self._should_exit(pos)
                except Exception:
                    self._log_best_effort(
                        "exception",
                        "Unexpected mark-phase exit evaluation failure for position %s",
                        position_id if position_id is not None else "unknown",
                    )
                    continue

                if exit_reason:
                    # Mark as PENDING_EXIT within transaction
                    await self.db.update_position_status(
                        position_id, "PENDING_EXIT", session=session
                    )
                    self._log_best_effort(
                        "info",
                        "Position %s marked PENDING_EXIT: %s",
                        position_id,
                        exit_reason,
                    )

        # The "Execute" phase (outside transaction)
        pending_query = "SELECT * FROM open_positions WHERE status = 'PENDING_EXIT'"
        pending = await self.db_core._execute_query_async(pending_query, fetch="all")

        for pos in pending:
            try:
                await self._execute_sell(pos, "exit_condition_met")
            except Exception:
                self._log_best_effort(
                    "exception",
                    "Unexpected sell execution failure for pending position %s",
                    pos.get("id"),
                )

    async def _should_exit(self, position: Dict[str, Any]) -> Optional[str]:
        """Determine if a position should be exited based on price and time.

        Args:
            position: The position dict from open_positions

        Returns:
            A string reason for the exit, or None if no exit condition is met.
        """
        now = datetime.now(timezone.utc)

        # Phase 1: Time-based expiry
        expires_at = position.get("expires_at")
        if not expires_at:
            opened = position.get("opened_ts")
            hold_hours = position.get("max_hold_hours") or 0
            if opened and hold_hours:
                try:
                    expires_at = opened + timedelta(hours=int(hold_hours))
                except Exception:
                    expires_at = None
        if expires_at and now >= expires_at:
            return "max_hold_time_reached"

        # Phase 2: Price-based exits (new S1 positions carry targets directly)
        if position["target_multiple"] is None:
            return None

        # Get current price
        current_price = await self._get_cached_price(position)
        if current_price is None:
            return None  # Can't decide without price

        # Convert to Decimal for consistent arithmetic
        current_price_decimal = Decimal(str(current_price))

        # Calculate multiple
        current_multiple = current_price_decimal / position["entry_price_usd"]

        # Check take-profit
        if current_multiple >= position["target_multiple"]:
            return f"take_profit_{current_multiple:.2f}x"

        # Stop-loss is disabled by default for the direct S1 path and only
        # remains available as an explicit operator overlay.
        if not bool(getattr(self.config, "ENABLE_STOP_LOSS_EXITS", False)):
            return None

        # Check stop-loss
        stop_loss_price = position["entry_price_usd"] * (
            Decimal("1")
            - Decimal(str(getattr(self.config, "STOP_LOSS_PCT", STOP_LOSS_PCT)))
        )
        if current_price_decimal <= stop_loss_price:
            return f"stop_loss_{current_multiple:.2f}x"

        return None

    async def _get_cached_price(self, position: Dict[str, Any]) -> Optional[float]:
        """Get the current token price (USD) with caching and freshness checks.

        Args:
            position: The position dict containing pool_address and token_mint_address

        Returns:
            The current price in USD, or None if unavailable or stale
        """
        now = datetime.now(timezone.utc)
        pool_address = position["pool_address"]
        token_mint = position["token_mint_address"]

        # Verify token_mint exists to prevent edge case failures
        if not token_mint:
            self._log_best_effort(
                "error", f"Position missing token_mint_address: {position.get('id')}"
            )
            return None

        # Check cache: structure is (price, source_ts, cached_at)
        cached = self._price_cache.get(pool_address)
        if cached:
            try:
                price, source_ts, cached_at = cached
            except ValueError:
                # Backward-compat with older 2-tuple cache: (price, cached_at)
                price, cached_at = cached
                source_ts = cached_at  # best effort
            if source_ts.tzinfo is None:
                source_ts = source_ts.replace(tzinfo=timezone.utc)
            # Ensure cached_at is timezone-aware
            if cached_at.tzinfo is None:
                cached_at = cached_at.replace(tzinfo=timezone.utc)
            age = (now - source_ts).total_seconds()
            # Bypass freshness check in validation mode or check normally
            if self.config.SKIP_PRICE_FRESHNESS_CHECK or (
                age <= LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS
                and (now - cached_at).total_seconds() <= TRADING_PRICE_CACHE_TTL_SECONDS
            ):
                return price

        # Fetch fresh price from the canonical pool-centric resolver.
        try:
            if self.price_resolver is None:
                self._log_best_effort(
                    "error",
                    "PriceResolver unavailable for pool %s; skipping exit evaluation",
                    pool_address,
                )
                return None

            resolver_kwargs: Dict[str, int] = {}
            if self.config.SKIP_PRICE_FRESHNESS_CHECK:
                # Preserve validation-mode bypass semantics for uncached
                # resolver-backed fetches without changing default behavior.
                resolver_kwargs["freshness_ttl_seconds"] = -1

            res = await self.price_resolver.get_token_price_usd(
                pool_address, token_mint, **resolver_kwargs
            )
            if not res:
                return None

            source_ts = res.get("timestamp")
            price_val = res.get("price_usd")
            if source_ts is None or price_val is None:
                return None
            if source_ts.tzinfo is None:
                source_ts = source_ts.replace(tzinfo=timezone.utc)

            price = float(price_val)
            self._price_cache[pool_address] = (price, source_ts, now)
            return price
        except Exception as e:
            self._log_best_effort("error", f"Price fetch error for {pool_address}: {e}")
            return None

    async def _execute_sell(self, position: Dict[str, Any], reason: str) -> bool:
        """Execute the sell transaction using the TradeExecutionHandler.

        Args:
            position: The position dict from open_positions
            reason: The reason for the exit (for logging)

        Returns:
            True on successful execution and logging, False on failure.
        """
        receipt: Any | None = None
        try:
            # 1. Calculate Quantity in Lamports
            try:
                token_mint = position["token_mint_address"]
                qty_tokens = Decimal(str(position["entry_qty"]))
                # Use executor's decimals cache
                decimals = await self.executor._decimals_cache.get_or_fetch(
                    token_mint, self.executor.rpc_pool
                )
                qty_lamports = int(qty_tokens * (Decimal(10) ** decimals))
            except Exception as conv_err:
                self._log_best_effort(
                    "error",
                    f"Failed to convert token quantity for position {position.get('id')}: {conv_err}",
                )
                raise

            if qty_lamports <= 0:
                self._log_best_effort(
                    "warning",
                    f"Computed lamports <= 0 for position {position.get('id')}; skipping sell",
                )
                return False

            # 2. Enrich with pool metadata (program_id, quote_mint) for routing
            program_id = None
            quote_mint = None
            pool_result: Dict[str, Any] | None = None
            pool_address = position.get("pool_address")
            stored_settlement_mint = position.get("settlement_mint")
            if pool_address:
                pool_query = (
                    "SELECT program_id, quote_mint "
                    "FROM pools WHERE pool_address = %s"
                )
                pool_result = await self.db_core._execute_query_async(
                    pool_query, (pool_address,), fetch="one"
                )
                if pool_result:
                    program_id = pool_result.get("program_id")
                    quote_mint = stored_settlement_mint or pool_result.get("quote_mint")
                    if program_id:
                        self._log_best_effort(
                            "debug",
                            f"Found program_id {program_id} for pool {pool_address}",
                        )
                else:
                    self._log_best_effort(
                        "warning",
                        f"No pool metadata found for pool {pool_address}, "
                        "will fall back to stored/default settlement rail",
                    )
            if stored_settlement_mint is None:
                is_sol_position = bool(
                    pool_result
                    and pool_result.get("quote_mint") in (WSOL_MINT_ADDRESS,)
                )
                if not is_sol_position:
                    self._log_best_effort(
                        "critical",
                        "Position %s missing settlement_mint; skipping exit to avoid silent USDC normalization",
                        position.get("id"),
                    )
                    update_query = """
                        UPDATE open_positions
                        SET status = 'ERROR',
                            retry_count = COALESCE(retry_count, 0) + 1,
                            updated_at = NOW()
                        WHERE id = %s
                    """
                    await self.db_core._execute_query_async(
                        update_query, (position["id"],)
                    )
                    try:
                        await self.metrics.increment_critical_errors(
                            "exit_missing_settlement_mint"
                        )
                    except Exception:
                        self._log_best_effort(
                            "exception",
                            "Failed to record missing settlement_mint metric",
                        )
                    return False
            if quote_mint is None and isinstance(stored_settlement_mint, str):
                quote_mint = stored_settlement_mint

            # 3. Decide exit currency: matching rail for stable exits, SOL for SOL-quoted
            is_sol_quoted = bool(
                quote_mint and quote_mint in (WSOL_MINT_ADDRESS,)
            ) and bool(getattr(self.config, "ENABLE_SOL_INPUT", False))
            swap_provider = getattr(self.config, "SWAP_PROVIDER", None)
            if not is_sol_quoted and (
                not isinstance(quote_mint, str) or not quote_mint
            ):
                # Defensive: the upstream guard at the `stored_settlement_mint
                # is None` branch should prevent reaching here for non-SOL
                # exits, but an empty-string settlement_mint combined with
                # missing pool metadata can still slip through. Fail closed
                # rather than silently normalizing to USDC.
                self._log_best_effort(
                    "critical",
                    "Position %s reached exit routing without resolved quote_mint",
                    position.get("id"),
                )
                update_query = """
                    UPDATE open_positions
                    SET status = 'ERROR',
                        retry_count = COALESCE(retry_count, 0) + 1,
                        updated_at = NOW()
                    WHERE id = %s
                """
                await self.db_core._execute_query_async(update_query, (position["id"],))
                try:
                    await self.metrics.increment_critical_errors(
                        "exit_missing_quote_mint"
                    )
                except Exception:
                    self._log_best_effort(
                        "exception", "Failed to record missing quote_mint metric"
                    )
                return False
            # After the guard above, non-SOL exits have a truthy string
            # quote_mint. SOL-quoted exits go down the is_sol_quoted branch
            # below and do not rely on stable_exit_mint.
            stable_exit_mint: str = (
                quote_mint if isinstance(quote_mint, str) and quote_mint else ""
            )

            precomputed_sol_exit_fx: tuple[Decimal | None, bool] | None = None
            if (
                is_sol_quoted
                and getattr(self.config, "SOL_QUOTED_TRADING_USE_DIRECT_EXITS", False)
                and self._is_fx_aware_sol_exit_accounting_enabled()
            ):
                precomputed_sol_exit_fx = await self._get_sol_exit_fx_metadata(position)

            # 4. Execute Trade (Delegated to centralized handler)
            if is_sol_quoted:
                # Exit to SOL (WSOL) for SOL-quoted pools
                receipt = await self.execution_handler.execute_sol_sell(
                    input_mint=token_mint,
                    qty_lamports=qty_lamports,
                    context_id=f"Pos_{position['id']}",
                    pool_address=pool_address,
                    program_id=program_id,
                    sol_price_usd=(
                        precomputed_sol_exit_fx[0]
                        if precomputed_sol_exit_fx is not None
                        else None
                    ),
                    fx_estimated=(
                        precomputed_sol_exit_fx[1]
                        if precomputed_sol_exit_fx is not None
                        else False
                    ),
                )
            else:
                # Stable-quoted pools exit to their stored/original settlement rail.
                receipt = await self.execution_handler.execute_sell(
                    input_mint=token_mint,
                    output_mint=stable_exit_mint,
                    qty_lamports=qty_lamports,
                    context_id=f"Pos_{position['id']}",
                    pool_address=pool_address,
                    program_id=program_id if swap_provider == "direct" else None,
                )

            receipt = await self._actualize_sell_receipt_if_needed(
                receipt,
                input_mint=token_mint,
                output_mint=WSOL_MINT_ADDRESS if is_sol_quoted else stable_exit_mint,
            )

            # 4. Enrich receipt with FX metadata for SOL exits (if applicable)
            if is_sol_quoted:
                try:
                    if precomputed_sol_exit_fx is not None:
                        exit_sol_price, fx_estimated = precomputed_sol_exit_fx
                    else:
                        (
                            exit_sol_price,
                            fx_estimated,
                        ) = await self._get_sol_exit_fx_metadata(position)
                    if exit_sol_price is None:
                        raise ValueError(
                            "missing execution-time SOL/USD price for normalized SOL exit"
                        )
                    enriched = dict(receipt)
                    if self._is_fx_aware_sol_exit_accounting_enabled():
                        normalized_price_usd = self._normalize_sol_exit_price_usd(
                            enriched,
                            exit_sol_price,
                        )
                        if normalized_price_usd is not None:
                            enriched["price_usd"] = normalized_price_usd
                    enriched.setdefault("fx_rate", exit_sol_price)
                    enriched.setdefault("fx_estimated", fx_estimated)
                    receipt = enriched
                except Exception as fx_err:
                    self._log_best_effort(
                        "error", f"Failed to attach FX metadata on SELL: {fx_err}"
                    )

            # 5. Reconcile and Close Position
            # FEAT-103: Atomic position close + boost clear
            async with self.db_core.transaction_session() as session:
                # ExecutedTradesLogger owns sell-success metrics and PnL bookkeeping.
                await self.trade_logger.log_sell(receipt, position, session=session)

                # Mark position as SOLD
                await self.registry.mark_closed(position["id"], "SOLD", session=session)

                # Clear or extend boost flag
                if OPEN_POSITION_STATE_FLOOR_ENABLED:
                    if POSITION_CLOSE_GRACE_PERIOD_MINUTES > 0:
                        # Extend with grace period
                        grace_until = datetime.now(timezone.utc) + timedelta(
                            minutes=POSITION_CLOSE_GRACE_PERIOD_MINUTES
                        )
                        await self.db.extend_pipeline_boost_flag(
                            position["pool_address"], grace_until, session=session
                        )
                        self._log_best_effort(
                            "debug",
                            f"Extended boost for {position['pool_address']} with "
                            f"{POSITION_CLOSE_GRACE_PERIOD_MINUTES}min grace period",
                        )
                    else:
                        # Clear immediately
                        await self.db.clear_pipeline_boost_flag(
                            position["pool_address"], session=session
                        )
                        self._log_best_effort(
                            "debug",
                            f"Cleared boost flag for {position['pool_address']}",
                        )

            self._log_best_effort("info", f"Sold position {position['id']}: {reason}")
            return True

        except Exception as e:
            tx_sig = (
                self._receipt_lookup(receipt, "tx_sig") if receipt is not None else None
            )
            if receipt is not None:
                self._log_best_effort(
                    "critical",
                    "Post-send sell reconciliation failure for position %s after tx %s: %s",
                    position["id"],
                    tx_sig or "unknown",
                    e,
                )
                # Residual gap: if this UPDATE fails during a wider DB outage, the
                # position can remain in its prior state. A future durable sell-side
                # breadcrumb/restart recovery path would close that last window.
                #
                # retry_count is bumped here so a row that re-enters this same
                # post-send-ambiguity branch via the EXIT_AMBIGUOUS retry path in
                # _process_error_retries is bounded. Without this bump, repeated
                # post-send failures on the retry path would never advance
                # retry_count and the sweeper's MAX_EXIT_RETRIES guard would never
                # fire — the wedge would loop indefinitely.
                update_query = """
                    UPDATE open_positions
                    SET status = %s,
                        retry_count = COALESCE(retry_count, 0) + 1,
                        updated_at = NOW()
                    WHERE id = %s
                """
                try:
                    await self.db_core._execute_query_async(
                        update_query,
                        (POSITION_STATUS_EXIT_AMBIGUOUS, position["id"]),
                    )
                except Exception as ambiguity_err:
                    self._log_best_effort(
                        "critical",
                        "Failed to persist EXIT_AMBIGUOUS for position %s after tx %s: %s",
                        position["id"],
                        tx_sig or "unknown",
                        ambiguity_err,
                    )
                try:
                    await self.metrics.increment_critical_errors(
                        "sell_post_send_reconciliation_failure"
                    )
                except Exception:
                    self._log_best_effort(
                        "exception",
                        "Failed to record sell post-send reconciliation failure metric",
                    )
                return False

            # Handle pre-send execution failure
            self._log_best_effort(
                "error", f"Sell failed for position {position['id']}: {e}"
            )

            update_query = """
                UPDATE open_positions 
                SET status = 'ERROR',
                    retry_count = COALESCE(retry_count, 0) + 1,
                    updated_at = NOW()
                WHERE id = %s
            """
            await self.db_core._execute_query_async(update_query, (position["id"],))

            try:
                await self.metrics.increment_executor_errors("sell_failed")
            except Exception as metric_exc:
                self._log_best_effort(
                    "warning",
                    "Failed to record sell_failed metric for position %s: %s",
                    position["id"],
                    metric_exc,
                )
            return False

    async def _process_error_retries(self) -> None:
        """A sweeper function to retry positions stuck in ERROR, PENDING_EXIT,
        or EXIT_AMBIGUOUS status.

        EXIT_AMBIGUOUS is included so that a sell whose post-send DB
        reconciliation failed (closing transaction blew up after a real on-chain
        send) gets a bounded retry path instead of wedging silently. The retry
        either:

        - succeeds, if the original sell did not actually settle and a fresh
          attempt can close the position cleanly, or
        - fails (e.g. the wallet has already lost the tokens to the original
          on-chain sell), driving the position through ERROR with a bumped
          retry_count until MAX_EXIT_RETRIES, after which it is marked FAILED
          for explicit operator follow-up.
        """
        # Find stuck positions. The EXIT_AMBIGUOUS status string is interpolated
        # from a code constant rather than user input, mirroring the existing
        # constant-interpolation pattern for retry interval / batch size.
        query = f"""
            SELECT * FROM open_positions
            WHERE status IN ('ERROR', 'PENDING_EXIT', '{POSITION_STATUS_EXIT_AMBIGUOUS}')
            AND updated_at < NOW() - INTERVAL '{TRADING_ERROR_RETRY_INTERVAL_MINUTES} minutes'
            LIMIT {ERROR_RETRY_BATCH_SIZE}
        """
        stuck = await self.db_core._execute_query_async(query, fetch="all")

        for pos in stuck:
            position_id = pos.get("id")

            self._log_best_effort(
                "warning",
                "Retrying stuck position %s (%s)",
                position_id,
                pos.get("status"),
            )

            try:
                if (
                    pos["status"] == "ERROR"
                    and pos.get("retry_count", 0) < MAX_EXIT_RETRIES
                ):
                    # Retry the sell
                    await self._execute_sell(pos, "error_retry")
                elif pos["status"] == "PENDING_EXIT":
                    # Force retry for stuck pending
                    await self._execute_sell(pos, "pending_retry")
                elif (
                    pos["status"] == POSITION_STATUS_EXIT_AMBIGUOUS
                    and pos.get("retry_count", 0) < MAX_EXIT_RETRIES
                ):
                    # Bounded recovery for sell post-send reconciliation failures.
                    await self._execute_sell(pos, "exit_ambiguous_retry")
                else:
                    # Mark as FAILED after max retries
                    await self.registry.mark_closed(pos["id"], "FAILED")
                    self._log_best_effort(
                        "error",
                        "Position %s marked FAILED after retries",
                        position_id,
                    )
            except Exception:
                self._log_best_effort(
                    "exception",
                    "Unexpected retry failure for stuck position %s",
                    position_id if position_id is not None else "unknown",
                )

    def stop(self) -> None:
        """Stop the monitor task gracefully."""
        self.running = False
