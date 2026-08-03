"""
Unit tests for `helios.trading.jito.metrics` defensive helpers.

These helpers must never raise, even if the underlying prometheus metric objects
are misconfigured or unavailable.
"""

from __future__ import annotations

from unittest.mock import MagicMock
from unittest.mock import patch

from prometheus_client import CollectorRegistry, generate_latest

from helios.monitoring import metrics_base
from helios.trading.jito.metrics import (
    _safe_inc,
    _safe_label,
    _safe_observe,
    _safe_set,
    c_jito_circuit_breaker_trips_total,
    c_jito_submissions_total,
    g_jito_circuit_breaker_state,
    h_jito_submission_duration_seconds,
)


def _reset_metrics_base_state() -> None:
    with metrics_base._factory_lock:
        metrics_base._factory_cache.clear()
        metrics_base._factory_conflicts_logged.clear()
    metrics_base._collectors_registered = False
    metrics_base._collectors_registered_by_registry.clear()


class TestSafeHelpers:
    def test_safe_label_returns_labeled_metric_when_supported(self):
        """Uses .labels() when available."""
        metric = MagicMock()
        labeled = MagicMock()
        metric.labels.return_value = labeled

        result = _safe_label(metric, status="success")

        assert result is labeled
        metric.labels.assert_called_once_with(status="success")

    def test_safe_label_returns_original_metric_on_label_error(self):
        """Returns original metric when .labels() raises."""
        metric = MagicMock()
        metric.labels.side_effect = RuntimeError("bad labels")

        result = _safe_label(metric, status="success")

        assert result is metric

    def test_safe_observe_never_raises(self):
        """Swallows observe errors."""
        metric = MagicMock()
        metric.observe.side_effect = RuntimeError("observe down")
        _safe_observe(metric, 1.23)

    def test_safe_inc_never_raises(self):
        """Swallows inc errors."""
        metric = MagicMock()
        metric.inc.side_effect = RuntimeError("inc down")
        _safe_inc(metric, 2.0)

    def test_safe_set_never_raises(self):
        """Swallows set errors."""
        metric = MagicMock()
        metric.set.side_effect = RuntimeError("set down")
        _safe_set(metric, 1.0)

    def test_lazy_metrics_stay_unexported_when_jito_metrics_disabled(self):
        """Disabled bootstrap keeps Jito lazy handles truthful and allocation-free."""
        registry = CollectorRegistry()

        with patch("helios.monitoring.metrics_base.REGISTRY", new=registry):
            _reset_metrics_base_state()
            metrics_base.init_metrics("jito", enabled=False)

            labeled = _safe_label(c_jito_submissions_total, status="success")
            _safe_inc(labeled)
            _safe_inc(c_jito_circuit_breaker_trips_total)
            _safe_set(g_jito_circuit_breaker_state, 1.0)
            _safe_observe(h_jito_submission_duration_seconds, 0.25)

            assert _safe_label(c_jito_submissions_total, status="success") is labeled
            assert generate_latest(registry).decode() == ""

        _reset_metrics_base_state()

    def test_lazy_metrics_export_when_jito_metrics_enabled(self):
        """Enabled bootstrap exposes Jito lazy metrics through the registry."""
        registry = CollectorRegistry()

        with patch("helios.monitoring.metrics_base.REGISTRY", new=registry):
            _reset_metrics_base_state()
            metrics_base.init_metrics("jito", enabled=True)

            labeled = _safe_label(c_jito_submissions_total, status="success")
            _safe_inc(labeled)
            _safe_inc(c_jito_circuit_breaker_trips_total)
            _safe_set(g_jito_circuit_breaker_state, 1.0)
            _safe_observe(h_jito_submission_duration_seconds, 0.25)

            text = generate_latest(registry).decode()

            assert _safe_label(c_jito_submissions_total, status="success") is labeled
            assert 'helios_jito_submissions_total{status="success"} 1.0' in text
            assert "helios_jito_circuit_breaker_trips_total 1.0" in text
            assert "helios_jito_circuit_breaker_state 1.0" in text
            assert "helios_jito_submission_duration_seconds_count 1.0" in text

        _reset_metrics_base_state()
