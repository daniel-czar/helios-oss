# helios/trading/jito/executor_integration.py
"""Integration helpers for Jito/Helius Sender with JupiterExecutor.

This module provides the bridge between the JupiterExecutor and the Jito
MEV protection infrastructure. It handles:
- Tip calculation based on trade value and attempt number
- Transaction submission via Helius Sender with tip appended
- Lightweight circuit breaker for resilient fallback behavior

Usage:
    This module is used internally by JupiterExecutor when JITO_ENABLED=true.
    The executor initializes JitoExecutorIntegration and calls send_with_mev_protection()
    instead of standard RPC submission.
"""

import logging
import time
from decimal import Decimal
from typing import Optional, Tuple, TYPE_CHECKING

from .tip_oracle import JitoTipOracle
from .tip_strategy import AdaptiveTipStrategy
from .sender import HeliusSender, SenderError, TransactionTooLargeError
from .metrics import (
    c_jito_submissions_total,
    c_jito_tip_percentile_used_total,
    c_jito_circuit_breaker_trips_total,
    g_jito_circuit_breaker_state,
    h_jito_tip_lamports,
    h_jito_submission_duration_seconds,
    _safe_label,
    _safe_observe,
    _safe_inc,
    _safe_set,
)

if TYPE_CHECKING:
    from solders.keypair import Keypair


logger = logging.getLogger(__name__)

# Circuit breaker defaults
DEFAULT_CB_FAILURE_THRESHOLD = 3
DEFAULT_CB_SUSPENSION_SECONDS = 60


def _log_best_effort(
    log_method, message: str, *args: object, exc_info: object | None = None
) -> None:
    """Emit a log message without letting logger failures alter execution flow."""

    try:
        if exc_info is None:
            log_method(message, *args)
        else:
            log_method(message, *args, exc_info=exc_info)
    except Exception:
        pass


class JitoCircuitOpenError(Exception):
    """Raised when Jito circuit breaker is open (suspended)."""

    pass


