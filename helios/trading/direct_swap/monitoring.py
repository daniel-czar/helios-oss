# helios/trading/direct_swap/monitoring.py
"""Monitoring utilities for direct swap execution.

Provides Prometheus metrics and execution outcome tracking.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Optional

from helios.monitoring.metrics_base import define_counter, define_histogram
from helios.trading.direct_swap.protocol import ExecutionOutcome

logger = logging.getLogger(__name__)


def _run_best_effort(action: Callable[[], object]) -> None:
    """Run observability side effects without letting them alter behavior."""
    try:
        action()
    except Exception:
        pass


def _log_best_effort(
    log_method: Callable[..., object],
    message: str,
    *args: object,
    **kwargs: object,
) -> None:
    """Emit a log message without letting logger failures alter behavior."""
    try:
        log_method(message, *args, **kwargs)
    except Exception:
        pass


# --- Prometheus Metrics ---

# Counters
c_direct_swap_attempts = define_counter(
    "direct_swap",
    "helios_direct_swap_attempts_total",
    "Total direct swap attempts",
    ("amm_type", "direction"),
)

c_direct_swap_success = define_counter(
    "direct_swap",
    "helios_direct_swap_success_total",
    "Total successful direct swaps",
    ("amm_type", "direction"),
)

c_direct_swap_failures = define_counter(
    "direct_swap",
    "helios_direct_swap_failures_total",
    "Total failed direct swaps",
    ("amm_type", "direction", "reason"),
)

# Histograms
h_direct_swap_latency = define_histogram(
    "direct_swap",
    "helios_direct_swap_latency_seconds",
    "Direct swap latency by phase",
    labelnames=("amm_type", "phase"),
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)


def record_attempt(amm_type: str, direction: str) -> None:
    """Record a swap attempt."""
    _run_best_effort(
        lambda: c_direct_swap_attempts.labels(
            amm_type=amm_type, direction=direction
        ).inc()
    )


def record_success(amm_type: str, direction: str) -> None:
    """Record a successful swap."""
    _run_best_effort(
        lambda: c_direct_swap_success.labels(
            amm_type=amm_type, direction=direction
        ).inc()
    )


def record_failure(amm_type: str, direction: str, reason: str) -> None:
    """Record a failed swap."""
    _run_best_effort(
        lambda: c_direct_swap_failures.labels(
            amm_type=amm_type, direction=direction, reason=reason
        ).inc()
    )


def observe_latency(amm_type: str, phase: str, duration_seconds: float) -> None:
    """Record latency for a phase."""
    _run_best_effort(
        lambda: h_direct_swap_latency.labels(amm_type=amm_type, phase=phase).observe(
            duration_seconds
        )
    )


def log_execution_outcome(outcome: ExecutionOutcome) -> None:
    """Log execution outcome for debugging and audit.

    Also updates Prometheus metrics.
    """
    amm_type = _program_to_amm_type(outcome.program_id)
    direction = outcome.direction.lower()

    if outcome.success:
        record_success(amm_type, direction)
        _log_best_effort(
            logger.info,
            f"Direct swap SUCCESS: pool={outcome.pool_address[:8]}... "
            f"amm={amm_type} dir={direction} "
            f"in={outcome.amount_in} expected_out={outcome.expected_out} "
            f"min_out={outcome.min_out} slippage={outcome.slippage_bps}bps "
            f"attempt={outcome.attempt} tx={outcome.tx_sig}",
        )
    else:
        reason = _classify_failure_reason(outcome.revert_reason)
        record_failure(amm_type, direction, reason)
        _log_best_effort(
            logger.warning,
            f"Direct swap FAILED: pool={outcome.pool_address[:8]}... "
            f"amm={amm_type} dir={direction} "
            f"in={outcome.amount_in} expected_out={outcome.expected_out} "
            f"slippage={outcome.slippage_bps}bps attempt={outcome.attempt} "
            f"reason={outcome.revert_reason}",
        )


def _program_to_amm_type(program_id: str) -> str:
    """Map program ID to human-readable AMM type for metrics."""
    from helios.trading.direct_swap.registry import (
        RAYDIUM_V4_PROGRAM,
        RAYDIUM_CPMM_PROGRAM,
        METEORA_DAMM_V2_PROGRAM,
        PUMPSWAP_PROGRAM,
    )

    mapping = {
        RAYDIUM_V4_PROGRAM: "raydium_v4",
        RAYDIUM_CPMM_PROGRAM: "raydium_cpmm",
        METEORA_DAMM_V2_PROGRAM: "meteora_damm_v2",
        PUMPSWAP_PROGRAM: "pumpswap",
    }
    return mapping.get(program_id, "unknown")


def _classify_failure_reason(revert_reason: Optional[str]) -> str:
    """Classify failure reason for metrics labeling."""
    if not revert_reason:
        return "unknown"
    lower = revert_reason.lower()
    if "slippage" in lower:
        return "slippage"
    if "insufficient" in lower:
        return "insufficient_balance"
    if "timeout" in lower:
        return "timeout"
    if "rpc" in lower or "network" in lower:
        return "rpc_error"
    return "other"
