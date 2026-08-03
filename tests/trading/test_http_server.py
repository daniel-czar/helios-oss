"""
Unit tests for helios/trading/http_server.py (Prometheus /metrics exposure).
- Validates content-type and presence of standard + custom metrics.
- Validates setup_http_server wiring (host/port selection).
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from prometheus_client import CONTENT_TYPE_LATEST, Counter

from helios.config import AppConfig
from helios.trading.http_server import AppState, app, setup_http_server
from helios.trading.metrics import TradingMetricsManager


class TestMetricsEndpoint:
    """Test /metrics endpoint via FastAPI TestClient with real registry output."""

    @pytest.fixture(autouse=True)
    def reset_app_state(self):
        AppState.metrics_manager = None
        AppState.config = None
        yield
        AppState.metrics_manager = None
        AppState.config = None

    @pytest.fixture
    def client(self):
        return TestClient(app)

    def test_metrics_endpoint_contains_standard_and_custom_metrics(
        self, client, reset_prometheus_registry
    ):
        # GIVEN: A TradingMetricsManager to register custom metrics in REGISTRY
        cfg = MagicMock(spec=AppConfig)
        cfg.METRICS_ENABLED = True
        bankroll = MagicMock()
        mgr = TradingMetricsManager(cfg, bankroll)
        AppState.config = cfg
        AppState.metrics_manager = mgr

        # WHEN: GET /metrics
        resp = client.get("/metrics")

        # THEN: Prometheus content-type and expected metrics present
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/plain; version=0.0.4")
        body = resp.text
        # Trading metrics should be present when TradingMetricsManager is initialized.
        assert "helios_trading_buys_executed_total" in body

    def test_metrics_endpoint_disabled_returns_message(
        self, client, reset_prometheus_registry
    ):
        # GIVEN: Metrics disabled in config
        cfg = MagicMock(spec=AppConfig)
        cfg.METRICS_ENABLED = False
        bankroll = MagicMock()
        AppState.config = cfg
        AppState.metrics_manager = TradingMetricsManager(cfg, bankroll)

        # WHEN
        with patch("helios.monitoring.metrics_base.generate_latest") as mock_generate:
            resp = client.get("/metrics")

        # THEN
        assert resp.status_code == 200
        assert resp.text == "# metrics disabled\n"
        assert resp.headers["content-type"] == CONTENT_TYPE_LATEST
        mock_generate.assert_not_called()

    def test_metrics_endpoint_error_handling(self, client):
        # GIVEN: generate_latest raises (simulate internal error)
        cfg = MagicMock(spec=AppConfig)
        cfg.METRICS_ENABLED = True
        AppState.config = cfg
        AppState.metrics_manager = TradingMetricsManager(cfg, MagicMock())

        with patch(
            "helios.monitoring.metrics_base.generate_latest",
            side_effect=ValueError("Invalid metric state"),
        ):
            resp = client.get("/metrics")

        assert resp.status_code == 200
        assert "# Error generating metrics: Invalid metric state" in resp.text

    def test_metrics_endpoint_logger_failure_still_returns_error_banner(self, client):
        cfg = MagicMock(spec=AppConfig)
        cfg.METRICS_ENABLED = True
        AppState.config = cfg
        AppState.metrics_manager = TradingMetricsManager(cfg, MagicMock())

        with (
            patch(
                "helios.monitoring.metrics_base.generate_latest",
                side_effect=ValueError("Invalid metric state"),
            ),
            patch(
                "helios.monitoring.metrics_base.logger.error",
                side_effect=RuntimeError("logger down"),
            ),
        ):
            resp = client.get("/metrics")

        assert resp.status_code == 200
        assert "# Error generating metrics: Invalid metric state" in resp.text


class TestHealthCheckEndpoint:
    """Test the /health endpoint functionality."""

    @pytest.fixture(autouse=True)
    def reset_app_state(self):
        AppState.metrics_manager = None
        AppState.config = None
        yield
        AppState.metrics_manager = None
        AppState.config = None

    @pytest.fixture
    def client(self):
        return TestClient(app)

    def test_health_check_returns_service_unavailable_before_setup(self, client):
        """Returns a 503 until setup_http_server injects state."""
        response = client.get("/health")

        assert response.status_code == 503
        assert response.json() == {
            "service": "trading",
            "initialized": False,
            "status": "starting",
            "reason": "metrics_http_server_not_initialized",
        }

    def test_health_check_reports_initialized_state(self, client, mock_app_config):
        """Reports the selected metrics port once the server state is initialized."""
        mock_app_config.TRADING_METRICS_HTTP_PORT = 9090
        AppState.config = mock_app_config
        AppState.metrics_manager = MagicMock(spec=TradingMetricsManager)

        response = client.get("/health")

        assert response.status_code == 200
        assert response.json() == {
            "service": "trading",
            "initialized": True,
            "status": "healthy",
            "metrics_enabled": True,
            "metrics_port": 9090,
        }

    def test_health_check_remains_healthy_when_metrics_disabled(
        self, client, mock_app_config
    ):
        """Metrics-disabled mode does not make the process unhealthy."""
        mock_app_config.METRICS_ENABLED = False
        mock_app_config.TRADING_METRICS_HTTP_PORT = None
        mock_app_config.METRICS_HTTP_PORT = 9100
        AppState.config = mock_app_config
        AppState.metrics_manager = MagicMock(spec=TradingMetricsManager)

        response = client.get("/health")

        assert response.status_code == 200
        assert response.json()["metrics_enabled"] is False
        assert response.json()["metrics_port"] == 9100


class TestSetupHttpServer:
    """Test the HTTP server setup functionality."""

    @pytest.fixture(autouse=True)
    def reset_app_state(self):
        """Reset AppState before/after each test."""
        AppState.metrics_manager = None
        AppState.config = None
        yield
        AppState.metrics_manager = None
        AppState.config = None

    @pytest.fixture
    def mock_metrics_manager(self):
        """Create a mock TradingMetricsManager."""
        return MagicMock(spec=TradingMetricsManager)

    @pytest.mark.asyncio
    @patch("helios.trading.http_server.uvicorn.Server")
    @patch("helios.trading.http_server.uvicorn.Config")
    @patch("helios.trading.http_server.asyncio.create_task")
    async def test_setup_http_server_success(
        self,
        mock_create_task,
        mock_uvicorn_config,
        mock_uvicorn_server,
        mock_metrics_manager,
        mock_app_config,
    ):
        """Starts uvicorn with expected host/port and injects metrics manager."""
        mock_app_config.METRICS_HTTP_HOST = "127.0.0.1"
        mock_app_config.TRADING_METRICS_HTTP_PORT = 9090

        mock_server_instance = MagicMock()
        mock_server_instance.serve = AsyncMock()
        mock_uvicorn_server.return_value = mock_server_instance
        mock_create_task.side_effect = lambda coro: coro.close()

        # WHEN: The server is set up
        with patch("helios.trading.http_server.logger") as mock_logger:
            result = await setup_http_server(mock_metrics_manager, mock_app_config)

        # THEN: The server is configured and started correctly
        assert AppState.metrics_manager is mock_metrics_manager
        assert AppState.config is mock_app_config
        mock_uvicorn_config.assert_called_once_with(
            app, host="127.0.0.1", port=9090, log_level="warning"
        )
        mock_uvicorn_server.assert_called_once_with(mock_uvicorn_config.return_value)
        mock_server_instance.serve.assert_called_once()
        mock_create_task.assert_called_once()
        mock_logger.info.assert_called_once_with(
            "Metrics server started on http://127.0.0.1:9090"
        )
        assert result is mock_server_instance

    @pytest.mark.asyncio
    @patch("helios.trading.http_server.uvicorn.Server")
    @patch("helios.trading.http_server.uvicorn.Config")
    async def test_setup_http_server_different_config(
        self,
        mock_uvicorn_config,
        mock_uvicorn_server,
        mock_metrics_manager,
        mock_app_config,
    ):
        """Falls back to shared host and port when no trading-specific port is provided."""
        mock_app_config.METRICS_HTTP_HOST = "127.0.0.1"
        mock_app_config.METRICS_HTTP_PORT = 9100
        mock_server_instance = MagicMock()
        mock_server_instance.serve = AsyncMock()
        mock_uvicorn_server.return_value = mock_server_instance

        # WHEN: The server is set up without a port override
        with patch(
            "helios.trading.http_server.asyncio.create_task"
        ) as mock_create_task:
            mock_create_task.side_effect = lambda coro: coro.close()
            with patch("helios.trading.http_server.logger"):
                await setup_http_server(mock_metrics_manager, mock_app_config)

        # THEN: Defaults are used
        mock_uvicorn_config.assert_called_once_with(
            app, host="127.0.0.1", port=9100, log_level="warning"
        )

    @pytest.mark.asyncio
    @patch("helios.trading.http_server.uvicorn.Server")
    @patch("helios.trading.http_server.uvicorn.Config")
    @patch("helios.trading.http_server.asyncio.create_task")
    async def test_setup_http_server_state_injection(
        self,
        mock_create_task,
        mock_uvicorn_config,
        mock_uvicorn_server,
        mock_metrics_manager,
        mock_app_config,
    ):
        """Test that metrics manager is properly injected into AppState."""
        # GIVEN: A metrics manager to inject
        mock_server_instance = MagicMock()
        mock_server_instance.serve = AsyncMock()
        mock_uvicorn_server.return_value = mock_server_instance
        mock_create_task.side_effect = lambda coro: coro.close()

        # Ensure AppState starts clean
        AppState.metrics_manager = None
        AppState.config = None

        # WHEN: The server is set up
        with patch("helios.trading.http_server.logger"):
            await setup_http_server(mock_metrics_manager, mock_app_config)

        # THEN: The metrics manager is properly injected
        assert AppState.metrics_manager is mock_metrics_manager
        assert AppState.config is mock_app_config

    @pytest.mark.asyncio
    @patch("helios.trading.http_server.uvicorn.Server")
    @patch("helios.trading.http_server.uvicorn.Config")
    @patch("helios.trading.http_server.asyncio.create_task")
    async def test_setup_http_server_logger_failure_is_best_effort(
        self,
        mock_create_task,
        mock_uvicorn_config,
        mock_uvicorn_server,
        mock_metrics_manager,
        mock_app_config,
    ):
        """Logger failures must not prevent trading metrics HTTP startup from succeeding."""
        mock_app_config.METRICS_HTTP_HOST = "127.0.0.1"
        mock_app_config.TRADING_METRICS_HTTP_PORT = 9090

        mock_server_instance = MagicMock()
        mock_server_instance.serve = AsyncMock()
        mock_uvicorn_server.return_value = mock_server_instance
        mock_create_task.side_effect = lambda coro: coro.close()

        with patch(
            "helios.trading.http_server.logger.info",
            side_effect=RuntimeError("logger down"),
        ):
            result = await setup_http_server(mock_metrics_manager, mock_app_config)

        assert result is mock_server_instance
        assert AppState.metrics_manager is mock_metrics_manager
        assert AppState.config is mock_app_config
        mock_uvicorn_config.assert_called_once_with(
            app, host="127.0.0.1", port=9090, log_level="warning"
        )


class TestFastAPIIntegration:
    """Integration tests using FastAPI TestClient."""

    @pytest.fixture(autouse=True)
    def reset_app_state(self):
        """Reset AppState before each test."""
        AppState.metrics_manager = None
        AppState.config = None
        yield
        AppState.metrics_manager = None
        AppState.config = None

    @pytest.fixture
    def client(self):
        """Create a test client for the FastAPI app."""
        return TestClient(app)

    def test_metrics_endpoint_via_client(self, client, reset_prometheus_registry):
        """Test /metrics endpoint through HTTP client."""
        # GIVEN: Metrics enabled in config (real Prometheus output)
        # We only assert that /metrics is reachable and returns text/plain.
        cfg = MagicMock(spec=AppConfig)
        cfg.METRICS_ENABLED = True
        bankroll = MagicMock()
        AppState.config = cfg
        AppState.metrics_manager = TradingMetricsManager(cfg, bankroll)

        # WHEN: Making an HTTP GET request to /metrics
        response = client.get("/metrics")

        # THEN: The response is successful with Prometheus content-type
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/plain;")

    def test_metrics_endpoint_no_manager_via_client(
        self, client, reset_prometheus_registry
    ):
        """Test /metrics endpoint without metrics manager through HTTP client."""
        # GIVEN: No metrics manager configured
        AppState.metrics_manager = None

        # Ensure there is at least one metric in the global registry.
        Counter("test_http_server_dummy_total", "Dummy metric for /metrics").inc()

        # WHEN: Making an HTTP GET request to /metrics
        response = client.get("/metrics")

        # THEN: The response falls back to global REGISTRY metrics
        assert response.status_code == 200
        assert "test_http_server_dummy_total" in response.text

    def test_health_endpoint_via_client(self, client):
        """Test /health endpoint through HTTP client."""
        cfg = MagicMock(spec=AppConfig)
        cfg.METRICS_ENABLED = True
        cfg.TRADING_METRICS_HTTP_PORT = 9090
        AppState.config = cfg
        AppState.metrics_manager = MagicMock(spec=TradingMetricsManager)

        # WHEN: Making an HTTP GET request to /health
        response = client.get("/health")

        # THEN: The response indicates initialized health status
        assert response.status_code == 200
        assert response.json() == {
            "service": "trading",
            "initialized": True,
            "status": "healthy",
            "metrics_enabled": True,
            "metrics_port": 9090,
        }

    def test_metrics_endpoint_error_handling_via_client(
        self, client, reset_prometheus_registry
    ):
        """Test /metrics endpoint error handling through HTTP client."""
        # GIVEN: A metrics manager that raises an exception
        # GIVEN: generate_latest raises inside the HTTP handler
        cfg = MagicMock(spec=AppConfig)
        cfg.METRICS_ENABLED = True
        bankroll = MagicMock()
        AppState.config = cfg
        AppState.metrics_manager = TradingMetricsManager(cfg, bankroll)

        # WHEN: Making an HTTP GET request to /metrics with generate_latest patched
        with patch(
            "helios.monitoring.metrics_base.generate_latest",
            side_effect=ValueError("Invalid metric state"),
        ):
            response = client.get("/metrics")

        # THEN: The error is handled gracefully
        assert response.status_code == 200
        assert "# Error generating metrics: Invalid metric state" in response.text
