# helios/monitoring/metrics_ws.py
"""Prometheus metrics for WebSocket connection health and subscription management."""

from __future__ import annotations

from helios.monitoring.metrics_base import MetricsFactory


class WebSocketMetrics:
    """Prometheus metrics for the WebSocket layer.

    Names are created via MetricsFactory and exported with a service prefix
    (e.g., `helios_rpc_ws_connection_active`). Labels are intentionally
    low‑cardinality per KB guidance.
    """

    def __init__(self, factory: MetricsFactory) -> None:
        # Connection health
        self.g_connection_active = factory.mk_gauge(
            "ws_connection_active", "1 if connected, 0 otherwise"
        )
        self.g_connection_age_seconds = factory.mk_gauge(
            "ws_connection_age_seconds", "Age of the current WS connection"
        )
        self.g_time_since_last_message_seconds = factory.mk_gauge(
            "ws_time_since_last_message_seconds",
            "Time since last message received",
        )
        self.g_time_since_last_pong_seconds = factory.mk_gauge(
            "ws_time_since_last_pong_seconds",
            "Time since last pong observed",
        )
        self.c_connects_total = factory.mk_counter(
            "ws_connects_total", "Total successful WS connections"
        )
        self.c_disconnects_total = factory.mk_counter(
            "ws_disconnects_total", "Total WS disconnects", labelnames=("reason",)
        )
        self.c_heartbeat_failures_total = factory.mk_counter(
            "ws_heartbeat_failures_total",
            "Total heartbeat failures triggering reconnect",
        )
        self.c_heartbeat_crashes_total = factory.mk_counter(
            "ws_heartbeat_crashes_total", "Total unexpected heartbeat task crashes"
        )

        # Reconnection
        self.c_reconnect_attempts_total = factory.mk_counter(
            "ws_reconnect_attempts_total",
            "Reconnect attempts",
            labelnames=("attempt_number",),
        )
        self.c_reconnect_successes_total = factory.mk_counter(
            "ws_reconnect_successes_total", "Reconnect successes"
        )
        self.c_reconnect_failures_total = factory.mk_counter(
            "ws_reconnect_failures_total",
            "Reconnect failures",
            labelnames=("reason",),
        )
        self.h_reconnect_duration_seconds = factory.mk_histogram(
            "ws_reconnect_duration_seconds",
            "Duration of reconnect cycles",
            buckets=(0.5, 1, 2, 5, 10, 30, 60),
        )

        # Subscriptions
        self.g_subscriptions_active = factory.mk_gauge(
            "ws_subscriptions_active", "Active subscriptions"
        )
        self.c_subscriptions_restored_total = factory.mk_counter(
            "ws_subscriptions_restored_total", "Subscriptions restored after reconnect"
        )
        self.c_subscription_restoration_failures_total = factory.mk_counter(
            "ws_subscription_restoration_failures_total",
            "Failed subscription restorations after reconnect",
        )
        self.c_duplicate_subscribe_total = factory.mk_counter(
            "ws_duplicate_subscribe_total",
            "Duplicate subscribe attempts by params",
            labelnames=("reason",),
        )
        self.g_mux_logical_subscriptions_active = factory.mk_gauge(
            "ws_mux_logical_subscriptions_active",
            "Active logical subscriptions tracked by PoolLogMux",
        )
        self.g_mux_physical_log_subscriptions_active = factory.mk_gauge(
            "ws_mux_physical_log_subscriptions_active",
            "Active physical log subscriptions tracked by PoolLogMux",
        )
        self.g_mux_shards_configured = factory.mk_gauge(
            "ws_mux_shards_configured",
            "Configured shard count for PoolLogMux physical log subscriptions",
        )
        self.g_mux_shard_physical_log_subscriptions_active = factory.mk_gauge(
            "ws_mux_shard_physical_log_subscriptions_active",
            "Active physical log subscriptions per PoolLogMux shard",
            labelnames=("shard",),
        )
        self.c_mux_shard_capacity_rejections_total = factory.mk_counter(
            "ws_mux_shard_capacity_rejections_total",
            "PoolLogMux physical log subscription rejections due to shard capacity",
            labelnames=("shard",),
        )
        self.c_mux_callback_errors_total = factory.mk_counter(
            "ws_mux_callback_errors_total",
            "PoolLogMux callback exceptions",
        )
        self.h_mux_fanout_subscribers = factory.mk_histogram(
            "ws_mux_fanout_subscribers",
            "Number of logical subscribers fanned out per physical notification",
            buckets=(1, 2, 3, 5, 10, 25, 50, 100),
        )

        # Messages & callbacks
        self.c_messages_received_total = factory.mk_counter(
            "ws_messages_received_total", "Total messages received from WS"
        )
        self.c_callback_errors_total = factory.mk_counter(
            "ws_callback_errors_total",
            "Callback exceptions",
            labelnames=("source",),
        )

        # Connection state gauge (one‑hot)
        self.g_connection_state = factory.mk_gauge(
            "ws_connection_state",
            "Connection state (one-hot)",
            labelnames=("state",),
        )

        # Lifecycle
        self.c_proactive_reconnects_total = factory.mk_counter(
            "ws_proactive_reconnects_total", "Proactive reconnects performed"
        )
        self.c_proactive_reconnect_failures_total = factory.mk_counter(
            "ws_proactive_reconnect_failures_total",
            "Proactive reconnect failures",
        )

    def set_state(self, state: str) -> None:
        """Set the one-hot connection state gauge."""
        states = ("connecting", "connected", "reconnecting", "disconnected")
        active_state = state if state in states else "disconnected"
        for s in states:
            try:
                self.g_connection_state.labels(state=s).set(
                    1 if s == active_state else 0
                )
            except Exception:
                pass
