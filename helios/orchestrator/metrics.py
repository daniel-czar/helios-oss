# helios/orchestrator/metrics.py
"""Prometheus metrics for the RPC pipeline orchestrator.

Defines counters, gauges, and histograms for monitoring pipeline health.
"""
from __future__ import annotations

from helios.monitoring.metrics_base import MetricsFactory, init_metrics, RPC_BUCKETS


class RPCMetrics:
    def __init__(self, factory: MetricsFactory) -> None:
        # Counters
        self.c_snap_ok = factory.mk_counter(
            "snapshots_success_total", "Successful snapshot batches"
        )
        self.c_snap_err = factory.mk_counter(
            "snapshot_errors_total", "Snapshot errors", labelnames=("reason",)
        )
        # Count of pools skipped from state snapshot due to per-status sampling
        self.c_skipped_pools_total = factory.mk_counter(
            "skipped_snapshots_total",
            "Skipped snapshots due to sampling",
            labelnames=("status",),
        )
        # Gauges
        self.g_slot_lag = factory.mk_gauge(
            "slot_lag", "Processed vs finalized slot lag"
        )
        self.g_monitored_pools = factory.mk_gauge(
            "monitored_pools", "Number of monitored pools"
        )
        # Histograms
        self.h_cycle = factory.mk_histogram(
            "cycle_duration_seconds", "Pipeline cycle duration", buckets=RPC_BUCKETS
        )


def init_rpc_metrics(enabled: bool = True) -> RPCMetrics:
    factory = init_metrics("rpc", enabled=enabled)
    return RPCMetrics(factory)
