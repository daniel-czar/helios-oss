---
id: 252c40856f2545bf
kind: kb
title: "WebSocket Robustness v2 — Minimal, Reliable, Observable Layer"
created: 2025-11-18
updated: 2026-05-09
domain: technical
subsystem: pipeline_and_discovery
doc_role: concept
canon_status: current
summary: "Reliability layer for the streaming-intake WebSocket: heartbeat detection, jittered exponential backoff, subscription restoration, and enhanced-discovery zombie detection."
tags: [websocket, robustness, reconnect, heartbeat, pipeline]
projects: [project_helios]
code_paths:
  - helios/providers/ws_client.py
  - helios/providers/ws_connection_manager.py
anchors:
  - id: 0c6e4a2f739c4d1e
    key: concepts
    heading: "3. Core Concepts & Model"
---

# Knowledge Base – WebSocket Robustness v2

## 0. Overview

**Summary:**
This KB explains how our robust WebSocket ingestion layer works (v2 minimal scope), how to configure it, and how to operate and troubleshoot it. It covers heartbeat/liveness, jittered reconnection, subscription continuity using public numeric IDs, proactive reconnection, enhanced-discovery self-healing, and Prometheus metrics/alerts.

**Scope:**
- Pipeline WebSocket ingestion (Helius).
- Applies to `WsClient` (transport) and `WebSocketConnectionManager` (lifecycle/registry) in `helios/providers`.
- Observability via `WebSocketMetrics`.

**Non‑goals:**
- Gap recovery via REST, DB‑backed subscription persistence, centralized WS backpressure (deferred by design).

---

## 1. Definitions & Terminology
- Heartbeat — Periodic liveness check combining last‑message age and ping/pong waiter.
- Reconnect backoff — Exponential (base*2^n) with multiplicative ±jitter; capped.
- Subscription continuity — Restoring subscriptions across reconnect while preserving public numeric IDs and resolving stale IDs.
- Proactive reconnect — Scheduled reconnect (daily off‑peak) to prevent slow leaks.
- Enhanced-discovery zombie — The process and 15s pipeline remain alive, but log-based discovery stops matching/persisting events because the subscription, callback, or processor path is dead or stale.
- Observability — Prometheus metrics and alerts for connection, reconnection, subscriptions, heartbeat, and callbacks.

---

## 2. Background & Context
- The prior WS layer could miss silent failures and had limited visibility; reconnect logic lacked jitter; unsubscribe could fail after reconnect due to numeric ID changes; no proactive reconnection existed.
- v2 “minimal, reliable, observable” focuses on prevention (fast detection), continuity (numeric ID remapping), and visibility (metrics/alerts) without over‑engineering gap recovery.

---

## 3. Core Concepts & Model
- Separation of roles:
  - `WsClient` handles transport, heartbeat loop, reconnect backoff with jitter, and callback dispatch.
  - `WebSocketConnectionManager` owns lifecycle, subscription registry, restoration/remapping, and proactive reconnection.
- Public API stability:
  - Collectors use `subscribe_logs(...) -> int`, `subscribe_program(...) -> int`, `unsubscribe(int)` — unchanged.
  - The manager maintains a registry keyed by provider numeric ID; each entry also stores a stable UUID and `previous_ids` for stale‑ID resolution after reconnect/handoff.
- No dedup at manager level:
  - Multiple identical subscriptions are allowed (observability warns but does not prevent). This avoids fragile callback identity checks and supports multi‑callback use cases.

---

## 4. How It Works (Mechanics)
- Heartbeat (in `WsClient`):
  1) Every `WS_HEARTBEAT_INTERVAL` seconds, compute time since last message. If `> WS_HEARTBEAT_TIMEOUT`, log `ERROR` and force reconnect (silent death).
  2) Send a ping; await the pong waiter with `WS_HEARTBEAT_TIMEOUT`. On timeout/failure, force reconnect.
  3) Metrics update gauges for last message/pong ages; heartbeat task crash increments a crash counter and triggers reconnect.
- Reconnection with jitter:
  - Backoff `min(base*2^(n-1), max)` and multiply by `random.uniform(1 - jitter, 1 + jitter)` with default jitter 0.2; retries are bounded by `WS_MAX_RECONNECT_ATTEMPTS` (default 8) before the fatal-disconnect hook is called; attempt counter resets on success; Prometheus counters remain cumulative.
