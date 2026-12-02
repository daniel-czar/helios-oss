# helios/trading/worker.py
"""Trading worker that processes ML predictions using the Three-Phase Transaction pattern.

This module has been refactored from a ~1500 LOC monolith into a lean orchestrator
that delegates to specialized components:
- EntryProcessor: Phase 2 (Decide & Execute)
- ReconciliationHandler: Phase 3 (Reconcile)
- RecoveryManager: Crash recovery and reaper functionality
- TradeScreener: In-house security checks via TokenSafetyChecker
- SafetyGatekeeper: Global pause management
- TradeExecutionHandler: Centralized slippage retry logic
"""

import asyncio
from dataclasses import dataclass
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, cast
from urllib.parse import urlparse
import uuid

from helios.config import AppConfig
from helios.constants import (
    INTENT_RECONCILIATION_TIMEOUT_SECONDS,
    TRADING_REAPER_RUN_INTERVAL_SECONDS,
    TRADING_WORKER_BATCH_SIZE,
    TRADING_WORKER_ERROR_SLEEP_SECONDS,
    TRADING_WORKER_SLEEP_AFTER_BATCH,
    TRADING_WORKER_SLEEP_EMPTY_BATCH,
    USDC_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)
from helios.database.core import DbCore
from helios.database.trading import BankrollDriftRuntimeContext, TradingDataAccess
from helios.trading.engine import DecisionAndRiskEngine
from helios.trading.executor import JupiterExecutor
from helios.utils.frontier_runtime_contract import get_frontier_runtime_family_policy
from helios.trading.inventory import (
    build_spendable_rail_inventory,
    stable_lamports_to_usd,
)
from helios.trading.registry import OpenPositionRegistry
from helios.trading.bankroll import BankrollManager
from helios.trading.capital_reconciliation import (
    BankrollReconciliationSnapshot,
    build_bankroll_reconciliation_snapshot,
    collect_wallet_spendable_capital_breakdown,
)
from helios.trading.drift_detector import (
    BankrollDriftEvaluation,
    BankrollDriftState,
    evaluate_bankroll_drift,
    should_emit_bankroll_drift_warning,
)
from helios.trading.logger import ExecutedTradesLogger
from helios.trading.metrics import TradingMetricsManager
from helios.trading.result_types import ReservationRolledBack
from helios.trading.schemas.prediction_signal import PredictionSignal
from helios.trading.schemas.processing import ProcessingResult

# In-house security checks (replaces external providers)
from helios.security.token_safety_checker import TokenSafetyChecker
from helios.security.mint_info_provider import MintInfoProvider

from helios.trading.common.safety import SafetyGatekeeper
from helios.trading.common.execution_handler import TradeExecutionHandler
from helios.trading.entry.screening import TradeScreener
from helios.trading.entry.processor import EntryProcessor
from helios.trading.entry.reconciliation import ReconciliationHandler
from helios.trading.recovery.manager import RecoveryManager
from helios.trading.tasks.enrichment import PositionEnrichmentTask
from helios.trading.tasks.monitor import PriceMonitorTask
from helios.trading.wallet import (
    FreshSolBalanceUnavailableError,
    FreshWalletBalancesUnavailableError,
    WalletBalanceSnapshot,
)
from solana.rpc.async_api import AsyncClient as SolanaAsyncClient

try:
    from solders.signature import Signature
except ImportError:
    Signature = None


@dataclass(frozen=True)
class MaintenanceSwapPlan:
    """One off-hot-path maintenance swap decision."""

    direction: str
    input_mint: str
    output_mint: str
    amount_usd: Decimal | None = None
    amount_lamports: int | None = None


@dataclass(frozen=True)
class StartupRpcCandidate:
    """Startup reconciliation RPC client plus ownership metadata."""

    pool_index: int | None
    endpoint: str
    client: Any
    should_close: bool


