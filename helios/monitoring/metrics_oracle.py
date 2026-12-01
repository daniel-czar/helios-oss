"""Prometheus metrics for the multi-pool on-chain SOL/USD oracle."""

from __future__ import annotations

from helios.monitoring.metrics_base import define_counter, define_gauge


# Current SOL/USD oracle price (Decimal converted to float)
sol_usd_oracle_price = define_gauge(
    "sol_usd_oracle",
    "helios_sol_usd_oracle_price",
    "Current SOL/USD price from multi-pool on-chain oracle",
)

# Oracle confidence levels: HIGH, MEDIUM, LOW, NONE
sol_usd_oracle_confidence = define_gauge(
    "sol_usd_oracle",
    "helios_sol_usd_oracle_confidence",
    "SOL/USD oracle confidence level (one-hot by label)",
    ("level",),
)

# Timestamp of the most recent accepted SOL/USD oracle result.
sol_usd_oracle_timestamp_seconds = define_gauge(
    "sol_usd_oracle",
    "helios_sol_usd_oracle_timestamp_seconds",
    "Unix timestamp for the current accepted SOL/USD oracle result",
)

# Number of pools participating in the current accepted oracle result.
sol_usd_oracle_pools_used_count = define_gauge(
    "sol_usd_oracle",
    "helios_sol_usd_oracle_pools_used_count",
    "Count of pools contributing to the current accepted SOL/USD oracle result",
)

# Current participation state for each bounded committee pool.
# Cardinality is intentionally capped by the fixed oracle committee size.
sol_usd_oracle_pool_active = define_gauge(
    "sol_usd_oracle",
    "helios_sol_usd_oracle_pool_active",
    "Whether a bounded committee pool is active in the current accepted SOL/USD oracle result",
    ("pool",),
)

# Pools that contributed to the current oracle price
sol_usd_oracle_pool_used_total = define_counter(
    "sol_usd_oracle",
    "helios_sol_usd_oracle_pool_used_total",
    "Count of times a pool contributed to the SOL/USD oracle price",
    ("pool",),
)

# Pools excluded from oracle computation and reasons (missing_timestamp,
# future_timestamp, stale, missing_price, unsupported_pair)
sol_usd_oracle_pool_excluded_total = define_counter(
    "sol_usd_oracle",
    "helios_sol_usd_oracle_pool_excluded_total",
    "Count of times a pool was excluded from SOL/USD oracle computation",
    ("pool", "reason"),
)


__all__ = [
    "sol_usd_oracle_price",
    "sol_usd_oracle_confidence",
    "sol_usd_oracle_timestamp_seconds",
    "sol_usd_oracle_pools_used_count",
    "sol_usd_oracle_pool_active",
    "sol_usd_oracle_pool_used_total",
    "sol_usd_oracle_pool_excluded_total",
]
