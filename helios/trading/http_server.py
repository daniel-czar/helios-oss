# helios/trading/http_server.py
"""
HTTP server for Trading Service metrics.
Exposes Prometheus-compatible /metrics endpoint using FastAPI.
"""

import asyncio
import logging
from collections.abc import Callable
from fastapi import FastAPI, Response, status
import uvicorn

from helios.config import AppConfig
from helios.monitoring.metrics_base import render_metrics_response
from helios.trading.metrics import TradingMetricsManager

logger = logging.getLogger(__name__)


def _log_best_effort(
    log_call: Callable[..., object], message: str, *args: object, **kwargs: object
) -> None:
    try:
        log_call(message, *args, **kwargs)
    except Exception:
        pass


class AppState:
    """Shared application state to provide metrics manager to routes."""

    metrics_manager: TradingMetricsManager | None = None
    config: AppConfig | None = None


app = FastAPI(title="Helios Trading Metrics")


@app.get("/metrics")
def get_metrics():
    """Return Prometheus metrics via prometheus_client."""
    cfg = AppState.config
    enabled = True if cfg is None else bool(getattr(cfg, "METRICS_ENABLED", True))
    return render_metrics_response(enabled=enabled)


def _metrics_port(config: AppConfig) -> int:
    return (
        config.TRADING_METRICS_HTTP_PORT
        if config.TRADING_METRICS_HTTP_PORT is not None
        else config.METRICS_HTTP_PORT
    )


@app.get("/health")
async def health_check(response: Response) -> dict[str, object]:
    """Report whether the metrics HTTP server has been initialized."""
    initialized = AppState.metrics_manager is not None and AppState.config is not None
    payload: dict[str, object] = {
        "service": "trading",
        "initialized": initialized,
    }
    if not initialized:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        payload["status"] = "starting"
        payload["reason"] = "metrics_http_server_not_initialized"
        return payload

    cfg = AppState.config
    assert cfg is not None
    response.status_code = status.HTTP_200_OK
    payload["status"] = "healthy"
    payload["metrics_enabled"] = bool(cfg.METRICS_ENABLED)
    payload["metrics_port"] = _metrics_port(cfg)
    return payload


async def setup_http_server(metrics_manager: TradingMetricsManager, config: AppConfig):
    """Injects dependencies and starts the Uvicorn server in the background."""
    AppState.metrics_manager = metrics_manager
    AppState.config = config

    port = _metrics_port(config)
    host = config.METRICS_HTTP_HOST
    server_config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(server_config)

    asyncio.create_task(server.serve())
    _log_best_effort(logger.info, f"Metrics server started on http://{host}:{port}")
    return server