class JitoExecutorIntegration:
    """Handles Jito MEV protection for the JupiterExecutor.

    This class encapsulates all Jito-related logic, keeping the main
    executor clean and allowing easy testing/mocking.

    Includes a lightweight circuit breaker: after N consecutive failures,
    Jito is temporarily suspended for M seconds, then auto-recovers.
    """

    def __init__(
        self,
        oracle: JitoTipOracle,
        strategy: AdaptiveTipStrategy,
        sender: HeliusSender,
        cb_failure_threshold: int = DEFAULT_CB_FAILURE_THRESHOLD,
        cb_suspension_seconds: int = DEFAULT_CB_SUSPENSION_SECONDS,
    ):
        """Initialize the integration.

        Args:
            oracle: JitoTipOracle instance for fetching tip percentiles
            strategy: AdaptiveTipStrategy instance for tip calculation
            sender: HeliusSender instance for transaction submission
            cb_failure_threshold: Consecutive failures before suspension
            cb_suspension_seconds: Seconds to suspend after threshold reached
        """
        self.oracle = oracle
        self.strategy = strategy
        self.sender = sender
        self._logger = logging.getLogger(self.__class__.__name__)

        # Circuit breaker state
        self._cb_failure_threshold = cb_failure_threshold
        self._cb_suspension_seconds = cb_suspension_seconds
        self._consecutive_failures = 0
        self._suspended_until: Optional[float] = None
        # Initial circuit breaker state: 0 = closed/available
        try:
            _safe_set(g_jito_circuit_breaker_state, 0.0)
        except Exception:
            pass

    def is_available(self) -> bool:
        """Check if Jito integration is currently available (not suspended).

        Returns:
            True if Jito can be used, False if circuit breaker is open.
        """
        if self._suspended_until is None:
            return True

        now = time.monotonic()
        if now >= self._suspended_until:
            # Suspension expired, auto-recover
            _log_best_effort(
                self._logger.info,
                "Jito circuit breaker recovered after %ss suspension",
                self._cb_suspension_seconds,
            )
            self._suspended_until = None
            self._consecutive_failures = 0
            try:
                _safe_set(g_jito_circuit_breaker_state, 0.0)
            except Exception:
                pass
            return True

        return False

    def _record_success(self) -> None:
        """Record a successful Jito transaction (resets failure counter)."""
        if self._consecutive_failures > 0:
            self._logger.debug(
                f"Jito success after {self._consecutive_failures} consecutive failures"
            )
        self._consecutive_failures = 0

    def _record_failure(self) -> None:
        """Record a Jito failure, potentially triggering suspension."""
        self._consecutive_failures += 1
        self._logger.warning(
            f"Jito failure recorded ({self._consecutive_failures}/{self._cb_failure_threshold})"
        )

        if self._consecutive_failures >= self._cb_failure_threshold:
            self._suspended_until = time.monotonic() + self._cb_suspension_seconds
            self._logger.error(
                f"Jito circuit breaker OPEN: suspended for {self._cb_suspension_seconds}s "
                f"after {self._consecutive_failures} consecutive failures"
            )
            try:
                _safe_set(g_jito_circuit_breaker_state, 1.0)
                _safe_inc(c_jito_circuit_breaker_trips_total, 1.0)
            except Exception:
                pass

    async def send_with_mev_protection(
        self,
        swap_tx_base64: str,
        wallet: "Keypair",
        trade_value_usd: Decimal,
        sol_price_usd: Decimal,
        attempt: int = 0,
    ) -> Tuple[str, Optional[int]]:
        """Send a transaction with Jito MEV protection.

        This method:
        1. Checks circuit breaker state (raises if suspended)
        2. Calculates the appropriate tip based on trade value and attempt
        3. Appends a tip instruction to the transaction
        4. Sends via Helius Sender endpoint
        5. Records success/failure for circuit breaker

        Args:
            swap_tx_base64: Base64-encoded swap transaction from Jupiter
            wallet: Keypair for signing
            trade_value_usd: Trade value in USD (for tip cap calculation)
            sol_price_usd: Current SOL/USD price (for tip conversion)
            attempt: Current retry attempt (0-indexed, for tip escalation)

        Returns:
            Tuple of (tx_signature_str, tip_lamports_paid)

        Raises:
            JitoCircuitOpenError: If circuit breaker is open (suspended)
            SenderError: If transaction submission fails
            TransactionTooLargeError: If transaction + tip exceeds size limit
        """
        start_monotonic = time.monotonic()
        status_label = "success"
        percentile = None
        tip_lamports: Optional[int] = None

        # Check circuit breaker
        if not self.is_available():
            remaining = (
                self._suspended_until - time.monotonic() if self._suspended_until else 0
            )
            status_label = "circuit_open"
            try:
                _safe_label(c_jito_submissions_total, status=status_label).inc()
                duration = max(0.0, time.monotonic() - start_monotonic)
                _safe_observe(h_jito_submission_duration_seconds, duration)
            except Exception:
                pass
            raise JitoCircuitOpenError(
                f"Jito suspended for {remaining:.0f}s more after consecutive failures"
            )

        # Calculate tip based on strategy
        tip_lamports = await self.strategy.calculate_tip(
            trade_value_usd=trade_value_usd,
            sol_price_usd=sol_price_usd,
            oracle=self.oracle,
            attempt=attempt,
        )
        assert tip_lamports is not None

        percentile = self.strategy.get_percentile_for_attempt(attempt)
        self._logger.info(
            f"Jito tip calculation: attempt={attempt}, percentile={percentile}, "
            f"tip={tip_lamports} lamports ({tip_lamports / 1e9:.6f} SOL), "
            f"trade_value=${trade_value_usd:.2f}"
        )
        try:
            if percentile:
                _safe_label(
                    c_jito_tip_percentile_used_total,
                    percentile=str(percentile).lower(),
                ).inc()
        except Exception:
            pass

        # Send with tip via Helius Sender
        try:
            tx_sig = await self.sender.send_with_tip(
                swap_tx_base64=swap_tx_base64,
                wallet=wallet,
                tip_lamports=tip_lamports,
            )

            self._logger.info(
                f"Transaction sent via Helius Sender: {tx_sig}, tip={tip_lamports} lamports"
            )

            # Record success (resets failure counter)
            self._record_success()
            status_label = "success"
            try:
                _safe_label(c_jito_submissions_total, status=status_label).inc()
                if tip_lamports is not None:
                    _safe_observe(h_jito_tip_lamports, float(tip_lamports))
            except Exception:
                pass

            try:
                duration = max(0.0, time.monotonic() - start_monotonic)
                _safe_observe(h_jito_submission_duration_seconds, duration)
            except Exception:
                pass

            return tx_sig, tip_lamports

        except TransactionTooLargeError as e:
            # Transaction size issue - don't count as circuit breaker failure
            # (this is a per-transaction issue, not a systemic Jito problem)
            _log_best_effort(
                self._logger.warning,
                "Transaction too large for tip addition: %s. Consider reducing tip or using smaller transaction.",
                e,
            )
            status_label = "too_large"
            try:
                _safe_label(c_jito_submissions_total, status=status_label).inc()
                duration = max(0.0, time.monotonic() - start_monotonic)
                _safe_observe(h_jito_submission_duration_seconds, duration)
            except Exception:
                pass
            raise

        except SenderError as e:
            # Record failure for circuit breaker
            self._record_failure()
            _log_best_effort(self._logger.error, "Helius Sender failed: %s", e)
            status_label = "sender_error"
            try:
                _safe_label(c_jito_submissions_total, status=status_label).inc()
                duration = max(0.0, time.monotonic() - start_monotonic)
                _safe_observe(h_jito_submission_duration_seconds, duration)
            except Exception:
                pass
            raise

    async def get_current_tip_percentiles(self) -> dict:
        """Get current tip floor percentiles from Jito API.

        Returns:
            Dict with percentile keys (p25, p50, p75, p95, p99) and lamport values
        """
        return await self.oracle.get_all_percentiles()

    def get_circuit_breaker_status(self) -> dict:
        """Get current circuit breaker status for observability.

        Returns:
            Dict with circuit breaker state information
        """
        return {
            "available": self.is_available(),
            "consecutive_failures": self._consecutive_failures,
            "failure_threshold": self._cb_failure_threshold,
            "suspended_until": self._suspended_until,
            "suspension_seconds": self._cb_suspension_seconds,
        }
