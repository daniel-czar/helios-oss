"""
Unit tests for the circuit breaker module.

Tests AsyncCircuitBreaker state management, CircuitBreakerHTTPX adapter,
error handling, and concurrent request patterns following Project Helios
testing best practices.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock
from types import SimpleNamespace

import httpx
import pytest

from helios.utils.circuit_breaker import (
    AsyncCircuitBreaker,
    CircuitBreakerHTTPX,
    CircuitOpenError,
)


# Test fixtures
@pytest.fixture
def mock_clock():
    """Create a controllable mock clock for time-based testing."""
    clock = MagicMock()
    clock.current_time = 0.0
    clock.side_effect = lambda: clock.current_time
    return clock


@pytest.fixture
def breaker(mock_clock):
    """Create a circuit breaker with test defaults and mock clock."""
    return AsyncCircuitBreaker(
        name="test",
        failure_threshold=2,
        recovery_timeout=60.0,
        half_open_max_successes=1,
        clock=mock_clock,
    )


@pytest.fixture
def mock_httpx_client():
    """Create a mock httpx.AsyncClient."""
    client = MagicMock(spec=httpx.AsyncClient)
    client.request = AsyncMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    return client


@pytest.fixture
def mock_logger():
    """Create a mock logger."""
    logger = MagicMock()
    logger.warning = MagicMock()
    logger.error = MagicMock()
    return logger


class TestAsyncCircuitBreaker:
    """Test AsyncCircuitBreaker core functionality."""

    def test_init_with_defaults(self):
        """Test circuit breaker initialization with default values."""
        # GIVEN/WHEN: Creating breaker with minimum required params
        cb = AsyncCircuitBreaker(
            name="test", failure_threshold=5, recovery_timeout=30.0
        )

        # THEN: Properly initialized with defaults
        assert cb.name == "test"
        assert cb._failure_threshold == 5
        assert cb._recovery_timeout == 30.0
        assert cb._half_open_max_successes == 1
        assert cb._state.state == "CLOSED"
        assert cb._state.failures == 0

    def test_init_with_invalid_values(self):
        """Test circuit breaker handles invalid constructor values."""
        # GIVEN/WHEN/THEN: Zero or negative threshold gets normalized
        cb = AsyncCircuitBreaker("test", failure_threshold=0, recovery_timeout=30)
        assert cb._failure_threshold == 1  # Normalized to min of 1

        cb = AsyncCircuitBreaker("test", failure_threshold=-5, recovery_timeout=30)
        assert cb._failure_threshold == 1

    def test_is_open(self, breaker):
        """Test is_open method in different states."""
        # GIVEN: Initial state
        # THEN: Should be closed
        assert not breaker.is_open()

        # GIVEN: Open state
        breaker._state.state = "OPEN"
        # THEN: Should report open
        assert breaker.is_open()

        # GIVEN: Half-open state
        breaker._state.state = "HALF_OPEN"
        # THEN: Should not report as open
        assert not breaker.is_open()

    def test_state_method(self, breaker):
        """Test state() method returns current state string."""
        # GIVEN/WHEN/THEN: Different states
        assert breaker.state() == "CLOSED"

        breaker._state.state = "OPEN"
        assert breaker.state() == "OPEN"

        breaker._state.state = "HALF_OPEN"
        assert breaker.state() == "HALF_OPEN"

    def test_time_remaining_when_closed(self, breaker):
        """Test time_remaining returns 0 when not open."""
        # GIVEN: Closed state
        assert breaker.state() == "CLOSED"

        # WHEN/THEN: Time remaining is 0
        assert breaker.time_remaining() == 0.0

        # GIVEN: Half-open state
        breaker._state.state = "HALF_OPEN"

        # WHEN/THEN: Time remaining is still 0
        assert breaker.time_remaining() == 0.0

    def test_time_remaining_when_open(self, breaker, mock_clock):
        """Test time_remaining calculates correctly when open."""
        # GIVEN: Open state with future recovery time
        breaker._state.state = "OPEN"
        breaker._state.open_until = 100.0
        mock_clock.current_time = 40.0

        # WHEN/THEN: Returns remaining time
        assert breaker.time_remaining() == 60.0

        # GIVEN: Time has passed recovery point
        mock_clock.current_time = 150.0

        # WHEN/THEN: Returns 0 (no negative values)
        assert breaker.time_remaining() == 0.0

    @pytest.mark.asyncio
    async def test_open_for_method(self, breaker, mock_clock):
        """Test open_for() forces circuit open for specific duration."""
        # GIVEN: Closed circuit
        assert breaker.state() == "CLOSED"
        mock_clock.current_time = 10.0

        # WHEN: Opening for 30 seconds
        await breaker.open_for(30.0)

        # THEN: Circuit is open with correct recovery time
        assert breaker.state() == "OPEN"
        assert breaker._state.open_until == 40.0
        assert breaker._state.failures == 0  # Resets failures

    @pytest.mark.asyncio
    async def test_open_for_with_negative_duration(self, breaker, mock_clock):
        """Test open_for() handles negative duration gracefully."""
        # GIVEN: Closed circuit
        mock_clock.current_time = 10.0

        # WHEN: Opening with negative duration
        await breaker.open_for(-10.0)

        # THEN: Circuit opens but immediately recoverable
        assert breaker.state() == "OPEN"
        assert breaker._state.open_until == 10.0  # Current time (immediate recovery)

    @pytest.mark.asyncio
    async def test_record_failure_closed_to_open(self, breaker):
        """Test recording failures transitions from CLOSED to OPEN."""
        # GIVEN: Closed circuit
        assert breaker.state() == "CLOSED"

        # WHEN: Recording first failure
        await breaker.record_failure()

        # THEN: Still closed, failure counted
        assert breaker.state() == "CLOSED"
        assert breaker._state.failures == 1

        # WHEN: Recording second failure (reaches threshold)
        await breaker.record_failure()

        # THEN: Circuit opens
        assert breaker.state() == "OPEN"
        assert breaker._state.failures == 0  # Reset on open

    @pytest.mark.asyncio
    async def test_record_failure_half_open_to_open(self, breaker, mock_clock):
        """Test failures in HALF_OPEN state reopens circuit using same threshold."""
        # GIVEN: Half-open state
        breaker._state.state = "HALF_OPEN"
        breaker._state.failures = 0
        mock_clock.current_time = 100.0

        # WHEN: Recording single failure
        await breaker.record_failure()

        # THEN: Still half-open (uses same threshold as closed)
        assert breaker.state() == "HALF_OPEN"
        assert breaker._state.failures == 1

        # WHEN: Recording second failure (reaches threshold)
        await breaker.record_failure()

        # THEN: Now opens
        assert breaker.state() == "OPEN"
        assert breaker._state.open_until == 160.0  # 100 + 60 recovery

    @pytest.mark.asyncio
    async def test_record_success_resets_failures(self, breaker):
        """Test recording success resets failure count."""
        # GIVEN: Some failures recorded
        breaker._state.failures = 1

        # WHEN: Recording success
        await breaker.record_success()

        # THEN: Failures reset
        assert breaker._state.failures == 0
        assert breaker.state() == "CLOSED"

    @pytest.mark.asyncio
    async def test_record_success_half_open_to_closed(self, breaker):
        """Test success in HALF_OPEN closes circuit."""
        # GIVEN: Half-open state
        breaker._state.state = "HALF_OPEN"
        breaker._state.half_open_trials = 1

        # WHEN: Recording success
        await breaker.record_success()

        # THEN: Circuit closes
        assert breaker.state() == "CLOSED"
        assert breaker._state.failures == 0

    @pytest.mark.asyncio
    async def test_record_success_multiple_trials(self):
        """Test multiple successes required in HALF_OPEN with higher threshold."""
        # GIVEN: Breaker requiring 2 successes to close
        breaker = AsyncCircuitBreaker(
            "test", failure_threshold=2, recovery_timeout=60, half_open_max_successes=2
        )
        breaker._state.state = "HALF_OPEN"
        breaker._state.half_open_trials = 2

        # WHEN: First success
        await breaker.record_success()

        # THEN: Still half-open
        assert breaker.state() == "HALF_OPEN"
        assert breaker._state.half_open_trials == 1

        # WHEN: Second success
        await breaker.record_success()

        # THEN: Now closed
        assert breaker.state() == "CLOSED"

    @pytest.mark.asyncio
    async def test_call_success_path(self, breaker):
        """Test successful call through breaker."""

        # GIVEN: Closed circuit and successful function
        async def successful_fn():
            return "success"

        # WHEN: Calling through breaker
        result = await breaker.call(successful_fn)

        # THEN: Returns result and records success
        assert result == "success"
        assert breaker._state.failures == 0
        assert breaker.state() == "CLOSED"

    @pytest.mark.asyncio
    async def test_call_failure_path(self, breaker):
        """Test failed call through breaker."""

        # GIVEN: Function that raises exception
        async def failing_fn():
            raise ValueError("test error")

        # WHEN/THEN: Exception propagated and failure recorded
        with pytest.raises(ValueError, match="test error"):
            await breaker.call(failing_fn)

        assert breaker._state.failures == 1

    @pytest.mark.asyncio
    async def test_call_when_open(self, breaker, mock_clock):
        """Test call raises CircuitOpenError when circuit is open."""
        # GIVEN: Open circuit
        breaker._state.state = "OPEN"
        breaker._state.open_until = 100.0
        mock_clock.current_time = 50.0

        async def test_fn():
            return "should not execute"

        # WHEN/THEN: Raises CircuitOpenError
        with pytest.raises(CircuitOpenError) as exc_info:
            await breaker.call(test_fn)

        assert "50.0s" in str(exc_info.value)  # Shows remaining time

    @pytest.mark.asyncio
    async def test_allow_transitions_to_half_open(self, breaker, mock_clock):
        """Test _allow transitions from OPEN to HALF_OPEN after recovery."""
        # GIVEN: Open circuit past recovery time
        breaker._state.state = "OPEN"
        breaker._state.open_until = 100.0
        mock_clock.current_time = 101.0

        # WHEN: Checking if allowed
        allowed = await breaker._allow()

        # THEN: Allowed and transitioned to half-open
        assert allowed
        assert breaker.state() == "HALF_OPEN"
        assert breaker._state.half_open_trials == 1

    @pytest.mark.asyncio
    async def test_concurrent_calls_thread_safety(self, breaker):
        """Test concurrent calls maintain thread safety."""
        # GIVEN: Multiple concurrent failure recordings
        failure_tasks = []
        for _ in range(10):
            failure_tasks.append(breaker.record_failure())

        # WHEN: Executing concurrently
        await asyncio.gather(*failure_tasks)

        # THEN: State is consistent (should be OPEN after 2 failures)
        assert breaker.state() == "OPEN"
        # Note: Due to race conditions, failures may be > 0 as concurrent tasks
        # continue recording failures even after circuit opens

    @pytest.mark.asyncio
    async def test_concurrent_allow_checks(self, breaker, mock_clock):
        """Test concurrent _allow checks don't cause race conditions."""
        # GIVEN: Circuit about to transition from OPEN to HALF_OPEN
        breaker._state.state = "OPEN"
        breaker._state.open_until = 100.0
        mock_clock.current_time = 101.0

        # WHEN: Multiple concurrent allow checks
        results = await asyncio.gather(
            breaker._allow(), breaker._allow(), breaker._allow()
        )

        # THEN: All return True (allowed) and state is consistent
        assert all(results)
        assert breaker.state() == "HALF_OPEN"


