---
id: 85cc54d2832a496a
alias: "follow segment page owner mimic swallow"
kind: kb
title: "Prometheus Metrics in Helios — Patterns, Wiring, and Best Practices"
created: 2025-11-18
updated: 2026-08-03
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

# Knowledge Base - Prometheus Metrics in Helios

## 0. Overview

Summary:
This KB explains how Helios services expose Prometheus metrics, how `METRICS_ENABLED` behaves, how to add new metrics safely (naming, labels, histograms), how heartbeats interact with Prom counters, and where to instrument latencies. It is the SSOT for wiring metrics in new or existing services.

Scope:
- Trading, Prediction, RPC pipeline.
- Historical backfill, when it is run as an offline process.
- Python `prometheus_client` usage via shared helpers.
- FastAPI `/metrics` endpoints per service.
- Configuration/environment flags and ports.

Non‑goals:
- Full tracing/OTel.
- High‑cardinality per‑pool metrics (kept in DB only).

---

## 1. Definitions & Terminology
- REGISTRY — Global Prometheus registry (prometheus_client.REGISTRY) that holds metrics per process.
- ProcessCollector/GCCollector/PlatformCollector — Default collectors (CPU/memory/GC/platform) registered once per process.
- Counter/Gauge/Histogram — Monotonic counter, instantaneous value, and distribution buckets, respectively.
- Dual‑dict heartbeat — Pattern where interval counters are tracked separately from Prom counters to avoid resets.
- Disabled metrics seam — `METRICS_ENABLED=false` means no live metric registration, no effective metric updates, and no live business metrics exposition. Business/runtime paths must continue to run.

---

## 2. Background & Context
- Prior state: Trading used a manual text exporter and reset counters on heartbeat; Prediction/RPC had no `/metrics`.
- Intermediate state: `METRICS_ENABLED=false` mostly changed HTTP presentation while metric factories still registered and updated live series.
- Current state: Live services and backfill use the shared metrics seam. Enabled mode registers and exposes live metrics. Disabled mode keeps service `/metrics` routes bound where present, returns the disabled exposition contract, and uses no-op metric primitives so business code does not grow scattered flag checks.

---

## 3. Core Concepts & Model
- Naming: `helios_<service>_<metric>` (snake_case). Example: `helios_trading_buys_executed_total`.
- Labels: Low cardinality only (≤~10 bounded values). Avoid dynamic IDs or per‑pool labels.
- Counters: Cumulative; never reset on heartbeat (R1).
- Heartbeats: Keep separately in `_interval_counters`; reset after send; never touch Prom counters.
- Histograms: Conservative buckets. Defaults vs RPC:
  - DEFAULT_BUCKETS = [0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 5]
  - RPC_BUCKETS = [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2]

---

## 4. How It Works (Mechanics)
- Shared base: helios/monitoring/metrics_base.py:1
  - `init_metrics(service, enabled=None) -> MetricsFactory` returns a mode-aware factory for namespaced metrics. The first factory creation wins for a service namespace; owners should pass an explicit mode before downstream lazy/global metric handles resolve.
  - Enabled factories register Process/GC (+ PlatformCollector with guard) and return live Prometheus objects.
  - Disabled factories never register collectors and return no-op metric primitives that preserve `.inc(...)`, `.set(...)`, `.observe(...)`, and `.labels(...)`.
  - Metric creation failures degrade to no-op metrics at the factory seam rather than poisoning business/runtime startup.
  - Import-time/global metric families should use `define_counter`, `define_gauge`, and `define_histogram` so they resolve lazily against the owning service mode.
  - `render_metrics_response(enabled=...)` is the shared HTTP exporter helper. Disabled mode returns `# metrics disabled\n` with `CONTENT_TYPE_LATEST` and skips registry generation.
- Trading:
  - Manager: helios/trading/metrics.py:1 — implements `_interval_counters` + Prom counters, error label normalization, executor latency histograms (`executor_latency_seconds{op}`), and current-state gauges such as `realized_pnl_usd` and `portfolio_open_positions_count`.
  - HTTP: helios/trading/http_server.py:1 — sync `/metrics` route uses the shared enabled/disabled renderer.
- Prediction:
  - Manager: helios/prediction/metrics.py:1 — `_interval_counters`, counters (frontier/exit/errors), latency histogram (`latency_seconds{kind}`).
  - HTTP: helios/prediction/http_server.py:1 — sync `/metrics` route uses the shared enabled/disabled renderer.
- RPC:
  - Central request latency: helios/monitoring/metrics_rpc.py:1 + helios/providers/rpc_client.py:1 (observe per‑method latency).
  - Orchestrator metrics: helios/orchestrator/metrics.py:1 (snapshots_success/error, slot_lag, monitored_pools, cycle_duration_seconds).
  - HTTP: helios/orchestrator/http_server.py:1 — sync `/metrics` route uses the shared enabled/disabled renderer.
