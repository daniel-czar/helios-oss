from __future__ import annotations

from decimal import Decimal
from unittest.mock import patch

from prometheus_client import CollectorRegistry, generate_latest

from helios.orchestrator.metrics import init_rpc_metrics
from helios.orchestrator.rpc_pipeline_orchestrator import RpcPipelineOrchestrator
from helios.monitoring import metrics_base
from helios.monitoring.metrics_oracle import (
    sol_usd_oracle_confidence,
    sol_usd_oracle_price,
)
from helios.monitoring.metrics_token_age import (
    token_age_classification,
    token_age_gating_enabled,
)


def _reset_metrics_base_state() -> None:
    with metrics_base._factory_lock:
        metrics_base._factory_cache.clear()
        metrics_base._factory_conflicts_logged.clear()
    metrics_base._collectors_registered = False
    metrics_base._collectors_registered_by_registry.clear()


def test_orchestrator_internal_metrics_initialization(
    mock_app_config, mock_pipeline_dal, mock_db_core, mock_reaper_dal
):
    """Verify that Orchestrator can be initialized with metrics enabled."""
    config = mock_app_config
    config.POOL_DISCOVERY_ENABLE = True
    config.ENABLE_VOLUME_TRACKING = False
    config.ENABLE_UNIQUE_TRADERS = False
    config.DECODER_PROBE_TTL_SECONDS = 1800
    config.REAPER_ENABLED = False
    config.REAPER_DRY_RUN = True
    config.REAPER_LIQUIDITY_THRESHOLD_USD = Decimal("50.0")
    config.REAPER_GRACE_MINUTES = 31
    config.REAPER_CONSEC_WINDOWS = 8
    config.REAPER_LOOKBACK_WINDOWS = 40
    config.REAPER_MIN_VALID_SAMPLES = 20

    # Patch network-heavy dependencies and isolate Prometheus REGISTRY
    with (
        patch("helios.orchestrator.rpc_pipeline_orchestrator.HeliusClient"),
        patch(
            "helios.orchestrator.rpc_pipeline_orchestrator.WebSocketConnectionManager"
        ),
        patch("helios.monitoring.metrics_base.REGISTRY", new=CollectorRegistry()),
    ):
        # Should be able to initialize orchestrator with metrics enabled
        orch = RpcPipelineOrchestrator(
            config, mock_pipeline_dal, mock_db_core, mock_reaper_dal
        )

        # Verify orchestrator was initialized
        assert orch is not None
        assert orch.config == config
        assert orch.pipeline is mock_pipeline_dal
        assert orch.core is mock_db_core
        assert orch.reaper_dal is mock_reaper_dal

        # Verify key components were initialized
        assert hasattr(orch, "_reaper")
        assert hasattr(orch, "_labeller")
        assert hasattr(orch, "_probe_cache")


def test_sampling_metrics_structure():
    """Verify the sampling metric requires status label."""
    # Isolate a fresh registry to avoid duplication across tests
    reg = CollectorRegistry()
    with patch("helios.monitoring.metrics_base.REGISTRY", new=reg):
        metrics = init_rpc_metrics(enabled=True)

        # Should be able to inc with label
        metrics.c_skipped_pools_total.labels(status="EARLY_COOLDOWN").inc()

        # Should find it in registry
        samples = [s for s in reg.collect() if s.name == "helios_rpc_skipped_snapshots"]
        assert len(samples) > 0

        found = False
        for s in samples[0].samples:
            if s.labels.get("status") == "EARLY_COOLDOWN" and s.value > 0:
                found = True
                break
        assert found

        # Verify labels are required (standard Prometheus client behavior)
        # Accessing without labels returns the metric wrapper, ensure labelnames are defined
        assert metrics.c_skipped_pools_total._labelnames == ("status",)


def test_standard_collectors_registration_is_idempotent(monkeypatch):
    """Duplicate collector registration should be treated as an idempotent success."""
    process_calls = {"count": 0}
    gc_calls = {"count": 0}

    def _dup_process(*, registry):  # noqa: ARG001
        process_calls["count"] += 1
        raise ValueError("Duplicated timeseries in CollectorRegistry")

    def _dup_gc(*, registry):  # noqa: ARG001
        gc_calls["count"] += 1
        raise ValueError("Duplicated timeseries in CollectorRegistry")

    _reset_metrics_base_state()

    monkeypatch.setattr(metrics_base, "ProcessCollector", _dup_process)
    monkeypatch.setattr(metrics_base, "GCCollector", _dup_gc)
    monkeypatch.setattr(metrics_base, "_HAS_PLATFORM", False)

    factory_one = metrics_base.init_metrics("rpc")
    factory_two = metrics_base.init_metrics("rpc")

    assert factory_one is factory_two
    assert process_calls["count"] == 1
    assert gc_calls["count"] == 1
    assert metrics_base._collectors_registered is True


def test_disabled_token_age_and_oracle_lazy_metrics_stay_unexported() -> None:
    registry = CollectorRegistry()

    with patch("helios.monitoring.metrics_base.REGISTRY", new=registry):
        _reset_metrics_base_state()
        metrics_base.init_metrics("token_age", enabled=False)
        metrics_base.init_metrics("sol_usd_oracle", enabled=False)

        token_age_classification.labels(classification="OLD").inc()
        token_age_gating_enabled.set(0.0)
        oracle_child = sol_usd_oracle_confidence.labels(level="HIGH")
        oracle_child.set(1.0)
        sol_usd_oracle_price.set(123.45)

        text = generate_latest(registry).decode()

        assert metrics_base.init_metrics("token_age").enabled is False
        assert metrics_base.init_metrics("sol_usd_oracle").enabled is False
        assert sol_usd_oracle_confidence.labels(level="HIGH") is oracle_child
        assert "helios_token_age_" not in text
        assert "helios_sol_usd_oracle_" not in text

    _reset_metrics_base_state()
