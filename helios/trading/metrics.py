# helios/trading/metrics.py
"""Trading metrics manager - Prometheus-first implementation with heartbeat decoupling."""

import asyncio
import logging
from collections import Counter as DictCounter
from collections.abc import Callable
from datetime import datetime, timezone
from decimal import Decimal
from typing import List, Protocol

from prometheus_client import REGISTRY, generate_latest

from helios.config import AppConfig
from helios.constants import TRADING_HEARTBEAT_INTERVAL_SECONDS
from helios.trading.bankroll import BankrollManager
from helios.trading.capital_reconciliation import BankrollReconciliationSnapshot
from helios.trading.drift_detector import (
    ALL_BANKROLL_DRIFT_STATES,
    BankrollDriftEvaluation,
)
from helios.trading.live_buy_capital import (
    LiveBuyCapitalProvider,
    LiveBuyCapitalSnapshot,
    build_ledger_live_buy_capital_snapshot,
    build_unavailable_live_buy_capital_snapshot,
)
from helios.monitoring.monitoring_utils import send_telegram_notification
from helios.monitoring.metrics_base import init_metrics, DEFAULT_BUCKETS


ALLOWED_EXEC_ERROR_TYPES = {
    "api_failure",
    "slippage",
    "tx_failed",
    "jupiter_retries_exhausted",
    "program_error_permanent",
    "unexpected",
}


class GaugeSetter(Protocol):
    """Minimal Prometheus gauge contract used by typed helper methods."""

    def set(self, value: float) -> None:
        """Update the gauge value."""


def _log_best_effort(
    log_call: Callable[..., object], message: str, *args: object, **kwargs: object
) -> None:
    try:
        log_call(message, *args, **kwargs)
    except Exception:
        pass


def _normalize_exec_error(t: str) -> str:
    """Normalize error types to bounded label values.

    Idempotent: already-normalized inputs pass through unchanged.
    """
    if t.startswith("slippage_error_"):
        return "slippage"
    if t.startswith("program_error_permanent_"):
        return "program_error_permanent"
    return t if t in ALLOWED_EXEC_ERROR_TYPES else "unexpected"


def _is_confirmed_wallet_capital_mismatch_reason(*, quote: str, reason: str) -> bool:
    """Return whether a mismatch reason reflects a confirmed spendability shortfall."""
    if reason.startswith("INSUFFICIENT_") and reason.endswith("_SPENDABLE_INVENTORY"):
        return True
    return quote == "SOL" and reason == "INSUFFICIENT_INVENTORY"


