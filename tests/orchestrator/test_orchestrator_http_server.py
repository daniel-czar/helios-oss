import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from prometheus_client import CONTENT_TYPE_LATEST

import helios.monitoring.metrics_base as metrics_base
import helios.orchestrator.http_server as srv


class _Cfg(SimpleNamespace):
    METRICS_ENABLED: bool = True
    METRICS_HTTP_HOST: str = "127.0.0.1"
    METRICS_HTTP_PORT: int = 9100
    RPC_METRICS_HTTP_PORT: int | None = None


@pytest.fixture(autouse=True)
def reset_app_state():
    srv.AppState.config = None
    yield
    srv.AppState.config = None


def test_metrics_route_respects_enabled_flag(monkeypatch):
    srv.AppState.config = _Cfg()
    mock_generate = MagicMock(return_value=b"metrics")
    monkeypatch.setattr(metrics_base, "generate_latest", mock_generate)
    resp = srv.get_metrics()
    assert hasattr(resp, "body") and resp.body == b"metrics"
    mock_generate.assert_called_once()


def test_metrics_route_disabled_returns_exact_banner_and_skips_generation(monkeypatch):
    srv.AppState.config = _Cfg(METRICS_ENABLED=False)
    mock_generate = MagicMock(return_value=b"metrics")
    monkeypatch.setattr(metrics_base, "generate_latest", mock_generate)

    resp = srv.get_metrics()

    assert hasattr(resp, "body")
    assert resp.body == b"# metrics disabled\n"
    assert resp.headers["content-type"] == CONTENT_TYPE_LATEST
    mock_generate.assert_not_called()


def test_metrics_route_logger_failure_still_returns_error_banner(monkeypatch):
    srv.AppState.config = _Cfg()

    def _boom(_registry):
        raise RuntimeError("metrics down")

    monkeypatch.setattr(metrics_base, "generate_latest", _boom)
    monkeypatch.setattr(
        metrics_base.logger, "error", MagicMock(side_effect=RuntimeError("logger down"))
    )

    resp = srv.get_metrics()

    assert hasattr(resp, "body")
    assert b"Error generating metrics: metrics down" in resp.body


def test_health_route_returns_service_unavailable_before_setup():
    srv.AppState.config = None

    client = TestClient(srv.app)
    response = client.get("/health")

    assert response.status_code == 503
    assert response.json() == {
        "service": "rpc",
        "initialized": False,
        "status": "starting",
        "reason": "metrics_http_server_not_initialized",
    }


def test_health_route_reports_initialized_state():
    srv.AppState.config = _Cfg(METRICS_ENABLED=False, RPC_METRICS_HTTP_PORT=9999)

    client = TestClient(srv.app)
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "service": "rpc",
        "initialized": True,
        "status": "healthy",
        "metrics_enabled": False,
        "metrics_port": 9999,
    }


@pytest.mark.asyncio
async def test_setup_http_server_starts_uvicorn(monkeypatch):
    created = {"started": False}

    class _Server:
        def __init__(self, cfg):  # noqa: D401
            self.cfg = cfg

        async def serve(self):
            created["started"] = True

    monkeypatch.setattr(srv.uvicorn, "Server", _Server)
    # prevent scheduling real task
    tasks = []

    # Preserve original create_task to avoid recursion in the fake
    _orig_create_task = asyncio.create_task

    def fake_create_task(coro):
        tasks.append(coro)
        # Schedule the provided coroutine to avoid un-awaited warnings
        return _orig_create_task(coro)

    monkeypatch.setattr(asyncio, "create_task", fake_create_task)

    cfg = _Cfg(RPC_METRICS_HTTP_PORT=9999)
    server = await srv.setup_http_server(cfg)
    assert isinstance(server, _Server)
    assert tasks  # ensure serve() scheduled
    assert srv.AppState.config is cfg
    assert server.cfg.host == "127.0.0.1"
    assert server.cfg.port == 9999


@pytest.mark.asyncio
async def test_setup_http_server_uses_shared_port_when_service_port_absent(monkeypatch):
    class _Server:
        def __init__(self, cfg):  # noqa: D401
            self.cfg = cfg

        async def serve(self):
            return None

    monkeypatch.setattr(srv.uvicorn, "Server", _Server)

    created_tasks = []
    original_create_task = asyncio.create_task

    def fake_create_task(coro):
        created_tasks.append(coro)
        return original_create_task(coro)

    monkeypatch.setattr(asyncio, "create_task", fake_create_task)

    cfg = _Cfg(METRICS_HTTP_HOST="0.0.0.0", METRICS_HTTP_PORT=9200)
    server = await srv.setup_http_server(cfg)

    assert isinstance(server, _Server)
    assert created_tasks
    assert server.cfg.host == "0.0.0.0"
    assert server.cfg.port == 9200


@pytest.mark.asyncio
async def test_setup_http_server_logger_failure_is_best_effort(monkeypatch):
    class _Server:
        def __init__(self, cfg):  # noqa: D401
            self.cfg = cfg

        async def serve(self):
            return None

    monkeypatch.setattr(srv.uvicorn, "Server", _Server)

    created_tasks = []
    original_create_task = asyncio.create_task

    def fake_create_task(coro):
        created_tasks.append(coro)
        return original_create_task(coro)

    monkeypatch.setattr(asyncio, "create_task", fake_create_task)
    monkeypatch.setattr(
        srv.logger, "info", MagicMock(side_effect=RuntimeError("logger down"))
    )

    cfg = _Cfg(METRICS_HTTP_HOST="0.0.0.0", METRICS_HTTP_PORT=9200)
    server = await srv.setup_http_server(cfg)

    assert isinstance(server, _Server)
    assert created_tasks
    assert server.cfg.host == "0.0.0.0"
    assert server.cfg.port == 9200