- Backfill:
  - CLI owner: helios/backfill/main.py:1 — passes the active `METRICS_ENABLED` mode into the orchestrator.
  - Private backfill drivers construct `AppConfig` and pass
    `config.METRICS_ENABLED` into the same orchestrator seam.
  - Orchestrator: helios/backfill/orchestrator.py:1 — constructs the `backfill` namespace with that explicit mode and otherwise writes metrics unconditionally through the seam.
  - Validation harness: helios/validation/harness.py:1 — passes its `AppConfig.METRICS_ENABLED` mode into backfill runs.
- Config:
  - Flags/ports: `METRICS_ENABLED` (default true), `METRICS_HTTP_HOST`, `METRICS_HTTP_PORT`, and per‑service overrides (`TRADING_METRICS_HTTP_PORT`, `PREDICTION_METRICS_HTTP_PORT`, `RPC_METRICS_HTTP_PORT`).
  - Normal production posture is `METRICS_ENABLED=true`.
  - `METRICS_ENABLED=false` is a deliberate observability-disable mode, not a service shutdown switch.
  - Files: helios/config.py:1; local `.env` includes the same section when present.

---

## 5. Examples & Use Cases
- Add a new counter in Trading:
  ```python
  factory = init_metrics("trading", enabled=config.METRICS_ENABLED)
  cnt = factory.mk_counter("orders_repriced_total", "Orders repriced due to volatility")
  # increment when applicable
  cnt.inc()
  ```
- Add a labeled counter with bounded enum:
  ```python
  cnt_err = factory.mk_counter("executor_errors_total", "Executor errors", labelnames=("type",))
  kind = normalize(error)  # map dynamic to bounded set
  cnt_err.labels(type=kind).inc()
  ```
- Instrument latency in executor:
  ```python
  t0 = time.perf_counter()
  # ... do op ...
  metrics.h_executor_latency.labels(op="buy").observe(max(0.0, time.perf_counter()-t0))
  ```
- Expose HTTP metrics in a new service (sync route):
  ```python
  from fastapi import FastAPI
  from helios.monitoring.metrics_base import render_metrics_response
  app = FastAPI()
  @app.get("/metrics")
  def metrics():
      return render_metrics_response(enabled=config.METRICS_ENABLED)
  ```

---

## 6. Pitfalls & Gotchas
- Do not reset Prometheus counters on heartbeat — only reset `_interval_counters`.
- Never include unbounded label values (e.g., error codes, pool IDs); normalize to a bounded set.
- Register collectors once per process (handled by `init_metrics`).
- Do not add scattered `if config.METRICS_ENABLED` branches through business logic; pass mode at the owner/bootstrap seam and write metrics unconditionally through the factory.
- Ensure `/metrics` returns `CONTENT_TYPE_LATEST`; disabled mode should return exactly `# metrics disabled\n` and should not call `generate_latest(REGISTRY)`.
- Port conflicts locally: use per‑service overrides (9000/9001/9002) when running multiple services.
- Test REGISTRY isolation: read via `generate_latest(REGISTRY)` and assert deltas rather than exact totals when tests run in process.

---

## 7. FAQ
- Q: How do I disable metrics in dev?
  A: Set `METRICS_ENABLED=false`. Live service `/metrics` listeners stay bound and return `# metrics disabled\n`; metric factories return no-op metrics and do not register live series. Backfill has no HTTP exporter, but its `backfill` namespace uses the same no-op registration/update semantics.
- Q: Where should I instrument RPC latencies?
  A: Centrally in `RpcClient._rpc` (already wired); add methods to the allowlist only if truly needed.
- Q: Do I need to call REGISTRY.clear()?
  A: No. Use the shared factory; tests should assert relative deltas from `generate_latest(REGISTRY)`.
- Q: Pushgateway support?
  A: Not required initially; can be added for RPC worker mode if web exposure isn’t viable.

---

## 8. References
- Specs/ADRs: not distributed
- Implementation Plan: not distributed
- Key files:
  - helios/monitoring/metrics_base.py:1
  - helios/monitoring/metrics_rpc.py:1
  - helios/backfill/main.py:1; helios/backfill/orchestrator.py:1
  - helios/trading/metrics.py:1; helios/trading/http_server.py:1
  - helios/prediction/metrics.py:1; helios/prediction/http_server.py:1
  - helios/orchestrator/metrics.py:1; helios/orchestrator/http_server.py:1
  - helios/providers/rpc_client.py:1
  - Config/env: helios/config.py:1
