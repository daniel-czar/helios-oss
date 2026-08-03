# helios/monitoring/metrics_rpc.py
"""Prometheus metrics for RPC client request latency tracking."""

from __future__ import annotations

from helios.monitoring.metrics_base import define_histogram

# Bounded set of method labels we care about; others map to "other"
RPC_METHODS = {
    "getMultipleAccounts",
    "getProgramAccounts",
    "getAccountInfo",
    "getSlot",
    "getRecentPerformanceSamples",
    "getBlockTime",
    "getBlock",
    "getSignaturesForAddress",
}

_RPC_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2)

rpc_latency = define_histogram(
    "rpc",
    "helios_rpc_request_latency_seconds",
    "Latency of Solana JSON-RPC requests",
    labelnames=("method",),
    buckets=_RPC_BUCKETS,
)
