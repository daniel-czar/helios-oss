# helios/trading/jito/__init__.py
"""
Jito integration module for MEV-protected transaction submission.

This module provides:
- JitoTipOracle: Fetches and caches Jito tip floor percentiles
- AdaptiveTipStrategy: Calculates capped tip amounts per retry attempt
- HeliusSender: Handles transaction manipulation and Sender submission
- JitoExecutorIntegration: Orchestrates oracle→strategy→sender with circuit breaker

Usage:
    from helios.trading.jito import (
        JitoTipOracle,
        AdaptiveTipStrategy,
        HeliusSender,
        JitoExecutorIntegration,
        JitoCircuitOpenError,
        SenderError,
        TransactionTooLargeError,
    )

    # Initialize components
    oracle = JitoTipOracle(cache_ttl_seconds=30)
    strategy = AdaptiveTipStrategy(
        tip_percentiles=["p50", "p50", "p75", "p95"],
        max_tip_pct=Decimal("0.05"),
        min_tip_lamports=10000,
    )
    sender = HeliusSender(
        rpc_url="https://mainnet.helius-rpc.com?api-key=...",
        sender_endpoint="https://ewr-sender.helius-rpc.com/fast",
    )

    # Create integration with circuit breaker
    integration = JitoExecutorIntegration(oracle, strategy, sender)

    # Check availability before use
    if integration.is_available():
        signature, tip = await integration.send_with_mev_protection(...)
"""

from .constants import TIP_ACCOUNTS, JITO_TIP_FLOOR_URL
from .sender import HeliusSender, SenderError, TransactionTooLargeError
from .tip_oracle import JitoTipOracle
from .tip_strategy import AdaptiveTipStrategy
from .executor_integration import (
    JitoExecutorIntegration,
    JitoCircuitOpenError,
    DEFAULT_CB_FAILURE_THRESHOLD,
    DEFAULT_CB_SUSPENSION_SECONDS,
)
from .metrics import (
    c_jito_submissions_total,
    c_jito_tip_percentile_used_total,
    c_jito_circuit_breaker_trips_total,
    c_jito_fallback_total,
    g_jito_circuit_breaker_state,
    h_jito_tip_lamports,
    h_jito_submission_duration_seconds,
    _safe_label as jito_safe_label,
)

__all__ = [
    # Core classes
    "JitoTipOracle",
    "AdaptiveTipStrategy",
    "HeliusSender",
    # Integration helpers
    "JitoExecutorIntegration",
    # Exceptions
    "SenderError",
    "TransactionTooLargeError",
    "JitoCircuitOpenError",
    # Constants
    "TIP_ACCOUNTS",
    "JITO_TIP_FLOOR_URL",
    "DEFAULT_CB_FAILURE_THRESHOLD",
    "DEFAULT_CB_SUSPENSION_SECONDS",
    # Metrics
    "c_jito_submissions_total",
    "c_jito_tip_percentile_used_total",
    "c_jito_circuit_breaker_trips_total",
    "c_jito_fallback_total",
    "g_jito_circuit_breaker_state",
    "h_jito_tip_lamports",
    "h_jito_submission_duration_seconds",
    "jito_safe_label",
]