class TestCircuitBreakerHTTPX:
    """Test CircuitBreakerHTTPX adapter functionality."""

    @pytest.mark.asyncio
    async def test_init_validates_client(self):
        """Test initialization validates httpx client type."""
        # GIVEN: Non-httpx client
        not_httpx = MagicMock()
        breaker = AsyncCircuitBreaker("test", failure_threshold=2, recovery_timeout=60)

        # WHEN/THEN: Raises assertion error
        with pytest.raises(AssertionError):
            CircuitBreakerHTTPX(not_httpx, breaker)

    @pytest.mark.asyncio
    async def test_successful_request(self, mock_httpx_client, breaker):
        """Test successful HTTP request through adapter."""
        # GIVEN: Successful response
        mock_response = SimpleNamespace(status_code=200, headers={})
        mock_httpx_client.request.return_value = mock_response

        adapter = CircuitBreakerHTTPX(mock_httpx_client, breaker)

        # WHEN: Making request
        result = await adapter.request("GET", "http://test.com")

        # THEN: Returns response and records success
        assert result == mock_response
        assert breaker._state.failures == 0
        mock_httpx_client.request.assert_called_once_with("GET", "http://test.com")

    @pytest.mark.asyncio
    async def test_5xx_response_records_failure(self, mock_httpx_client, breaker):
        """Test 5xx responses are treated as failures."""
        # GIVEN: 500 response
        mock_response = SimpleNamespace(status_code=500, headers={})
        mock_httpx_client.request.return_value = mock_response

        adapter = CircuitBreakerHTTPX(mock_httpx_client, breaker)

        # WHEN: Making request
        result = await adapter.request("GET", "http://test.com")

        # THEN: Returns response but records failure
        assert result == mock_response
        assert breaker._state.failures == 1

    @pytest.mark.asyncio
    async def test_429_response_records_failure(self, mock_httpx_client, breaker):
        """Test 429 responses are treated as failures."""
        # GIVEN: 429 response without Retry-After
        mock_response = SimpleNamespace(status_code=429, headers={})
        mock_httpx_client.request.return_value = mock_response

        adapter = CircuitBreakerHTTPX(mock_httpx_client, breaker)

        # WHEN: Making request
        result = await adapter.request("GET", "http://test.com")

        # THEN: Returns response and records failure
        assert result == mock_response
        assert breaker._state.failures == 1

    @pytest.mark.asyncio
    async def test_429_with_retry_after_opens_circuit(
        self, mock_httpx_client, breaker, mock_clock
    ):
        """Test 429 with Retry-After header opens circuit for specified duration."""
        # GIVEN: 429 response with Retry-After header
        mock_response = SimpleNamespace(status_code=429, headers={"Retry-After": "30"})
        mock_httpx_client.request.return_value = mock_response
        mock_clock.current_time = 10.0

        adapter = CircuitBreakerHTTPX(mock_httpx_client, breaker)

        # WHEN: Making request
        result = await adapter.request("GET", "http://test.com")

        # THEN: Opens circuit for Retry-After duration
        assert result == mock_response
        assert breaker.state() == "OPEN"
        assert breaker._state.open_until == 40.0  # 10 + 30

    @pytest.mark.asyncio
    async def test_429_with_invalid_retry_after(self, mock_httpx_client, breaker):
        """Test 429 with invalid Retry-After falls back to normal failure."""
        # GIVEN: 429 with non-numeric Retry-After
        mock_response = SimpleNamespace(
            status_code=429, headers={"Retry-After": "Wed, 21 Oct 2025 07:28:00 GMT"}
        )
        mock_httpx_client.request.return_value = mock_response

        adapter = CircuitBreakerHTTPX(mock_httpx_client, breaker)

        # WHEN: Making request
        result = await adapter.request("GET", "http://test.com")

        # THEN: Records normal failure (doesn't parse HTTP-date)
        assert result == mock_response
        assert breaker._state.failures == 1
        assert breaker.state() == "CLOSED"  # Not immediately opened

    @pytest.mark.asyncio
    async def test_4xx_responses_not_failures_by_default(
        self, mock_httpx_client, breaker
    ):
        """Test 4xx responses (except 429) are not failures by default."""
        # GIVEN: Various 4xx responses
        for status_code in [400, 401, 403, 404]:
            mock_response = SimpleNamespace(status_code=status_code, headers={})
            mock_httpx_client.request.return_value = mock_response
            breaker._state.failures = 0  # Reset

            adapter = CircuitBreakerHTTPX(mock_httpx_client, breaker)

            # WHEN: Making request
            result = await adapter.request("GET", "http://test.com")

            # THEN: Not counted as failure
            assert result == mock_response
            assert breaker._state.failures == 0

    @pytest.mark.asyncio
    async def test_custom_failure_predicate(self, mock_httpx_client, breaker):
        """Test custom failure predicate overrides default behavior."""

        # GIVEN: Custom predicate that treats 404 as failure
        def is_failure(response):
            return response.status_code == 404

        mock_response = SimpleNamespace(status_code=404, headers={})
        mock_httpx_client.request.return_value = mock_response

        adapter = CircuitBreakerHTTPX(
            mock_httpx_client, breaker, treat_status_as_failure=is_failure
        )

        # WHEN: Making request
        result = await adapter.request("GET", "http://test.com")

        # THEN: 404 is treated as failure
        assert result == mock_response
        assert breaker._state.failures == 1

    @pytest.mark.asyncio
    async def test_network_exception_records_failure(self, mock_httpx_client, breaker):
        """Test network exceptions are recorded as failures."""
        # GIVEN: Network error
        mock_httpx_client.request.side_effect = httpx.NetworkError("Connection failed")

        adapter = CircuitBreakerHTTPX(mock_httpx_client, breaker)

        # WHEN/THEN: Exception propagated and failure recorded
        with pytest.raises(httpx.NetworkError):
            await adapter.request("GET", "http://test.com")

        assert breaker._state.failures == 1

    @pytest.mark.asyncio
    async def test_fast_fail_when_circuit_open(
        self, mock_httpx_client, breaker, mock_clock
    ):
        """Test fast-fail behavior when circuit is open."""
        # GIVEN: Open circuit
        breaker._state.state = "OPEN"
        breaker._state.open_until = 100.0
        mock_clock.current_time = 50.0

        adapter = CircuitBreakerHTTPX(mock_httpx_client, breaker)

        # WHEN/THEN: Raises CircuitOpenError without calling client
        with pytest.raises(CircuitOpenError):
            await adapter.request("GET", "http://test.com")

        mock_httpx_client.request.assert_not_called()

    @pytest.mark.asyncio
    async def test_on_open_callback(self, mock_httpx_client, breaker):
        """Test on_open callback is invoked when circuit opens."""
        # GIVEN: Adapter with on_open callback
        on_open_called = False

        async def on_open():
            nonlocal on_open_called
            on_open_called = True

        # Setup responses to trigger circuit opening
        mock_httpx_client.request.return_value = SimpleNamespace(
            status_code=500, headers={}
        )

        adapter = CircuitBreakerHTTPX(mock_httpx_client, breaker, on_open=on_open)

        # WHEN: Making requests to open circuit
        await adapter.request("GET", "http://test.com")  # First failure
        assert not on_open_called

        await adapter.request("GET", "http://test.com")  # Second failure opens circuit

        # THEN: Callback was invoked
        assert on_open_called
        assert breaker.state() == "OPEN"

    @pytest.mark.asyncio
    async def test_on_fast_fail_callback(self, mock_httpx_client, breaker, mock_clock):
        """Test on_fast_fail callback is invoked on fast-fail."""
        # GIVEN: Open circuit and callback
        breaker._state.state = "OPEN"
        breaker._state.open_until = 100.0
        mock_clock.current_time = 50.0

        fast_fail_called = False

        async def on_fast_fail():
            nonlocal fast_fail_called
            fast_fail_called = True

        adapter = CircuitBreakerHTTPX(
            mock_httpx_client, breaker, on_fast_fail=on_fast_fail
        )

        # WHEN: Attempting request
        with pytest.raises(CircuitOpenError):
            await adapter.request("GET", "http://test.com")

        # THEN: Callback was invoked
        assert fast_fail_called

    @pytest.mark.asyncio
    async def test_logger_usage(
        self, mock_httpx_client, breaker, mock_logger, mock_clock
    ):
        """Test logger is used for warnings and errors."""
        # GIVEN: Adapter with logger
        adapter = CircuitBreakerHTTPX(mock_httpx_client, breaker, logger=mock_logger)

        # Test 1: Fast-fail warning
        breaker._state.state = "OPEN"
        breaker._state.open_until = 100.0
        mock_clock.current_time = 50.0

        with pytest.raises(CircuitOpenError):
            await adapter.request("GET", "http://test.com/path")

        mock_logger.warning.assert_called()
        warning_call = mock_logger.warning.call_args[0][0]
        assert "fast-fail" in warning_call
        assert "50.0s" in warning_call
        assert "http://test.com/path" in warning_call

        # Test 2: Network error logging
        breaker._state.state = "CLOSED"
        mock_httpx_client.request.side_effect = httpx.NetworkError("Connection failed")

        with pytest.raises(httpx.NetworkError):
            await adapter.request("GET", "http://test.com/error")

        mock_logger.error.assert_called_with(
            "[CB] upstream error via test (url=http://test.com/error)", exc_info=True
        )

    @pytest.mark.asyncio
    async def test_fast_fail_logger_failure_is_best_effort(
        self, mock_httpx_client, breaker, mock_logger, mock_clock
    ):
        """Fast-fail logging should not replace the open-circuit behavior."""
        breaker._state.state = "OPEN"
        breaker._state.open_until = 100.0
        mock_clock.current_time = 50.0
        mock_logger.warning.side_effect = Exception("log failed")

        fast_fail_called = False

        async def on_fast_fail() -> None:
            nonlocal fast_fail_called
            fast_fail_called = True

        adapter = CircuitBreakerHTTPX(
            mock_httpx_client,
            breaker,
            logger=mock_logger,
            on_fast_fail=on_fast_fail,
        )

        with pytest.raises(CircuitOpenError):
            await adapter.request("GET", "http://test.com/path")

        assert fast_fail_called

    @pytest.mark.asyncio
    async def test_upstream_error_logger_failure_is_best_effort(
        self, mock_httpx_client, breaker, mock_logger
    ):
        """Upstream error logging should not replace failure recording or re-raise."""
        mock_httpx_client.request.side_effect = httpx.NetworkError("Connection failed")
        mock_logger.error.side_effect = Exception("log failed")
        adapter = CircuitBreakerHTTPX(mock_httpx_client, breaker, logger=mock_logger)

        with pytest.raises(httpx.NetworkError, match="Connection failed"):
            await adapter.request("GET", "http://test.com/error")

        assert breaker._state.failures == 1

    @pytest.mark.asyncio
    async def test_get_method_delegates_to_request(self, mock_httpx_client, breaker):
        """Test get() method delegates to request()."""
        # GIVEN: Successful response
        mock_response = SimpleNamespace(status_code=200, headers={})
        mock_httpx_client.request.return_value = mock_response

        adapter = CircuitBreakerHTTPX(mock_httpx_client, breaker)

        # WHEN: Using get method
        result = await adapter.get("http://test.com", params={"key": "value"})

        # THEN: Delegates to request with GET method
        assert result == mock_response
        mock_httpx_client.request.assert_called_once_with(
            "GET", "http://test.com", params={"key": "value"}
        )

    @pytest.mark.asyncio
    async def test_post_method_delegates_to_request(self, mock_httpx_client, breaker):
        """Test post() method delegates to request()."""
        # GIVEN: Successful response
        mock_response = SimpleNamespace(status_code=201, headers={})
        mock_httpx_client.request.return_value = mock_response

        adapter = CircuitBreakerHTTPX(mock_httpx_client, breaker)

        # WHEN: Using post method
        result = await adapter.post("http://test.com", json={"data": "test"})

        # THEN: Delegates to request with POST method
        assert result == mock_response
        mock_httpx_client.request.assert_called_once_with(
            "POST", "http://test.com", json={"data": "test"}
        )

    @pytest.mark.asyncio
    async def test_context_manager_methods(self, mock_httpx_client, breaker):
        """Test async context manager methods."""
        # GIVEN: Adapter
        adapter = CircuitBreakerHTTPX(mock_httpx_client, breaker)

        # WHEN: Using as context manager
        async with adapter as ctx:
            # THEN: Returns self and delegates to client
            assert ctx == adapter

        mock_httpx_client.__aenter__.assert_called_once()
        mock_httpx_client.__aexit__.assert_called_once()

    @pytest.mark.asyncio
    async def test_retry_after_float_value(
        self, mock_httpx_client, breaker, mock_clock
    ):
        """Test Retry-After with float value is handled correctly."""
        # GIVEN: 429 with float Retry-After
        mock_response = SimpleNamespace(
            status_code=429, headers={"Retry-After": "15.5"}
        )
        mock_httpx_client.request.return_value = mock_response
        mock_clock.current_time = 0.0

        adapter = CircuitBreakerHTTPX(mock_httpx_client, breaker)

        # WHEN: Making request
        await adapter.request("GET", "http://test.com")

        # THEN: Parses float and opens circuit
        assert breaker.state() == "OPEN"
        assert breaker._state.open_until == 15.5

    @pytest.mark.asyncio
    async def test_exception_during_callback_handled(self, mock_httpx_client, breaker):
        """Test that callbacks must handle their own exceptions."""

        # GIVEN: Callback that raises exception
        async def bad_callback():
            raise RuntimeError("Callback error")

        mock_response = SimpleNamespace(status_code=500, headers={})
        mock_httpx_client.request.return_value = mock_response

        adapter = CircuitBreakerHTTPX(mock_httpx_client, breaker, on_open=bad_callback)

        # WHEN: Making requests to trigger callback
        await adapter.request("GET", "http://test.com")  # First failure

        # THEN: Second failure triggers callback which raises
        with pytest.raises(RuntimeError, match="Callback error"):
            await adapter.request("GET", "http://test.com")

        # The circuit should still be open despite the callback error
        assert breaker.state() == "OPEN"

        # Alternative test: callback that handles its own exceptions
        async def safe_callback():
            try:
                raise RuntimeError("Internal error")
            except RuntimeError:
                pass  # Handled internally

        adapter = CircuitBreakerHTTPX(mock_httpx_client, breaker, on_open=safe_callback)
        breaker._state.state = "CLOSED"  # Reset for test
        breaker._state.failures = 1  # One away from opening

        # This should work fine
        result = await adapter.request("GET", "http://test.com")
        assert result == mock_response