- Subscription continuity (manager):
  - On connect/reconnect/proactive handoff: replay all registry entries; for each, resubscribe and update mappings: `previous_ids.add(old)`, `current_id = new`, update `subs_by_id`.
  - `unsubscribe(int)` resolves both current and stale IDs via registry.
  - Any restoration failure after reconnect is fail-closed: the manager records the failure, marks WS disconnected, and calls the fatal-disconnect hook so the orchestrator stops instead of running socket-connected but subscription-dead.
- Proactive reconnect (manager):
  - Check hourly; if connection age `> WS_MAX_CONNECTION_AGE` and current UTC hour within ±1 of `WS_PROACTIVE_RECONNECT_HOUR`, perform graceful handoff: connect a new client → restore subs (update registry) → swap → close old client (5s timeout) → reset age and collect GC.
- Enhanced-discovery health guard (orchestrator):
  - Each RPC cycle checks `EnhancedPoolDiscoveryCollector.get_health()` when enhanced discovery is enabled.
  - The collector reports processor-task state, subscription count, queue size, last raw log/matched/persisted event age, enqueue failures, requeued batches, batch timeouts, and the last internal error.
  - Fail-closed freshness uses two per-program signals: stale raw program logs indicate a dead/stuck subscription, and fresh matched init logs with stale persisted discovery rows indicate a dead parser/persistence path.
  - Fresh raw program logs without matching init logs do not fail closed by themselves; that avoids restart loops during legitimately quiet pool-creation periods.
  - If unhealthy, the orchestrator first attempts local self-heal: force a WS handoff through `WebSocketConnectionManager.force_reconnect_handoff(...)`, then restart the enhanced collector.
  - If the collector remains unhealthy after configured self-heal attempts, the orchestrator fails closed and exits so the service supervisor restarts the process.
  - Default health knobs: `ENABLE_ENHANCED_DISCOVERY_HEALTHCHECK=true`, `ENHANCED_DISCOVERY_STARTUP_GRACE_SECONDS=300`, `ENHANCED_DISCOVERY_STALE_EVENT_SECONDS=900`, `ENHANCED_DISCOVERY_BATCH_TIMEOUT_SECONDS=120`, `ENHANCED_DISCOVERY_MAX_QUEUE_SIZE=5000`, `ENHANCED_DISCOVERY_SELF_HEAL_ATTEMPTS=1`.
- Observability:
  - Metrics names all start with `ws_` and are exported as `helios_<service>_ws_*` via `MetricsFactory`. Enhanced discovery also emits `helios_rpc_enhanced_discovery_*` freshness metrics for log-based discovery. Alerts watch for long disconnects, stale message age, stale enhanced discovery, high reconnect rate, and restoration failures. App logs now also include `WS_HANDOFF_*`, `ENHANCED_DISCOVERY_UNHEALTHY`, `ENHANCED_DISCOVERY_SELF_HEAL_*`, and `ENHANCED_DISCOVERY_FATAL` markers.

---

## 5. Examples & Use Cases
- Example A — Numeric ID continuity:
  A collector subscribed to logs gets id `123`. After reconnect, provider assigns `456`. The manager updates the registry (adds `123` to `previous_ids`, sets `current_id=456`), so `unsubscribe(123)` still succeeds and messages keep flowing.
- Example B — Proactive handoff:
  Connection age exceeds 24h around 03:00 UTC; the manager creates a new `WsClient`, restores subscriptions (updates registry), swaps clients, closes the old one, and resets age; metrics reflect a proactive reconnect.

---

## 6. Pitfalls & Gotchas
- Do not block callbacks: callbacks are invoked synchronously; create async tasks for work.
- No dedup: duplicate subscriptions will receive duplicate events; fix at the caller if undesired. You will see WARN logs and `ws_duplicate_subscribe_total{reason="params_match"}`.
- Reconnection window: messages arriving during reconnect/hand‑off are not buffered; small gaps are tolerated by design (v2 scope).
- Config validation: the app fails fast if `WS_HEARTBEAT_TIMEOUT ≤ WS_HEARTBEAT_INTERVAL` or jitter factor out of bounds.
- Metrics: prefer low‑cardinality labels (`source` for callback errors uses a bounded mapping).
- Stale-event guard sensitivity: `ENHANCED_DISCOVERY_STALE_EVENT_SECONDS` is a production liveness assertion, not a Solana protocol guarantee. It is safest for high-volume programs where raw program logs should be continuous. If the enabled AMM set changes to a genuinely quiet market, tune this threshold rather than disabling the processor/task checks.

