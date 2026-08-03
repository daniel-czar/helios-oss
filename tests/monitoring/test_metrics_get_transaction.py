from __future__ import annotations

from dataclasses import dataclass
from unittest.mock import create_autospec

from helios.monitoring.metrics_base import MetricsFactory
from helios.monitoring.metrics_get_transaction import SharedGetTransactionMetrics


class _DummyGauge:
    def __init__(self) -> None:
        self.value: float | None = None

    def set(self, value: float) -> None:
        self.value = float(value)


@dataclass(frozen=True)
class _CounterCall:
    value: float


class _DummyCounter:
    def __init__(self) -> None:
        self.calls: list[_CounterCall] = []

    def inc(self, value: int = 1) -> None:
        self.calls.append(_CounterCall(float(value)))


class TestSharedGetTransactionMetrics:
    def test_metrics_are_constructed_with_low_cardinality_shape(self) -> None:
        factory = create_autospec(MetricsFactory, instance=True, spec_set=True)
        factory.mk_gauge.side_effect = lambda name, doc, labelnames=(): _DummyGauge()
        factory.mk_counter.side_effect = (
            lambda name, doc, labelnames=(): _DummyCounter()
        )

        metrics = SharedGetTransactionMetrics(factory)

        metrics.c_cache_hits_total.inc()
        metrics.c_coalesced_waits_total.inc()
        metrics.c_network_misses_total.inc()
        metrics.c_fallback_retries_total.inc()
        metrics.c_errors_total.inc()
        metrics.g_inflight_requests_active.set(2)
        metrics.g_cache_entries_active.set(4)

        assert metrics.c_cache_hits_total.calls == [_CounterCall(1.0)]
        assert metrics.c_coalesced_waits_total.calls == [_CounterCall(1.0)]
        assert metrics.c_network_misses_total.calls == [_CounterCall(1.0)]
        assert metrics.c_fallback_retries_total.calls == [_CounterCall(1.0)]
        assert metrics.c_errors_total.calls == [_CounterCall(1.0)]
        assert metrics.g_inflight_requests_active.value == 2.0
        assert metrics.g_cache_entries_active.value == 4.0