class TestIntegrationScenarios:
    """Test end-to-end integration scenarios."""

    @pytest.mark.asyncio
    async def test_complete_circuit_lifecycle(self, mock_clock):
        """Test complete circuit lifecycle: CLOSED -> OPEN -> HALF_OPEN -> CLOSED."""
        # GIVEN: Fresh circuit breaker and mock client
        breaker = AsyncCircuitBreaker(
            "lifecycle", failure_threshold=2, recovery_timeout=60, clock=mock_clock
        )

        client = MagicMock(spec=httpx.AsyncClient)
        adapter = CircuitBreakerHTTPX(client, breaker)

        # Phase 1: CLOSED - Normal operation
        client.request = AsyncMock(
            return_value=SimpleNamespace(status_code=200, headers={})
        )
        response = await adapter.get("http://api.test/endpoint")
        assert response.status_code == 200
        assert breaker.state() == "CLOSED"

        # Phase 2: Failures trigger OPEN
        client.request = AsyncMock(
            return_value=SimpleNamespace(status_code=500, headers={})
        )
        await adapter.get("http://api.test/endpoint")  # First failure
        assert breaker.state() == "CLOSED"

        await adapter.get("http://api.test/endpoint")  # Second failure - opens
        assert breaker.state() == "OPEN"

        # Phase 3: Fast-fail while OPEN
        with pytest.raises(CircuitOpenError):
            await adapter.get("http://api.test/endpoint")

        # Phase 4: Time passes, transitions to HALF_OPEN
        mock_clock.current_time = 61.0  # Past recovery timeout
        client.request = AsyncMock(
            return_value=SimpleNamespace(status_code=200, headers={})
        )

        # First request after recovery transitions to HALF_OPEN
        response = await adapter.get("http://api.test/endpoint")
        assert response.status_code == 200
        assert breaker.state() == "CLOSED"  # Success in HALF_OPEN closes circuit

        # Phase 5: Back to normal operation
        response = await adapter.get("http://api.test/endpoint")
        assert response.status_code == 200
        assert breaker.state() == "CLOSED"

    @pytest.mark.asyncio
    async def test_concurrent_requests_during_state_transitions(self):
        """Test handling of concurrent requests during state transitions."""
        # GIVEN: Circuit near failure threshold
        breaker = AsyncCircuitBreaker(
            "concurrent", failure_threshold=2, recovery_timeout=60
        )
        client = MagicMock(spec=httpx.AsyncClient)

        # Simulate mix of successes and failures
        responses = [
            SimpleNamespace(status_code=500, headers={}),  # Failure 1
            SimpleNamespace(status_code=200, headers={}),  # Success (resets)
            SimpleNamespace(status_code=500, headers={}),  # Failure 1 again
            SimpleNamespace(status_code=500, headers={}),  # Failure 2 (opens)
        ]
        client.request = AsyncMock(side_effect=responses)

        adapter = CircuitBreakerHTTPX(client, breaker)

        # WHEN: Making concurrent requests
        results = await asyncio.gather(
            adapter.get("http://api.test/1"),
            adapter.get("http://api.test/2"),
            adapter.get("http://api.test/3"),
            adapter.get("http://api.test/4"),
            return_exceptions=True,
        )

        # THEN: State transitions handled correctly
        # Some requests succeed, last one triggers open
        successful_responses = [r for r in results if hasattr(r, "status_code")]
        assert len(successful_responses) == 4
        assert breaker.state() == "OPEN"


