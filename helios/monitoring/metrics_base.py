"""Base Prometheus metrics infrastructure with truthful enabled/disabled seams."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from threading import Lock
from typing import Protocol, TypeAlias

from fastapi import Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    REGISTRY,
    GCCollector,
    Counter as PromCounter,
    Gauge as PromGauge,
    Histogram as PromHistogram,
    ProcessCollector,
    generate_latest,
)
from prometheus_client.registry import CollectorRegistry

# Optional PlatformCollector (prometheus_client >= 0.17.0)
try:  # pragma: no cover - version dependent
    from prometheus_client import PlatformCollector

    _HAS_PLATFORM = True
except Exception:  # pragma: no cover
    PlatformCollector = None
    _HAS_PLATFORM = False

logger = logging.getLogger(__name__)


DEFAULT_BUCKETS: tuple[float, ...] = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 5)
RPC_BUCKETS: tuple[float, ...] = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2)

LabelTuple: TypeAlias = tuple[tuple[str, str], ...]


class CounterChildProtocol(Protocol):
    """Minimal child contract needed by counter call sites."""

    def inc(self, amount: float = 1.0) -> None:
        """Increment the counter."""


class CounterMetricProtocol(CounterChildProtocol, Protocol):
    """Counter contract used by factory-backed code."""

    _labelnames: tuple[str, ...]

    def labels(
        self, *labelvalues: object, **labelkwargs: object
    ) -> CounterChildProtocol:
        """Return the labeled child."""


class GaugeChildProtocol(Protocol):
    """Minimal child contract needed by gauge call sites."""

    def set(self, value: float) -> None:
        """Set the gauge value."""

    def inc(self, amount: float = 1.0) -> None:
        """Increment the gauge value."""


class GaugeMetricProtocol(GaugeChildProtocol, Protocol):
    """Gauge contract used by factory-backed code."""

    _labelnames: tuple[str, ...]

    def labels(self, *labelvalues: object, **labelkwargs: object) -> GaugeChildProtocol:
        """Return the labeled child."""


class HistogramChildProtocol(Protocol):
    """Minimal child contract needed by histogram call sites."""

    def observe(self, value: float) -> None:
        """Observe a histogram sample."""


class HistogramMetricProtocol(HistogramChildProtocol, Protocol):
    """Histogram contract used by factory-backed code."""

    _labelnames: tuple[str, ...]

    def labels(
        self, *labelvalues: object, **labelkwargs: object
    ) -> HistogramChildProtocol:
        """Return the labeled child."""


_collectors_registered = False
_collectors_registered_by_registry: set[int] = set()
_collectors_lock = Lock()
_factory_lock = Lock()
_factory_cache: dict[tuple[int, str], "MetricsFactory"] = {}
_factory_conflicts_logged: set[tuple[int, str]] = set()


def _log_warning_best_effort(message: str, *args: object) -> None:
    try:
        logger.warning(message, *args)
    except Exception:
        pass


def _normalize_label_key(
    labelnames: tuple[str, ...],
    labelvalues: tuple[object, ...],
    labelkwargs: dict[str, object],
) -> LabelTuple:
    if not labelnames:
        raise ValueError("No label names were set when constructing metric")
    if labelvalues and labelkwargs:
        raise ValueError("Cannot mix positional and keyword labels")
    if labelvalues:
        if len(labelvalues) != len(labelnames):
            raise ValueError("Incorrect label count")
        return tuple(
            (label_name, str(label_value))
            for label_name, label_value in zip(labelnames, labelvalues, strict=True)
        )
    if set(labelkwargs) != set(labelnames):
        raise ValueError("Incorrect label names")
    return tuple(
        (label_name, str(labelkwargs[label_name])) for label_name in labelnames
    )


class _NoOpMetricChild:
    """Child metric that silently absorbs all writes."""

    def inc(self, amount: float = 1.0) -> None:
        del amount

    def set(self, value: float) -> None:
        del value

    def observe(self, value: float) -> None:
        del value


class _NoOpMetricBase:
    """Base class for inert metrics that preserve label semantics."""

    def __init__(self, labelnames: Iterable[str] = ()) -> None:
        self._labelnames: tuple[str, ...] = tuple(labelnames) or tuple()
        self._children: dict[LabelTuple, _NoOpMetricChild] = {}

    def labels(self, *labelvalues: object, **labelkwargs: object) -> _NoOpMetricChild:
        key = _normalize_label_key(self._labelnames, labelvalues, labelkwargs)
        child = self._children.get(key)
        if child is None:
            child = _NoOpMetricChild()
            self._children[key] = child
        return child


class _NoOpCounter(_NoOpMetricBase):
    """Inert counter preserving Prometheus-like labels behavior."""

    def inc(self, amount: float = 1.0) -> None:
        del amount


class _NoOpGauge(_NoOpMetricBase):
    """Inert gauge preserving Prometheus-like labels behavior."""

    def inc(self, amount: float = 1.0) -> None:
        del amount

    def set(self, value: float) -> None:
        del value


class _NoOpHistogram(_NoOpMetricBase):
    """Inert histogram preserving Prometheus-like labels behavior."""

    def observe(self, value: float) -> None:
        del value


def _register_standard_collector(
    collector_factory: Callable[..., object],
    collector_name: str,
    *,
    registry: CollectorRegistry | None = None,
) -> None:
    registry_to_use = REGISTRY if registry is None else registry
    try:
        collector_factory(registry=registry_to_use)
    except ValueError as exc:
        if "Duplicated timeseries in CollectorRegistry" in str(exc):
            return
        _log_warning_best_effort("Failed to register %s: %s", collector_name, exc)
    except Exception as exc:
        _log_warning_best_effort("Failed to register %s: %s", collector_name, exc)


def _ensure_standard_collectors(registry: CollectorRegistry | None = None) -> None:
    global _collectors_registered
    registry_to_use = REGISTRY if registry is None else registry
    registry_key = id(registry_to_use)
    if registry_key in _collectors_registered_by_registry:
        return
    with _collectors_lock:
        if registry_key in _collectors_registered_by_registry:
            return
        _register_standard_collector(
            ProcessCollector,
            "ProcessCollector",
            registry=registry_to_use,
        )
        _register_standard_collector(
            GCCollector,
            "GCCollector",
            registry=registry_to_use,
        )
        if _HAS_PLATFORM and PlatformCollector is not None:
            _register_standard_collector(
                PlatformCollector,
                "PlatformCollector",
                registry=registry_to_use,
            )
        _collectors_registered_by_registry.add(registry_key)
        _collectors_registered = bool(_collectors_registered_by_registry)


class _LazyCounter:
    """Counter handle that resolves against the active factory on each use."""

    def __init__(
        self,
        service: str,
        name: str,
        doc: str,
        labelnames: Iterable[str] = (),
    ) -> None:
        self._service = service
        self._name = name
        self._doc = doc
        self._labelnames: tuple[str, ...] = tuple(labelnames) or tuple()

    def _resolve(self) -> CounterMetricProtocol:
        factory = init_metrics(self._service)
        return factory.mk_counter(self._name, self._doc, labelnames=self._labelnames)

    def labels(
        self, *labelvalues: object, **labelkwargs: object
    ) -> CounterChildProtocol:
        return self._resolve().labels(*labelvalues, **labelkwargs)

    def inc(self, amount: float = 1.0) -> None:
        self._resolve().inc(amount)


class _LazyGauge:
    """Gauge handle that resolves against the active factory on each use."""

    def __init__(
        self,
        service: str,
        name: str,
        doc: str,
        labelnames: Iterable[str] = (),
    ) -> None:
        self._service = service
        self._name = name
        self._doc = doc
        self._labelnames: tuple[str, ...] = tuple(labelnames) or tuple()

    def _resolve(self) -> GaugeMetricProtocol:
        factory = init_metrics(self._service)
        return factory.mk_gauge(self._name, self._doc, labelnames=self._labelnames)

    def labels(self, *labelvalues: object, **labelkwargs: object) -> GaugeChildProtocol:
        return self._resolve().labels(*labelvalues, **labelkwargs)

    def inc(self, amount: float = 1.0) -> None:
        self._resolve().inc(amount)

    def set(self, value: float) -> None:
        self._resolve().set(value)


class _LazyHistogram:
    """Histogram handle that resolves against the active factory on each use."""

    def __init__(
        self,
        service: str,
        name: str,
        doc: str,
        *,
        buckets: Iterable[float] | None = None,
        labelnames: Iterable[str] = (),
    ) -> None:
        self._service = service
        self._name = name
        self._doc = doc
        self._buckets = tuple(buckets) if buckets is not None else None
        self._labelnames: tuple[str, ...] = tuple(labelnames) or tuple()

    def _resolve(self) -> HistogramMetricProtocol:
        factory = init_metrics(self._service)
        return factory.mk_histogram(
            self._name,
            self._doc,
            buckets=self._buckets,
            labelnames=self._labelnames,
        )

    def labels(
        self, *labelvalues: object, **labelkwargs: object
    ) -> HistogramChildProtocol:
        return self._resolve().labels(*labelvalues, **labelkwargs)

    def observe(self, value: float) -> None:
        self._resolve().observe(value)


class MetricsFactory:
    """Factory bound to a service namespace that caches metric instances."""

    def __init__(
        self,
        service: str,
        registry: CollectorRegistry,
        *,
        enabled: bool,
    ) -> None:
        self._service = service.strip().lower()
        self._registry = registry
        self._enabled = enabled
        self._counters: dict[tuple[str, tuple[str, ...]], CounterMetricProtocol] = {}
        self._gauges: dict[tuple[str, tuple[str, ...]], GaugeMetricProtocol] = {}
        self._hists: dict[tuple[str, tuple[str, ...]], HistogramMetricProtocol] = {}

    @property
    def enabled(self) -> bool:
        return self._enabled

    def _pref(self, name: str) -> str:
        normalized = name.strip().lower()
        if not normalized.startswith("helios_"):
            return f"helios_{self._service}_{normalized}"
        return normalized

    def mk_counter(
        self, name: str, doc: str, labelnames: Iterable[str] = ()
    ) -> CounterMetricProtocol:
        key = (self._pref(name), tuple(labelnames) or tuple())
        cached = self._counters.get(key)
        if cached is not None:
            return cached
        if not self._enabled:
            metric: CounterMetricProtocol = _NoOpCounter(key[1])
            self._counters[key] = metric
            return metric
        try:
            metric = PromCounter(
                key[0], doc, labelnames=key[1], registry=self._registry
            )
        except Exception as exc:
            _log_warning_best_effort("Failed to create counter %s: %s", key[0], exc)
            metric = _NoOpCounter(key[1])
        self._counters[key] = metric
        return metric

    def mk_gauge(
        self, name: str, doc: str, labelnames: Iterable[str] = ()
    ) -> GaugeMetricProtocol:
        key = (self._pref(name), tuple(labelnames) or tuple())
        cached = self._gauges.get(key)
        if cached is not None:
            return cached
        if not self._enabled:
            metric: GaugeMetricProtocol = _NoOpGauge(key[1])
            self._gauges[key] = metric
            return metric
        try:
            metric = PromGauge(key[0], doc, labelnames=key[1], registry=self._registry)
        except Exception as exc:
            _log_warning_best_effort("Failed to create gauge %s: %s", key[0], exc)
            metric = _NoOpGauge(key[1])
        self._gauges[key] = metric
        return metric

    def mk_histogram(
        self,
        name: str,
        doc: str,
        *,
        buckets: Iterable[float] | None = None,
        labelnames: Iterable[str] = (),
    ) -> HistogramMetricProtocol:
        key = (self._pref(name), tuple(labelnames) or tuple())
        cached = self._hists.get(key)
        if cached is not None:
            return cached
        if not self._enabled:
            metric: HistogramMetricProtocol = _NoOpHistogram(key[1])
            self._hists[key] = metric
            return metric
        try:
            metric = PromHistogram(
                key[0],
                doc,
                buckets=tuple(buckets) if buckets is not None else DEFAULT_BUCKETS,
                labelnames=key[1],
                registry=self._registry,
            )
        except Exception as exc:
            _log_warning_best_effort("Failed to create histogram %s: %s", key[0], exc)
            metric = _NoOpHistogram(key[1])
        self._hists[key] = metric
        return metric


def init_metrics(service_name: str, enabled: bool | None = None) -> MetricsFactory:
    """Return a process-local metrics factory for the requested service."""
    normalized_service = service_name.strip().lower()
    cache_key = (id(REGISTRY), normalized_service)
    resolved_enabled = True if enabled is None else bool(enabled)

    with _factory_lock:
        factory = _factory_cache.get(cache_key)
        if factory is None:
            factory = MetricsFactory(
                normalized_service,
                REGISTRY,
                enabled=resolved_enabled,
            )
            _factory_cache[cache_key] = factory
        elif enabled is not None and factory.enabled != resolved_enabled:
            if cache_key not in _factory_conflicts_logged:
                _log_warning_best_effort(
                    "Conflicting metrics mode requested for %s: keeping enabled=%s and ignoring enabled=%s",
                    normalized_service,
                    factory.enabled,
                    resolved_enabled,
                )
                _factory_conflicts_logged.add(cache_key)

    if factory.enabled:
        _ensure_standard_collectors(factory._registry)

    return factory


def define_counter(
    service: str,
    name: str,
    doc: str,
    labelnames: Iterable[str] = (),
) -> CounterMetricProtocol:
    """Create a lazy counter definition for import-time global modules."""
    return _LazyCounter(service, name, doc, labelnames=labelnames)


def define_gauge(
    service: str,
    name: str,
    doc: str,
    labelnames: Iterable[str] = (),
) -> GaugeMetricProtocol:
    """Create a lazy gauge definition for import-time global modules."""
    return _LazyGauge(service, name, doc, labelnames=labelnames)


def define_histogram(
    service: str,
    name: str,
    doc: str,
    *,
    buckets: Iterable[float] | None = None,
    labelnames: Iterable[str] = (),
) -> HistogramMetricProtocol:
    """Create a lazy histogram definition for import-time global modules."""
    return _LazyHistogram(
        service,
        name,
        doc,
        buckets=buckets,
        labelnames=labelnames,
    )


def render_metrics_response(
    *,
    enabled: bool,
    registry: CollectorRegistry | None = None,
) -> Response:
    """Render the shared metrics HTTP response for live services."""
    if not enabled:
        return Response(content=b"# metrics disabled\n", media_type=CONTENT_TYPE_LATEST)

    registry_to_use = REGISTRY if registry is None else registry
    try:
        data = generate_latest(registry_to_use)
        return Response(content=data, media_type=CONTENT_TYPE_LATEST)
    except Exception as exc:  # pragma: no cover - defensive
        try:
            logger.error("metrics generation failed: %s", exc, exc_info=True)
        except Exception:
            pass
        return Response(
            content=f"# Error generating metrics: {exc}\n".encode(),
            media_type="text/plain; charset=utf-8",
        )


def mount_metrics_endpoint(app, enabled: bool = True) -> None:
    """Attach a sync /metrics route to a FastAPI app."""

    @app.get("/metrics")
    def _metrics_route():
        return render_metrics_response(enabled=enabled)
