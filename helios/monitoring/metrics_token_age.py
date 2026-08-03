# helios/monitoring/metrics_token_age.py
"""Prometheus metrics for token age verification latency and classification results."""

from __future__ import annotations

from helios.monitoring.metrics_base import (
    define_counter,
    define_gauge,
    define_histogram,
)

# Token age verification latency
token_age_verification_duration = define_histogram(
    "token_age",
    "helios_token_age_verification_seconds",
    "Time to verify token age",
    buckets=(0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)

# Token age results: FRESH, OLD, UNKNOWN, FRESH_UNVERIFIED, SUSPICIOUS
token_age_classification = define_counter(
    "token_age",
    "helios_token_age_classification_total",
    "Token age classification results",
    ("classification",),
)

# Number of times pagination cap was hit
token_age_cap_hits = define_counter(
    "token_age",
    "helios_token_age_cap_hits_total",
    "Number of times pagination cap was hit",
)

__all__ = [
    "token_age_verification_duration",
    "token_age_classification",
    "token_age_cap_hits",
]

# BlockTime source visibility: direct (tx/meta), retry (getBlockTime), estimate (~0.4s/slot)
token_age_blocktime_source = define_counter(
    "token_age",
    "helios_token_age_blocktime_source_total",
    "Source of blockTime values",
    ("source",),
)

__all__.append("token_age_blocktime_source")

# Pool activation decisions after age verification
token_age_pool_decisions = define_counter(
    "token_age",
    "helios_token_age_pool_decisions_total",
    "Pool activation decisions after age verification",
    ("decision",),  # 'activated', 'kept_inactive'
)

__all__.append("token_age_pool_decisions")

# Kill switch state (1 enabled, 0 disabled)
token_age_gating_enabled = define_gauge(
    "token_age",
    "helios_token_age_gating_enabled",
    "Whether token age gating is enabled (1) or disabled (0)",
)

__all__.append("token_age_gating_enabled")

# Number of times resolved risky-token semantics differ from parser base ordering.
token_age_resolved_risk_diff = define_counter(
    "token_age",
    "helios_token_age_resolved_risk_diff_total",
    "Number of pools where resolved risky-token semantics differ from parser base mint",
)

__all__.append("token_age_resolved_risk_diff")