class TradingMetricsManager:
    """Metrics collector for trading service performance and P&L tracking.

    Counters for Prometheus are cumulative and never reset. A separate set of
    interval counters is maintained for Telegram heartbeats and is reset after
    each send.
    """

    def __init__(
        self,
        config: AppConfig,
        bankroll_manager: BankrollManager,
        shutdown_event=None,
        live_buy_capital_provider: LiveBuyCapitalProvider | None = None,
    ):
        self.config = config
        self.bankroll_manager = bankroll_manager
        self.shutdown_event = shutdown_event or asyncio.Event()
        self.live_buy_capital_provider = live_buy_capital_provider
        self.logger = logging.getLogger(self.__class__.__name__)
        self._lock = asyncio.Lock()
        # Interval counters/gauges for snapshotting in heartbeat
        self._interval_counters: DictCounter[str] = DictCounter()
        self._confirmed_wallet_capital_mismatch_skip_delta = 0
        self.latencies: List[float] = []
        self.pnl_total: float = 0.0
        self.last_heartbeat_ts = datetime.now(timezone.utc)

        # Prometheus metrics (cumulative)
        factory = init_metrics(
            "trading", enabled=getattr(config, "METRICS_ENABLED", True)
        )
        # Counters
        self.cnt_buys = factory.mk_counter(
            "buys_executed_total", "Number of buys executed"
        )
        self.cnt_sells = factory.mk_counter(
            "sells_executed_total", "Number of sells executed"
        )
        self.cnt_trades_profit = factory.mk_counter(
            "trades_in_profit_total", "Trades in profit"
        )
        self.cnt_trades_loss = factory.mk_counter(
            "trades_in_loss_total", "Trades in loss"
        )
        self.cnt_exec_errors = factory.mk_counter(
            "executor_errors_total", "Executor errors", labelnames=("type",)
        )
        self.cnt_crit_errors = factory.mk_counter(
            "critical_errors_total", "Critical errors", labelnames=("type",)
        )
        self.cnt_sniffer_events = factory.mk_counter(
            "sniffer_events_total",
            "Token safety check events (in-house checker)",
            labelnames=("event",),
        )
        self.cnt_circuit_events = factory.mk_counter(
            "circuit_events_total",
            "Circuit breaker events",
            labelnames=("service", "event"),
        )
        self.cnt_positions_recovered = factory.mk_counter(
            "positions_recovered_total", "Recovered positions count"
        )
        self.cnt_recovery_outcomes = factory.mk_counter(
            "recovery_outcome_total",
            "Recovery outcomes by stage and result",
            labelnames=("stage", "result"),
        )
        self.cnt_low_liquidity_confident_buy_candidates = factory.mk_counter(
            "low_liquidity_confident_buy_candidates_total",
            "Confident-buy candidates observed below the entry liquidity floor",
        )
        self.cnt_entry_liquidity_gate_skips = factory.mk_counter(
            "entry_liquidity_gate_skips_total",
            "Confident-buy candidates skipped by the entry liquidity eligibility gate",
        )
        # Multi-currency / safety metrics
        self.cnt_trade_skips = factory.mk_counter(
            "trade_skip_total",
            "Number of trades skipped",
            labelnames=("side", "quote", "reason"),
        )
        self.cnt_rebalance_skip = factory.mk_counter(
            "rebalance_skip_total",
            "Rebalance operations skipped",
            labelnames=("reason",),
        )
        self.cnt_rebalance_triggered = factory.mk_counter(
            "rebalance_triggered_total",
            "Rebalances triggered",
            labelnames=("direction",),
        )
        self.cnt_maintenance_swaps = factory.mk_counter(
            "maintenance_swap_total",
            "Maintenance swap outcomes",
            labelnames=("direction", "result"),
        )
        self.cnt_system_halt = factory.mk_counter(
            "system_halt_total", "System halt events", labelnames=("reason",)
        )
        self.c_sol_usd_unavailable_total = factory.mk_counter(
            "sol_usd_unavailable_total",
            "Trading-side best-effort SOL/USD lookups that found no fresh canary price",
        )
        self.cnt_wallet_capital_mismatch_skips = factory.mk_counter(
            "wallet_capital_mismatch_skip_total",
            "Wallet-side spendability vetoes after ledger-side reservation allowed the BUY path to proceed",
            labelnames=("side", "quote", "reason"),
        )
        self.cnt_reservation_revalidation_rejects = factory.mk_counter(
            "reservation_revalidation_reject_total",
            "Reservation-time revalidation rejects after BUY approval",
            labelnames=("reason",),
        )
        self.cnt_boost_flag_write_failed = factory.mk_counter(
            "boost_flag_write_failed_total",
            "Phase 3 set_pipeline_boost_flag failures absorbed by the M2 "
            "best-effort nested savepoint. Trade is durable; pool reverts to "
            "default sampling cadence and may transition INACTIVE on its "
            "normal lifecycle schedule despite an open position. Sustained "
            "non-zero rate signals a pipeline_state outage.",
        )
        # Gauges
        self.g_bankroll = factory.mk_gauge(
            "bankroll_balance_usd", "Current bankroll balance (USD)"
        )
        self.g_ledger_bankroll = factory.mk_gauge(
            "ledger_bankroll_usd",
            "Ledger-backed trading bankroll balance used by current sizing logic",
        )
        self.g_wallet_spendable_capital = factory.mk_gauge(
            "wallet_spendable_capital_usd",
            "Lock-adjusted, floor-adjusted wallet spendable capital (USD) when fully valuated",
        )
        self.g_bankroll_drift_usd = factory.mk_gauge(
            "bankroll_drift_usd",
            "Wallet spendable capital minus ledger bankroll (USD)",
        )
        self.g_bankroll_drift_ratio = factory.mk_gauge(
            "bankroll_drift_ratio",
            "Relative wallet-versus-ledger bankroll drift",
        )
        self.g_bankroll_reconciliation_last_success_unixtime = factory.mk_gauge(
            "bankroll_reconciliation_last_success_unixtime",
            "Unix timestamp of the last successful non-degraded bankroll reconciliation",
        )
        self.g_bankroll_reconciliation_degraded = factory.mk_gauge(
            "bankroll_reconciliation_degraded",
            "Whether the most recent bankroll reconciliation is degraded or partial (1=yes, 0=no)",
        )
        self.g_spendable_stable_capital = factory.mk_gauge(
            "spendable_stable_capital_usd",
            "Spendable stable-rail capital after lock/floor adjustment (USD)",
        )
        self.g_locked_stable_capital = factory.mk_gauge(
            "locked_stable_capital_usd",
            "Stable-rail capital currently committed to unreconciled intents (USD)",
        )
        self.g_spendable_sol_usd = factory.mk_gauge(
            "spendable_sol_usd",
            "Spendable SOL capital (USD) when a usable SOL/USD price is available",
        )
        self.g_spendable_sol_lamports = factory.mk_gauge(
            "spendable_sol_lamports",
            "Spendable SOL lamports after fee-buffer subtraction and, when possible, WSOL lock adjustment",
        )
        self.g_bankroll_drift_state = factory.mk_gauge(
            "bankroll_drift_state",
            "One-hot detector state for bankroll drift classification",
            labelnames=("state",),
        )
        self.g_bankroll_drift_breach_streak = factory.mk_gauge(
            "bankroll_drift_breach_streak",
            "Current consecutive non-transitional bankroll drift breach streak",
        )
        self.g_bankroll_drift_has_business_impact = factory.mk_gauge(
            "bankroll_drift_has_business_impact",
            "Whether the latest detector evaluation observed confirmed wallet-capital mismatch impact (1=yes, 0=no)",
        )
        self.g_bankroll_pending_capital_reservations = factory.mk_gauge(
            "bankroll_pending_capital_reservations",
            "Pending capital reservation count seen by the bankroll drift detector",
        )
        self.g_bankroll_unreconciled_trade_intents = factory.mk_gauge(
            "bankroll_unreconciled_trade_intents",
            "Unreconciled trade intent count seen by the bankroll drift detector",
        )
        self.g_bankroll_unreconciled_maintenance_intents = factory.mk_gauge(
            "bankroll_unreconciled_maintenance_intents",
            "Unreconciled maintenance intent count seen by the bankroll drift detector",
        )
        self.g_live_buy_deployable_capital = factory.mk_gauge(
            "live_buy_deployable_capital_usd",
            "Current deployable BUY capital under the active capital-source mode",
        )
        self.g_live_buy_unbacked_pending_reservations = factory.mk_gauge(
            "live_buy_unbacked_pending_reservations_usd",
            "Current pending reservation USD not already represented by live execution-intent locks",
        )
        self.g_live_buy_capital_degraded = factory.mk_gauge(
            "live_buy_capital_degraded",
            "Whether the active live BUY capital snapshot is degraded or unavailable (1=yes, 0=no)",
        )
        self.g_live_buy_capital_source = factory.mk_gauge(
            "live_buy_capital_source",
            "One-hot active BUY capital source",
            labelnames=("source",),
        )
        self.g_realized_pnl = factory.mk_gauge(
            "realized_pnl_usd", "Current cumulative realized PnL (USD)"
        )
        self.g_inventory_nav = factory.mk_gauge(
            "inventory_nav_usd", "Idle inventory NAV (USD)"
        )
        self.g_inventory_sol = factory.mk_gauge(
            "inventory_sol_lamports", "SOL balance (lamports)"
        )
        self.g_inventory_usdc = factory.mk_gauge(
            "inventory_usdc_lamports", "USDC balance (lamports)"
        )
        self.g_inventory_usd1 = factory.mk_gauge(
            "inventory_usd1_lamports", "USD1 balance (lamports)"
        )
        self.g_portfolio_total_value = factory.mk_gauge(
            "portfolio_total_value_usd",
            "Best-effort economic portfolio value (wallet cash plus OPEN positions) in USD",
        )
        self.g_portfolio_wallet_cash_value = factory.mk_gauge(
            "portfolio_wallet_cash_value_usd",
            "Best-effort wallet cash value in USD used as the cash leg of portfolio valuation",
        )
        self.g_portfolio_open_positions_value = factory.mk_gauge(
            "portfolio_open_positions_value_usd",
            "Best-effort mark-to-market value of OPEN positions in USD",
        )
        self.g_portfolio_open_positions_count = factory.mk_gauge(
            "portfolio_open_positions_count",
            "Current OPEN positions considered by the portfolio valuation pass",
        )
        self.g_portfolio_open_positions_priced = factory.mk_gauge(
            "portfolio_open_positions_priced",
            "OPEN positions successfully valued in the latest portfolio valuation pass",
        )
        self.g_portfolio_open_positions_unpriced = factory.mk_gauge(
            "portfolio_open_positions_unpriced",
            "OPEN positions not successfully valued in the latest portfolio valuation pass",
        )
        self.g_portfolio_valuation_degraded = factory.mk_gauge(
            "portfolio_valuation_degraded",
            "Whether the latest portfolio valuation is partial or degraded (1=yes, 0=no)",
        )
        self.g_portfolio_valuation_last_updated_unixtime = factory.mk_gauge(
            "portfolio_valuation_last_updated_unixtime",
            "Unix timestamp of the latest portfolio valuation refresh attempt",
        )
        self.g_entry_liquidity_floor = factory.mk_gauge(
            "entry_liquidity_floor_usd",
            "Configured ex-ante entry liquidity floor for live-entry eligibility",
        )
        self.g_stablecoin_floor_ratio = factory.mk_gauge(
            "stablecoin_operational_floor_ratio",
            "Ratio of actual stable-rail balance to configured operational floor",
            labelnames=("mint",),
        )
        self.g_stablecoin_floor_breach = factory.mk_gauge(
            "stablecoin_operational_floor_breach",
            "Whether a stable rail is below the operational floor (1=breach, 0=healthy)",
            labelnames=("mint",),
        )
        self.g_maintenance_recovery_blocked = factory.mk_gauge(
            "maintenance_recovery_blocked",
            "Whether outstanding maintenance recovery is currently blocking fresh maintenance work (1=blocked, 0=clear)",
        )
        # Histograms
        self.h_executor_latency = factory.mk_histogram(
            "executor_latency_seconds",
            "Executor op latency",
            buckets=DEFAULT_BUCKETS,
            labelnames=("op",),
        )
        try:
            self.g_entry_liquidity_floor.set(
                float(
                    Decimal(
                        str(
                            getattr(
                                config,
                                "ENTRY_ELIGIBILITY_MIN_LIQUIDITY_USD",
                                Decimal("0"),
                            )
                        )
                    )
                )
            )
        except Exception:
            self.g_entry_liquidity_floor.set(0.0)

    def _reset_interval_counters(self) -> None:
        self._interval_counters = DictCounter()

    def set_live_buy_capital_provider(
        self, provider: LiveBuyCapitalProvider | None
    ) -> None:
        """Update the live-buy capital provider after runtime wiring."""
        self.live_buy_capital_provider = provider

    def _live_buy_capital_source(self) -> str:
        """Return the active BUY-capital source mode."""
        return str(getattr(self.config, "LIVE_BUY_CAPITAL_SOURCE", "ledger")).lower()

    @staticmethod
    def _coerce_decimal(value: object) -> Decimal | None:
        """Best-effort conversion to ``Decimal`` for heartbeat bookkeeping."""
        try:
            return Decimal(str(value))
        except Exception:
            return None

    async def _collect_live_buy_capital_snapshot(
        self, ledger_bankroll_usd: Decimal | None
    ) -> LiveBuyCapitalSnapshot:
        """Return the heartbeat-time live-buy capital snapshot."""
        reserve_policy_usd = self.config.MIN_RESERVE_CAPITAL_USD
        if self._live_buy_capital_source() == "wallet_reconciled":
            if self.live_buy_capital_provider is None:
                return build_unavailable_live_buy_capital_snapshot(
                    capital_source="wallet_reconciled",
                    reserve_policy_usd=reserve_policy_usd,
                    degraded_reason="capital_snapshot_unavailable",
                    ledger_bankroll_usd=ledger_bankroll_usd,
                )
            return await self.live_buy_capital_provider.get_wallet_reconciled_snapshot()

        return build_ledger_live_buy_capital_snapshot(
            ledger_bankroll_usd=ledger_bankroll_usd,
            reserve_policy_usd=reserve_policy_usd,
        )

    async def increment_buys_executed(self, count: int = 1):
        async with self._lock:
            self._interval_counters["buys_executed"] += count
        # Note: Prom counter is thread-safe; update outside lock to minimize contention
        self.cnt_buys.inc(count)

    async def increment_sells_executed(self, count: int = 1):
        async with self._lock:
            self._interval_counters["sells_executed"] += count
        self.cnt_sells.inc(count)

    async def increment_trades_in_profit(self, count: int = 1):
        async with self._lock:
            self._interval_counters["trades_in_profit"] += count
        self.cnt_trades_profit.inc(count)

    async def increment_trades_in_loss(self, count: int = 1):
        async with self._lock:
            self._interval_counters["trades_in_loss"] += count
        self.cnt_trades_loss.inc(count)

    async def increment_executor_errors(self, error_type: str, count: int = 1):
        norm = _normalize_exec_error(error_type)
        async with self._lock:
            self._interval_counters["executor_errors"] += count
        self.cnt_exec_errors.labels(type=norm).inc(count)

    async def increment_critical_errors(self, error_type: str, count: int = 1):
        async with self._lock:
            self._interval_counters["critical_errors"] += count
        self.cnt_crit_errors.labels(type=error_type).inc(count)

    async def increment_boost_flag_write_failed(self, count: int = 1) -> None:
        """Track Phase 3 boost-flag write failures (M2 best-effort path).

        Trade is durable in this path — the failure does NOT roll back the
        position/commit/log/intent_reconciled writes. Sustained non-zero
        rate indicates a pipeline_state outage (e.g. transient lock
        contention, schema migration window, varchar(50) truncation
        regression). Operators should alarm on rate-of-change.
        """
        async with self._lock:
            self._interval_counters["boost_flag_write_failed"] += count
        self.cnt_boost_flag_write_failed.inc(count)

    async def add_pnl(self, pnl_usd: float):
        async with self._lock:
            self.pnl_total += float(pnl_usd)
        self.g_realized_pnl.set(self.pnl_total)

    async def increment_sniffer_checks(self, count: int = 1):
        async with self._lock:
            self._interval_counters["sniffer_checks"] += count
        self.cnt_sniffer_events.labels(event="check").inc(count)

    async def increment_sniffer_blocked(self, count: int = 1):
        async with self._lock:
            self._interval_counters["sniffer_blocked"] += count
        self.cnt_sniffer_events.labels(event="blocked").inc(count)

    async def increment_sniffer_bypassed(self, count: int = 1):
        async with self._lock:
            self._interval_counters["sniffer_bypassed"] += count
        self.cnt_sniffer_events.labels(event="bypassed").inc(count)

    async def increment_sniffer_cache_hits(self, count: int = 1):
        async with self._lock:
            self._interval_counters["sniffer_cache_hits"] += count
        self.cnt_sniffer_events.labels(event="cache_hit").inc(count)

    async def increment_sniffer_errors(self, count: int = 1):
        async with self._lock:
            self._interval_counters["sniffer_errors"] += count
        self.cnt_sniffer_events.labels(event="error").inc(count)

    async def increment_trade_skip(
        self, side: str, quote: str, reason: str, count: int = 1
    ) -> None:
        """Increment trade skip counter for a specific side/quote/reason tuple."""
        self.cnt_trade_skips.labels(side=side, quote=quote, reason=reason).inc(count)

    async def increment_wallet_capital_mismatch_skip(
        self,
        side: str,
        quote: str,
        reason: str,
        count: int = 1,
    ) -> None:
        """Increment wallet-side spendability mismatch skips."""
        async with self._lock:
            if _is_confirmed_wallet_capital_mismatch_reason(
                quote=quote,
                reason=reason,
            ):
                self._confirmed_wallet_capital_mismatch_skip_delta += count
        self.cnt_wallet_capital_mismatch_skips.labels(
            side=side,
            quote=quote,
            reason=reason,
        ).inc(count)

    async def consume_confirmed_wallet_capital_mismatch_skip_delta(self) -> int:
        """Return and reset the confirmed mismatch delta used by the drift detector."""
        async with self._lock:
            delta = self._confirmed_wallet_capital_mismatch_skip_delta
            self._confirmed_wallet_capital_mismatch_skip_delta = 0
        return delta

    async def increment_reservation_revalidation_reject(
        self, reason: str, count: int = 1
    ) -> None:
        """Increment reservation-time revalidation rejects by reason."""
        self.cnt_reservation_revalidation_rejects.labels(reason=reason).inc(count)

    async def increment_rebalance_skip(self, reason: str, count: int = 1) -> None:
        """Increment rebalance skip counter for a given reason."""
        self.cnt_rebalance_skip.labels(reason=reason).inc(count)

    async def increment_rebalance_triggered(
        self, direction: str, count: int = 1
    ) -> None:
        """Increment rebalance triggered counter for a given direction."""
        self.cnt_rebalance_triggered.labels(direction=direction).inc(count)

    async def increment_system_halt(self, reason: str, count: int = 1) -> None:
        """Increment system halt counter for a given reason."""
        self.cnt_system_halt.labels(reason=reason).inc(count)

    async def increment_low_score_trades(self, count: int = 1):
        async with self._lock:
            self._interval_counters["low_score_trades"] += count

    async def increment_stale_predictions_skipped(self, count: int = 1):
        async with self._lock:
            self._interval_counters["stale_predictions_skipped"] += count

    async def increment_stale_liquidity_rejections(self, count: int = 1):
        async with self._lock:
            self._interval_counters["stale_liquidity_rejections"] += count

    async def increment_stale_claims_reaped(self, count: int = 1):
        async with self._lock:
            self._interval_counters["stale_claims_reaped"] += count

    async def increment_stale_data_exit_skips(self, count: int = 1):
        async with self._lock:
            self._interval_counters["stale_data_exit_skips"] += count

    async def increment_circuit_breaker_trip(self, service: str, count: int = 1):
        self.cnt_circuit_events.labels(service=service, event="trip").inc(count)

    async def increment_circuit_breaker_fast_fail(self, service: str, count: int = 1):
        self.cnt_circuit_events.labels(service=service, event="fast_fail").inc(count)

    async def increment_positions_recovered(self, count: int = 1):
        self.cnt_positions_recovered.inc(count)

    async def increment_recovery_outcome(
        self, stage: str, result: str, count: int = 1
    ) -> None:
        """Increment recovery outcome counter for a stage/result tuple."""
        self.cnt_recovery_outcomes.labels(stage=stage, result=result).inc(count)

    async def increment_low_liquidity_confident_buy_candidates(
        self, count: int = 1
    ) -> None:
        self.cnt_low_liquidity_confident_buy_candidates.inc(count)

    async def increment_entry_liquidity_gate_skips(self, count: int = 1) -> None:
        self.cnt_entry_liquidity_gate_skips.inc(count)

    async def increment_maintenance_swap(
        self, direction: str, result: str, count: int = 1
    ) -> None:
        """Increment maintenance swap outcome counter."""
        self.cnt_maintenance_swaps.labels(direction=direction, result=result).inc(count)

    async def run_heartbeat_loop(self) -> None:
        _log_best_effort(
            self.logger.info,
            f"Starting heartbeat loop. Sending updates every {TRADING_HEARTBEAT_INTERVAL_SECONDS} seconds.",
        )
        while not self.shutdown_event.is_set():
            try:
                await asyncio.wait_for(
                    self.shutdown_event.wait(),
                    timeout=TRADING_HEARTBEAT_INTERVAL_SECONDS,
                )
                break
            except asyncio.TimeoutError:
                pass
            try:
                await self._send_heartbeat()
            except Exception as e:
                _log_best_effort(
                    self.logger.error, f"Failed to send heartbeat: {e}", exc_info=True
                )
            finally:
                async with self._lock:
                    self._reset_interval_counters()

    async def _send_heartbeat(self) -> None:
        async with self._lock:
            now = datetime.now(timezone.utc)
            interval_seconds = (now - self.last_heartbeat_ts).total_seconds()
            if self._live_buy_capital_source() == "wallet_reconciled":
                # Keep the heartbeat comparison honest: the provider's direct ledger
                # read may intentionally return None, and we must not mask that with
                # a cached or normalized value from ``get_available_capital()``.
                live_buy_snapshot = await self._collect_live_buy_capital_snapshot(None)
                available_capital = live_buy_snapshot.ledger_bankroll_usd
            else:
                available_capital = await self.bankroll_manager.get_available_capital()
                ledger_bankroll_usd = self._coerce_decimal(available_capital)
                live_buy_snapshot = await self._collect_live_buy_capital_snapshot(
                    ledger_bankroll_usd
                )

            self.record_live_buy_capital_snapshot(live_buy_snapshot)
            self._set_numeric_gauge(self.g_bankroll, available_capital)

            denom = (
                self._interval_counters["trades_in_profit"]
                + self._interval_counters["trades_in_loss"]
            ) or 1
            win_rate = self._interval_counters["trades_in_profit"] / denom * 100.0
            cache_denom = max(1, self._interval_counters["sniffer_checks"])
            cache_hit_rate = (
                self._interval_counters["sniffer_cache_hits"] / cache_denom * 100.0
            )
            deployable_display = (
                f"${live_buy_snapshot.deployable_capital_usd:,.2f}"
                if live_buy_snapshot.deployable_capital_usd is not None
                else "unavailable"
            )
            wallet_spendable_display = (
                f"${live_buy_snapshot.wallet_spendable_capital_usd:,.2f}"
                if live_buy_snapshot.wallet_spendable_capital_usd is not None
                else "n/a"
            )
            unbacked_pending_display = (
                f"${live_buy_snapshot.unbacked_pending_reservations_total_usd:,.2f}"
                if live_buy_snapshot.unbacked_pending_reservations_total_usd is not None
                else (
                    "unavailable"
                    if live_buy_snapshot.capital_source == "wallet_reconciled"
                    else "n/a"
                )
            )
            degraded_suffix = (
                f" ({live_buy_snapshot.degraded_reason})"
                if live_buy_snapshot.is_degraded and live_buy_snapshot.degraded_reason
                else ""
            )
            bankroll_display = (
                f"${available_capital:,.2f}"
                if available_capital is not None
                else "unavailable"
            )

            message = (
                f"--- Helios Trading Heartbeat ---\n"
                f"Timestamp: {now.strftime('%Y-%m-%d %H:%M:%S UTC')}\n"
                f"🏦 Bankroll: {bankroll_display}\n"
                f"🧭 Capital Source: {live_buy_snapshot.capital_source}\n"
                f"💵 Deployable Capital: {deployable_display}\n"
                f"💳 Wallet Spendable Capital: {wallet_spendable_display}\n"
                f"⏳ Unbacked Pending Reservations: {unbacked_pending_display}\n"
                f"⚠️ Capital Snapshot Degraded: {live_buy_snapshot.is_degraded}{degraded_suffix}\n"
                f"--------------------------------------\n"
                f"📊 Metrics (last {interval_seconds:.0f}s):\n"
                f"  - Buys Executed: {self._interval_counters['buys_executed']}\n"
                f"  - Sells Executed: {self._interval_counters['sells_executed']}\n"
                f"  - Realized PnL (cum): ${self.pnl_total:+.2f}\n"
                f"  - Win Rate: {win_rate:.1f}%\n"
                f"  - Executor Errors: {self._interval_counters['executor_errors']}\n"
                f"  - Critical Errors: {self._interval_counters['critical_errors']}\n"
                f"\n🔍 Security Checks:\n"
                f"  - Total Checks: {self._interval_counters['sniffer_checks']}\n"
                f"  - Blocked (Security): {self._interval_counters['sniffer_blocked']}\n"
                f"  - Bypassed (API Down): {self._interval_counters['sniffer_bypassed']}\n"
                f"  - Cache Hit Rate: {cache_hit_rate:.1f}%\n"
                f"  - Low Score Trades: {self._interval_counters['low_score_trades']}\n"
            )
            _log_best_effort(
                self.logger.info, "Sending trading heartbeat to Telegram..."
            )
            await send_telegram_notification(message, self.config)

    @staticmethod
    def _set_numeric_gauge(
        gauge: GaugeSetter, value: Decimal | float | int | None
    ) -> None:
        """Set a gauge from a numeric value or emit NaN for unknown values."""
        if value is None:
            gauge.set(float("nan"))
            return
        try:
            gauge.set(float(Decimal(str(value))))
        except Exception:
            try:
                gauge.set(float(value))
            except Exception:
                gauge.set(float("nan"))

    def record_bankroll_reconciliation(
        self, snapshot: BankrollReconciliationSnapshot
    ) -> None:
        """Record the most recent bankroll reconciliation snapshot to Prometheus."""
        self._set_numeric_gauge(self.g_ledger_bankroll, snapshot.ledger_bankroll_usd)

        wallet_breakdown = snapshot.wallet_breakdown
        if wallet_breakdown is None:
            self._set_numeric_gauge(self.g_wallet_spendable_capital, None)
            self._set_numeric_gauge(self.g_bankroll_drift_usd, None)
            self._set_numeric_gauge(self.g_bankroll_drift_ratio, None)
            self._set_numeric_gauge(self.g_spendable_stable_capital, None)
            self._set_numeric_gauge(self.g_locked_stable_capital, None)
            self._set_numeric_gauge(self.g_spendable_sol_usd, None)
            self._set_numeric_gauge(self.g_spendable_sol_lamports, None)
            self.g_bankroll_reconciliation_degraded.set(1.0)
            return

        self._set_numeric_gauge(
            self.g_wallet_spendable_capital,
            wallet_breakdown.wallet_spendable_capital_usd,
        )
        self._set_numeric_gauge(self.g_bankroll_drift_usd, snapshot.drift_usd)
        self._set_numeric_gauge(self.g_bankroll_drift_ratio, snapshot.drift_ratio)
        self._set_numeric_gauge(
            self.g_spendable_stable_capital,
            wallet_breakdown.spendable_stable_capital_usd,
        )
        self._set_numeric_gauge(
            self.g_locked_stable_capital,
            wallet_breakdown.locked_stable_capital_usd,
        )
        self._set_numeric_gauge(
            self.g_spendable_sol_usd,
            wallet_breakdown.spendable_sol_usd,
        )
        self._set_numeric_gauge(
            self.g_spendable_sol_lamports,
            wallet_breakdown.spendable_sol_lamports,
        )
        self.g_bankroll_reconciliation_degraded.set(
            1.0 if snapshot.is_degraded else 0.0
        )
        if not snapshot.is_degraded:
            self.g_bankroll_reconciliation_last_success_unixtime.set(
                snapshot.collected_at.replace(tzinfo=timezone.utc).timestamp()
            )

    def record_bankroll_drift_evaluation(
        self, evaluation: BankrollDriftEvaluation
    ) -> None:
        """Record the latest detector evaluation to Prometheus."""
        for state_name in ALL_BANKROLL_DRIFT_STATES:
            self.g_bankroll_drift_state.labels(state=state_name).set(
                1.0 if evaluation.state == state_name else 0.0
            )

        self._set_numeric_gauge(
            self.g_bankroll_drift_breach_streak,
            evaluation.breach_streak,
        )
        self.g_bankroll_drift_has_business_impact.set(
            1.0 if evaluation.has_business_impact else 0.0
        )
        self._set_numeric_gauge(
            self.g_bankroll_pending_capital_reservations,
            evaluation.pending_capital_reservation_count,
        )
        self._set_numeric_gauge(
            self.g_bankroll_unreconciled_trade_intents,
            evaluation.unreconciled_trade_intent_count,
        )
        self._set_numeric_gauge(
            self.g_bankroll_unreconciled_maintenance_intents,
            evaluation.unreconciled_maintenance_intent_count,
        )

    def record_live_buy_capital_snapshot(
        self, snapshot: LiveBuyCapitalSnapshot
    ) -> None:
        """Record the latest Phase C live-buy capital snapshot to Prometheus."""
        self._set_numeric_gauge(
            self.g_live_buy_deployable_capital,
            snapshot.deployable_capital_usd,
        )
        self._set_numeric_gauge(
            self.g_live_buy_unbacked_pending_reservations,
            snapshot.unbacked_pending_reservations_total_usd,
        )
        self.g_live_buy_capital_degraded.set(1.0 if snapshot.is_degraded else 0.0)
        for source_name in ("ledger", "wallet_reconciled"):
            self.g_live_buy_capital_source.labels(source=source_name).set(
                1.0 if snapshot.capital_source == source_name else 0.0
            )

        self._set_numeric_gauge(self.g_ledger_bankroll, snapshot.ledger_bankroll_usd)
        if snapshot.capital_source == "wallet_reconciled":
            self._set_numeric_gauge(
                self.g_wallet_spendable_capital,
                snapshot.wallet_spendable_capital_usd,
            )

    def record_portfolio_valuation(
        self,
        *,
        total_value_usd: Decimal | float | int | None,
        wallet_cash_value_usd: Decimal | float | int | None,
        open_positions_value_usd: Decimal | float | int | None,
        open_positions_total: int | None,
        open_positions_priced: int | None,
        open_positions_unpriced: int | None,
        is_degraded: bool,
        updated_at: datetime,
    ) -> None:
        """Record the latest best-effort portfolio valuation snapshot to Prometheus."""
        self._set_numeric_gauge(self.g_portfolio_total_value, total_value_usd)
        self._set_numeric_gauge(
            self.g_portfolio_wallet_cash_value,
            wallet_cash_value_usd,
        )
        self._set_numeric_gauge(
            self.g_portfolio_open_positions_value,
            open_positions_value_usd,
        )
        self._set_numeric_gauge(
            self.g_portfolio_open_positions_count,
            open_positions_total,
        )
        self._set_numeric_gauge(
            self.g_portfolio_open_positions_priced,
            open_positions_priced,
        )
        self._set_numeric_gauge(
            self.g_portfolio_open_positions_unpriced,
            open_positions_unpriced,
        )
        self.g_portfolio_valuation_degraded.set(1.0 if is_degraded else 0.0)
        self.g_portfolio_valuation_last_updated_unixtime.set(
            updated_at.astimezone(timezone.utc).timestamp()
        )

    async def get_prometheus_metrics(self) -> str:
        """Compatibility shim — return prometheus_client output as text."""
        try:
            return generate_latest(REGISTRY).decode()
        except Exception:
            return "# metrics unavailable\n"
