---
id: 252c40856f2545bf
kind: kb
title: "WebSocket Robustness v2 — Minimal, Reliable, Observable Layer"
created: 2025-11-18
updated: 2026-11-28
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
    heading: "Design"
---

# WebSocket robustness (v2)

The WebSocket robustness layer keeps the pipeline's Helius WebSocket
ingestion alive and observable. It lives in `WsClient` (transport) and
`WebSocketConnectionManager` (lifecycle and registry) in `helios/providers`,
with observability through `WebSocketMetrics`.

The previous layer could miss silent failures and had little visibility; its
reconnect logic had no jitter, unsubscribe could fail after a reconnect
because numeric IDs changed, and nothing reconnected proactively. v2,
"minimal, reliable, observable", targets prevention (fast detection),
continuity (numeric ID remapping) and visibility (metrics and alerts).

Deferred by design: gap recovery via REST (v2 avoids over-engineering gap
recovery), DB-backed subscription persistence and centralised WS
backpressure.
Messages that arrive during a reconnect or hand-off are not buffered, so
in-flight messages are lost; v2 accepts small gaps. If that becomes a
problem, redundant WS connections are the candidate future enhancement.

## Design

- **Separate roles.** `WsClient` handles transport, the heartbeat loop,
  reconnect backoff with jitter, and callback dispatch.
  `WebSocketConnectionManager` owns the lifecycle, the subscription registry,
  restoration and remapping, and proactive reconnection.
- **Stable public API.** Collectors use `subscribe_logs(...) -> int`,
  `subscribe_program(...) -> int` and `unsubscribe(int)`, unchanged. The IDs
  stay numeric rather than a stable handle, for backward compatibility with
  existing collectors. The manager keeps a registry keyed by the provider's
  numeric ID; each entry also stores a stable UUID and `previous_ids`, so it
  can resolve stale IDs after a reconnect or hand-off.
- **No dedup in the manager.** Identical subscriptions are allowed; the
  layer warns but does not prevent them. This avoids fragile callback
  identity checks and supports multi-callback use. Duplicate subscriptions
  receive duplicate events, with WARN logs and
  `ws_duplicate_subscribe_total{reason="params_match"}`. Keep idempotency at
  the caller (for example map pool→sub_id), as `volume_collector` and
  `unique_trader_collector` do.

## How it works

### Heartbeat

`WsClient` combines last-message age with a ping/pong waiter:

1) Every `WS_HEARTBEAT_INTERVAL` seconds, compute the time since the last
   message. If it is `> WS_HEARTBEAT_TIMEOUT`, log `ERROR` and force a
   reconnect (silent death).
2) Send a ping and await the pong waiter with `WS_HEARTBEAT_TIMEOUT`. On
   timeout or failure, force a reconnect.
3) Metrics update the last-message and last-pong age gauges. A heartbeat
   task crash increments a crash counter and triggers a reconnect.

The WS tuning values are fixed in `helios/config.py` (`WS_HEARTBEAT_INTERVAL`
30 s, `WS_HEARTBEAT_TIMEOUT` 60 s, jitter 0.2, connection age 24 h, reconnect
hour 3 UTC). Only `WS_MAX_RECONNECT_ATTEMPTS` reads an env variable.

### Reconnection

The backoff is `min(base*2^(n-1), max)`, multiplied by
`random.uniform(1 - jitter, 1 + jitter)` with a default jitter of 0.2.
Retries are bounded by `WS_MAX_RECONNECT_ATTEMPTS` (default 8); after that
the fatal-disconnect hook is called. The attempt counter resets on success;
the Prometheus counters stay cumulative.

### Subscription continuity

On connect, reconnect or proactive hand-off, the manager replays every
registry entry. For each one it resubscribes and updates the mappings:
`previous_ids.add(old)`, `current_id = new`, and `subs_by_id`.
`unsubscribe(int)` resolves both current and stale IDs through the
registry. For example, a collector's log subscription gets id `123`; after a
reconnect the provider assigns `456`. The manager adds `123` to
`previous_ids` and sets `current_id=456`, so `unsubscribe(123)` still
succeeds and messages keep flowing.

Restoration after a reconnect fails closed: on any failure the manager
records it, marks the WS disconnected and calls the fatal-disconnect hook,
so the orchestrator stops instead of running socket-connected but
subscription-dead.

### Proactive reconnect

A scheduled daily off-peak reconnect prevents slow leaks. The manager checks
hourly. If the connection age is `> WS_MAX_CONNECTION_AGE` and the current
UTC hour is within ±1 of `WS_PROACTIVE_RECONNECT_HOUR`, it performs a
graceful hand-off: connect a new client, restore the subscriptions (updating
the registry), swap, close the old client (5s timeout), reset the age and
collect garbage. For example, a connection older than 24h around 03:00 UTC
is handed off this way, and the metrics record a proactive reconnect.

### Enhanced-discovery health guard

An enhanced-discovery zombie is a state in which the process and the 15s
pipeline stay alive but log-based discovery stops matching or persisting
events, because the subscription, callback or processor path is dead or
stale. The orchestrator guards against it:

- Each RPC cycle checks `EnhancedPoolDiscoveryCollector.get_health()` when
  enhanced discovery is enabled. The collector reports processor-task state,
  subscription count, queue size, the age of the last raw log, matched and
  persisted event, enqueue failures, requeued batches, batch timeouts and the
  last internal error.
- Freshness fails closed on two per-program signals: stale raw program logs
  mean a dead or stuck subscription; fresh matched init logs with stale
  persisted discovery rows mean a dead parser or persistence path. Fresh raw
  logs without matching init logs do not fail closed by themselves, which
  avoids restart loops in legitimately quiet pool-creation periods.
