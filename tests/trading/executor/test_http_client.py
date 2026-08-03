# tests/trading/executor/test_http_client.py
"""Unit tests for JupiterHttpClient."""

import logging

import pytest
from unittest.mock import MagicMock, AsyncMock, patch
import httpx


class MockConfig:
    """Mock configuration for testing."""

    def __init__(self):
        self.JUPITER_API_TIMEOUT_SECONDS = 30
        self.JUPITER_CB_FAILURES = 3
        self.JUPITER_CB_RECOVERY_SECONDS = 60
        self.CB_HALF_OPEN_MAX_SUCCESSES = 2
        self.JUPITER_MAX_RETRIES = 3
        self.JUPITER_BACKOFF_CAP_SECONDS = 10


class MockResponse:
    """Mock HTTP response."""

    def __init__(self, status_code: int, json_data: dict = None, text: str = ""):
        self.status_code = status_code
        self._json_data = json_data
        self.text = text
        self.headers = {}

    def json(self):
        if self._json_data is None:
            raise ValueError("No JSON data")
        return self._json_data


class TestJupiterHttpClient:
    """Tests for JupiterHttpClient component."""

    @pytest.fixture
    def config(self):
        """Create mock config."""
        return MockConfig()

    @pytest.fixture
    def metrics(self):
        """Create mock metrics."""
        metrics = MagicMock()
        metrics.increment_circuit_breaker_trip = AsyncMock()
        metrics.increment_circuit_breaker_fast_fail = AsyncMock()
        metrics.increment_executor_errors = AsyncMock()
        return metrics

    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    def test_init_creates_circuit_breaker(
        self, mock_cb_httpx, mock_cb, mock_httpx, config, metrics
    ):
        """Constructor creates circuit breaker with correct config."""
        from helios.trading.executor.http_client import JupiterHttpClient

        JupiterHttpClient(config, metrics, "https://api.jup.ag", {})

        mock_cb.assert_called_once()
        call_kwargs = mock_cb.call_args.kwargs
        assert call_kwargs["name"] == "jupiter"
        assert call_kwargs["failure_threshold"] == 3
        assert call_kwargs["recovery_timeout"] == 60

    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    def test_base_url_property(
        self, mock_cb_httpx, mock_cb, mock_httpx, config, metrics
    ):
        """base_url property returns configured URL."""
        from helios.trading.executor.http_client import JupiterHttpClient

        client = JupiterHttpClient(config, metrics, "https://api.jup.ag/v1", {})

        assert client.base_url == "https://api.jup.ag/v1"

    @pytest.mark.asyncio
    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    async def test_make_request_success(
        self, mock_cb_httpx, mock_cb, mock_httpx, config, metrics
    ):
        """make_request returns JSON on success."""
        from helios.trading.executor.http_client import JupiterHttpClient

        mock_http = MagicMock()
        mock_http.request = AsyncMock(return_value=MockResponse(200, {"quote": "data"}))
        mock_cb_httpx.return_value = mock_http

        client = JupiterHttpClient(config, metrics, "https://api.jup.ag", {})
        result = await client.make_request("GET", "https://api.jup.ag/quote")

        assert result == {"quote": "data"}

    @pytest.mark.asyncio
    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    async def test_make_request_4xx_no_retry(
        self, mock_cb_httpx, mock_cb, mock_httpx, config, metrics
    ):
        """make_request raises ApiError immediately on 4xx."""
        from helios.trading.executor.http_client import JupiterHttpClient
        from helios.trading.executor.types import ApiError

        mock_http = MagicMock()
        mock_http.request = AsyncMock(
            return_value=MockResponse(400, text="Bad request")
        )
        mock_cb_httpx.return_value = mock_http

        client = JupiterHttpClient(config, metrics, "https://api.jup.ag", {})

        with pytest.raises(ApiError) as exc_info:
            await client.make_request("GET", "https://api.jup.ag/quote")

        assert "400" in str(exc_info.value)
        # Should only call once (no retry on 4xx)
        assert mock_http.request.call_count == 1

    @pytest.mark.asyncio
    @patch("helios.trading.executor.http_client.asyncio.sleep", new_callable=AsyncMock)
    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    async def test_make_request_5xx_retry(
        self, mock_cb_httpx, mock_cb, mock_httpx, mock_sleep, config, metrics
    ):
        """make_request retries on 5xx with backoff."""
        from helios.trading.executor.http_client import JupiterHttpClient

        mock_http = MagicMock()
        mock_http.request = AsyncMock(
            side_effect=[
                MockResponse(502, text="Bad gateway"),
                MockResponse(200, {"quote": "data"}),
            ]
        )
        mock_cb_httpx.return_value = mock_http

        client = JupiterHttpClient(config, metrics, "https://api.jup.ag", {})
        result = await client.make_request("GET", "https://api.jup.ag/quote")

        assert result == {"quote": "data"}
        assert mock_http.request.call_count == 2
        mock_sleep.assert_called()  # Should have slept for backoff

    @pytest.mark.asyncio
    @patch("helios.trading.executor.http_client.asyncio.sleep", new_callable=AsyncMock)
    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    async def test_make_request_429_respects_retry_after(
        self, mock_cb_httpx, mock_cb, mock_httpx, mock_sleep, config, metrics
    ):
        """make_request respects Retry-After header on 429."""
        from helios.trading.executor.http_client import JupiterHttpClient

        resp_429 = MockResponse(429, text="Rate limited")
        resp_429.headers = {"Retry-After": "5"}

        mock_http = MagicMock()
        mock_http.request = AsyncMock(
            side_effect=[
                resp_429,
                MockResponse(200, {"quote": "data"}),
            ]
        )
        mock_cb_httpx.return_value = mock_http

        client = JupiterHttpClient(config, metrics, "https://api.jup.ag", {})
        result = await client.make_request("GET", "https://api.jup.ag/quote")

        assert result == {"quote": "data"}
        # Should sleep for 5 seconds (the Retry-After value)
        mock_sleep.assert_called_with(5.0)

    @pytest.mark.asyncio
    @patch("helios.trading.executor.http_client.asyncio.sleep", new_callable=AsyncMock)
    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    async def test_make_request_429_logger_failure_still_retries(
        self, mock_cb_httpx, mock_cb, mock_httpx, mock_sleep, config, metrics
    ):
        """Logger failures must not override 429 retry/backoff behavior."""
        from helios.trading.executor.http_client import JupiterHttpClient

        resp_429 = MockResponse(429, text="Rate limited")
        resp_429.headers = {"Retry-After": "5"}

        mock_http = MagicMock()
        mock_http.request = AsyncMock(
            side_effect=[resp_429, MockResponse(200, {"quote": "data"})]
        )
        mock_cb_httpx.return_value = mock_http

        client = JupiterHttpClient(config, metrics, "https://api.jup.ag", {})
        client._logger = MagicMock()
        client._logger.warning.side_effect = RuntimeError("logger broken")

        result = await client.make_request("GET", "https://api.jup.ag/quote")

        assert result == {"quote": "data"}
        assert mock_http.request.call_count == 2
        mock_sleep.assert_called_with(5.0)

    @pytest.mark.asyncio
    @patch("helios.trading.executor.http_client.asyncio.sleep", new_callable=AsyncMock)
    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    async def test_make_request_exhausted_records_metric(
        self, mock_cb_httpx, mock_cb, mock_httpx, mock_sleep, config, metrics
    ):
        """make_request records metric when retries exhausted."""
        from helios.trading.executor.http_client import JupiterHttpClient
        from helios.trading.executor.types import ApiError

        mock_http = MagicMock()
        mock_http.request = AsyncMock(
            return_value=MockResponse(500, text="Server error")
        )
        mock_cb_httpx.return_value = mock_http

        client = JupiterHttpClient(config, metrics, "https://api.jup.ag", {})

        with pytest.raises(ApiError):
            await client.make_request("GET", "https://api.jup.ag/quote")

        metrics.increment_executor_errors.assert_called_with(
            "jupiter_retries_exhausted"
        )

    @pytest.mark.asyncio
    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    async def test_make_request_4xx_logger_failure_still_raises_api_error(
        self, mock_cb_httpx, mock_cb, mock_httpx, config, metrics
    ):
        """Logger failures must not replace the public 4xx ApiError contract."""
        from helios.trading.executor.http_client import JupiterHttpClient
        from helios.trading.executor.types import ApiError

        mock_http = MagicMock()
        mock_http.request = AsyncMock(
            return_value=MockResponse(400, text="Bad request")
        )
        mock_cb_httpx.return_value = mock_http

        client = JupiterHttpClient(config, metrics, "https://api.jup.ag", {})
        client._logger = MagicMock()
        client._logger.error.side_effect = RuntimeError("logger broken")

        with pytest.raises(ApiError, match="400"):
            await client.make_request("GET", "https://api.jup.ag/quote")

    @pytest.mark.asyncio
    @patch("helios.trading.executor.http_client.asyncio.sleep", new_callable=AsyncMock)
    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    async def test_make_request_exhausted_metric_failure_preserves_api_error(
        self,
        mock_cb_httpx,
        mock_cb,
        mock_httpx,
        mock_sleep,
        config,
        metrics,
        caplog,
    ):
        """An exhausted 5xx request should still raise `ApiError` if metrics fail."""
        from helios.trading.executor.http_client import JupiterHttpClient
        from helios.trading.executor.types import ApiError

        metrics.increment_executor_errors.side_effect = RuntimeError("metric down")

        mock_http = MagicMock()
        mock_http.request = AsyncMock(
            return_value=MockResponse(500, text="Server error")
        )
        mock_cb_httpx.return_value = mock_http

        client = JupiterHttpClient(config, metrics, "https://api.jup.ag", {})

        with caplog.at_level(logging.WARNING, logger="JupiterHttpClient"):
            with pytest.raises(
                ApiError, match="Jupiter request failed after 4 attempts"
            ):
                await client.make_request("GET", "https://api.jup.ag/quote")

        metrics.increment_executor_errors.assert_awaited_once_with(
            "jupiter_retries_exhausted"
        )
        assert "Failed to record jupiter_retries_exhausted metric" in caplog.text

    @pytest.mark.asyncio
    @patch("helios.trading.executor.http_client.asyncio.sleep", new_callable=AsyncMock)
    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    async def test_make_request_network_exhaustion_metric_failure_preserves_api_error(
        self,
        mock_cb_httpx,
        mock_cb,
        mock_httpx,
        mock_sleep,
        config,
        metrics,
        caplog,
    ):
        """An exhausted network-retry path should keep its `ApiError` contract."""
        from helios.trading.executor.http_client import JupiterHttpClient
        from helios.trading.executor.types import ApiError

        metrics.increment_executor_errors.side_effect = RuntimeError("metric down")

        mock_http = MagicMock()
        mock_http.request = AsyncMock(
            side_effect=httpx.NetworkError("Connection reset")
        )
        mock_cb_httpx.return_value = mock_http

        client = JupiterHttpClient(config, metrics, "https://api.jup.ag", {})

        with caplog.at_level(logging.WARNING, logger="JupiterHttpClient"):
            with pytest.raises(
                ApiError, match="Jupiter request failed after 4 attempts"
            ):
                await client.make_request("GET", "https://api.jup.ag/quote")

        metrics.increment_executor_errors.assert_awaited_once_with(
            "jupiter_retries_exhausted"
        )
        assert "Failed to record jupiter_retries_exhausted metric" in caplog.text

    @pytest.mark.asyncio
    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    async def test_request_circuit_open_raises_api_error(
        self, mock_cb_httpx, mock_cb, mock_httpx, config, metrics
    ):
        """request raises ApiError when circuit is open."""
        from helios.trading.executor.http_client import JupiterHttpClient
        from helios.trading.executor.types import ApiError
        from helios.utils.circuit_breaker import CircuitOpenError

        mock_http = MagicMock()
        mock_http.request = AsyncMock(side_effect=CircuitOpenError("test"))
        mock_cb_httpx.return_value = mock_http

        client = JupiterHttpClient(config, metrics, "https://api.jup.ag", {})

        with pytest.raises(ApiError) as exc_info:
            await client.request("GET", "https://api.jup.ag/quote")

        assert "circuit open" in str(exc_info.value).lower()

    @pytest.mark.asyncio
    async def test_request_fast_fail_metric_failure_preserves_api_error(
        self, config, metrics, caplog
    ):
        """A fast-fail metric outage should not replace the public `ApiError`."""
        from helios.trading.executor.http_client import JupiterHttpClient
        from helios.trading.executor.types import ApiError

        client = JupiterHttpClient(config, metrics, "https://api.jup.ag", {})
        try:
            metrics.increment_circuit_breaker_fast_fail.side_effect = RuntimeError(
                "metric down"
            )
            await client._cb.open_for(60)

            with caplog.at_level(logging.WARNING, logger="JupiterHttpClient"):
                with pytest.raises(ApiError, match="circuit open"):
                    await client.request("GET", "https://api.jup.ag/quote")

            metrics.increment_circuit_breaker_fast_fail.assert_awaited_once_with(
                "jupiter"
            )
            assert (
                "Failed to record jupiter circuit breaker fast-fail metric"
                in caplog.text
            )
        finally:
            await client.close()

    @pytest.mark.asyncio
    async def test_request_fast_fail_metric_and_logger_failure_preserves_api_error(
        self, config, metrics
    ):
        """Logger failures must not replace fast-fail ApiError behavior."""
        from helios.trading.executor.http_client import JupiterHttpClient
        from helios.trading.executor.types import ApiError

        client = JupiterHttpClient(config, metrics, "https://api.jup.ag", {})
        try:
            metrics.increment_circuit_breaker_fast_fail.side_effect = RuntimeError(
                "metric down"
            )
            client._logger = MagicMock()
            client._logger.warning.side_effect = RuntimeError("logger broken")
            await client._cb.open_for(60)

            with pytest.raises(ApiError, match="circuit open"):
                await client.request("GET", "https://api.jup.ag/quote")
        finally:
            await client.close()

    @pytest.mark.asyncio
    async def test_request_on_open_metric_failure_preserves_http_response(
        self, config, metrics, caplog
    ):
        """An on-open metric outage should not replace the underlying HTTP response."""
        from helios.trading.executor.http_client import JupiterHttpClient

        config.JUPITER_CB_FAILURES = 1
        client = JupiterHttpClient(config, metrics, "https://api.jup.ag", {})
        try:
            metrics.increment_circuit_breaker_trip.side_effect = RuntimeError(
                "metric down"
            )
            client._http.client.request = AsyncMock(
                return_value=MockResponse(500, text="Server error")
            )

            with caplog.at_level(logging.WARNING, logger="JupiterHttpClient"):
                response = await client.request("GET", "https://api.jup.ag/quote")

            assert response.status_code == 500
            metrics.increment_circuit_breaker_trip.assert_awaited_once_with("jupiter")
            assert "Failed to record jupiter circuit breaker trip metric" in caplog.text
        finally:
            await client.close()

    @pytest.mark.asyncio
    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    async def test_close_closes_client(
        self, mock_cb_httpx, mock_cb, mock_httpx, config, metrics
    ):
        """close() closes the underlying HTTP client."""
        from helios.trading.executor.http_client import JupiterHttpClient

        mock_underlying = MagicMock()
        mock_underlying.aclose = AsyncMock()
        mock_http = MagicMock()
        mock_http.client = mock_underlying
        mock_cb_httpx.return_value = mock_http

        client = JupiterHttpClient(config, metrics, "https://api.jup.ag", {})
        await client.close()

        mock_underlying.aclose.assert_called_once()

    # --- Header merging tests ---

    @pytest.mark.asyncio
    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    async def test_request_merges_default_headers(
        self, mock_cb_httpx, mock_cb, mock_httpx, config, metrics
    ):
        """request() merges default headers with request-specific headers."""
        from helios.trading.executor.http_client import JupiterHttpClient

        mock_http = MagicMock()
        mock_http.request = AsyncMock(return_value=MockResponse(200, {"result": "ok"}))
        mock_cb_httpx.return_value = mock_http

        default_headers = {"Authorization": "Bearer token123", "X-Custom": "default"}
        client = JupiterHttpClient(
            config, metrics, "https://api.jup.ag", default_headers
        )

        await client.request(
            "GET", "https://api.jup.ag/quote", headers={"X-Extra": "extra"}
        )

        call_kwargs = mock_http.request.call_args.kwargs
        assert call_kwargs["headers"]["Authorization"] == "Bearer token123"
        assert call_kwargs["headers"]["X-Custom"] == "default"
        assert call_kwargs["headers"]["X-Extra"] == "extra"

    @pytest.mark.asyncio
    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    async def test_request_allows_header_override(
        self, mock_cb_httpx, mock_cb, mock_httpx, config, metrics
    ):
        """request() allows request-specific headers to override defaults."""
        from helios.trading.executor.http_client import JupiterHttpClient

        mock_http = MagicMock()
        mock_http.request = AsyncMock(return_value=MockResponse(200, {}))
        mock_cb_httpx.return_value = mock_http

        default_headers = {"Content-Type": "application/json"}
        client = JupiterHttpClient(
            config, metrics, "https://api.jup.ag", default_headers
        )

        await client.request(
            "POST", "https://api.jup.ag/swap", headers={"Content-Type": "text/plain"}
        )

        call_kwargs = mock_http.request.call_args.kwargs
        # Request-specific header should override
        assert call_kwargs["headers"]["Content-Type"] == "text/plain"

    @pytest.mark.asyncio
    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    async def test_request_uses_default_headers_when_none_provided(
        self, mock_cb_httpx, mock_cb, mock_httpx, config, metrics
    ):
        """request() uses only default headers when no request headers provided."""
        from helios.trading.executor.http_client import JupiterHttpClient

        mock_http = MagicMock()
        mock_http.request = AsyncMock(return_value=MockResponse(200, {}))
        mock_cb_httpx.return_value = mock_http

        default_headers = {"X-Api-Key": "secret123"}
        client = JupiterHttpClient(
            config, metrics, "https://api.jup.ag", default_headers
        )

        await client.request("GET", "https://api.jup.ag/quote")

        call_kwargs = mock_http.request.call_args.kwargs
        assert call_kwargs["headers"]["X-Api-Key"] == "secret123"

    # --- JSON decode error tests ---

    @pytest.mark.asyncio
    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    async def test_make_request_raises_on_json_decode_error(
        self, mock_cb_httpx, mock_cb, mock_httpx, config, metrics
    ):
        """make_request raises ApiError on JSON decode failure."""
        from helios.trading.executor.http_client import JupiterHttpClient
        from helios.trading.executor.types import ApiError

        # Create response with invalid JSON
        invalid_response = MockResponse(200, None, text="Not valid JSON {{{")

        mock_http = MagicMock()
        mock_http.request = AsyncMock(return_value=invalid_response)
        mock_cb_httpx.return_value = mock_http

        client = JupiterHttpClient(config, metrics, "https://api.jup.ag", {})

        with pytest.raises(ApiError) as exc_info:
            await client.make_request("GET", "https://api.jup.ag/quote")

        assert "JSON decode error" in str(exc_info.value)
        assert "200" in str(exc_info.value)

    # --- Network error retry tests ---

    @pytest.mark.asyncio
    @patch("helios.trading.executor.http_client.asyncio.sleep", new_callable=AsyncMock)
    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    async def test_make_request_retries_on_network_error(
        self, mock_cb_httpx, mock_cb, mock_httpx, mock_sleep, config, metrics
    ):
        """make_request retries on network errors."""
        from helios.trading.executor.http_client import JupiterHttpClient

        mock_http = MagicMock()
        mock_http.request = AsyncMock(
            side_effect=[
                httpx.NetworkError("Connection reset"),
                MockResponse(200, {"success": True}),
            ]
        )
        mock_cb_httpx.return_value = mock_http

        client = JupiterHttpClient(config, metrics, "https://api.jup.ag", {})
        result = await client.make_request("GET", "https://api.jup.ag/quote")

        assert result == {"success": True}
        assert mock_http.request.call_count == 2
        mock_sleep.assert_called()

    @pytest.mark.asyncio
    @patch("helios.trading.executor.http_client.asyncio.sleep", new_callable=AsyncMock)
    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    async def test_make_request_retries_on_timeout(
        self, mock_cb_httpx, mock_cb, mock_httpx, mock_sleep, config, metrics
    ):
        """make_request retries on timeout errors."""
        from helios.trading.executor.http_client import JupiterHttpClient

        mock_http = MagicMock()
        mock_http.request = AsyncMock(
            side_effect=[
                httpx.TimeoutException("Request timed out"),
                MockResponse(200, {"data": "ok"}),
            ]
        )
        mock_cb_httpx.return_value = mock_http

        client = JupiterHttpClient(config, metrics, "https://api.jup.ag", {})
        result = await client.make_request("GET", "https://api.jup.ag/quote")

        assert result == {"data": "ok"}
        assert mock_http.request.call_count == 2

    # --- Unexpected status code test ---

    @pytest.mark.asyncio
    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    async def test_make_request_raises_on_unexpected_status(
        self, mock_cb_httpx, mock_cb, mock_httpx, config, metrics
    ):
        """make_request raises ApiError on unexpected status codes (e.g., 301)."""
        from helios.trading.executor.http_client import JupiterHttpClient
        from helios.trading.executor.types import ApiError

        mock_http = MagicMock()
        mock_http.request = AsyncMock(
            return_value=MockResponse(301, text="Moved Permanently")
        )
        mock_cb_httpx.return_value = mock_http

        client = JupiterHttpClient(config, metrics, "https://api.jup.ag", {})

        with pytest.raises(ApiError) as exc_info:
            await client.make_request("GET", "https://api.jup.ag/quote")

        assert "301" in str(exc_info.value)
        assert "Unexpected" in str(exc_info.value)

    # --- 429 rate limit edge cases ---

    @pytest.mark.asyncio
    @patch("helios.trading.executor.http_client.asyncio.sleep", new_callable=AsyncMock)
    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    async def test_make_request_429_caps_retry_after_at_30s(
        self, mock_cb_httpx, mock_cb, mock_httpx, mock_sleep, config, metrics
    ):
        """make_request caps Retry-After at 30 seconds."""
        from helios.trading.executor.http_client import JupiterHttpClient

        resp_429 = MockResponse(429, text="Rate limited")
        resp_429.headers = {"Retry-After": "120"}  # Way over 30s

        mock_http = MagicMock()
        mock_http.request = AsyncMock(
            side_effect=[resp_429, MockResponse(200, {"ok": True})]
        )
        mock_cb_httpx.return_value = mock_http

        client = JupiterHttpClient(config, metrics, "https://api.jup.ag", {})
        result = await client.make_request("GET", "https://api.jup.ag/quote")

        assert result == {"ok": True}
        # Should sleep for min(120, 30) = 30 seconds
        mock_sleep.assert_called_with(30.0)

    @pytest.mark.asyncio
    @patch("helios.trading.executor.http_client.asyncio.sleep", new_callable=AsyncMock)
    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    async def test_make_request_429_invalid_retry_after_uses_default(
        self, mock_cb_httpx, mock_cb, mock_httpx, mock_sleep, config, metrics
    ):
        """make_request uses default 5s when Retry-After is invalid."""
        from helios.trading.executor.http_client import JupiterHttpClient

        resp_429 = MockResponse(429, text="Rate limited")
        resp_429.headers = {"Retry-After": "not-a-number"}

        mock_http = MagicMock()
        mock_http.request = AsyncMock(
            side_effect=[resp_429, MockResponse(200, {"ok": True})]
        )
        mock_cb_httpx.return_value = mock_http

        client = JupiterHttpClient(config, metrics, "https://api.jup.ag", {})
        result = await client.make_request("GET", "https://api.jup.ag/quote")

        assert result == {"ok": True}
        mock_sleep.assert_called_with(5.0)

    @pytest.mark.asyncio
    @patch("helios.trading.executor.http_client.asyncio.sleep", new_callable=AsyncMock)
    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    async def test_make_request_429_no_retry_after_uses_default(
        self, mock_cb_httpx, mock_cb, mock_httpx, mock_sleep, config, metrics
    ):
        """make_request uses default 5s when no Retry-After header."""
        from helios.trading.executor.http_client import JupiterHttpClient

        resp_429 = MockResponse(429, text="Rate limited")
        # No Retry-After header

        mock_http = MagicMock()
        mock_http.request = AsyncMock(
            side_effect=[resp_429, MockResponse(200, {"ok": True})]
        )
        mock_cb_httpx.return_value = mock_http

        client = JupiterHttpClient(config, metrics, "https://api.jup.ag", {})
        await client.make_request("GET", "https://api.jup.ag/quote")

        mock_sleep.assert_called_with(5.0)

    # --- Metrics without manager test ---

    @pytest.mark.asyncio
    @patch("helios.trading.executor.http_client.asyncio.sleep", new_callable=AsyncMock)
    @patch("helios.trading.executor.http_client.httpx.AsyncClient")
    @patch("helios.trading.executor.http_client.AsyncCircuitBreaker")
    @patch("helios.trading.executor.http_client.CircuitBreakerHTTPX")
    async def test_make_request_handles_no_metrics_manager(
        self, mock_cb_httpx, mock_cb, mock_httpx, mock_sleep, config
    ):
        """make_request works when metrics manager is None."""
        from helios.trading.executor.http_client import JupiterHttpClient
        from helios.trading.executor.types import ApiError

        mock_http = MagicMock()
        mock_http.request = AsyncMock(
            return_value=MockResponse(500, text="Server error")
        )
        mock_cb_httpx.return_value = mock_http

        # No metrics manager
        client = JupiterHttpClient(config, None, "https://api.jup.ag", {})

        with pytest.raises(ApiError):
            await client.make_request("GET", "https://api.jup.ag/quote")

        # Should not crash even without metrics
