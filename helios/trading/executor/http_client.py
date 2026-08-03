# helios/trading/executor/http_client.py
"""HTTP client with circuit breaker for Jupiter API requests."""

import asyncio
import logging
import random
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Dict, Optional

import httpx

from helios.utils.circuit_breaker import (
    AsyncCircuitBreaker,
    CircuitBreakerHTTPX,
    CircuitOpenError,
)
from helios.constants import (
    CB_HALF_OPEN_MAX_SUCCESSES,
    JUPITER_API_TIMEOUT_SECONDS,
    JUPITER_BACKOFF_CAP_SECONDS,
    JUPITER_MAX_RETRIES,
)
from .types import ApiError, RETRYABLE_5XX

if TYPE_CHECKING:
    from helios.config import AppConfig
    from helios.trading.metrics import TradingMetricsManager


class JupiterHttpClient:
    """HTTP client for Jupiter API with circuit breaker and retry logic."""

    def __init__(
        self,
        config: "AppConfig",
        metrics: Optional["TradingMetricsManager"],
        base_url: str,
        headers: Optional[Dict[str, str]] = None,
    ) -> None:
        self._config = config
        self._metrics = metrics
        self._base_url = base_url
        self._headers = headers or {}
        self._logger = logging.getLogger(self.__class__.__name__)

        raw = httpx.AsyncClient(timeout=JUPITER_API_TIMEOUT_SECONDS)
        self._cb = AsyncCircuitBreaker(
            name="jupiter",
            failure_threshold=config.JUPITER_CB_FAILURES,
            recovery_timeout=config.JUPITER_CB_RECOVERY_SECONDS,
            half_open_max_successes=CB_HALF_OPEN_MAX_SUCCESSES,
        )

        async def _on_open() -> None:
            if self._metrics:
                try:
                    await self._metrics.increment_circuit_breaker_trip("jupiter")
                except Exception as metric_exc:
                    self._log_best_effort(
                        self._logger.warning,
                        "Failed to record jupiter circuit breaker trip metric: %s",
                        metric_exc,
                    )

        async def _on_fast_fail() -> None:
            if self._metrics:
                try:
                    await self._metrics.increment_circuit_breaker_fast_fail("jupiter")
                except Exception as metric_exc:
                    self._log_best_effort(
                        self._logger.warning,
                        "Failed to record jupiter circuit breaker fast-fail metric: %s",
                        metric_exc,
                    )

        self._http = CircuitBreakerHTTPX(
            raw,
            self._cb,
            logger=self._logger,
            on_open=_on_open,
            on_fast_fail=_on_fast_fail,
        )
        self.client = self._http.client

    def _log_best_effort(
        self,
        log_method: Callable[..., object],
        message: str,
        *args: object,
        **kwargs: object,
    ) -> None:
        """Emit a log message without letting logger failures alter behavior."""
        try:
            log_method(message, *args, **kwargs)
        except Exception:
            pass

    @property
    def base_url(self) -> str:
        return self._base_url

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """Make an HTTP request through the circuit breaker."""
        try:
            if "headers" in kwargs:
                kwargs["headers"] = {**self._headers, **kwargs["headers"]}
            else:
                kwargs["headers"] = self._headers
            return await self._http.request(method, url, **kwargs)
        except CircuitOpenError:
            raise ApiError("Jupiter circuit open; fast-fail")

    async def make_request(
        self, method: str, url: str, **kwargs: Any
    ) -> Dict[str, Any]:
        """HTTP call with bounded retries, 429 handling, and jittered backoff."""
        attempts = JUPITER_MAX_RETRIES + 1
        cap = JUPITER_BACKOFF_CAP_SECONDS
        last_err: Optional[Exception] = None

        for i in range(1, attempts + 1):
            try:
                self._log_best_effort(
                    self._logger.debug,
                    f"Jupiter {method} {url} (attempt {i}/{attempts})",
                )
                resp = await self.request(method, url, **kwargs)

                if 200 <= resp.status_code < 300:
                    try:
                        return resp.json()
                    except ValueError as e:
                        msg = f"Jupiter JSON decode error ({resp.status_code}): {resp.text[:200]}"
                        self._log_best_effort(self._logger.error, msg)
                        raise ApiError(msg) from e

                if resp.status_code == 429:
                    retry_after = resp.headers.get("Retry-After")
                    try:
                        wait = min(float(retry_after), 30.0) if retry_after else 5.0
                    except (TypeError, ValueError):
                        wait = 5.0
                    if i < attempts:
                        self._log_best_effort(
                            self._logger.warning,
                            f"Jupiter rate limited. Sleeping {wait:.1f}s...",
                        )
                        await asyncio.sleep(wait)
                        continue
                    else:
                        break

                if 400 <= resp.status_code < 500:
                    msg = f"Jupiter client error {resp.status_code}: {resp.text[:200]}"
                    self._log_best_effort(self._logger.error, msg)
                    raise ApiError(msg)

                if resp.status_code in RETRYABLE_5XX:
                    if i < attempts:
                        backoff = min(2 ** (i - 1), cap) + random.random() / 10.0
                        self._log_best_effort(
                            self._logger.warning,
                            f"Jupiter {resp.status_code}. Retrying in {backoff:.2f}s...",
                        )
                        await asyncio.sleep(backoff)
                        continue
                    else:
                        break

                raise ApiError(
                    f"Unexpected Jupiter response {resp.status_code}: {resp.text[:200]}"
                )

            except (
                httpx.TimeoutException,
                httpx.NetworkError,
                httpx.RequestError,
            ) as e:
                last_err = e
                if i < attempts:
                    backoff = min(2 ** (i - 1), cap) + random.random() / 10.0
                    self._log_best_effort(
                        self._logger.warning,
                        f"Jupiter network error {e.__class__.__name__}. Retrying in {backoff:.2f}s...",
                    )
                    await asyncio.sleep(backoff)
                    continue
                else:
                    break

        if self._metrics:
            try:
                await self._metrics.increment_executor_errors(
                    "jupiter_retries_exhausted"
                )
            except Exception as metric_exc:
                self._log_best_effort(
                    self._logger.warning,
                    "Failed to record jupiter_retries_exhausted metric: %s",
                    metric_exc,
                )
        detail = f"last_err={last_err!r}" if last_err else "see logs"
        raise ApiError(f"Jupiter request failed after {attempts} attempts; {detail}")

    async def close(self) -> None:
        await self._http.client.aclose()
