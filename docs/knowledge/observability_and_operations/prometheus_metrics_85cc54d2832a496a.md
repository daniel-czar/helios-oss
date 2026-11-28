---
id: 85cc54d2832a496a
alias: "follow segment page owner mimic swallow"
kind: kb
title: "Prometheus Metrics in Helios — Patterns, Wiring, and Best Practices"
created: 2025-11-18
updated: 2026-11-28
domain: technical
subsystem: observability_and_operations
doc_role: concept
canon_status: current
summary: "Current Helios Prometheus metrics contract, truthful METRICS_ENABLED semantics, and safe instrumentation patterns."
tags: [prometheus, metrics, observability, instrumentation]
projects: [project_helios]
code_paths:
  - helios/monitoring/
---

# Prometheus metrics

Helios services expose Prometheus metrics through one shared seam. This page
is the reference for wiring metrics into a new or existing service: how
`METRICS_ENABLED` behaves, how to name and label metrics, how heartbeats
interact with Prometheus counters, and where to instrument latency.

It covers Trading, Prediction and the RPC pipeline, plus historical backfill
when it runs as an offline process: Python `prometheus_client` usage through
shared helpers, each service's FastAPI `/metrics` endpoint, and the
configuration flags and ports. Out of scope: full tracing (OTel), and
high-cardinality per-pool metrics, which are kept in the database only.
Pushgateway support was not required initially; it can be added for RPC
worker mode if web exposure is not viable.

## Conventions

- **Names:** `helios_<service>_<metric>`, in snake_case. Example:
  `helios_trading_buys_executed_total`.
- **Labels:** low cardinality only (≤~10 bounded values). Map dynamic values
  such as error codes to a bounded set; never use dynamic IDs or per-pool
  labels.
- **Counters** are cumulative and never reset on heartbeat (R1). Gauges hold
  an instantaneous value; histograms count observations into buckets.
- **Heartbeats** use the dual-dict pattern: interval counts are kept
  separately in `_interval_counters`, reset after each heartbeat is sent, and
  never touch the Prometheus counters.
- **Histogram buckets** are conservative. Defaults versus RPC:
  - `DEFAULT_BUCKETS = [0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 5]`
  - `RPC_BUCKETS = [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2]`

## The shared seam

The shared base is `helios/monitoring/metrics_base.py`:

- `init_metrics(service, enabled=None) -> MetricsFactory` returns a
  mode-aware factory for namespaced metrics. The first factory created for a
  service namespace wins, so owners should pass an explicit mode before
  downstream lazy or global metric handles resolve.
- Enabled factories register the default collectors (`ProcessCollector`,
  `GCCollector` and, behind a guard, `PlatformCollector`: CPU, memory, GC and
  platform) once per process, so `init_metrics` handles collector
  registration. They return live objects in the global per-process
  registry, `prometheus_client.REGISTRY`.
- Disabled factories never register collectors and return no-op metric
  primitives that preserve `.inc(...)`, `.set(...)`, `.observe(...)` and
  `.labels(...)`.
- Metric creation failures degrade to no-op metrics at the factory seam
  instead of poisoning business or runtime startup.
- Import-time and global metric families should use `define_counter`,
  `define_gauge` and `define_histogram`, so they resolve lazily against the
  owning service's mode.
- `render_metrics_response(enabled=...)` is the shared HTTP exporter helper.
  Disabled mode returns exactly `# metrics disabled\n` with
  `CONTENT_TYPE_LATEST` and skips registry generation, so it never calls
  `generate_latest(REGISTRY)`.

## METRICS_ENABLED

`METRICS_ENABLED` defaults to true, and the normal production posture is
`METRICS_ENABLED=true`. `METRICS_ENABLED=false` is a deliberate
observability-disable mode, not a service shutdown switch; use it to disable
metrics in development. It means no live metric registration, no effective
metric updates and no live business metrics exposition. Service `/metrics`
listeners stay bound where present and return the disabled exposition
contract. Business and runtime paths must continue to run. Backfill has no
HTTP exporter, but its `backfill` namespace uses the same no-op registration
and update semantics.

