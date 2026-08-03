from __future__ import annotations

from dataclasses import dataclass
from unittest.mock import create_autospec

from helios.monitoring.metrics_base import MetricsFactory
from helios.monitoring.metrics_ws import WebSocketMetrics


class _DummyGauge:
    def __init__(self) -> None:
        self.value: float | None = None

    def set(self, value: float) -> None:
        self.value = float(value)


@dataclass(frozen=True)
class _LabelSetCall:
    label: str
    value: float


class _LabelChild:
    def __init__(self, label: str, calls: list[_LabelSetCall]) -> None:
        self._label = label
        self._calls = calls

    def set(self, value: float) -> None:
        self._calls.append(_LabelSetCall(self._label, float(value)))


class _LabeledGauge:
    def __init__(self) -> None:
        self.calls: list[_LabelSetCall] = []

    def labels(self, **labels: str) -> _LabelChild:
        assert len(labels) == 1
        return _LabelChild(next(iter(labels.values())), self.calls)


class _FailingLabelChild:
    def set(self, value: float) -> None:
        raise RuntimeError("label set failed")


class _PartiallyFailingLabeledGauge(_LabeledGauge):
    def labels(self, **labels: str) -> _LabelChild | _FailingLabelChild:
        assert len(labels) == 1
        label = next(iter(labels.values()))
        if label == "connected":
            return _FailingLabelChild()
        return _LabelChild(label, self.calls)


class _DummyCounter:
    def __init__(self) -> None:
        self.count = 0

    def inc(self, value: int = 1) -> None:
        self.count += int(value)


class _DummyHistogram:
    def __init__(self) -> None:
        self.last_observed: float | None = None

    def observe(self, value: float) -> None:
        self.last_observed = float(value)


class _LabeledCounterChild:
    def __init__(self, label: str, calls: list[_LabelSetCall]) -> None:
        self._label = label
        self._calls = calls

    def inc(self, value: int = 1) -> None:
        self._calls.append(_LabelSetCall(self._label, float(value)))


class _LabeledCounter:
    def __init__(self) -> None:
        self.calls: list[_LabelSetCall] = []

    def labels(self, **labels: str) -> _LabeledCounterChild:
        assert len(labels) == 1
        return _LabeledCounterChild(next(iter(labels.values())), self.calls)


class TestWebSocketMetrics:
    def test_set_state_uses_labeled_one_hot_gauge(self) -> None:
        """`set_state` exports the honest labeled one-hot connection-state gauge."""
        factory = create_autospec(MetricsFactory, instance=True, spec_set=True)
        factory.mk_gauge.side_effect = lambda name, doc, labelnames=(): (
            _LabeledGauge() if labelnames else _DummyGauge()
        )
        factory.mk_counter.side_effect = lambda name, doc, labelnames=(): (
            _LabeledCounter() if labelnames else _DummyCounter()
        )
        factory.mk_histogram.side_effect = lambda name, doc, **kwargs: _DummyHistogram()

        metrics = WebSocketMetrics(factory)

        metrics.set_state("connected")
        assert metrics.g_connection_state.calls == [
            _LabelSetCall("connecting", 0.0),
            _LabelSetCall("connected", 1.0),
            _LabelSetCall("reconnecting", 0.0),
            _LabelSetCall("disconnected", 0.0),
        ]

        metrics.g_connection_state.calls.clear()
        metrics.set_state("unknown")

        assert metrics.g_connection_state.calls == [
            _LabelSetCall("connecting", 0.0),
            _LabelSetCall("connected", 0.0),
            _LabelSetCall("reconnecting", 0.0),
            _LabelSetCall("disconnected", 1.0),
        ]

    def test_set_state_label_failure_does_not_skip_remaining_states(self) -> None:
        """One bad label child should not prevent remaining one-hot writes."""
        factory = create_autospec(MetricsFactory, instance=True, spec_set=True)
        factory.mk_gauge.side_effect = lambda name, doc, labelnames=(): (
            _PartiallyFailingLabeledGauge() if labelnames else _DummyGauge()
        )
        factory.mk_counter.side_effect = lambda name, doc, labelnames=(): (
            _LabeledCounter() if labelnames else _DummyCounter()
        )
        factory.mk_histogram.side_effect = lambda name, doc, **kwargs: _DummyHistogram()

        metrics = WebSocketMetrics(factory)

        metrics.set_state("reconnecting")

        assert metrics.g_connection_state.calls == [
            _LabelSetCall("connecting", 0.0),
            _LabelSetCall("reconnecting", 1.0),
            _LabelSetCall("disconnected", 0.0),
        ]

    def test_mux_metrics_are_constructed(self) -> None:
        """Mux-specific low-cardinality metrics are available for PR 1B wiring."""
        factory = create_autospec(MetricsFactory, instance=True, spec_set=True)
        factory.mk_gauge.side_effect = lambda name, doc, labelnames=(): (
            _LabeledGauge() if labelnames else _DummyGauge()
        )
        factory.mk_counter.side_effect = lambda name, doc, labelnames=(): (
            _LabeledCounter() if labelnames else _DummyCounter()
        )
        factory.mk_histogram.side_effect = lambda name, doc, **kwargs: _DummyHistogram()

        metrics = WebSocketMetrics(factory)

        metrics.g_mux_logical_subscriptions_active.set(3)
        metrics.g_mux_physical_log_subscriptions_active.set(2)
        metrics.g_mux_shards_configured.set(2)
        metrics.g_mux_shard_physical_log_subscriptions_active.labels(shard="0").set(1)
        metrics.c_mux_shard_capacity_rejections_total.labels(shard="1").inc()
        metrics.c_mux_callback_errors_total.inc()
        metrics.h_mux_fanout_subscribers.observe(4)

        assert metrics.g_mux_logical_subscriptions_active.value == 3.0
        assert metrics.g_mux_physical_log_subscriptions_active.value == 2.0
        assert metrics.g_mux_shards_configured.value == 2.0
        assert metrics.g_mux_shard_physical_log_subscriptions_active.calls == [
            _LabelSetCall("0", 1.0)
        ]
        assert metrics.c_mux_shard_capacity_rejections_total.calls == [
            _LabelSetCall("1", 1.0)
        ]
        assert metrics.c_mux_callback_errors_total.count == 1
        assert metrics.h_mux_fanout_subscribers.last_observed == 4.0
