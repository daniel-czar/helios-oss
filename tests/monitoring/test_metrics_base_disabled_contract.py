"""Regression tests for disabled-mode metrics factory truthfulness."""

from __future__ import annotations

from collections.abc import Callable
from unittest.mock import MagicMock

import pytest
from prometheus_client import CollectorRegistry, generate_latest

from helios.monitoring import metrics_base


def _reset_metrics_base_state() -> None:
    with metrics_base._factory_lock:
        metrics_base._factory_cache.clear()
        metrics_base._factory_conflicts_logged.clear()
    metrics_base._collectors_registered = False
    metrics_base._collectors_registered_by_registry.clear()


@pytest.fixture
def isolated_metrics_registry(monkeypatch: pytest.MonkeyPatch) -> CollectorRegistry:
    registry = CollectorRegistry()
    monkeypatch.setattr(metrics_base, "REGISTRY", registry)
    _reset_metrics_base_state()
    yield registry
    _reset_metrics_base_state()


def test_disabled_factory_uses_noop_metrics_and_reuses_labeled_children(
    isolated_metrics_registry: CollectorRegistry,
) -> None:
    factory = metrics_base.init_metrics("phase4", enabled=False)

    counter = factory.mk_counter(
        "events_total",
        "Disabled counter",
        labelnames=("reason",),
    )
    gauge = factory.mk_gauge(
        "state",
        "Disabled gauge",
        labelnames=("mode",),
    )
    histogram = factory.mk_histogram(
        "latency_seconds",
        "Disabled histogram",
        labelnames=("kind",),
        buckets=(0.1, 1.0),
    )

    counter_child = counter.labels(reason="noop")
    gauge_child = gauge.labels(mode="disabled")
    histogram_child = histogram.labels(kind="smoke")

    counter_child.inc()
    gauge_child.set(1.0)
    histogram_child.observe(0.25)

    assert factory.enabled is False
    assert counter.__class__.__name__ == "_NoOpCounter"
    assert gauge.__class__.__name__ == "_NoOpGauge"
    assert histogram.__class__.__name__ == "_NoOpHistogram"
    assert counter.labels(reason="noop") is counter_child
    assert gauge.labels(mode="disabled") is gauge_child
    assert histogram.labels(kind="smoke") is histogram_child
    assert generate_latest(isolated_metrics_registry).decode() == ""


def test_disabled_unlabeled_metrics_raise_on_labels_call(
    isolated_metrics_registry: CollectorRegistry,
) -> None:
    del isolated_metrics_registry

    factory = metrics_base.init_metrics("phase4", enabled=False)
    counter = factory.mk_counter("events_total", "Disabled counter without labels")

    with pytest.raises(ValueError, match="No label names were set"):
        counter.labels()


@pytest.mark.parametrize(
    ("constructor_name", "metric_getter", "operation", "expected_class"),
    [
        (
            "PromCounter",
            lambda factory: factory.mk_counter(
                "fallback_metric",
                "Counter fallback",
                labelnames=("mode",),
            ),
            lambda child: child.inc(),
            "_NoOpCounter",
        ),
        (
            "PromGauge",
            lambda factory: factory.mk_gauge(
                "fallback_metric",
                "Gauge fallback",
                labelnames=("mode",),
            ),
            lambda child: child.set(1.0),
            "_NoOpGauge",
        ),
        (
            "PromHistogram",
            lambda factory: factory.mk_histogram(
                "fallback_metric",
                "Histogram fallback",
                labelnames=("mode",),
                buckets=(0.1, 1.0),
            ),
            lambda child: child.observe(0.5),
            "_NoOpHistogram",
        ),
    ],
)
def test_real_metric_creation_failure_falls_back_to_noop_metrics(
    monkeypatch: pytest.MonkeyPatch,
    isolated_metrics_registry: CollectorRegistry,
    constructor_name: str,
    metric_getter: Callable[[metrics_base.MetricsFactory], object],
    operation: Callable[[object], None],
    expected_class: str,
) -> None:
    monkeypatch.setattr(
        metrics_base,
        constructor_name,
        MagicMock(side_effect=RuntimeError("registry broken")),
    )
    warning = MagicMock()
    monkeypatch.setattr(metrics_base.logger, "warning", warning)

    factory = metrics_base.init_metrics("phase4", enabled=True)
    metric = metric_getter(factory)
    child = metric.labels(mode="fallback")
    operation(child)

    text = generate_latest(isolated_metrics_registry).decode()

    assert metric.__class__.__name__ == expected_class
    assert metric.labels(mode="fallback") is child
    assert "helios_phase4_fallback_metric" not in text
    warning.assert_called_once()


def test_first_explicit_mode_wins_and_logs_conflict_once(
    monkeypatch: pytest.MonkeyPatch,
    isolated_metrics_registry: CollectorRegistry,
) -> None:
    warning = MagicMock()
    monkeypatch.setattr(metrics_base.logger, "warning", warning)

    factory_one = metrics_base.init_metrics("phase4", enabled=False)
    factory_two = metrics_base.init_metrics("phase4", enabled=True)
    factory_three = metrics_base.init_metrics("phase4", enabled=True)

    metric = factory_two.mk_counter(
        "events_total",
        "Should stay disabled",
        labelnames=("mode",),
    )
    metric.labels(mode="still_disabled").inc()

    assert factory_one is factory_two is factory_three
    assert factory_one.enabled is False
    assert generate_latest(isolated_metrics_registry).decode() == ""
    warning.assert_called_once()
