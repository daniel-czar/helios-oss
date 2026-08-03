"""Unit tests for `helios/prediction/http_server.py` (Prometheus /metrics exposure)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from prometheus_client import CONTENT_TYPE_LATEST, Counter

from helios.config import AppConfig
from helios.prediction.http_server import AppState, app, setup_http_server
from helios.prediction.metrics import PredictionMetricsManager


class TestMetricsEndpoint:
    """Test /metrics endpoint via FastAPI TestClient with real registry output."""

    @pytest.fixture(autouse=True)
    def reset_app_state(self) -> None:
        AppState.config = None
        yield
        AppState.config = None

    @pytest.fixture
    def client(self) -> TestClient:
        return TestClient(app)

    def test_metrics_endpoint_contains_prediction_metrics(
        self, client: TestClient, reset_prometheus_registry, mock_app_config: AppConfig
    ) -> None:
        """Serves Prometheus exposition format and includes prediction metric names."""
        mock_app_config.METRICS_ENABLED = True
        _ = PredictionMetricsManager(mock_app_config)
        AppState.config = mock_app_config

        resp = client.get("/metrics")

        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/plain; version=0.0.4")
        assert "helios_prediction_frontier_predictions_total" in resp.text

    def test_metrics_endpoint_disabled_returns_message(
        self, client: TestClient, reset_prometheus_registry, mock_app_config: AppConfig
    ) -> None:
        """Returns a friendly disabled message with 200 OK when metrics are disabled."""
        mock_app_config.METRICS_ENABLED = False
        AppState.config = mock_app_config

        with patch("helios.monitoring.metrics_base.generate_latest") as mock_generate:
            resp = client.get("/metrics")

        assert resp.status_code == 200
        assert resp.text == "# metrics disabled\n"
        assert resp.headers["content-type"] == CONTENT_TYPE_LATEST
        mock_generate.assert_not_called()

    def test_metrics_endpoint_without_config_still_serves_registry(
        self, client: TestClient, reset_prometheus_registry
    ) -> None:
        """Does not require AppState.config to be set to serve metrics."""
        AppState.config = None
        Counter(
            "test_prediction_http_server_dummy_total", "Dummy metric for /metrics"
        ).inc()

        resp = client.get("/metrics")

        assert resp.status_code == 200
        assert "test_prediction_http_server_dummy_total" in resp.text

    def test_metrics_endpoint_error_handling_returns_text(
        self, client: TestClient, mock_app_config: AppConfig
    ) -> None:
        """Handles exceptions from generate_latest by returning an error body with 200 OK."""
        mock_app_config.METRICS_ENABLED = True
        AppState.config = mock_app_config

        with patch(
            "helios.monitoring.metrics_base.generate_latest",
            side_effect=ValueError("Invalid metric state"),
        ):
            resp = client.get("/metrics")

        assert resp.status_code == 200
        assert "# Error generating metrics: Invalid metric state" in resp.text

    def test_metrics_endpoint_logger_failure_still_returns_error_text(
        self, client: TestClient, mock_app_config: AppConfig
    ) -> None:
        """Logger failures must not prevent the fallback error body from being returned."""
        mock_app_config.METRICS_ENABLED = True
        AppState.config = mock_app_config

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
    def reset_app_state(self) -> None:
        AppState.config = None
        yield
        AppState.config = None

    @pytest.fixture
    def client(self) -> TestClient:
        return TestClient(app)

    def test_health_check_returns_service_unavailable_before_setup(
        self, client: TestClient
    ) -> None:
        """Returns a 503 until config is injected by setup_http_server."""
        response = client.get("/health")

        assert response.status_code == 503
        assert response.json() == {
            "service": "prediction",
            "initialized": False,
            "status": "starting",
            "reason": "metrics_http_server_not_initialized",
        }

    def test_health_check_reports_initialized_state(
        self, client: TestClient, mock_app_config: AppConfig
    ) -> None:
        """Exposes simple operator-facing metadata once initialized."""
        mock_app_config.PREDICTION_METRICS_HTTP_PORT = 9091
        AppState.config = mock_app_config

        response = client.get("/health")

        assert response.status_code == 200
        assert response.json() == {
            "service": "prediction",
            "initialized": True,
            "status": "healthy",
            "metrics_enabled": True,
            "metrics_port": 9091,
        }

    def test_health_check_reports_disabled_metrics_without_failing(
        self, client: TestClient, mock_app_config: AppConfig
    ) -> None:
        """Metrics-disabled mode remains healthy after initialization."""
        mock_app_config.METRICS_ENABLED = False
        mock_app_config.PREDICTION_METRICS_HTTP_PORT = None
        mock_app_config.METRICS_HTTP_PORT = 9100
        AppState.config = mock_app_config

        response = client.get("/health")

        assert response.status_code == 200
        assert response.json()["metrics_enabled"] is False
        assert response.json()["metrics_port"] == 9100


class TestSetupHttpServer:
    """Test Uvicorn startup wiring for the prediction metrics server."""

    @pytest.fixture(autouse=True)
    def reset_app_state(self) -> None:
        AppState.config = None
        yield
        AppState.config = None

    @pytest.mark.asyncio
    @patch("helios.prediction.http_server.uvicorn.Server")
    @patch("helios.prediction.http_server.uvicorn.Config")
    @patch("helios.prediction.http_server.asyncio.create_task")
    async def test_setup_http_server_uses_port_override(
        self,
        mock_create_task: MagicMock,
        mock_uvicorn_config: MagicMock,
        mock_uvicorn_server: MagicMock,
        mock_app_config: AppConfig,
    ) -> None:
        """Uses `PREDICTION_METRICS_HTTP_PORT` override when provided and sets AppState.config."""
        mock_app_config.METRICS_HTTP_HOST = "127.0.0.1"
        mock_app_config.PREDICTION_METRICS_HTTP_PORT = 9091

        mock_server_instance = MagicMock()
        mock_server_instance.serve = AsyncMock()
        mock_uvicorn_server.return_value = mock_server_instance
        mock_create_task.side_effect = lambda coro: coro.close()

        with patch("helios.prediction.http_server.logger") as mock_logger:
            server = await setup_http_server(mock_app_config)

        assert AppState.config is mock_app_config
        mock_uvicorn_config.assert_called_once_with(
            app, host="127.0.0.1", port=9091, log_level="warning"
        )
        mock_uvicorn_server.assert_called_once_with(mock_uvicorn_config.return_value)
        mock_server_instance.serve.assert_called_once()
        mock_create_task.assert_called_once()
        mock_logger.info.assert_called_once_with(
            "Prediction metrics server started on http://127.0.0.1:9091"
        )
        assert server is mock_server_instance

    @pytest.mark.asyncio
    @patch("helios.prediction.http_server.uvicorn.Server")
    @patch("helios.prediction.http_server.uvicorn.Config")
    @patch("helios.prediction.http_server.asyncio.create_task")
    async def test_setup_http_server_defaults_to_metrics_http_port(
        self,
        mock_create_task: MagicMock,
        mock_uvicorn_config: MagicMock,
        mock_uvicorn_server: MagicMock,
        mock_app_config: AppConfig,
    ) -> None:
        """Falls back to the shared metrics host and port when no override is provided."""
        mock_app_config.METRICS_HTTP_HOST = "127.0.0.1"
        mock_app_config.METRICS_HTTP_PORT = 9100
        mock_server_instance = MagicMock()
        mock_server_instance.serve = AsyncMock()
        mock_uvicorn_server.return_value = mock_server_instance
        mock_create_task.side_effect = lambda coro: coro.close()

        with patch("helios.prediction.http_server.logger"):
            await setup_http_server(mock_app_config)

        mock_uvicorn_config.assert_called_once_with(
            app, host="127.0.0.1", port=9100, log_level="warning"
        )

    @pytest.mark.asyncio
    @patch("helios.prediction.http_server.uvicorn.Server")
    @patch("helios.prediction.http_server.uvicorn.Config")
    @patch("helios.prediction.http_server.asyncio.create_task")
    async def test_setup_http_server_logger_failure_is_best_effort(
        self,
        mock_create_task: MagicMock,
        mock_uvicorn_config: MagicMock,
        mock_uvicorn_server: MagicMock,
        mock_app_config: AppConfig,
    ) -> None:
        """Startup logger failures must not prevent the server from being returned."""
        mock_app_config.METRICS_HTTP_HOST = "127.0.0.1"
        mock_app_config.PREDICTION_METRICS_HTTP_PORT = 9091

        mock_server_instance = MagicMock()
        mock_server_instance.serve = AsyncMock()
        mock_uvicorn_server.return_value = mock_server_instance
        mock_create_task.side_effect = lambda coro: coro.close()

        with patch(
            "helios.prediction.http_server.logger.info",
            side_effect=RuntimeError("logger down"),
        ):
            server = await setup_http_server(mock_app_config)

        assert AppState.config is mock_app_config
        assert server is mock_server_instance
        mock_uvicorn_config.assert_called_once_with(
            app, host="127.0.0.1", port=9091, log_level="warning"
        )
        mock_create_task.assert_called_once()