Troubleshooting:
- Heartbeat false positives: If `ws_heartbeat_failures_total` rises but connection appears stable, consider increasing `WS_HEARTBEAT_TIMEOUT` or checking for event loop stalls (GC pauses, CPU starvation). Ensure timeout >> interval (e.g., 60s vs 30s).
- Reconnection storms: If `ws_reconnect_attempts_total` grows rapidly, check Helius status and network stability. Verify `ws_reconnect_duration_seconds` shows increasing backoff (not constant rapid retries).

---

## 7. FAQ
- Q: Why numeric IDs instead of exposing a stable handle?
  A: Backward compatibility with existing collectors; the manager resolves stale IDs internally via `previous_ids` and a stable UUID mapping.
- Q: How do I tune liveness sensitivity?
  A: Increase `WS_HEARTBEAT_INTERVAL`/`WS_HEARTBEAT_TIMEOUT` (e.g., 45/90). Keep timeout > interval (validation enforces this).
- Q: How do I avoid duplicate subscriptions?
  A: The manager does not dedup; maintain caller‑level idempotency (e.g., map pool→sub_id) as done in `volume_collector` and `unique_trader_collector`.
- Q: What happens to in‑flight messages on reconnect?
  A: They are lost. v2 design accepts small gaps; if this becomes problematic, consider redundant WS connections as a future enhancement.

Operational health check:
- Q: How do I know if the WebSocket layer is healthy?
  A: Check these metrics, in order:
    1) `helios_rpc_ws_connection_active == 1` (connected)
    2) `helios_rpc_ws_time_since_last_message_seconds < 30` (receiving data)
    3) `helios_rpc_ws_subscriptions_active > 0` (subscriptions present)
    4) `helios_rpc_ws_messages_received_total` increasing (data flowing)
    5) for enhanced discovery, the runtime health guard enforces per-program raw-log freshness internally; for dashboards, check `program`-scoped `helios_rpc_enhanced_discovery_last_event_timestamp_seconds{stage="persisted"}` when matched init events continue.
  If any fail, inspect logs for `ERROR/CRITICAL` with `WS_HANDOFF`, `ENHANCED_DISCOVERY_UNHEALTHY`, `ENHANCED_DISCOVERY_SELF_HEAL`, `ENHANCED_DISCOVERY_FATAL`, or heartbeat tags.

## Typical Operational Values (Production)

Under normal conditions, expect:
- `helios_rpc_ws_connection_active`: 1 (always)
- `helios_rpc_ws_time_since_last_message_seconds`: ~0–15 (depends on traffic)
- `helios_rpc_ws_heartbeat_failures_total`: ~0 (very rare: ~1–2/month)
- `helios_rpc_ws_reconnect_attempts_total`: low (0–10/day depending on provider stability)
- `helios_rpc_ws_subscriptions_active`: 3–10 (depends on enabled collectors)
- `helios_rpc_ws_messages_received_total`: ~1k–10k/hour (pool activity dependent)

Concerning patterns:
- `helios_rpc_ws_reconnect_attempts_total > 50/hour`: provider issues or network instability
- `helios_rpc_ws_heartbeat_failures_total > 5/day`: misconfiguration (timeouts) or sustained silent failures
- `helios_rpc_ws_subscription_restoration_failures_total > 0`: requires investigation (param mismatch/provider reject)
- `helios_rpc_enhanced_discovery_last_event_timestamp_seconds{program="<amm_program>",stage="persisted"}` stale while that program's matched-init logs continue: treat as live discovery-intake failure. The runtime health guard should first attempt local self-heal, then fail closed for supervisor restart if the stale state persists.

---

## 8. References
- Spec: not distributed
- Implementation Plan: not distributed
- Evidence: not distributed
- Prometheus KB: [`Prometheus Metrics in Helios`](../observability_and_operations/prometheus_metrics_85cc54d2832a496a.md)
- Helius WS docs: https://docs.helius.dev/solana-rpc-nodes/geyser-enhanced-websocket-streaming