class TestEdgeCasesAndBoundaries:
    """Test edge cases and boundary conditions."""

    @pytest.mark.asyncio
    async def test_zero_recovery_timeout(self):
        """Test circuit with zero recovery timeout."""
        # GIVEN: Zero recovery timeout
        breaker = AsyncCircuitBreaker("test", failure_threshold=1, recovery_timeout=0.0)

        # WHEN: Circuit opens
        await breaker.record_failure()
        assert breaker.state() == "OPEN"

        # THEN: Immediately recoverable
        assert await breaker._allow()  # Transitions to HALF_OPEN
        assert breaker.state() == "HALF_OPEN"

    @pytest.mark.asyncio
    async def test_extremely_high_failure_threshold(self):
        """Test circuit with very high failure threshold."""
        # GIVEN: Threshold of 1000
        breaker = AsyncCircuitBreaker(
            "test", failure_threshold=1000, recovery_timeout=60
        )

        # WHEN: Recording many failures
        for _ in range(999):
            await breaker.record_failure()

        # THEN: Still closed
        assert breaker.state() == "CLOSED"
        assert breaker._state.failures == 999

        # WHEN: One more failure
        await breaker.record_failure()

        # THEN: Finally opens
        assert breaker.state() == "OPEN"

    @pytest.mark.asyncio
    async def test_empty_url_handling(self, mock_httpx_client, breaker):
        """Test adapter handles empty URLs gracefully."""
        # GIVEN: Empty URL
        mock_response = SimpleNamespace(status_code=200, headers={})
        mock_httpx_client.request.return_value = mock_response

        adapter = CircuitBreakerHTTPX(mock_httpx_client, breaker)

        # WHEN: Requesting with empty URL
        result = await adapter.request("GET", "")

        # THEN: Passes through to client
        assert result == mock_response
        mock_httpx_client.request.assert_called_once_with("GET", "")

    @pytest.mark.asyncio
    async def test_none_headers_handling(self, mock_httpx_client, breaker):
        """Test adapter handles None headers gracefully."""
        # GIVEN: Response with None headers
        mock_response = SimpleNamespace(status_code=429, headers=None)
        mock_httpx_client.request.return_value = mock_response

        adapter = CircuitBreakerHTTPX(mock_httpx_client, breaker)

        # WHEN: Making request
        result = await adapter.request("GET", "http://test.com")

        # THEN: Handles gracefully without crashing
        assert result == mock_response
        assert breaker._state.failures == 1  # Records as normal failure
