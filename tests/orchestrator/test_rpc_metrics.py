"""Unit tests for RPC metrics registration and basic usage."""

from unittest.mock import MagicMock
from unittest.mock import patch

from prometheus_client import CollectorRegistry, REGISTRY, generate_latest

from helios.monitoring import metrics_base
from helios.monitoring.metrics_base import init_metrics
from helios.orchestrator.metrics import init_rpc_metrics
from helios.orchestrator.pipeline.cycle_pipeline import CyclePipeline
from helios.orchestrator.pipeline.stages.filter_stage import FilterStage
from helios.orchestrator.pipeline.stages.persistence_stage import PersistenceStage
from helios.orchestrator.pipeline.stages.snapshot_stage import SnapshotStage
from helios.orchestrator.pipeline.stages.sync_stage import SyncStateStage
from helios.orchestrator.pipeline.stages.tx_drain_stage import TxDrainStage
from helios.monitoring.metrics_rpc import rpc_latency


def _reset_metrics_base_state() -> None:
    with metrics_base._factory_lock:
        metrics_base._factory_cache.clear()
        metrics_base._factory_conflicts_logged.clear()
    metrics_base._collectors_registered = False
    metrics_base._collectors_registered_by_registry.clear()


def _has_line(prefix: str) -> bool:
    text = generate_latest(REGISTRY).decode()
    return any(line.startswith(prefix) for line in text.splitlines())


def test_rpc_metrics_registration_and_update(reset_prometheus_registry):
    m = init_rpc_metrics(enabled=True)
    # Gauges settable
    m.g_slot_lag.set(5)
    m.g_monitored_pools.set(42)
    # Counters incrementable
    m.c_snap_ok.inc(3)
    m.c_snap_err.labels(reason="persist").inc()
    # Hist present
    assert _has_line("helios_rpc_cycle_duration_seconds_bucket")

    # Latency histogram exists (from metrics_rpc) and exports live samples.
    rpc_latency.labels(method="getSlot").observe(0.001)
    assert _has_line('helios_rpc_request_latency_seconds_count{method="getSlot"}')


def test_init_metrics_returns_process_local_singleton(reset_prometheus_registry):
    factory_one = init_metrics("rpc")
    factory_two = init_metrics("rpc", enabled=False)

    assert factory_one is factory_two
    assert factory_one.enabled is True


def test_disabled_rpc_lazy_histogram_does_not_register_samples() -> None:
    registry = CollectorRegistry()

    with patch("helios.monitoring.metrics_base.REGISTRY", new=registry):
        _reset_metrics_base_state()
        init_metrics("rpc", enabled=False)

        child = rpc_latency.labels(method="getSlot")
        child.observe(0.001)

        assert rpc_latency.labels(method="getSlot") is child
        assert generate_latest(registry).decode() == ""

    _reset_metrics_base_state()


def test_rpc_metrics_do_not_double_prefix_and_stage_gauges_survive(
    reset_prometheus_registry,
):
    rpc_metrics = init_rpc_metrics(enabled=True)
    sync_stage = SyncStateStage(MagicMock())
    tx_stage = TxDrainStage(MagicMock())
    _ = FilterStage(MagicMock(), MagicMock())
    _ = SnapshotStage(MagicMock(), MagicMock(), MagicMock(), MagicMock())
    _ = PersistenceStage(MagicMock(), MagicMock(), None, None)

    pipeline = CyclePipeline([])
    pipeline._ensure_metrics()

    output = generate_latest(REGISTRY).decode()

    assert "helios_rpc_rpc_" not in output
    assert "helios_rpc_skipped_snapshots_total" in output
    assert "helios_rpc_snapshot_errors_total" in output
    assert "helios_rpc_snapshots_success_total" in output
    assert "helios_rpc_stage_duration_seconds" in output
    assert "helios_rpc_cycle_duration_seconds" in output
    assert sync_stage._g_slot_lag is rpc_metrics.g_slot_lag
    assert tx_stage._g_monitored_pools is rpc_metrics.g_monitored_pools