This seam replaced two earlier designs. Trading first used a manual text
exporter and reset counters on heartbeat, while Prediction and RPC had no
`/metrics`. In an intermediate state, `METRICS_ENABLED=false` mostly changed
the HTTP presentation while metric factories still registered and updated
live series.

## Per-service wiring

| Service | Metrics | `/metrics` route |
| :-- | :-- | :-- |
| Trading | `helios/trading/metrics.py`: `_interval_counters` plus Prometheus counters, error-label normalization, executor latency histograms (`executor_latency_seconds{op}`), and current-state gauges such as `realized_pnl_usd` and `portfolio_open_positions_count` | `helios/trading/http_server.py` |
| Prediction | `helios/prediction/metrics.py`: `_interval_counters`, frontier, exit and error counters, latency histogram (`latency_seconds{kind}`) | `helios/prediction/http_server.py` |
| RPC pipeline | Central per-method request latency in `helios/monitoring/metrics_rpc.py`, observed by `helios/providers/rpc_client.py`; pipeline metrics (snapshots_success/error, slot_lag, monitored_pools, cycle_duration_seconds) created by the stages in `helios/orchestrator/pipeline/stages/` and by `helios/orchestrator/pipeline/cycle_pipeline.py` | `helios/orchestrator/http_server.py` |

Each `/metrics` route is a sync route that uses the shared enabled/disabled
renderer. Instrument RPC latency centrally in `RpcClient._rpc` (already
wired); add methods to its allowlist only if truly needed.

Backfill passes the mode explicitly. The CLI owner, `helios/backfill/main.py`,
passes the active `METRICS_ENABLED` mode into the orchestrator; private
backfill drivers construct `AppConfig` and pass `config.METRICS_ENABLED` into
the same orchestrator seam; and the validation harness,
`helios/validation/harness.py`, passes its `AppConfig.METRICS_ENABLED` mode
into backfill runs. `helios/backfill/orchestrator.py` constructs the
`backfill` namespace with that explicit mode and otherwise writes metrics
unconditionally through the seam.

## Configuration

Flags and ports are defined in `helios/config.py`; a local `.env` includes
the same section when present: `METRICS_ENABLED` (default true),
`METRICS_HTTP_HOST`, `METRICS_HTTP_PORT`, and the per-service overrides
`TRADING_METRICS_HTTP_PORT`, `PREDICTION_METRICS_HTTP_PORT` and
`RPC_METRICS_HTTP_PORT`.

## Examples

Add a new counter in Trading:

```python
factory = init_metrics("trading", enabled=config.METRICS_ENABLED)
cnt = factory.mk_counter("orders_repriced_total", "Orders repriced due to volatility")
# increment when applicable
cnt.inc()
```

Add a labeled counter with a bounded enum:

```python
cnt_err = factory.mk_counter("executor_errors_total", "Executor errors", labelnames=("type",))
kind = normalize(error)  # map dynamic to bounded set
cnt_err.labels(type=kind).inc()
```

Instrument latency in the executor:

```python
t0 = time.perf_counter()
# ... do op ...
metrics.h_executor_latency.labels(op="buy").observe(max(0.0, time.perf_counter()-t0))
```

Expose `/metrics` in a new service (sync route):

```python
from fastapi import FastAPI
from helios.monitoring.metrics_base import render_metrics_response
app = FastAPI()
@app.get("/metrics")
def metrics():
    return render_metrics_response(enabled=config.METRICS_ENABLED)
```

## Pitfalls

- Do not add scattered `if config.METRICS_ENABLED` branches through business
  logic. Pass the mode at the owner or bootstrap seam and write metrics
  unconditionally through the factory.
- Ensure `/metrics` returns `CONTENT_TYPE_LATEST`; disabled mode should
  return exactly `# metrics disabled\n` and should not call
  `generate_latest(REGISTRY)`.
- Local port conflicts: use the per-service overrides (9000/9001/9002) when
  you run several services.
- Tests that run in process share the registry. Read it through
  `generate_latest(REGISTRY)` and assert deltas rather than exact totals.
  You do not need REGISTRY.clear(); use the shared factory.

## References

The specifications, ADRs and implementation plan are not distributed.