- If unhealthy, the orchestrator first tries to self-heal locally: it forces
  a WS hand-off through
  `WebSocketConnectionManager.force_reconnect_handoff(...)`, then restarts
  the enhanced collector. If the collector is still unhealthy after the
  configured self-heal attempts, the orchestrator fails closed and exits so
  that the service supervisor restarts the process.

Default health knobs:

- `ENABLE_ENHANCED_DISCOVERY_HEALTHCHECK=true`
- `ENHANCED_DISCOVERY_STARTUP_GRACE_SECONDS=300`
- `ENHANCED_DISCOVERY_STALE_EVENT_SECONDS=900`
- `ENHANCED_DISCOVERY_BATCH_TIMEOUT_SECONDS=120`
- `ENHANCED_DISCOVERY_MAX_QUEUE_SIZE=5000`
- `ENHANCED_DISCOVERY_SELF_HEAL_ATTEMPTS=1`

`ENHANCED_DISCOVERY_STALE_EVENT_SECONDS` is a production liveness assertion,
not a Solana protocol guarantee. It is safest for high-volume programs whose
raw program logs should be continuous. If the enabled AMM set changes to a
genuinely quiet market, tune this threshold rather than disabling the
processor and task checks.

## Observability

Metric names all start with `ws_` and are exported as `helios_<service>_ws_*`
through `MetricsFactory`. Enhanced discovery also emits
`helios_rpc_enhanced_discovery_*` freshness metrics. Alerts watch for long
disconnects, stale message age, stale enhanced discovery, a high reconnect
rate and restoration failures. Keep labels low in cardinality; the `source`
label for callback errors uses a bounded mapping. App logs carry the markers
`WS_HANDOFF_*`, `ENHANCED_DISCOVERY_UNHEALTHY`,
`ENHANCED_DISCOVERY_SELF_HEAL_*` and `ENHANCED_DISCOVERY_FATAL`.

To check that the WebSocket layer is healthy, check these metrics in order:

1) `helios_rpc_ws_connection_active == 1` (connected)
2) `helios_rpc_ws_time_since_last_message_seconds < 30` (receiving data)
3) `helios_rpc_ws_subscriptions_active > 0` (subscriptions present)
4) `helios_rpc_ws_messages_received_total` increasing (data flowing)
5) For enhanced discovery, the runtime health guard enforces per-program
   raw-log freshness internally; on dashboards, check the `program`-scoped
   `helios_rpc_enhanced_discovery_last_event_timestamp_seconds{stage="persisted"}`
   while matched init events continue.

If any check fails, search the logs for `ERROR/CRITICAL` with `WS_HANDOFF`,
`ENHANCED_DISCOVERY_UNHEALTHY`, `ENHANCED_DISCOVERY_SELF_HEAL`,
`ENHANCED_DISCOVERY_FATAL` or heartbeat tags.

Typical values under normal conditions, as observed in production before
suspension:

| Metric | Normal |
| :-- | :-- |
| `helios_rpc_ws_connection_active` | 1 (always) |
| `helios_rpc_ws_time_since_last_message_seconds` | ~0–15 (depends on traffic) |
| `helios_rpc_ws_heartbeat_failures_total` | ~0 (very rare: ~1–2/month) |
| `helios_rpc_ws_reconnect_attempts_total` | low (0–10/day depending on provider stability) |
| `helios_rpc_ws_subscriptions_active` | 3–10 (depends on enabled collectors) |
| `helios_rpc_ws_messages_received_total` | ~1k–10k/hour (pool activity dependent) |

Concerning patterns:

- `helios_rpc_ws_reconnect_attempts_total > 50/hour`: provider issues or
  network instability.
- `helios_rpc_ws_heartbeat_failures_total > 5/day`: misconfigured timeouts
  or sustained silent failures.
- `helios_rpc_ws_subscription_restoration_failures_total > 0`: investigate
  (parameter mismatch or provider reject).
- `helios_rpc_enhanced_discovery_last_event_timestamp_seconds{program="<amm_program>",stage="persisted"}`
  stale while that program's matched-init logs continue: treat it as a live
  discovery-intake failure; the runtime health guard should first attempt
  self-heal, then fail closed for supervisor restart if the stale state
  persists.

## Pitfalls and troubleshooting

- **Do not block callbacks.** Callbacks run synchronously; create async
  tasks for the work.
- **Config validation.** The app fails fast if
  `WS_HEARTBEAT_TIMEOUT ≤ WS_HEARTBEAT_INTERVAL` or the jitter factor is out
  of bounds. To tune liveness sensitivity, increase
  `WS_HEARTBEAT_INTERVAL`/`WS_HEARTBEAT_TIMEOUT` in `helios/config.py`
  (e.g., 45/90).
- **Heartbeat false positives.** If `ws_heartbeat_failures_total` rises but
  the connection looks stable, increase `WS_HEARTBEAT_TIMEOUT` or look for
  event loop stalls (GC pauses, CPU starvation). Keep the timeout well above
  the interval (e.g., 60s vs 30s).
- **Reconnection storms.** If `ws_reconnect_attempts_total` grows rapidly,
  check Helius status and network stability, and verify that
  `ws_reconnect_duration_seconds` shows increasing backoff rather than
  constant rapid retries.

## References

- Spec, implementation plan and evidence: not distributed
- Prometheus KB: [`Prometheus Metrics in Helios`](../observability_and_operations/prometheus_metrics_85cc54d2832a496a.md)
- Helius WS docs: https://docs.helius.dev/solana-rpc-nodes/geyser-enhanced-websocket-streaming
