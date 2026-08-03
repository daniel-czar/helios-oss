# helios/utils/circuit_breaker.py
"""Async circuit breaker implementation for external HTTP clients with fault isolation."""

from __future__ import annotations
import asyncio
import time
from dataclasses import dataclass
from typing import Any, Callable, Awaitable, Optional


class CircuitOpenError(Exception):
    """Raised on fast-fail when the circuit is OPEN."""

    pass


@dataclass
class _CBState:
    failures: int = 0
    state: str = "CLOSED"  # CLOSED | OPEN | HALF_OPEN
    open_until: float = 0.0
    half_open_trials: int = 1


def _log_best_effort(
    log_method: Optional[Callable[..., Any]],
    message: str,
    *args: Any,
    exc_info: Any | None = None,
) -> None:
    """Emit adapter logs without letting logger failures alter breaker behavior."""
    if log_method is None:
        return
    try:
        if exc_info is None:
            log_method(message, *args)
        else:
            log_method(message, *args, exc_info=exc_info)
    except Exception:
        pass


class AsyncCircuitBreaker:
    """
    Minimal async circuit breaker for external HTTP clients.
    - Failure: exception raised by call OR treat_status_as_failure(resp) == True
    - Success: normal return and treat_status_as_failure(resp) == False
    """

    def __init__(
        self,
        name: str,
        *,
        failure_threshold: int,
        recovery_timeout: float,
        half_open_max_successes: int = 1,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.name = name
        self._failure_threshold = max(1, int(failure_threshold))
        self._recovery_timeout = float(recovery_timeout)
        self._half_open_max_successes = max(1, int(half_open_max_successes))
        self._clock = clock
        self._state = _CBState()
        self._lock = asyncio.Lock()

    def is_open(self) -> bool:
        return self._state.state == "OPEN"

    def state(self) -> str:
        """Return 'CLOSED' | 'OPEN' | 'HALF_OPEN' (for diagnostics)."""
        return self._state.state

    def time_remaining(self) -> float:
        if not self.is_open():
            return 0.0
        return max(0.0, self._state.open_until - self._clock())

    async def open_for(self, seconds: float):
        """Force OPEN for a specific duration (e.g., Retry-After)."""
        async with self._lock:
            self._state.state = "OPEN"
            self._state.open_until = self._clock() + max(0.0, float(seconds))
            self._state.failures = 0

    async def _allow(self) -> bool:
        now = self._clock()
        async with self._lock:
            s = self._state
            if s.state == "OPEN":
                if now < s.open_until:
                    return False
                # Move to HALF_OPEN to allow a probe call
                s.state = "HALF_OPEN"
                s.half_open_trials = self._half_open_max_successes
                return True
            return True

    async def call(self, fn: Callable[[], Awaitable]):
        if not await self._allow():
            raise CircuitOpenError(
                f"Circuit '{self.name}' is OPEN for {self.time_remaining():.1f}s"
            )
        try:
            result = await fn()
        except Exception:
            await self.record_failure()
            raise
        else:
            await self.record_success()
            return result

    async def record_failure(self):
        async with self._lock:
            s = self._state
            s.failures += 1
            if (
                s.state in ("CLOSED", "HALF_OPEN")
                and s.failures >= self._failure_threshold
            ):
                s.state = "OPEN"
                s.open_until = self._clock() + self._recovery_timeout
                s.failures = 0

    async def record_success(self):
        async with self._lock:
            s = self._state
            s.failures = 0
            if s.state == "HALF_OPEN":
                # Require N consecutive successes before fully closing
                s.half_open_trials -= 1
                if s.half_open_trials <= 0:
                    s.state = "CLOSED"


class CircuitBreakerHTTPX:
    """
    Thin adapter that wraps an httpx.AsyncClient with a circuit breaker.
    Usage:
        raw = httpx.AsyncClient(...)
        cb  = AsyncCircuitBreaker("coingecko", failure_threshold=5, recovery_timeout=60)
        http = CircuitBreakerHTTPX(raw, cb, logger=logger, on_open=..., on_fast_fail=...)
        await http.get(url)
    """

    def __init__(
        self,
        client,
        breaker: AsyncCircuitBreaker,
        *,
        logger=None,
        on_open: Optional[Callable[[], Awaitable[None]]] = None,
        on_fast_fail: Optional[Callable[[], Awaitable[None]]] = None,
        treat_status_as_failure: Optional[Callable[[Any], bool]] = None,
    ):
        import httpx  # local import to avoid hard dependency in non-HTTP contexts

        assert isinstance(client, httpx.AsyncClient)
        self.client = client
        self.breaker = breaker
        self.logger = logger
        self.on_open = on_open
        self.on_fast_fail = on_fast_fail
        self._is_failure = (
            treat_status_as_failure
            if treat_status_as_failure is not None
            else (lambda r: r.status_code >= 500 or r.status_code == 429)
        )

    async def request(self, method: str, url: str, **kwargs):
        # Check if circuit allows request
        if not await self.breaker._allow():
            _log_best_effort(
                getattr(self.logger, "warning", None),
                f"[CB] fast-fail: {self.breaker.name} OPEN for {self.breaker.time_remaining():.1f}s (url={url})",
            )
            if self.on_fast_fail:
                await self.on_fast_fail()
            raise CircuitOpenError(
                f"Circuit '{self.breaker.name}' is OPEN for {self.breaker.time_remaining():.1f}s"
            )

        # Make the actual request
        try:
            resp = await self.client.request(method, url, **kwargs)
        except Exception:
            _log_best_effort(
                getattr(self.logger, "error", None),
                f"[CB] upstream error via {self.breaker.name} (url={url})",
                exc_info=True,
            )
            await self.breaker.record_failure()
            raise

        # Check response and record success/failure
        if self._is_failure(resp):
            # Special-case 429: respect Retry-After if present (int or float seconds)
            try:
                if resp.status_code == 429:
                    ra = resp.headers.get("Retry-After")
                    delay = 0.0
                    if ra is not None:
                        try:
                            delay = float(ra)
                        except Exception:
                            delay = 0.0
                    if delay > 0:
                        await self.breaker.open_for(delay)
                    else:
                        await self.breaker.record_failure()
                else:
                    await self.breaker.record_failure()
            except Exception:
                await self.breaker.record_failure()
            if self.breaker.is_open() and self.on_open:
                await self.on_open()
        else:
            await self.breaker.record_success()
        return resp

    async def get(self, url: str, **kwargs):
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs):
        return await self.request("POST", url, **kwargs)

    async def __aenter__(self):
        await self.client.__aenter__()
        return self

    async def __aexit__(self, *args):
        return await self.client.__aexit__(*args)
