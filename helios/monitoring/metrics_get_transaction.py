# helios/monitoring/metrics_get_transaction.py
"""Prometheus metrics for shared `getTransaction` fetching."""

from __future__ import annotations

from helios.monitoring.metrics_base import MetricsFactory


class SharedGetTransactionMetrics:
    """Low-cardinality metrics for shared raw transaction fetching."""

    def __init__(self, factory: MetricsFactory) -> None:
        self.c_cache_hits_total = factory.mk_counter(
            "shared_gettransaction_cache_hits_total",
            "Shared getTransaction cache hits",
        )
        self.c_coalesced_waits_total = factory.mk_counter(
            "shared_gettransaction_coalesced_waits_total",
            "Waiters joined to an in-flight shared getTransaction request",
        )
        self.c_network_misses_total = factory.mk_counter(
            "shared_gettransaction_network_misses_total",
            "Shared getTransaction requests that performed a real network fetch",
        )
        self.c_fallback_retries_total = factory.mk_counter(
            "shared_gettransaction_fallback_retries_total",
            "Fallback retries without explicit maxSupportedTransactionVersion",
        )
        self.c_errors_total = factory.mk_counter(
            "shared_gettransaction_errors_total",
            "Shared getTransaction fetch failures after fallback",
        )
        self.g_inflight_requests_active = factory.mk_gauge(
            "shared_gettransaction_inflight_requests_active",
            "Active in-flight shared getTransaction requests",
        )
        self.g_cache_entries_active = factory.mk_gauge(
            "shared_gettransaction_cache_entries_active",
            "Active shared getTransaction cache entries",
        )