class TradingWorker:
    """Orchestrates the processing of ML predictions using the Three-Phase Transaction pattern.

    This worker implements a crash-safe, three-phase transaction pattern to
    process new trading signals from the `predictions_outbox` table.

    - **Phase 1: Claim**: Atomically claims a batch of predictions.
    - **Phase 2: Decide & Execute**: Performs slow operations (API calls, risk
      checks, trade execution) outside of any database transaction.
    - **Phase 3: Reconcile**: Atomically updates the database with the results
      of Phase 2 (creates positions, logs trades, refunds capital, marks
      predictions as processed).

    **SAFETY FEATURES:**
    - **Global Trading Pause**: Supports emergency pause of new entries via database flag
    - **FAIL-CLOSED Design**: ANY error checking pause state = trading halted (safe default)
    - **Entry-Only Gate**: Pause only affects new positions; exits/monitoring continue

    It also periodically runs a "reaper" to clean up stale claims from workers
    that may have crashed.
    """

    def __init__(
        self,
        config: AppConfig,
        db_core: DbCore,
        engine: DecisionAndRiskEngine,
        executor: JupiterExecutor,
        registry: OpenPositionRegistry,
        bankroll: BankrollManager,
        trade_logger: ExecutedTradesLogger,
        price_oracle: Any,  # PriceOracle - kept for interface compatibility
        metrics: TradingMetricsManager,
        shutdown_event: Optional[asyncio.Event] = None,
        wallet_cache: Optional[Any] = None,
    ):
        """Initialize the trading worker.

        Args:
            config: Application configuration
            db_core: Database core for transactions
            engine: Decision and risk engine for ML-based decisions
            executor: Jupiter executor for on-chain trades
            registry: Open position registry
            bankroll: Bankroll manager for capital management
            trade_logger: Logger for executed trades
            price_oracle: Price oracle (kept for interface compatibility)
            metrics: Metrics manager
            shutdown_event: Optional event to signal shutdown
        """
        self.config = config
        self.db_core = db_core
        self.db = TradingDataAccess(db_core)
        self.metrics = metrics
        self.bankroll = bankroll
        self.shutdown_event = shutdown_event or asyncio.Event()
        self.worker_id = f"worker_{uuid.uuid4().hex[:8]}"
        self.logger = logging.getLogger(self.__class__.__name__)
        self.price_oracle = price_oracle
        self.wallet_cache = wallet_cache

        # Initialize specialized components
        self.safety = SafetyGatekeeper(db_core)
        self.execution_handler = TradeExecutionHandler(config, executor)

        # Initialize In-House Security (TokenSafetyChecker)
        self._security_rpc_client: Optional[SolanaAsyncClient] = None
        self._mint_info_provider: Optional[MintInfoProvider] = None
        security_checker = self._initialize_security_checker(config, db_core, executor)
        self.screener = TradeScreener(config, security_checker, metrics)

        # Initialize Recovery
        self.recovery_manager = RecoveryManager(
            config, db_core, self.db, bankroll, executor, trade_logger, metrics
        )

        # Initialize Process Flow Handlers (Phases 2 and 3)
        self.processor = EntryProcessor(
            config,
            db_core,
            engine,
            bankroll,
            self.screener,
            self.execution_handler,
            metrics,
            wallet_cache=self.wallet_cache,
            price_oracle=self.price_oracle,
        )
        self.reconciliation_handler = ReconciliationHandler(
            config,
            db_core,
            bankroll,
            registry,
            trade_logger,
            metrics,
            self.recovery_manager,
        )

        # State variables
        self._running = False
        self._inventory_swap_in_flight = False  # Guard against concurrent swaps
        self._last_replenishment_check = datetime.now(timezone.utc)
        self._pause_announced: Optional[bool] = None
        self._entry_disabled_announced: Optional[bool] = None
        self._next_bankroll_reconciliation_eligible_at = datetime.now(timezone.utc)
        self._bankroll_drift_breach_streak = 0
        self._last_bankroll_drift_state: BankrollDriftState | None = None
        self._last_bankroll_drift_warning_at: datetime | None = None
        self._log_best_effort("info", "Initialized %s", self.worker_id)

    def _log_best_effort(
        self,
        method_name: str,
        message: str,
        *args: Any,
        exc_info: Any | None = None,
    ) -> None:
        """Emit a log message without letting logger failures alter worker flow."""

        try:
            method = getattr(self.logger, method_name)
            if exc_info is None:
                method(message, *args)
            else:
                method(message, *args, exc_info=exc_info)
        except Exception:
            pass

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

    def _initialize_security_checker(
        self,
        config: AppConfig,
        db_core: DbCore,
        executor: JupiterExecutor,
    ) -> Optional[TokenSafetyChecker]:
        """Initialize in-house TokenSafetyChecker if security checks are enabled.

        Creates:
        - MintInfoProvider: For fetching mint account data (freeze/mint authority, Token-2022)
        - TokenSafetyChecker: Performs contract-level and empirical honeypot checks
        """
        if not getattr(config, "SECURITY_CHECK_ENABLED", True):
            self._log_best_effort(
                "info", "Security checks disabled via SECURITY_CHECK_ENABLED=false"
            )
            return None

        try:
            self._security_rpc_client = None
            self._mint_info_provider = MintInfoProvider(
                rpc_client=executor.rpc_pool,
                max_size=5000,
            )

            # Create TokenSafetyChecker with config-driven settings
            checker = TokenSafetyChecker(
                mint_info_source=self._mint_info_provider,
                db_core=db_core,
                block_on_freeze_authority=getattr(
                    config, "BLOCK_ON_FREEZE_AUTHORITY", True
                ),
                block_on_transfer_hook=getattr(config, "BLOCK_ON_TRANSFER_HOOK", True),
                warn_on_mint_authority=getattr(config, "WARN_ON_MINT_AUTHORITY", True),
                empirical_honeypot_enabled=getattr(
                    config, "EMPIRICAL_HONEYPOT_ENABLED", True
                ),
                empirical_min_buys=getattr(config, "EMPIRICAL_MIN_BUYS", 10),
                empirical_window_minutes=getattr(
                    config, "EMPIRICAL_WINDOW_MINUTES", 30
                ),
            )

            self._log_best_effort(
                "info",
                "Initialized in-house security checker "
                "(freeze_block=%s, hook_block=%s, empirical=%s)",
                config.BLOCK_ON_FREEZE_AUTHORITY,
                config.BLOCK_ON_TRANSFER_HOOK,
                config.EMPIRICAL_HONEYPOT_ENABLED,
            )
            return checker

        except Exception as e:
            self._log_best_effort(
                "error",
                "Failed to initialize security checker: %s",
                e,
                exc_info=True,
            )
            return None

    @staticmethod
    def _is_real_tx_signature(tx_sig: object) -> bool:
        """Return True when a tx signature is durable enough for recovery."""
        return (
            isinstance(tx_sig, str)
            and tx_sig != ""
            and tx_sig != "unknown"
            and not tx_sig.startswith("pending_")
        )

    @staticmethod
    def _classify_startup_signature_status(status: object) -> str:
        """Classify startup signature lookups with the same rules as runtime recovery."""
        if status is None:
            return "unknown"

        if getattr(status, "err", None):
            return "failed"

        confirmation_status_raw = getattr(status, "confirmation_status", None)
        confirmation_status = (
            (
                getattr(confirmation_status_raw, "name", None)
                or str(confirmation_status_raw)
            ).lower()
            if confirmation_status_raw
            else None
        )
        confirmations = getattr(status, "confirmations", None)

        if confirmation_status in ("confirmed", "finalized"):
            return "confirmed"
        if isinstance(confirmations, int) and confirmations >= 1:
            return "confirmed"
        return "unknown"

    async def _get_startup_reconciliation_signatures(
        self, pool_address: str, pending_tx_sig: object
    ) -> tuple[list[str], list[dict[str, Any]]]:
        """Collect startup reconciliation signatures plus unreconciled intents."""
        signatures: set[str] = set()

        if self._is_real_tx_signature(pending_tx_sig):
            signatures.add(str(pending_tx_sig))

        intents = await self.db.get_unreconciled_intents_for_claim(pool_address)
        for intent in intents:
            tx_sig = intent.get("tx_signature")
            if self._is_real_tx_signature(tx_sig):
                signatures.add(str(tx_sig))

        return sorted(signatures), intents

    @staticmethod
    async def _get_signature_statuses_with_transport_fallback(
        rpc_client: Any, tx_signature: str
    ) -> Any:
        """Fetch signature status across Signature-vs-string client variants.

        Startup reconciliation must preserve the existing fail-safe ambiguity
        contract while tolerating RPC client/runtime combinations that disagree
        on whether `get_signature_statuses()` expects solders `Signature`
        objects, raw strings, or the `search_transaction_history` kwarg.
        """
        signature_arg: object = tx_signature
        if Signature is not None:
            try:
                signature_arg = Signature.from_string(tx_signature)
            except Exception:
                signature_arg = tx_signature

        use_signature_arg = not isinstance(signature_arg, str)
        transport_attempts: list[tuple[list[object], dict[str, Any]]] = []
        if use_signature_arg:
            transport_attempts.append(
                ([signature_arg], {"search_transaction_history": True})
            )
        transport_attempts.append(
            ([tx_signature], {"search_transaction_history": True})
        )
        if use_signature_arg:
            transport_attempts.append(([signature_arg], {}))
        transport_attempts.append(([tx_signature], {}))

        last_transport_error: TypeError | ValueError | None = None
        for signatures, kwargs in transport_attempts:
            try:
                return await rpc_client.get_signature_statuses(signatures, **kwargs)
            except (TypeError, ValueError) as exc:
                last_transport_error = exc

        if last_transport_error is not None:
            raise last_transport_error
        raise RuntimeError("No signature-status transport attempts were constructed")

    @staticmethod
    def _startup_rpc_endpoint_label(endpoint: object) -> str:
        """Return a non-secret RPC endpoint label safe for logs."""
        if not isinstance(endpoint, str) or endpoint == "":
            return "<unknown-rpc>"

        parsed = urlparse(endpoint)
        return parsed.hostname or endpoint

    @staticmethod
    def _describe_startup_rpc_exception(exc: BaseException) -> str:
        """Return a useful, non-empty exception description for startup logs."""
        detail = str(exc).strip()
        if not detail:
            detail = str(getattr(exc, "error_msg", "") or "").strip()
        if not detail:
            return type(exc).__name__
        return f"{type(exc).__name__}: {detail}"

    def _build_startup_reconciliation_rpc_candidates(
        self,
    ) -> list[StartupRpcCandidate]:
        """Return RPC clients for startup reconciliation with fallback support."""
        recovery_executor = getattr(
            getattr(self, "recovery_manager", None), "executor", None
        )
        rpc_clients = getattr(recovery_executor, "rpc_clients", None)
        rpc_endpoints = getattr(recovery_executor, "rpc_endpoints", None)

        if (
            isinstance(rpc_clients, list)
            and isinstance(rpc_endpoints, list)
            and rpc_clients
            and len(rpc_clients) == len(rpc_endpoints)
        ):
            return [
                StartupRpcCandidate(
                    pool_index=index,
                    endpoint=str(rpc_endpoints[index]),
                    client=client,
                    should_close=False,
                )
                for index, client in enumerate(rpc_clients)
            ]

        configured_endpoints = [
            str(endpoint)
            for endpoint in getattr(self.config, "SOLANA_RPC_ENDPOINTS", [])
            if str(endpoint)
        ]
        if not configured_endpoints:
            raise RuntimeError("No RPC endpoints configured for startup reconciliation")

        return [
            StartupRpcCandidate(
                pool_index=None,
                endpoint=endpoint,
                client=SolanaAsyncClient(endpoint),
                should_close=True,
            )
            for endpoint in configured_endpoints
        ]

    async def _close_startup_reconciliation_rpc_candidates(
        self,
        rpc_candidates: list[StartupRpcCandidate],
    ) -> None:
        """Close only the startup-owned RPC clients."""
        for candidate in rpc_candidates:
            if not candidate.should_close:
                continue
            try:
                await candidate.client.close()
            except Exception as exc:
                self._log_best_effort(
                    "warning",
                    "Failed to close startup RPC client for %s: %s",
                    self._startup_rpc_endpoint_label(candidate.endpoint),
                    self._describe_startup_rpc_exception(exc),
                )

    async def _get_signature_statuses_across_startup_rpcs(
        self,
        rpc_candidates: list[StartupRpcCandidate],
        tx_signature: str,
    ) -> tuple[Any, int]:
        """Try startup signature lookups across configured RPC endpoints."""
        errors: list[str] = []
        first_ambiguous_response: tuple[Any, int] | None = None
        for candidate_position, candidate in enumerate(rpc_candidates):
            try:
                response = await self._get_signature_statuses_with_transport_fallback(
                    candidate.client,
                    tx_signature,
                )
            except Exception as exc:
                errors.append(
                    f"{self._startup_rpc_endpoint_label(candidate.endpoint)}="
                    f"{self._describe_startup_rpc_exception(exc)}"
                )
                continue

            status = response.value[0] if response.value else None
            verification_status = self._classify_startup_signature_status(status)
            if verification_status != "unknown":
                return response, candidate_position
            if first_ambiguous_response is None:
                first_ambiguous_response = (response, candidate_position)

        if first_ambiguous_response is not None:
            return first_ambiguous_response

        joined_errors = (
            "; ".join(errors) if errors else "no endpoint attempts were made"
        )
        raise RuntimeError(
            "All configured RPC endpoints failed for signature status lookup: "
            f"{joined_errors}"
        )

    def _promote_startup_rpc_candidate(
        self,
        rpc_candidates: list[StartupRpcCandidate],
        candidate_position: int,
    ) -> None:
        """Reuse the first successful startup RPC endpoint for later recovery work."""
        if candidate_position <= 0:
            return

        chosen_candidate = rpc_candidates[candidate_position]
        rpc_candidates[:] = [
            chosen_candidate,
            *rpc_candidates[:candidate_position],
            *rpc_candidates[candidate_position + 1 :],
        ]

        recovery_executor = getattr(
            getattr(self, "recovery_manager", None), "executor", None
        )
        switch_rpc_endpoint = getattr(recovery_executor, "switch_rpc_endpoint", None)
        if callable(switch_rpc_endpoint) and chosen_candidate.pool_index is not None:
            switch_rpc_endpoint(chosen_candidate.pool_index)

        self._log_best_effort(
            "warning",
            "Startup reconciliation switched RPC verification to %s after earlier endpoint failures",
            self._startup_rpc_endpoint_label(chosen_candidate.endpoint),
        )

    @staticmethod
    def _normalize_utc_datetime(value: object) -> datetime | None:
        """Normalize a database timestamp into UTC for age checks."""
        if not isinstance(value, datetime):
            return None

        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)

        return value.astimezone(timezone.utc)

    @classmethod
    def _intent_is_fresh_without_real_signature(
        cls, intent: dict[str, Any], now: datetime
    ) -> bool:
        """Return True when a non-durable intent is still inside the halt window."""
        if cls._is_real_tx_signature(intent.get("tx_signature")):
            return False

        created_at = cls._normalize_utc_datetime(intent.get("created_at"))
        if created_at is None:
            return True

        age_seconds = (now - created_at).total_seconds()
        return age_seconds <= INTENT_RECONCILIATION_TIMEOUT_SECONDS

    @staticmethod
    def _estimate_maintenance_fee_lamports() -> int:
        """Return a conservative fee estimate for maintenance-swap safety checks."""
        return 10_000_000

    def _enabled_stable_settlement_mints(self) -> tuple[str, ...]:
        """Return the configured stable settlement rails for runtime decisions."""
        configured = getattr(self.config, "ENABLED_STABLE_SETTLEMENT_MINTS", None)
        if isinstance(configured, tuple) and configured:
            return configured
        if isinstance(configured, list) and configured:
            return tuple(str(mint) for mint in configured)

        enabled = [USDC_MINT_ADDRESS]
        if getattr(self.config, "ENABLE_USD1_SETTLEMENT", False):
            enabled.append(USD1_MINT_ADDRESS)
        return tuple(enabled)

    def _update_floor_gauges(self, balance_snapshot: WalletBalanceSnapshot) -> None:
        """Refresh stable floor gauges from a fresh wallet snapshot."""
        floor_ratio_gauge = getattr(self.metrics, "g_stablecoin_floor_ratio", None)
        floor_breach_gauge = getattr(self.metrics, "g_stablecoin_floor_breach", None)
        if floor_ratio_gauge is None or floor_breach_gauge is None:
            return

        stable_floor_usd = self.config.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD
        for mint_addr, mint_lamports in (
            (USDC_MINT_ADDRESS, balance_snapshot.usdc_lamports),
            (USD1_MINT_ADDRESS, balance_snapshot.usd1_lamports),
        ):
            balance_usd = stable_lamports_to_usd(mint_addr, mint_lamports)
            if stable_floor_usd > Decimal("0"):
                ratio = float(balance_usd / stable_floor_usd)
                try:
                    floor_ratio_gauge.labels(mint=mint_addr).set(ratio)
                    floor_breach_gauge.labels(mint=mint_addr).set(
                        1.0 if balance_usd < stable_floor_usd else 0.0
                    )
                except Exception:
                    self._log_best_effort(
                        "exception",
                        "Failed to update stable floor gauges for mint %s",
                        mint_addr,
                    )
            else:
                try:
                    floor_ratio_gauge.labels(mint=mint_addr).set(0.0)
                    floor_breach_gauge.labels(mint=mint_addr).set(0.0)
                except Exception:
                    self._log_best_effort(
                        "exception",
                        "Failed to update stable floor gauges for mint %s",
                        mint_addr,
                    )

    def _rebalance_interval_seconds(self) -> int:
        """Return the configured full maintenance cadence in seconds."""
        return int(getattr(self.config, "REBALANCE_CHECK_INTERVAL_SECONDS", 21600))

    def _rebalance_failure_backoff_seconds(self) -> int:
        """Return the configured degraded-mode maintenance retry backoff."""
        return int(getattr(self.config, "REBALANCE_FAILURE_BACKOFF_SECONDS", 1800))

    def _bankroll_reconciliation_interval_seconds(self) -> int:
        """Return the configured bankroll-reconciliation cadence."""
        return int(
            getattr(self.config, "BANKROLL_RECONCILIATION_INTERVAL_SECONDS", 300)
        )

    def _bankroll_drift_alert_consecutive_breaches(self) -> int:
        """Return the configured anomaly escalation streak length."""
        return int(getattr(self.config, "BANKROLL_DRIFT_ALERT_CONSECUTIVE_BREACHES", 3))

    def _bankroll_drift_log_cooldown_seconds(self) -> int:
        """Return the configured cooldown for repeated anomaly warning logs."""
        return int(getattr(self.config, "BANKROLL_DRIFT_LOG_COOLDOWN_SECONDS", 1800))

    def _bankroll_drift_mismatch_skip_escalation_threshold(self) -> int:
        """Return the confirmed mismatch count required for anomaly escalation."""
        return int(
            getattr(
                self.config,
                "BANKROLL_DRIFT_MISMATCH_SKIP_ESCALATION_THRESHOLD",
                1,
            )
        )

    def _prediction_freshness_threshold_seconds(self) -> int:
        """Return the runtime-specific stale-prediction threshold."""

        return get_frontier_runtime_family_policy(
            self.config
        ).prediction_freshness_threshold_seconds

    def _entry_liquidity_freshness_threshold_seconds(self) -> int:
        """Return the runtime-specific liquidity freshness override threshold."""

        return get_frontier_runtime_family_policy(
            self.config
        ).entry_liquidity_freshness_threshold_seconds

    def _set_next_bankroll_reconciliation_eligible_at(
        self, now: datetime, *, delay_seconds: int
    ) -> None:
        """Persist the next bankroll-reconciliation eligibility time."""
        self._next_bankroll_reconciliation_eligible_at = now + timedelta(
            seconds=max(0, delay_seconds)
        )

    def _should_run_bankroll_reconciliation(self, now: datetime) -> bool:
        """Return whether wallet-vs-ledger reconciliation should run now."""
        if not getattr(self.config, "BANKROLL_RECONCILIATION_ENABLED", True):
            return False
        next_eligible_at = getattr(
            self,
            "_next_bankroll_reconciliation_eligible_at",
            now,
        )
        return now >= next_eligible_at

    @staticmethod
    def _wallet_breakdown_capital_value(
        snapshot: BankrollReconciliationSnapshot,
        attr_name: str,
    ) -> Decimal | int | None:
        """Best-effort access to wallet breakdown fields for structured logging."""
        wallet_breakdown = getattr(snapshot, "wallet_breakdown", None)
        if wallet_breakdown is None:
            return None
        return cast(Decimal | int | None, getattr(wallet_breakdown, attr_name, None))

    async def _collect_bankroll_drift_runtime_context(
        self,
    ) -> BankrollDriftRuntimeContext | None:
        """Return the per-interval detector context or ``None`` on failure."""
        try:
            return await self.db.get_bankroll_drift_runtime_context()
        except Exception as exc:
            self._log_best_effort(
                "warning",
                "Bankroll drift detector could not read runtime context: %s",
                exc,
            )
            return None

    async def _consume_confirmed_wallet_capital_mismatch_skip_delta(self) -> int:
        """Return the confirmed mismatch delta without letting metrics failures block."""
        try:
            return (
                await self.metrics.consume_confirmed_wallet_capital_mismatch_skip_delta()
            )
        except Exception as exc:
            self._log_best_effort(
                "warning",
                "Bankroll drift detector could not consume mismatch delta: %s",
                exc,
            )
            return 0

    def _log_bankroll_drift_evaluation(
        self,
        *,
        evaluation: BankrollDriftEvaluation,
        snapshot: BankrollReconciliationSnapshot,
        now: datetime,
    ) -> None:
        """Emit a state-aware bankroll drift log line."""
        previous_state = self._last_bankroll_drift_state
        if should_emit_bankroll_drift_warning(
            evaluation=evaluation,
            previous_state=previous_state,
            last_warning_at=self._last_bankroll_drift_warning_at,
            now=now,
            cooldown_seconds=self._bankroll_drift_log_cooldown_seconds(),
        ):
            self._log_best_effort(
                "warning",
                "Bankroll drift anomalous: state=%s reason=%s ledger=%s wallet=%s drift_usd=%s drift_ratio=%s spendable_stable_capital_usd=%s spendable_sol_usd=%s confirmed_mismatch_delta=%s pending_reservations=%s unreconciled_trade_intents=%s unreconciled_maintenance_intents=%s breach_streak=%s",
                evaluation.state,
                evaluation.reason,
                snapshot.ledger_bankroll_usd,
                self._wallet_breakdown_capital_value(
                    snapshot,
                    "wallet_spendable_capital_usd",
                ),
                snapshot.drift_usd,
                snapshot.drift_ratio,
                self._wallet_breakdown_capital_value(
                    snapshot,
                    "spendable_stable_capital_usd",
                ),
                self._wallet_breakdown_capital_value(snapshot, "spendable_sol_usd"),
                evaluation.confirmed_wallet_capital_mismatch_skip_delta,
                evaluation.pending_capital_reservation_count,
                evaluation.unreconciled_trade_intent_count,
                evaluation.unreconciled_maintenance_intent_count,
                evaluation.breach_streak,
            )
            self._last_bankroll_drift_warning_at = now
            return

        if evaluation.state == "degraded":
            self._log_best_effort(
                "info",
                "Bankroll drift degraded: reason=%s ledger=%s wallet=%s confirmed_mismatch_delta=%s pending_reservations=%s unreconciled_trade_intents=%s unreconciled_maintenance_intents=%s",
                evaluation.reason,
                snapshot.ledger_bankroll_usd,
                self._wallet_breakdown_capital_value(
                    snapshot,
                    "wallet_spendable_capital_usd",
                ),
                evaluation.confirmed_wallet_capital_mismatch_skip_delta,
                evaluation.pending_capital_reservation_count,
                evaluation.unreconciled_trade_intent_count,
                evaluation.unreconciled_maintenance_intent_count,
            )
            return

        log_level = "info" if evaluation.state == "candidate" else "debug"
        self._log_best_effort(
            log_level,
            "Bankroll drift %s: reason=%s ledger=%s wallet=%s drift_usd=%s drift_ratio=%s confirmed_mismatch_delta=%s pending_reservations=%s unreconciled_trade_intents=%s unreconciled_maintenance_intents=%s breach_streak=%s",
            evaluation.state,
            evaluation.reason,
            snapshot.ledger_bankroll_usd,
            self._wallet_breakdown_capital_value(
                snapshot,
                "wallet_spendable_capital_usd",
            ),
            snapshot.drift_usd,
            snapshot.drift_ratio,
            evaluation.confirmed_wallet_capital_mismatch_skip_delta,
            evaluation.pending_capital_reservation_count,
            evaluation.unreconciled_trade_intent_count,
            evaluation.unreconciled_maintenance_intent_count,
            evaluation.breach_streak,
        )

    def _set_next_rebalance_eligible_at(
        self, now: datetime, *, delay_seconds: int
    ) -> None:
        """Persist the next maintenance eligibility time and compatibility marker."""
        self._last_rebalance_check = now
        self._next_rebalance_eligible_at = now + timedelta(
            seconds=max(0, delay_seconds)
        )

    def _set_next_rebalance_interval(self, now: datetime) -> None:
        """Consume the full rebalance cadence for a success or no-op outcome."""
        self._set_next_rebalance_eligible_at(
            now, delay_seconds=self._rebalance_interval_seconds()
        )

    def _set_next_rebalance_failure_backoff(self, now: datetime) -> None:
        """Apply bounded degraded-mode retry backoff for maintenance blockers/failures."""
        self._set_next_rebalance_eligible_at(
            now, delay_seconds=self._rebalance_failure_backoff_seconds()
        )

    async def _record_recovery_outcome_best_effort(
        self, *, stage: str, result: str
    ) -> None:
        """Record recovery outcome metrics without changing control flow."""
        if not hasattr(self.metrics, "increment_recovery_outcome"):
            return
        try:
            await self.metrics.increment_recovery_outcome(stage=stage, result=result)
        except Exception:
            self._log_best_effort(
                "exception",
                "Failed to record recovery outcome metric for %s/%s",
                stage,
                result,
            )

    def _set_maintenance_recovery_blocked_gauge(self, blocked: bool) -> None:
        """Expose whether maintenance recovery is currently blocking fresh swaps."""
        gauge = getattr(self.metrics, "g_maintenance_recovery_blocked", None)
        if gauge is None:
            return
        try:
            gauge.set(1.0 if blocked else 0.0)
        except Exception:
            self._log_best_effort(
                "exception",
                "Failed to update maintenance recovery blocked gauge",
            )

    async def _record_maintenance_swap_best_effort(
        self, *, direction: str, result: str
    ) -> None:
        """Record maintenance swap outcome metrics without changing control flow."""
        if not hasattr(self.metrics, "increment_maintenance_swap"):
            return
        try:
            await self.metrics.increment_maintenance_swap(
                direction=direction, result=result
            )
        except Exception:
            self._log_best_effort(
                "exception",
                "Failed to record maintenance swap metric for %s/%s",
                direction,
                result,
            )

    @classmethod
    def _select_startup_recovery_intent(
        cls,
        intents: list[dict[str, Any]],
        tx_signature: str,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        """Choose the intent that should anchor confirmed startup reconstruction."""
        matching_real_intents = [
            dict(intent)
            for intent in intents
            if cls._is_real_tx_signature(intent.get("tx_signature"))
            and str(intent.get("tx_signature")) == tx_signature
        ]
        if len(matching_real_intents) == 1:
            return matching_real_intents[0]
        if len(matching_real_intents) > 1:
            return None
        if any(
            cls._is_real_tx_signature(intent.get("tx_signature")) for intent in intents
        ):
            return None
        if len(intents) != 1:
            if now is None:
                return None
            fresh_non_durable_intents = [
                dict(intent)
                for intent in intents
                if cls._intent_is_fresh_without_real_signature(intent, now)
            ]
            if len(fresh_non_durable_intents) == 1:
                return fresh_non_durable_intents[0]
            return None

        return dict(intents[0])

    @classmethod
    def _select_startup_failed_intent_ids(
        cls,
        intents: list[dict[str, Any]],
        tx_signature: str,
        now: datetime | None = None,
    ) -> list[object] | None:
        """Choose which intent rows can be safely failed for a confirmed failed tx."""
        matching_real_intent_ids = [
            intent.get("intent_id")
            for intent in intents
            if intent.get("intent_id") is not None
            and cls._is_real_tx_signature(intent.get("tx_signature"))
            and str(intent.get("tx_signature")) == tx_signature
        ]
        if len(matching_real_intent_ids) > 1:
            return None

        non_durable_intents = [
            intent
            for intent in intents
            if intent.get("intent_id") is not None
            and not cls._is_real_tx_signature(intent.get("tx_signature"))
        ]

        if not matching_real_intent_ids and not non_durable_intents:
            return []

        if matching_real_intent_ids:
            if now is not None and any(
                cls._intent_is_fresh_without_real_signature(intent, now)
                for intent in non_durable_intents
            ):
                return None
            failed_intent_ids = [intent_id for intent_id in matching_real_intent_ids]
            if now is not None:
                failed_intent_ids.extend(
                    intent["intent_id"]
                    for intent in non_durable_intents
                    if not cls._intent_is_fresh_without_real_signature(intent, now)
                )
            else:
                failed_intent_ids.extend(
                    intent["intent_id"] for intent in non_durable_intents
                )
            return failed_intent_ids

        if len(non_durable_intents) == 1:
            return [non_durable_intents[0]["intent_id"]]

        return None

    @staticmethod
    def _select_startup_stale_sibling_intent_ids(
        intents: list[dict[str, Any]], selected_intent_id: object
    ) -> list[str]:
        """Return sibling intent ids that should be cleared after successful recovery."""
        sibling_intent_ids: list[str] = []
        for intent in intents:
            intent_id = intent.get("intent_id")
            if intent_id is None or intent_id == selected_intent_id:
                continue
            sibling_intent_ids.append(str(intent_id))
        return sibling_intent_ids

    @staticmethod
    def _enabled_stable_bucket_shares(config: AppConfig) -> dict[str, Decimal]:
        """Return enabled stable-bucket shares from config."""
        shares = getattr(config, "ENABLED_STABLE_BUCKET_SHARES", None)
        if isinstance(shares, dict) and shares:
            return {str(mint): Decimal(str(share)) for mint, share in shares.items()}

        fallback = {USDC_MINT_ADDRESS: Decimal("1.0")}
        if getattr(config, "ENABLE_USD1_SETTLEMENT", False):
            fallback[USD1_MINT_ADDRESS] = Decimal(
                str(getattr(config, "USD1_SHARE_STABLE_BUCKET", Decimal("0")))
            )
            fallback[USDC_MINT_ADDRESS] = Decimal(
                str(getattr(config, "USDC_SHARE_STABLE_BUCKET", Decimal("0")))
            )
        return fallback

    @staticmethod
    def _maintenance_direction_label(input_mint: str, output_mint: str) -> str:
        """Return a stable label for maintenance swap metrics/logging."""
        if output_mint == WSOL_MINT_ADDRESS:
            return "BUY_SOL"
        if input_mint == WSOL_MINT_ADDRESS:
            return "SELL_SOL"
        if input_mint == USDC_MINT_ADDRESS and output_mint == USD1_MINT_ADDRESS:
            return "USDC_TO_USD1"
        if input_mint == USD1_MINT_ADDRESS and output_mint == USDC_MINT_ADDRESS:
            return "USD1_TO_USDC"
        return f"{input_mint}_TO_{output_mint}"

    async def _reconcile_outstanding_maintenance_intents(self) -> bool:
        """Revisit persisted maintenance intents before allowing another swap."""
        get_intents = getattr(self.db, "get_unreconciled_intents_for_scope", None)
        if not callable(get_intents):
            self._set_maintenance_recovery_blocked_gauge(False)
            return False

        try:
            raw_intents = await get_intents("maintenance")
        except Exception as exc:
            self._set_maintenance_recovery_blocked_gauge(True)
            self._log_best_effort(
                "error",
                "Failed to query outstanding maintenance intents: %s",
                exc,
            )
            return True

        if not isinstance(raw_intents, list) or not raw_intents:
            self._set_maintenance_recovery_blocked_gauge(False)
            return False

        now = datetime.now(timezone.utc)
        recovery_manager = getattr(self, "recovery_manager", None)
        verify_trade = getattr(recovery_manager, "_verify_trade_on_chain", None)
        saw_confirmed_success = False
        has_blocking_intents = False

        for intent in raw_intents:
            intent_id = intent.get("intent_id")
            if intent_id is None:
                has_blocking_intents = True
                self._log_best_effort(
                    "warning",
                    "Outstanding maintenance intent is missing intent_id: %s",
                    intent,
                )
                continue

            tx_signature = intent.get("tx_signature")
            if not self._is_real_tx_signature(tx_signature):
                if self._intent_is_fresh_without_real_signature(intent, now):
                    has_blocking_intents = True
                    self._log_best_effort(
                        "warning",
                        "Deferring maintenance recovery for %s: durable tx signature not yet available",
                        intent_id,
                    )
                    continue

                await self.db.update_intent_failed(intent_id)
                await self._record_recovery_outcome_best_effort(
                    stage="maintenance_recovery", result="failed"
                )
                self._log_best_effort(
                    "warning",
                    "Expired maintenance intent %s had no durable tx signature; marking failed",
                    intent_id,
                )
                continue

            if not callable(verify_trade):
                has_blocking_intents = True
                self._log_best_effort(
                    "warning",
                    "Skipping maintenance verification for %s: recovery manager unavailable",
                    intent_id,
                )
                continue

            verification_status = await verify_trade(str(tx_signature))
            if verification_status == "confirmed":
                async with self.db_core.transaction_session() as session:
                    await self.db.update_intent_reconciled(session, intent_id)
                await self._record_recovery_outcome_best_effort(
                    stage="maintenance_recovery", result="recovered"
                )
                saw_confirmed_success = True
                self._log_best_effort(
                    "info",
                    "Recovered maintenance intent %s from tx %s",
                    intent_id,
                    tx_signature,
                )
                continue

            if verification_status == "failed":
                await self.db.update_intent_failed(intent_id)
                await self._record_recovery_outcome_best_effort(
                    stage="maintenance_recovery", result="failed"
                )
                self._log_best_effort(
                    "warning",
                    "Maintenance intent %s failed on-chain; lock released",
                    intent_id,
                )
                continue

            # verification_status is unknown — check age for timeout escalation
            created_at = self._normalize_utc_datetime(intent.get("created_at"))
            unknown_timeout = getattr(
                self.config,
                "MAINTENANCE_UNKNOWN_VERIFICATION_TIMEOUT_SECONDS",
                900,
            )
            if (
                created_at is not None
                and (now - created_at).total_seconds() > unknown_timeout
            ):
                await self.db.update_intent_failed(intent_id)
                await self._record_recovery_outcome_best_effort(
                    stage="maintenance_recovery",
                    result="unknown_timeout_escalated",
                )
                self._log_best_effort(
                    "critical",
                    "Maintenance intent %s escalated to manual_required: "
                    "on-chain verification remained unknown for >%ds (tx=%s). "
                    "Rail lock released; operator review required.",
                    intent_id,
                    unknown_timeout,
                    tx_signature,
                )
                continue

            has_blocking_intents = True
            self._log_best_effort(
                "warning",
                "Maintenance intent %s remains unresolved on-chain (tx=%s)",
                intent_id,
                tx_signature,
            )

        if (
            saw_confirmed_success
            and self.wallet_cache is not None
            and hasattr(self.wallet_cache, "invalidate")
        ):
            self.wallet_cache.invalidate()

        self._set_maintenance_recovery_blocked_gauge(has_blocking_intents)
        return True

    async def _run_bankroll_reconciliation(self) -> None:
        """Refresh wallet-vs-ledger bankroll reconciliation metrics."""
        if self.wallet_cache is None:
            return

        now = datetime.now(timezone.utc)
        if not self._should_run_bankroll_reconciliation(now):
            return

        interval_seconds = self._bankroll_reconciliation_interval_seconds()
        ledger_degraded_reason: str | None = None
        try:
            ledger_bankroll_usd = await self.db.get_bankroll_balance()
        except Exception as exc:
            ledger_bankroll_usd = None
            ledger_degraded_reason = f"ledger_read_failed:{type(exc).__name__}"
            self._log_best_effort(
                "warning",
                "Bankroll reconciliation could not read ledger bankroll: %s",
                exc,
            )

        try:
            wallet_breakdown = await collect_wallet_spendable_capital_breakdown(
                trading_db=self.db,
                wallet_cache=self.wallet_cache,
                enabled_stable_mints=self._enabled_stable_settlement_mints(),
                stable_operational_floor_usd=Decimal(
                    str(self.config.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD)
                ),
                enable_sol_input=self.config.ENABLE_SOL_INPUT,
                sol_min_fee_buffer_lamports=self.config.SOL_MIN_FEE_BUFFER_LAMPORTS,
                price_reader=self.price_oracle,
                allow_partial_sol_valuation=False,
            )
            snapshot = build_bankroll_reconciliation_snapshot(
                ledger_bankroll_usd=ledger_bankroll_usd,
                wallet_breakdown=wallet_breakdown,
                collected_at=now,
                degraded_reason=ledger_degraded_reason,
            )
        except FreshWalletBalancesUnavailableError as exc:
            snapshot = build_bankroll_reconciliation_snapshot(
                ledger_bankroll_usd=ledger_bankroll_usd,
                wallet_breakdown=None,
                collected_at=now,
                degraded_reason=f"wallet_snapshot_unavailable:{exc}",
            )
        except Exception as exc:
            snapshot = build_bankroll_reconciliation_snapshot(
                ledger_bankroll_usd=ledger_bankroll_usd,
                wallet_breakdown=None,
                collected_at=now,
                degraded_reason=f"wallet_reconciliation_failed:{type(exc).__name__}",
            )

        try:
            self.metrics.record_bankroll_reconciliation(snapshot)
        except Exception as exc:
            self._log_best_effort(
                "warning",
                "Failed to record bankroll reconciliation metrics: %s",
                exc,
            )
        runtime_context = await self._collect_bankroll_drift_runtime_context()
        confirmed_mismatch_delta = (
            await self._consume_confirmed_wallet_capital_mismatch_skip_delta()
        )
        evaluation = evaluate_bankroll_drift(
            snapshot=snapshot,
            runtime_context=runtime_context,
            confirmed_wallet_capital_mismatch_skip_delta=confirmed_mismatch_delta,
            current_breach_streak=self._bankroll_drift_breach_streak,
            previous_state=self._last_bankroll_drift_state,
            abs_warn_usd=Decimal(str(self.config.BANKROLL_DRIFT_WARN_ABS_USD)),
            ratio_warn=Decimal(str(self.config.BANKROLL_DRIFT_WARN_RATIO)),
            consecutive_breach_threshold=self._bankroll_drift_alert_consecutive_breaches(),
            mismatch_skip_escalation_threshold=self._bankroll_drift_mismatch_skip_escalation_threshold(),
        )

        try:
            self.metrics.record_bankroll_drift_evaluation(evaluation)
        except Exception as exc:
            self._log_best_effort(
                "warning",
                "Failed to record bankroll drift detector metrics: %s",
                exc,
            )

        self._log_bankroll_drift_evaluation(
            evaluation=evaluation,
            snapshot=snapshot,
            now=now,
        )
        self._bankroll_drift_breach_streak = evaluation.breach_streak
        self._last_bankroll_drift_state = evaluation.state

        self._set_next_bankroll_reconciliation_eligible_at(
            now,
            delay_seconds=interval_seconds,
        )

    async def run(self) -> None:
        """Main worker loop."""
        self._log_best_effort("info", f"Starting {self.worker_id}...")
        self._running = True

        # Phase 7: Startup reconciliation for stuck reservations
        reconciliation_result = await self._reconcile_stuck_reservations_on_startup()
        if reconciliation_result < 0:
            self._log_best_effort(
                "critical",
                "Startup reconciliation halted due to ambiguity. Manual review required.",
            )
            # Record a system halt event for observability
            try:
                await self.metrics.increment_system_halt(
                    reason="RECONCILIATION_AMBIGUOUS"
                )
            except Exception:
                # Metrics failures must never block safety behavior
                self._log_best_effort(
                    "exception", "Failed to record system_halt metric"
                )
            # System halt - exit the worker
            self._running = False
            return
        elif reconciliation_result > 0:
            self._log_best_effort(
                "info",
                f"Startup reconciliation completed: {reconciliation_result} reservations rolled back",
            )

        await self._reconcile_outstanding_maintenance_intents()

        last_reaper_run = datetime.now(timezone.utc)

        while self._running and not self.shutdown_event.is_set():
            try:
                # === Fee Buffer Check (SOL) ===
                if not await self._check_fee_buffer():
                    self._log_best_effort(
                        "critical",
                        "Halting worker due to SOL fee buffer breach.",
                    )
                    self._running = False
                    break

                # === Global Entry Gates ===
                if not self._check_trading_enabled():
                    await asyncio.sleep(TRADING_WORKER_SLEEP_EMPTY_BATCH)
                    continue

                if await self._check_trading_paused():
                    await asyncio.sleep(TRADING_WORKER_SLEEP_EMPTY_BATCH)
                    continue

                # === Process Batch ===
                processed_count = await self._process_batch()

                # === Periodic Reaper ===
                if self._should_run_reaper(last_reaper_run):
                    await self.recovery_manager.reap_stale_claims()
                    last_reaper_run = datetime.now(timezone.utc)

                # === Multi-Currency Management (Phases 9-11) ===
                if self.wallet_cache:
                    # SOL replenishment remains tied to SOL-input operation.
                    if self.config.ENABLE_SOL_INPUT:
                        await self._check_and_replenish_sol()
                    # Rebalancing and inventory logging apply to the wallet even
                    # when SOL-quoted entry routing is disabled.
                    await self._check_and_rebalance()
                    await self._log_inventory_snapshot()
                    await self._run_bankroll_reconciliation()

                # === Sleep Management ===
                if processed_count == 0:
                    sleep_duration = TRADING_WORKER_SLEEP_EMPTY_BATCH
                else:
                    sleep_duration = TRADING_WORKER_SLEEP_AFTER_BATCH

                if sleep_duration > 0:
                    await self._interruptible_sleep(sleep_duration)

            except Exception as e:
                self._log_best_effort(
                    "critical",
                    f"Unhandled exception in {self.worker_id}: {e}",
                    exc_info=True,
                )
                try:
                    await self.metrics.increment_critical_errors(
                        error_type="worker_crash"
                    )
                except Exception as metric_exc:
                    self._log_best_effort(
                        "warning",
                        "Failed to record worker_crash metric: %s",
                        metric_exc,
                    )
                await asyncio.sleep(min(TRADING_WORKER_ERROR_SLEEP_SECONDS, 1.0))

    async def cleanup(self) -> None:
        """Clean up worker resources."""
        await self.screener.cleanup()

        # Close security RPC client
        if self._security_rpc_client:
            try:
                await self._security_rpc_client.close()
            except Exception as e:
                self._log_best_effort(
                    "warning", "Error closing security RPC client: %s", e
                )

        self._running = False

    async def _process_batch(self) -> int:
        """The core orchestration method.

        Returns:
            The number of predictions processed in the batch.
        """
        # ========== PHASE 1: CLAIM (Quick Transaction) ==========
        claimed_predictions = await self._claim_batch()

        if not claimed_predictions:
            return 0

        total_predictions = len(claimed_predictions)

        # ========== PHASE 2: DECIDE & EXECUTE (No Transaction) ==========
        self._log_best_effort(
            "info",
            "[Phase 2] Processing %s claimed predictions (parallel)...",
            total_predictions,
        )

        # Process in parallel for better throughput
        tasks = [
            self._process_prediction_with_batch_isolation(cast(PredictionSignal, pred))
            for pred in claimed_predictions
        ]
        processing_results = await asyncio.gather(*tasks)

        # ========== PHASE 3: RECONCILE (Quick Transaction) ==========
        self._log_best_effort(
            "info", "[Phase 3] Reconciling %s results...", len(processing_results)
        )
        await self.reconciliation_handler.reconcile_batch(list(processing_results))

        return total_predictions

    async def _process_prediction_with_batch_isolation(
        self, prediction: PredictionSignal
    ) -> ProcessingResult:
        """Convert unexpected per-prediction crashes into claim-local failures.

        Unexpected processor exceptions should not poison later predictions in the
        same claimed batch, but cooperative cancellation must still propagate.
        """
        pool_address = prediction.get("pool_address")
        if not pool_address:
            raise ValueError("prediction missing required field: pool_address")

        try:
            return await self.processor.process(prediction, self.worker_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._log_best_effort(
                "critical",
                "Unexpected processor exception for %s in %s: %s",
                pool_address,
                self.worker_id,
                exc,
                exc_info=True,
            )
            return ProcessingResult(
                prediction=prediction,
                pool_address=pool_address,
                worker_id=self.worker_id,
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
                execution_success=False,
                execution_receipt=None,
                execution_error=str(exc),
                tx_signature=None,
                entry_fx_rate=None,
                entry_fx_estimated=None,
                permanent_failure=False,
                permanent_reason=None,
                critical_failure=True,
            )

    # =================================================================
    # PHASE 1 IMPLEMENTATION
    # =================================================================

    async def _claim_batch(self) -> List[Dict[str, Any]]:
        """Phase 1: Atomically claim predictions and perform initial validation.

        Returns:
            List of claimed prediction dicts ready for Phase 2 processing.
        """
        claimed_predictions: List[Dict[str, Any]] = []
        claim_candidates: list[tuple[Dict[str, Any], float | None]] = []
        predictions_to_skip: list[tuple[str, str]] = []

        async with self.db_core.transaction_session() as session:
            # Get and claim predictions atomically
            unprocessed_preds = await self.db.get_and_lock_unprocessed_predictions(
                session, TRADING_WORKER_BATCH_SIZE, self.worker_id
            )

            if not unprocessed_preds:
                return []

            self._log_best_effort(
                "info",
                "[Phase 1] %s claimed %s predictions",
                self.worker_id,
                len(unprocessed_preds),
            )

            # Quick staleness check (with fresh-liquidity override)
            current_time = datetime.now(timezone.utc)

            for pred in unprocessed_preds:
                if not isinstance(pred, dict):
                    self._log_best_effort(
                        "error",
                        "[Phase 1] Claimed prediction row is not a dict; leaving claim for recovery: %r",
                        pred,
                    )
                    continue

                pool_address = pred.get("pool_address")
                if not isinstance(pool_address, str) or not pool_address:
                    self._log_best_effort(
                        "error",
                        "[Phase 1] Claimed prediction missing pool_address; leaving claim for recovery: %r",
                        pred,
                    )
                    continue

                ts_utc = pred.get("ts_utc")
                if (
                    not isinstance(ts_utc, datetime)
                    or ts_utc.tzinfo is None
                    or ts_utc.utcoffset() is None
                ):
                    predictions_to_skip.append(
                        (pool_address, f"invalid ts_utc={ts_utc!r}")
                    )
                    self._log_best_effort(
                        "error",
                        "[Phase 1] Deferring malformed claimed prediction %s for skip: invalid ts_utc=%r",
                        pool_address,
                        ts_utc,
                    )
                    continue

                prediction_age = (current_time - ts_utc).total_seconds()
                prediction_freshness_threshold = (
                    self._prediction_freshness_threshold_seconds()
                )
                if prediction_age > prediction_freshness_threshold:
                    claim_candidates.append((pred, prediction_age))
                    continue

                claim_candidates.append((pred, None))

            # Transaction commits here
            self._log_best_effort(
                "info",
                "[Phase 1] Complete: %s candidates claimed for processing.",
                len(claim_candidates),
            )

        # Resolve stale candidates outside the claim transaction so a failed
        # override lookup cannot poison the whole claimed batch.
        for pred, stale_prediction_age in claim_candidates:
            if stale_prediction_age is None:
                claimed_predictions.append(pred)
                continue

            pool_address = pred.get("pool_address")
            if not isinstance(pool_address, str) or not pool_address:
                self._log_best_effort(
                    "error",
                    "[Phase 1] Stale claim candidate missing pool_address during post-claim resolution: %r",
                    pred,
                )
                continue

            (
                liq_age,
                liquidity_lookup_failed,
            ) = await self._get_claim_pool_liquidity_age_best_effort(
                pool_address=pool_address
            )
            entry_liquidity_freshness_threshold = (
                self._entry_liquidity_freshness_threshold_seconds()
            )
            if liq_age is not None and liq_age <= entry_liquidity_freshness_threshold:
                self._log_best_effort(
                    "info",
                    "Bypassing stale prediction %s (%.0fs) due to fresh liquidity (%.0fs).",
                    pool_address,
                    stale_prediction_age,
                    liq_age,
                )
                claimed_predictions.append(pred)
                continue

            if liquidity_lookup_failed:
                predictions_to_skip.append(
                    (
                        pool_address,
                        f"liquidity lookup failure for stale prediction ({stale_prediction_age:.0f}s old)",
                    )
                )
            else:
                predictions_to_skip.append(
                    (
                        pool_address,
                        f"stale prediction ({stale_prediction_age:.0f}s old)",
                    )
                )
                self._log_best_effort(
                    "warning",
                    "Stale prediction %s: %.0fs old",
                    pool_address,
                    stale_prediction_age,
                )

        for pool_address, reason in predictions_to_skip:
            await self._mark_claim_prediction_skipped_best_effort(
                pool_address=pool_address, reason=reason
            )

        return claimed_predictions

    async def _get_claim_pool_liquidity_age_best_effort(
        self, *, pool_address: str
    ) -> tuple[Decimal | None, bool]:
        """Load liquidity age outside the claim transaction.

        A failed lookup should fail closed for the current row without aborting
        later claimed predictions in the same batch.
        """
        try:
            return await self.db.get_pool_liquidity_age_seconds(pool_address), False
        except Exception as exc:
            self._log_best_effort(
                "error",
                "[Phase 1] Failed to load liquidity age for stale prediction %s; failing closed: %s",
                pool_address,
                exc,
                exc_info=True,
            )
            return None, True

    async def _mark_claim_prediction_skipped_best_effort(
        self, *, pool_address: str, reason: str
    ) -> None:
        """Best-effort skip write for a claimed prediction after claim transaction commit.

        A failed skip update should not poison later valid predictions in the same
        claimed batch. If this write fails, the claim remains in place for recovery.
        """
        try:
            async with self.db_core.transaction_session() as session:
                await self.db.mark_predictions_skipped(session, [pool_address])
        except Exception as exc:
            self._log_best_effort(
                "error",
                "[Phase 1] Failed to mark claimed prediction %s skipped after %s; leaving claim for recovery: %s",
                pool_address,
                reason,
                exc,
                exc_info=True,
            )

    # =================================================================
    # HELPER METHODS (Lifecycle and Gates)
    # =================================================================

    def _check_trading_enabled(self) -> bool:
        """Check TRADING_ENABLED config flag."""
        if not getattr(self.config, "TRADING_ENABLED", False):
            if self._entry_disabled_announced is not True:
                self._entry_disabled_announced = True
                self._log_best_effort(
                    "warning",
                    "TRADING_ENABLED=false: skipping entry execution (exits still active).",
                )
            return False
        else:
            if self._entry_disabled_announced is not False:
                self._entry_disabled_announced = False
                self._log_best_effort(
                    "info", "TRADING_ENABLED=true: entry execution enabled."
                )
            return True

    async def _check_trading_paused(self) -> bool:
        """Check the global trading pause state via SafetyGatekeeper."""
        if await self.safety.is_trading_paused():
            if self._pause_announced is not True:
                self._pause_announced = True
                self._log_best_effort(
                    "warning",
                    "Global trading is PAUSED. No new entries will be opened.",
                )
            return True
        else:
            if self._pause_announced is not False:
                self._pause_announced = False
                self._log_best_effort(
                    "info", "Global trading pause cleared. Resuming entries."
                )
            return False

    async def _reconcile_stuck_reservations_on_startup(self) -> int:
        """Reconcile reservations stuck due to service crash.

        V1 Strategy: Halt on Ambiguity
        - Confirmed tx + missing position → HALT (manual reconciliation)
        - Real signature with unknown/expired status → HALT (manual review)
        - Fresh no-signature intent → HALT until timeout window expires
        - Expired no-signature intent OR confirmed failure → Auto fail/rollback

        Returns:
            Number of reservations auto-rolled back (-1 if halted)
        """
        try:
            stuck = await self.db.get_pending_reservations_without_positions()

            if not stuck:
                self._log_best_effort("info", "No stuck reservations found on startup")
                return 0

            self._log_best_effort(
                "warning",
                "Found %s stuck reservations, beginning reconciliation",
                len(stuck),
            )
            rolled_back = 0
            rpc_candidates = self._build_startup_reconciliation_rpc_candidates()

            try:
                for reservation in stuck:
                    pool_address = reservation["prediction_pool_address"]
                    pending_tx_sig = reservation.get("pending_tx_sig")
                    (
                        real_tx_sigs,
                        intents,
                    ) = await self._get_startup_reconciliation_signatures(
                        pool_address, pending_tx_sig
                    )
                    now = datetime.now(timezone.utc)
                    failed_intent_ids_on_startup: set[object] = set()
                    fresh_non_durable_intents = [
                        intent
                        for intent in intents
                        if self._intent_is_fresh_without_real_signature(intent, now)
                    ]

                    if fresh_non_durable_intents and not real_tx_sigs:
                        await self._record_recovery_outcome_best_effort(
                            stage="startup", result="manual_required"
                        )
                        self._log_best_effort(
                            "critical",
                            "HALT: Fresh unreconciled intent without durable tx signature for %s. "
                            "Manual review required until the timeout window expires.",
                            pool_address,
                        )
                        return -1

                    if not real_tx_sigs:
                        for intent in intents:
                            if self._intent_is_fresh_without_real_signature(
                                intent, now
                            ):
                                continue

                            intent_id = intent.get("intent_id")
                            if intent_id is None:
                                continue

                            await self.db.update_intent_failed(intent_id)
                            failed_intent_ids_on_startup.add(intent_id)

                    if len(real_tx_sigs) > 1:
                        await self._record_recovery_outcome_best_effort(
                            stage="startup", result="manual_required"
                        )
                        self._log_best_effort(
                            "critical",
                            "HALT: Multiple real tx signatures found for %s during startup reconciliation: %s",
                            pool_address,
                            real_tx_sigs,
                        )
                        return -1

                    if real_tx_sigs:
                        tx_sig_to_check = real_tx_sigs[0]
                        if not self._is_real_tx_signature(pending_tx_sig):
                            self._log_best_effort(
                                "warning",
                                "Using execution_intents tx signature %s for startup reconciliation of %s",
                                tx_sig_to_check,
                                pool_address,
                            )
                        # Has a real signature - check status
                        try:
                            self._log_best_effort(
                                "info",
                                "Checking status of tx %s for %s",
                                tx_sig_to_check,
                                pool_address,
                            )

                            (
                                response,
                                candidate_position,
                            ) = await self._get_signature_statuses_across_startup_rpcs(
                                rpc_candidates,
                                tx_sig_to_check,
                            )

                            status = response.value[0] if response.value else None
                            verification_status = (
                                self._classify_startup_signature_status(status)
                            )
                            if verification_status != "unknown":
                                self._promote_startup_rpc_candidate(
                                    rpc_candidates,
                                    candidate_position,
                                )

                            if verification_status == "confirmed":
                                recovery_intent = self._select_startup_recovery_intent(
                                    intents, tx_sig_to_check, now
                                )
                                if recovery_intent is None:
                                    await self._record_recovery_outcome_best_effort(
                                        stage="startup",
                                        result="manual_required",
                                    )
                                    self._log_best_effort(
                                        "critical",
                                        "HALT: Confirmed tx %s succeeded for %s but "
                                        "startup recovery could not select a unique intent. "
                                        "Manual reconciliation required.",
                                        tx_sig_to_check,
                                        pool_address,
                                    )
                                    return -1

                                if not self._is_real_tx_signature(
                                    recovery_intent.get("tx_signature")
                                ):
                                    intent_id = recovery_intent.get("intent_id")
                                    if intent_id is None:
                                        await self._record_recovery_outcome_best_effort(
                                            stage="startup",
                                            result="manual_required",
                                        )
                                        self._log_best_effort(
                                            "critical",
                                            "HALT: Confirmed tx %s for %s has no durable "
                                            "intent id for startup reconstruction.",
                                            tx_sig_to_check,
                                            pool_address,
                                        )
                                        return -1
                                    try:
                                        await self.db.update_intent_executed(
                                            intent_id,
                                            tx_sig_to_check,
                                        )
                                    except Exception as exc:
                                        await self._record_recovery_outcome_best_effort(
                                            stage="startup",
                                            result="manual_required",
                                        )
                                        self._log_best_effort(
                                            "critical",
                                            "HALT: Failed to persist recovered tx signature "
                                            "%s for intent %s on %s: %s",
                                            tx_sig_to_check,
                                            intent_id,
                                            pool_address,
                                            exc,
                                        )
                                        return -1
                                    recovery_intent["tx_signature"] = tx_sig_to_check

                                selected_intent_id = recovery_intent.get("intent_id")
                                if any(
                                    self._intent_is_fresh_without_real_signature(
                                        intent, now
                                    )
                                    and intent.get("intent_id") != selected_intent_id
                                    for intent in intents
                                ):
                                    await self._record_recovery_outcome_best_effort(
                                        stage="startup",
                                        result="manual_required",
                                    )
                                    self._log_best_effort(
                                        "critical",
                                        "HALT: Fresh unreconciled sibling intents remain for %s "
                                        "after confirmed tx %s. Manual reconciliation required.",
                                        pool_address,
                                        tx_sig_to_check,
                                    )
                                    return -1

                                sibling_intent_ids_to_fail = (
                                    self._select_startup_stale_sibling_intent_ids(
                                        intents,
                                        selected_intent_id,
                                    )
                                )
                                reconstructed = await self.recovery_manager._reconstruct_position_from_intent(
                                    recovery_intent,
                                    {
                                        "pool_address": pool_address,
                                        "claimed_by": self.worker_id,
                                    },
                                    sibling_intent_ids_to_fail=sibling_intent_ids_to_fail,
                                )
                                if not reconstructed:
                                    await self._record_recovery_outcome_best_effort(
                                        stage="startup",
                                        result="manual_required",
                                    )
                                    self._log_best_effort(
                                        "critical",
                                        "HALT: Confirmed tx %s for %s could not be "
                                        "reconstructed cleanly during startup recovery. "
                                        "Manual reconciliation required.",
                                        tx_sig_to_check,
                                        pool_address,
                                    )
                                    return -1

                                await self._record_recovery_outcome_best_effort(
                                    stage="startup", result="recovered"
                                )
                                self._log_best_effort(
                                    "info",
                                    "Startup reconciliation reconstructed confirmed tx %s for %s",
                                    tx_sig_to_check,
                                    pool_address,
                                )
                                continue

                            if verification_status == "failed":
                                failed_intent_ids = (
                                    self._select_startup_failed_intent_ids(
                                        intents,
                                        tx_sig_to_check,
                                        now=now,
                                    )
                                )
                                if failed_intent_ids is None:
                                    await self._record_recovery_outcome_best_effort(
                                        stage="startup",
                                        result="manual_required",
                                    )
                                    self._log_best_effort(
                                        "critical",
                                        "HALT: Confirmed failed tx %s for %s still has ambiguous fresh sibling intents. "
                                        "Manual reconciliation required.",
                                        tx_sig_to_check,
                                        pool_address,
                                    )
                                    return -1
                                for intent_id in failed_intent_ids:
                                    if intent_id in failed_intent_ids_on_startup:
                                        continue
                                    await self.db.update_intent_failed(
                                        cast(str, intent_id)
                                    )
                                    failed_intent_ids_on_startup.add(intent_id)
                                self._log_best_effort(
                                    "info",
                                    "Tx %s confirmed failed with error: %s, rolling back reservation",
                                    tx_sig_to_check,
                                    getattr(status, "err", None),
                                )
                            else:
                                await self._record_recovery_outcome_best_effort(
                                    stage="startup", result="manual_required"
                                )
                                self._log_best_effort(
                                    "critical",
                                    "HALT: Unknown signature status for %s. Manual review required for %s",
                                    tx_sig_to_check,
                                    pool_address,
                                )
                                return -1

                        except Exception as e:
                            # RPC error checking status - halt to be safe
                            await self._record_recovery_outcome_best_effort(
                                stage="startup", result="manual_required"
                            )
                            self._log_best_effort(
                                "critical",
                                "Cannot verify signature status: %s. Halting.",
                                e,
                            )
                            return -1

                    # No real signature OR confirmed failure - safe to auto-rollback
                    self._log_best_effort(
                        "warning",
                        "Rolling back stuck reservation %s for %s",
                        reservation["id"],
                        pool_address,
                    )

                    rollback_result = await self.bankroll.rollback_reservation(
                        reservation_id=reservation["id"], notes="STARTUP_RECONCILIATION"
                    )

                    if isinstance(rollback_result, ReservationRolledBack):
                        # Clear the in-flight claim so reaper recovery will not
                        # refund a reservation already resolved during startup.
                        try:
                            async with self.db_core.transaction_session() as session:
                                await self.db.clear_claims_and_mark_failed(
                                    session, [pool_address]
                                )
                        except Exception:
                            self._log_best_effort(
                                "error",
                                "Startup cleanup failed after rollback for %s; "
                                "attempting to disarm stale-claim refund state",
                                pool_address,
                                exc_info=True,
                            )
                            await self._disarm_claim_after_startup_rollback(
                                pool_address
                            )
                            raise
                        rolled_back += 1
                    else:
                        self._log_best_effort(
                            "error",
                            "Failed to rollback reservation %s: %s",
                            reservation["id"],
                            rollback_result.message,
                        )

                if rolled_back:
                    self._log_best_effort(
                        "info",
                        "Startup reconciliation: rolled back %s reservations",
                        rolled_back,
                    )

                return rolled_back

            finally:
                await self._close_startup_reconciliation_rpc_candidates(rpc_candidates)

        except Exception as e:
            self._log_best_effort(
                "critical",
                "Startup reconciliation failed: %s",
                e,
                exc_info=True,
            )
            return -1  # Halt on any unexpected error

    async def _disarm_claim_after_startup_rollback(self, pool_address: str) -> None:
        """Clear refundable claim state after startup already rolled the reservation back."""
        async with self.db_core.transaction_session() as session:
            await self.db.clear_claim_after_reservation_rollback(session, pool_address)

    async def _check_and_replenish_sol(self) -> None:
        """Placeholder for SOL replenishment logic.

        Ensures the worker does not crash when ENABLE_SOL_INPUT is true.
        Full replenishment behavior will be implemented in a dedicated phase.
        """
        # Skip if no wallet cache is available or a swap is already in flight
        if self.wallet_cache is None or self._inventory_swap_in_flight:
            return

        try:
            balance_snapshot = self._coerce_wallet_snapshot(
                await self.wallet_cache.get_balances()
            )
            sol_lamports = balance_snapshot.sol_lamports
        except Exception as exc:
            self._log_best_effort(
                "error",
                "Error fetching balances for SOL replenishment: %s",
                exc,
            )
            return

        # Log when SOL is below the configured replenishment threshold
        if sol_lamports < self.config.SOL_REPLENISHMENT_THRESHOLD_LAMPORTS:
            self._log_best_effort(
                "info",
                "SOL balance below replenishment threshold "
                "(%s < %s); replenishment service not yet implemented.",
                sol_lamports,
                self.config.SOL_REPLENISHMENT_THRESHOLD_LAMPORTS,
            )

    async def _check_fee_buffer(self) -> bool:
        """Check if SOL fee buffer is above critical threshold.

        When ENABLE_SOL_INPUT is false or no wallet cache is configured, this
        check is a no-op and returns True.
        """
        if not self.config.ENABLE_SOL_INPUT:
            return True
        if self.wallet_cache is None:
            # Without a wallet cache, we cannot meaningfully enforce the buffer.
            return True

        try:
            sol_balance = await self.wallet_cache.get_fresh_sol_balance()
        except FreshSolBalanceUnavailableError as exc:
            self._log_best_effort(
                "error", "Fee buffer check failed (wallet error): %s", exc
            )
            try:
                await self.metrics.increment_system_halt(
                    reason="FEE_BUFFER_CHECK_ERROR"
                )
            except Exception:
                self._log_best_effort(
                    "exception", "Failed to record system_halt metric"
                )
            return False
        except Exception as exc:
            self._log_best_effort(
                "error", "Fee buffer check failed (wallet error): %s", exc
            )
            try:
                await self.metrics.increment_system_halt(
                    reason="FEE_BUFFER_CHECK_ERROR"
                )
            except Exception:
                self._log_best_effort(
                    "exception", "Failed to record system_halt metric"
                )
            return False

        if sol_balance < self.config.SOL_MIN_FEE_BUFFER_LAMPORTS:
            self._log_best_effort(
                "critical",
                "FEE BUFFER BREACH: SOL balance %s < critical threshold %s. "
                "Manual SOL top-up required; halting new entries.",
                sol_balance,
                self.config.SOL_MIN_FEE_BUFFER_LAMPORTS,
            )
            try:
                await self.metrics.increment_system_halt(reason="FEE_BUFFER_BREACH")
            except Exception:
                self._log_best_effort(
                    "exception", "Failed to record system_halt metric"
                )
            return False

        return True

    def _clamp_rebalance_amount_usd(self, amount_usd: Decimal) -> Decimal:
        """Clamp a rebalance amount into the configured maintenance window."""
        if amount_usd < self.config.REBALANCE_MIN_AMOUNT_USD:
            return Decimal("0")
        return min(amount_usd, self.config.REBALANCE_MAX_AMOUNT_USD)

    def _select_top_level_rebalance_plan(
        self,
        *,
        balance_snapshot: WalletBalanceSnapshot,
        sol_price: Decimal,
        sol_value_usd: Decimal,
        aggregate_stable_value_usd: Decimal,
        total_nav: Decimal,
        effective_sol_value_usd: Decimal,
        effective_stable_value_usd: Decimal,
        effective_total_nav: Decimal,
        wsol_locked_lamports: int,
        spendable_inventory: dict[str, Any],
    ) -> MaintenanceSwapPlan | None:
        """Choose a stable<->SOL maintenance swap when top-level allocation drifts.

        Uses raw NAV to detect drift direction, then requires the lock-adjusted
        ("effective") view to agree on both direction and threshold before
        executing. This keeps maintenance off the hot path of unresolved trade
        commitments: stable locks cannot front-run BUY_SOL from a free rail,
        and WSOL locks cannot drive SELL_SOL into committed SOL. Sizing and
        sellable caps are computed against effective values to further
        constrain any swap we do take.
        """
        target_allocation = self.config.TARGET_SOL_ALLOCATION_PCT
        threshold = self.config.REBALANCE_DRIFT_THRESHOLD_PCT

        raw_allocation = (
            sol_value_usd / total_nav if total_nav > Decimal("0") else Decimal("0")
        )
        raw_drift = abs(raw_allocation - target_allocation)
        if raw_drift < threshold:
            return None

        target_sol_value = total_nav * target_allocation
        raw_is_stable_heavy = sol_value_usd < target_sol_value

        effective_allocation = (
            effective_sol_value_usd / effective_total_nav
            if effective_total_nav > Decimal("0")
            else Decimal("0")
        )
        effective_drift = abs(effective_allocation - target_allocation)
        effective_target_sol_value = effective_total_nav * target_allocation
        effective_is_stable_heavy = effective_sol_value_usd < effective_target_sol_value

        # Both raw and effective must still show drift in the same direction.
        # If locks explain the apparent raw imbalance, skip top-level
        # maintenance instead of reshaping around unresolved state.
        if effective_drift < threshold:
            return None
        if raw_is_stable_heavy != effective_is_stable_heavy:
            return None

        rebalance_usd = self._clamp_rebalance_amount_usd(
            abs(effective_target_sol_value - effective_sol_value_usd)
        )
        if rebalance_usd <= Decimal("0"):
            return None

        stable_shares = self._enabled_stable_bucket_shares(self.config)
        current_stable_values = {
            settlement_mint: max(
                (
                    spendable_inventory[settlement_mint].spendable_rail_balance_usd
                    if settlement_mint in spendable_inventory
                    else stable_lamports_to_usd(settlement_mint, lamports)
                ),
                Decimal("0"),
            )
            for settlement_mint, lamports in balance_snapshot.stable_balances_lamports.items()
        }

        if effective_is_stable_heavy:
            source_mint_candidates = sorted(
                (
                    item
                    for item in spendable_inventory.items()
                    if item[1].spendable_rail_balance_usd
                    >= self.config.REBALANCE_MIN_AMOUNT_USD
                ),
                key=lambda item: (
                    current_stable_values.get(item[0], Decimal("0"))
                    - (
                        effective_stable_value_usd
                        * stable_shares.get(item[0], Decimal("0"))
                    ),
                    item[1].spendable_rail_balance_usd,
                ),
                reverse=True,
            )
            if not source_mint_candidates:
                return None
            source_mint, source_inventory = source_mint_candidates[0]
            spendable_usd = min(
                rebalance_usd, source_inventory.spendable_rail_balance_usd
            )
            if spendable_usd < self.config.REBALANCE_MIN_AMOUNT_USD:
                return None
            return MaintenanceSwapPlan(
                direction="BUY_SOL",
                input_mint=source_mint,
                output_mint=WSOL_MINT_ADDRESS,
                amount_usd=spendable_usd,
            )

        destination_candidates = sorted(
            current_stable_values.items(),
            key=lambda item: (
                (effective_stable_value_usd * stable_shares.get(item[0], Decimal("0")))
                - item[1]
            ),
            reverse=True,
        )
        if not destination_candidates:
            return None
        destination_mint = destination_candidates[0][0]
        max_sellable_sol_lamports = max(
            0,
            balance_snapshot.sol_lamports
            - wsol_locked_lamports
            - self.config.SOL_MIN_FEE_BUFFER_LAMPORTS
            - self._estimate_maintenance_fee_lamports(),
        )
        if max_sellable_sol_lamports <= 0:
            return None
        max_sellable_sol_usd = (
            Decimal(max_sellable_sol_lamports) / Decimal(10**9)
        ) * sol_price
        sell_usd = min(rebalance_usd, max_sellable_sol_usd)
        if sell_usd < self.config.REBALANCE_MIN_AMOUNT_USD:
            return None
        sell_lamports = int((sell_usd / sol_price) * Decimal(10**9))
        if sell_lamports <= 0:
            return None
        return MaintenanceSwapPlan(
            direction="SELL_SOL",
            input_mint=WSOL_MINT_ADDRESS,
            output_mint=destination_mint,
            amount_usd=sell_usd,
            amount_lamports=sell_lamports,
        )

    def _select_stable_bucket_rebalance_plan(
        self,
        *,
        spendable_inventory: dict[str, Any],
    ) -> MaintenanceSwapPlan | None:
        """Choose a USDC<->USD1 maintenance swap when stable-bucket shares drift."""
        stable_shares = self._enabled_stable_bucket_shares(self.config)
        if len(stable_shares) < 2:
            return None

        current_stable_values = {
            settlement_mint: max(
                (
                    spendable_inventory[settlement_mint].spendable_rail_balance_usd
                    if settlement_mint in spendable_inventory
                    else Decimal("0")
                ),
                Decimal("0"),
            )
            for settlement_mint in stable_shares
        }
        aggregate_spendable_stable_value_usd = sum(
            current_stable_values.values(),
            Decimal("0"),
        )
        if aggregate_spendable_stable_value_usd <= Decimal("0"):
            return None

        target_stable_values = {
            settlement_mint: aggregate_spendable_stable_value_usd * share
            for settlement_mint, share in stable_shares.items()
        }
        drifts = {
            settlement_mint: current_stable_values.get(settlement_mint, Decimal("0"))
            - target_stable_values.get(settlement_mint, Decimal("0"))
            for settlement_mint in stable_shares
        }

        source_mint, source_drift = max(drifts.items(), key=lambda item: item[1])
        destination_mint, destination_drift = min(
            drifts.items(), key=lambda item: item[1]
        )
        if source_drift <= Decimal("0") or destination_drift >= Decimal("0"):
            return None

        drift_ratio = max(source_drift, -destination_drift) / (
            aggregate_spendable_stable_value_usd
        )
        if drift_ratio < self.config.REBALANCE_DRIFT_THRESHOLD_PCT:
            return None

        source_inventory = spendable_inventory.get(source_mint)
        if source_inventory is None:
            return None

        rebalance_usd = self._clamp_rebalance_amount_usd(
            min(source_drift, -destination_drift)
        )
        rebalance_usd = min(rebalance_usd, source_inventory.spendable_rail_balance_usd)
        if rebalance_usd < self.config.REBALANCE_MIN_AMOUNT_USD:
            return None

        return MaintenanceSwapPlan(
            direction=self._maintenance_direction_label(source_mint, destination_mint),
            input_mint=source_mint,
            output_mint=destination_mint,
            amount_usd=rebalance_usd,
        )

    async def _create_maintenance_lock_intent(
        self, plan: MaintenanceSwapPlan
    ) -> str | None:
        """Persist a maintenance intent so crash recovery can serialize restarts."""
        amount_usd = plan.amount_usd
        if amount_usd is None:
            if (
                plan.amount_lamports is None
                or plan.input_mint not in self._enabled_stable_settlement_mints()
            ):
                return None
            amount_usd = stable_lamports_to_usd(plan.input_mint, plan.amount_lamports)
        if amount_usd <= Decimal("0"):
            return None

        intent_id = f"maintenance_{uuid.uuid4().hex[:16]}"
        await self.db.create_execution_intent(
            intent_id=intent_id,
            pool_address=f"maintenance:{plan.direction}",
            token_address=plan.output_mint,
            worker_id=self.worker_id,
            trade_type="BUY",
            amount_usd=amount_usd,
            settlement_mint=plan.input_mint,
            intent_scope="maintenance",
        )
        return intent_id

    async def _persist_maintenance_tx_signature_with_retries(
        self,
        intent_id: str,
        tx_signature: str,
        *,
        max_attempts: int = 5,
        initial_delay_seconds: float = 0.05,
    ) -> bool:
        """Persist an observed maintenance tx signature with bounded retries.

        A real maintenance swap can already have landed on-chain by the time
        this runs, so dropping the breadcrumb would leave restart recovery
        with a fresh-looking pending intent that would later time out as
        failed. Retries with short exponential backoff (capped at ~5 attempts
        totaling under one second) give a flaking DB path a realistic chance
        to accept the write before we give up. Returns True on the first
        successful write, False if every attempt fails.
        """
        delay_seconds = initial_delay_seconds
        for attempt in range(1, max_attempts + 1):
            try:
                await self.db.update_intent_tx_signature(intent_id, tx_signature)
                return True
            except Exception as exc:
                self._log_best_effort(
                    "warning",
                    "Attempt %d/%d to persist maintenance tx signature %s for intent %s failed: %s",
                    attempt,
                    max_attempts,
                    tx_signature,
                    intent_id,
                    exc,
                )
                if attempt == max_attempts:
                    break
                try:
                    await asyncio.sleep(delay_seconds)
                except Exception:
                    pass
                delay_seconds = min(delay_seconds * 3, 0.5)
        return False

    async def _execute_maintenance_swap_plan(
        self, plan: MaintenanceSwapPlan
    ) -> dict[str, Any] | None:
        """Execute one maintenance swap with serialization and outcome metrics."""
        if self._inventory_swap_in_flight:
            self._log_best_effort(
                "debug",
                "Skipping maintenance swap %s: another swap is already in flight",
                plan.direction,
            )
            return None

        self._inventory_swap_in_flight = True
        maintenance_intent_id: str | None = None
        receipt: dict[str, Any] | None = None
        tx_persisted = False
        tx_signature_persisted = False
        observed_tx_signature: str | None = None
        try:
            maintenance_intent_id = await self._create_maintenance_lock_intent(plan)

            async def persist_execution_signature(tx_signature: str) -> None:
                nonlocal observed_tx_signature, tx_persisted, tx_signature_persisted
                if maintenance_intent_id is None:
                    return

                if not isinstance(tx_signature, str) or tx_signature == "":
                    raise RuntimeError(
                        f"Maintenance swap {plan.direction} returned no tx_sig"
                    )
                observed_tx_signature = tx_signature
                await self.db.update_intent_tx_signature(
                    maintenance_intent_id,
                    tx_signature,
                )
                tx_signature_persisted = True
                await self.db.update_intent_executed(
                    maintenance_intent_id,
                    tx_signature,
                )
                tx_persisted = True

            if (
                plan.input_mint == WSOL_MINT_ADDRESS
                and plan.amount_lamports is not None
            ):
                receipt = await self.execution_handler.execute_maintenance_sell(
                    input_mint=plan.input_mint,
                    output_mint=plan.output_mint,
                    qty_lamports=plan.amount_lamports,
                    context_id=f"maintenance:{plan.direction}",
                    tx_sig_hook=persist_execution_signature,
                )
            elif plan.amount_usd is not None:
                receipt = await self.execution_handler.execute_maintenance_buy(
                    input_mint=plan.input_mint,
                    output_mint=plan.output_mint,
                    qty_usd=plan.amount_usd,
                    context_id=f"maintenance:{plan.direction}",
                    tx_sig_hook=persist_execution_signature,
                )
            elif plan.amount_lamports is not None:
                receipt = await self.execution_handler.execute_maintenance_sell(
                    input_mint=plan.input_mint,
                    output_mint=plan.output_mint,
                    qty_lamports=plan.amount_lamports,
                    context_id=f"maintenance:{plan.direction}",
                    tx_sig_hook=persist_execution_signature,
                )
            else:
                raise RuntimeError(
                    f"Maintenance plan {plan.direction} is missing an amount"
                )

            if receipt is None:
                raise RuntimeError(
                    f"Maintenance swap {plan.direction} returned no receipt"
                )
            if maintenance_intent_id is not None:
                if not tx_persisted:
                    tx_signature = receipt.get("tx_sig")
                    if not isinstance(tx_signature, str) or tx_signature == "":
                        raise RuntimeError(
                            f"Maintenance swap {plan.direction} returned no tx_sig"
                        )
                    observed_tx_signature = tx_signature
                    await self.db.update_intent_tx_signature(
                        maintenance_intent_id,
                        tx_signature,
                    )
                    tx_signature_persisted = True
                    await self.db.update_intent_executed(
                        maintenance_intent_id,
                        tx_signature,
                    )
                    tx_persisted = True
                async with self.db_core.transaction_session() as session:
                    await self.db.update_intent_reconciled(
                        session, maintenance_intent_id
                    )

            if self.wallet_cache is not None and hasattr(
                self.wallet_cache, "invalidate"
            ):
                self.wallet_cache.invalidate()

            await self._record_maintenance_swap_best_effort(
                direction=plan.direction,
                result="success",
            )
            self._log_best_effort(
                "info",
                "Executed maintenance swap %s via %s -> %s (tx=%s)",
                plan.direction,
                plan.input_mint,
                plan.output_mint,
                receipt.get("tx_sig"),
            )
            return receipt
        except Exception as exc:
            if (
                maintenance_intent_id is not None
                and observed_tx_signature is not None
                and not tx_signature_persisted
            ):
                persisted = await self._persist_maintenance_tx_signature_with_retries(
                    maintenance_intent_id,
                    observed_tx_signature,
                )
                if persisted:
                    tx_signature_persisted = True
                    self._log_best_effort(
                        "warning",
                        "Recovered durable maintenance tx signature %s for intent %s during error handling",
                        observed_tx_signature,
                        maintenance_intent_id,
                    )
                else:
                    self._log_best_effort(
                        "exception",
                        "Failed to recover maintenance tx signature %s for intent %s during error handling after retries",
                        observed_tx_signature,
                        maintenance_intent_id,
                    )
            if (
                maintenance_intent_id is not None
                and receipt is None
                and not tx_persisted
                and observed_tx_signature is None
            ):
                try:
                    await self.db.update_intent_failed(maintenance_intent_id)
                except Exception:
                    self._log_best_effort(
                        "exception",
                        "Failed to mark maintenance intent %s as failed",
                        maintenance_intent_id,
                    )
            elif maintenance_intent_id is not None:
                if observed_tx_signature is not None:
                    self._log_best_effort(
                        "error" if tx_signature_persisted else "critical",
                        (
                            "Maintenance swap %s observed tx %s for intent %s but could not durably mark it executed; "
                            "preserving recovery breadcrumb for follow-up"
                            if tx_signature_persisted
                            else "Maintenance swap %s observed tx %s for intent %s but still could not durably persist the signature; "
                            "manual follow-up is required before restart can trust maintenance state"
                        ),
                        plan.direction,
                        observed_tx_signature,
                        maintenance_intent_id,
                    )
                else:
                    self._log_best_effort(
                        "error",
                        "Maintenance swap %s left intent %s unreconciled after send; preserving durable rail lock for manual follow-up",
                        plan.direction,
                        maintenance_intent_id,
                    )
            await self._record_maintenance_swap_best_effort(
                direction=plan.direction,
                result=(
                    "manual_required"
                    if observed_tx_signature is not None
                    else "failure"
                ),
            )
            self._log_best_effort(
                "error",
                "Maintenance swap %s failed (%s -> %s): %s",
                plan.direction,
                plan.input_mint,
                plan.output_mint,
                exc,
            )
            return None
        finally:
            self._inventory_swap_in_flight = False

    async def _check_and_rebalance(self) -> None:
        """Check inventory drift and execute at most one maintenance swap.

        With ``TRADING_DRY_RUN`` set, a selected swap is logged and skipped.
        """
        now = datetime.now(timezone.utc)
        if not hasattr(self, "_next_rebalance_eligible_at"):
            if hasattr(self, "_last_rebalance_check"):
                self._next_rebalance_eligible_at = (
                    self._last_rebalance_check
                    + timedelta(seconds=self._rebalance_interval_seconds())
                )
            else:
                self._set_next_rebalance_interval(now)
                return

        if self._inventory_swap_in_flight:
            self._log_best_effort("debug", "Skipping rebalance check: swap in flight")
            return

        if self.wallet_cache is None:
            return

        try:
            if await self._reconcile_outstanding_maintenance_intents():
                try:
                    await self.metrics.increment_rebalance_skip(
                        reason="OUTSTANDING_MAINTENANCE_RECOVERY"
                    )
                except Exception:
                    self._log_best_effort(
                        "exception",
                        "Failed to record rebalance_skip metric for outstanding maintenance recovery",
                    )
                self._log_best_effort(
                    "debug",
                    "Skipping new maintenance swap while outstanding maintenance intents are being reconciled",
                )
                return

            if now < self._next_rebalance_eligible_at:
                return

            balance_snapshot = self._coerce_wallet_snapshot(
                await self.wallet_cache.get_fresh_balances()
            )
            sol_lamports = balance_snapshot.sol_lamports

            if self.price_oracle is None:
                self._log_best_effort(
                    "warning", "Cannot check rebalance: SOL price oracle unavailable"
                )
                self._set_next_rebalance_failure_backoff(now)
                return

            sol_price = await self.price_oracle.get_best_effort_sol_usd()
            if not sol_price:
                self._log_best_effort(
                    "warning", "Cannot check rebalance: SOL price unavailable"
                )
                self._set_next_rebalance_failure_backoff(now)
                return

            sol_value_usd = (Decimal(sol_lamports) / Decimal(10**9)) * sol_price
            aggregate_stable_value_usd = sum(
                (
                    stable_lamports_to_usd(settlement_mint, lamports)
                    for settlement_mint, lamports in balance_snapshot.stable_balances_lamports.items()
                ),
                Decimal("0"),
            )
            total_nav = sol_value_usd + aggregate_stable_value_usd

            if total_nav < Decimal("100"):
                self._log_best_effort(
                    "debug",
                    "Inventory too low for rebalancing: $%.2f",
                    total_nav,
                )
                self._set_next_rebalance_interval(now)
                return

            estimated_fee_lamports = self._estimate_maintenance_fee_lamports()
            if (
                sol_lamports - estimated_fee_lamports
            ) <= self.config.SOL_MIN_FEE_BUFFER_LAMPORTS:
                self._log_best_effort(
                    "warning",
                    "Rebalance skipped: swap fee would breach critical threshold",
                )
                try:
                    await self.metrics.increment_rebalance_skip(
                        reason="SELF_STRAND_GUARD"
                    )
                except Exception:
                    self._log_best_effort(
                        "exception", "Failed to record rebalance_skip metric"
                    )
                self._set_next_rebalance_failure_backoff(now)
                return

            stable_locks: dict[str, Decimal] = {}
            wsol_locked_usd = Decimal("0")
            get_rail_locks = getattr(self.db, "get_unreconciled_rail_locks", None)
            if callable(get_rail_locks):
                stable_mints = tuple(balance_snapshot.stable_balances_lamports.keys())
                rail_lock_mints = stable_mints + (WSOL_MINT_ADDRESS,)
                rail_locks_raw = await get_rail_locks(
                    rail_lock_mints,
                    intent_scopes=("trade", "maintenance"),
                )
                if isinstance(rail_locks_raw, dict):
                    wsol_locked_usd = rail_locks_raw.get(
                        WSOL_MINT_ADDRESS, Decimal("0")
                    )
                    stable_locks = {
                        mint: amount
                        for mint, amount in rail_locks_raw.items()
                        if mint != WSOL_MINT_ADDRESS
                    }
            spendable_inventory = build_spendable_rail_inventory(
                balance_snapshot,
                stable_locks,
                Decimal(str(self.config.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD)),
            )
            self._update_floor_gauges(balance_snapshot)

            # Lock-adjusted ("effective") values keep maintenance decisions off
            # any inventory that is still committed to an unreconciled trade.
            wsol_locked_lamports = 0
            if wsol_locked_usd > Decimal("0") and sol_price > Decimal("0"):
                wsol_locked_lamports = min(
                    sol_lamports,
                    int((wsol_locked_usd / sol_price) * Decimal(10**9)),
                )
            effective_sol_lamports = max(0, sol_lamports - wsol_locked_lamports)
            effective_sol_value_usd = (
                Decimal(effective_sol_lamports) / Decimal(10**9)
            ) * sol_price
            committed_stable_usd = sum(stable_locks.values(), Decimal("0"))
            effective_stable_value_usd = max(
                Decimal("0"), aggregate_stable_value_usd - committed_stable_usd
            )
            effective_total_nav = effective_sol_value_usd + effective_stable_value_usd

            plan = self._select_top_level_rebalance_plan(
                balance_snapshot=balance_snapshot,
                sol_price=sol_price,
                sol_value_usd=sol_value_usd,
                aggregate_stable_value_usd=aggregate_stable_value_usd,
                total_nav=total_nav,
                effective_sol_value_usd=effective_sol_value_usd,
                effective_stable_value_usd=effective_stable_value_usd,
                effective_total_nav=effective_total_nav,
                wsol_locked_lamports=wsol_locked_lamports,
                spendable_inventory=spendable_inventory,
            )
            if plan is None:
                plan = self._select_stable_bucket_rebalance_plan(
                    spendable_inventory=spendable_inventory,
                )

            if plan is None:
                self._set_next_rebalance_interval(now)
                self._log_best_effort(
                    "debug",
                    "Rebalance not needed after evaluating top-level and stable-bucket drift",
                )
                return

            if self.config.TRADING_DRY_RUN:
                amount_display = (
                    f"${plan.amount_usd:.2f}"
                    if plan.amount_usd is not None
                    else f"{plan.amount_lamports} lamports"
                )
                self._log_best_effort(
                    "info",
                    "DRY RUN: Skipping maintenance swap %s (%s).",
                    plan.direction,
                    amount_display,
                )
                try:
                    await self.metrics.increment_rebalance_skip(reason="DRY_RUN")
                except Exception:
                    self._log_best_effort(
                        "exception",
                        "Failed to record rebalance_skip metric for dry run",
                    )
                # A skipped plan is a no-op outcome: wait the normal cadence
                # rather than re-planning every loop or applying failure backoff.
                self._set_next_rebalance_interval(now)
                return

            try:
                await self.metrics.increment_rebalance_triggered(
                    direction=plan.direction
                )
            except Exception:
                self._log_best_effort(
                    "exception", "Failed to record rebalance_triggered metric"
                )

            receipt = await self._execute_maintenance_swap_plan(plan)
            if receipt is not None:
                self._set_next_rebalance_interval(now)
            else:
                self._set_next_rebalance_failure_backoff(now)

        except FreshWalletBalancesUnavailableError as e:
            self._log_best_effort("error", "Error during rebalance check: %s", e)
            self._set_next_rebalance_failure_backoff(now)
        except Exception as e:
            self._log_best_effort("error", "Error during rebalance check: %s", e)
            self._set_next_rebalance_failure_backoff(now)

    async def _log_inventory_snapshot(self) -> None:
        """Log periodic inventory snapshots for analysis.

        Phase 11: Inventory logging for monitoring and analysis.
        """
        # Only log periodically (every hour)
        now = datetime.now(timezone.utc)
        if not hasattr(self, "_last_inventory_log"):
            self._last_inventory_log = now

        if (now - self._last_inventory_log).total_seconds() < 3600:  # 1 hour
            return

        self._last_inventory_log = now

        if self.wallet_cache is None:
            return

        try:
            from decimal import Decimal

            # Get current balances
            balance_snapshot = self._coerce_wallet_snapshot(
                await self.wallet_cache.get_balances()
            )
            sol_lamports = balance_snapshot.sol_lamports
            usdc_lamports = balance_snapshot.usdc_lamports
            usd1_lamports = balance_snapshot.usd1_lamports
            aggregate_stable_nav_usd = sum(
                (
                    stable_lamports_to_usd(settlement_mint, lamports)
                    for settlement_mint, lamports in balance_snapshot.stable_balances_lamports.items()
                ),
                Decimal("0"),
            )
            stable_floor_usd = self.config.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD
            usdc_floor_ratio = None
            usd1_floor_ratio = None
            if stable_floor_usd > Decimal("0"):
                usdc_floor_ratio = (
                    stable_lamports_to_usd(USDC_MINT_ADDRESS, usdc_lamports)
                    / stable_floor_usd
                )
                usd1_floor_ratio = (
                    stable_lamports_to_usd(USD1_MINT_ADDRESS, usd1_lamports)
                    / stable_floor_usd
                )

            # Get SOL price for NAV calculation
            sol_price = await self.price_oracle.get_best_effort_sol_usd()

            if sol_price:
                sol_value_usd = (Decimal(sol_lamports) / Decimal(10**9)) * sol_price
                idle_nav = sol_value_usd + aggregate_stable_nav_usd
                status = "VALID"
            else:
                idle_nav = None
                status = "PRICE_UNAVAILABLE"

            # Record snapshot to database
            snapshot_id = await self.db.record_inventory_snapshot(
                sol_balance_lamports=sol_lamports,
                usdc_balance_lamports=usdc_lamports,
                usd1_balance_lamports=usd1_lamports,
                sol_usd_rate=sol_price,
                idle_inventory_nav_usd=idle_nav,
                aggregate_stable_nav_usd=aggregate_stable_nav_usd,
                stablecoin_operational_floor_usd=stable_floor_usd,
                usdc_floor_ratio=usdc_floor_ratio,
                usd1_floor_ratio=usd1_floor_ratio,
                status=status,
            )

            if snapshot_id:
                nav_str = f"{idle_nav:.2f}" if idle_nav is not None else "N/A"
                self._log_best_effort(
                    "info",
                    f"Inventory snapshot recorded: SOL={sol_lamports} lamports, "
                    f"USDC={usdc_lamports} lamports, USD1={usd1_lamports} lamports, "
                    f"aggregate_stable=${aggregate_stable_nav_usd:.2f}, NAV=${nav_str}",
                )

            # Update metrics. Raw balances should refresh even when NAV pricing is
            # temporarily unavailable so Prometheus still reflects current wallet state.
            self.metrics.g_inventory_sol.set(sol_lamports)
            self.metrics.g_inventory_usdc.set(usdc_lamports)
            inventory_usd1_gauge = getattr(self.metrics, "g_inventory_usd1", None)
            if inventory_usd1_gauge is not None:
                inventory_usd1_gauge.set(usd1_lamports)
            if idle_nav is not None:
                self.metrics.g_inventory_nav.set(float(idle_nav))

            self._update_floor_gauges(balance_snapshot)

        except Exception as e:
            self._log_best_effort("error", "Error logging inventory snapshot: %s", e)

    def _should_run_reaper(self, last_run: datetime) -> bool:
        """Determine if the reaper should run based on the configured interval."""
        return (
            datetime.now(timezone.utc) - last_run
        ).total_seconds() > TRADING_REAPER_RUN_INTERVAL_SECONDS and not self.shutdown_event.is_set()

    async def _interruptible_sleep(self, duration: float) -> None:
        """Sleep that can be interrupted by the shutdown event."""
        try:
            await asyncio.wait_for(self.shutdown_event.wait(), timeout=duration)
        except asyncio.TimeoutError:
            pass  # Normal timeout

    def stop(self) -> None:
        """Gracefully stop the worker."""
        self._running = False


__all__ = ["TradingWorker", "PositionEnrichmentTask", "PriceMonitorTask"]
