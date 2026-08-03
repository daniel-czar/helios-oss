# helios/trading/jito/metrics.py
"""Prometheus metrics for Jito / Helius Sender MEV protection.

All metrics here are process-wide lazy handles. They are safe to import even
when Jito is disabled.
"""

from helios.monitoring.metrics_base import (
    define_counter,
    define_gauge,
    define_histogram,
)


# Histogram buckets (explicit per spec)
TIP_LAMPORT_BUCKETS: tuple[float, ...] = (
    1000,
    5000,
    10000,
    25000,
    50000,
    100000,
    250000,
    500000,
    1000000,
    5000000,
)

SUBMISSION_DURATION_BUCKETS: tuple[float, ...] = (
    0.1,
    0.25,
    0.5,
    1.0,
    2.0,
    5.0,
    10.0,
    30.0,
)


# Counters
c_jito_submissions_total = define_counter(
    "jito",
    "submissions_total",
    "Total Jito submission attempts, labeled by status",
    labelnames=("status",),
)

c_jito_tip_percentile_used_total = define_counter(
    "jito",
    "tip_percentile_used_total",
    "Total count of Jito tip percentile usage",
    labelnames=("percentile",),
)

c_jito_circuit_breaker_trips_total = define_counter(
    "jito",
    "circuit_breaker_trips_total",
    "Total number of times the Jito circuit breaker opened",
)

c_jito_fallback_total = define_counter(
    "jito",
    "fallback_total",
    "Total Jito fallbacks to standard RPC, labeled by reason",
    labelnames=("reason",),
)


# Gauges
g_jito_circuit_breaker_state = define_gauge(
    "jito",
    "circuit_breaker_state",
    "Jito circuit breaker state (0=closed/available, 1=open/suspended)",
)


# Histograms
h_jito_tip_lamports = define_histogram(
    "jito",
    "tip_lamports",
    "Distribution of Jito tip amounts in lamports",
    buckets=TIP_LAMPORT_BUCKETS,
)

h_jito_submission_duration_seconds = define_histogram(
    "jito",
    "submission_duration_seconds",
    "End-to-end Jito submission latency in seconds",
    buckets=SUBMISSION_DURATION_BUCKETS,
)


def _safe_label(metric, **labels: str):
    """Apply labels defensively (metric is a Counter with labelnames)."""
    try:
        return metric.labels(**labels)
    except Exception:
        return metric


def _safe_observe(metric, value: float) -> None:
    try:
        metric.observe(value)
    except Exception:
        pass


def _safe_inc(metric, amount: float = 1.0) -> None:
    try:
        metric.inc(amount)
    except Exception:
        pass


def _safe_set(metric, value: float) -> None:
    try:
        metric.set(value)
    except Exception:
        pass


__all__: tuple[str, ...] = (
    "c_jito_submissions_total",
    "c_jito_tip_percentile_used_total",
    "c_jito_circuit_breaker_trips_total",
    "c_jito_fallback_total",
    "g_jito_circuit_breaker_state",
    "h_jito_tip_lamports",
    "h_jito_submission_duration_seconds",
    "_safe_label",
    "_safe_observe",
    "_safe_inc",
    "_safe_set",
)
