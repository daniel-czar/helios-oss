"""Dune API client for periodic exchange-wallet snapshot refreshes."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Literal, Optional, TypedDict, cast
from urllib.parse import urlencode

import aiohttp


DunePerformance = Literal["medium", "large"]
_RETRYABLE_HTTP_STATUSES = {408, 429, 500, 502, 503, 504}
_TERMINAL_STATES = {
    "QUERY_STATE_COMPLETED",
    "QUERY_STATE_COMPLETED_PARTIAL",
    "QUERY_STATE_FAILED",
    "QUERY_STATE_CANCELED",
    "QUERY_STATE_EXPIRED",
}
_SUCCESS_STATES = {"QUERY_STATE_COMPLETED", "QUERY_STATE_COMPLETED_PARTIAL"}


@dataclass(frozen=True)
class DuneConfig:
    """Configuration for the Dune API client."""

    api_key: str
    base_url: str = "https://api.dune.com/api/v1"
    timeout_seconds: int = 30
    poll_interval_seconds: float = 2.0
    max_poll_seconds: int = 300
    max_retries: int = 3


def _retry_delay_seconds(attempt: int) -> float:
    """Return a simple exponential backoff delay."""
    return min(8.0, float(2**attempt))


class DuneExecutionErrorBody(TypedDict, total=False):
    """Error details returned by Dune for failed executions."""

    type: str
    message: str
    metadata: dict[str, object]


class DuneExecutionResponse(TypedDict, total=False):
    """Response from SQL execution submission."""

    execution_id: str
    state: str


class DuneExecutionStatusResponse(TypedDict, total=False):
    """Response from execution status polling."""

    execution_id: str
    is_execution_finished: bool
    state: str
    error: DuneExecutionErrorBody
    execution_cost_credits: int | float


@dataclass(frozen=True)
class DuneCsvExecutionResult:
    """Completed Dune execution plus CSV output."""

    execution_id: str
    state: str
    csv_text: str
    execution_cost_credits: int | float | None = None


class DuneAPIError(RuntimeError):
    """Raised for HTTP-level Dune API failures."""

    def __init__(self, *, status: int, method: str, url: str, message: str) -> None:
        super().__init__(f"{status} {message} ({method} {url})")
        self.status = int(status)
        self.method = str(method)
        self.url = str(url)
        self.message = str(message)


class DuneExecutionFailedError(RuntimeError):
    """Raised when a Dune query execution ends unsuccessfully."""


class DuneExecutionTimeoutError(TimeoutError):
    """Raised when a Dune execution does not finish within the timeout."""


class DuneClient:
    """Thin async client for the Dune executions API."""

    def __init__(self, config: DuneConfig) -> None:
        self._cfg = config
        self._session: Optional[aiohttp.ClientSession] = None

    async def __aenter__(self) -> "DuneClient":
        if self._session is None:
            timeout = aiohttp.ClientTimeout(total=self._cfg.timeout_seconds)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    async def close(self) -> None:
        """Close the underlying HTTP session."""
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    async def execute_sql(
        self,
        sql: str,
        *,
        performance: DunePerformance = "medium",
    ) -> DuneExecutionResponse:
        """Submit raw SQL for execution and return the execution envelope."""
        payload: dict[str, object] = {"sql": sql, "performance": performance}
        response = await self._request_json("POST", "/sql/execute", json=payload)
        execution_id = str(response.get("execution_id", "")).strip()
        if not execution_id:
            raise RuntimeError("Dune execute_sql response did not include execution_id")
        return cast(DuneExecutionResponse, response)

    async def get_execution_status(
        self,
        execution_id: str,
    ) -> DuneExecutionStatusResponse:
        """Return the latest status for one execution."""
        response = await self._request_json(
            "GET",
            f"/execution/{execution_id}/status",
        )
        return cast(DuneExecutionStatusResponse, response)

    async def get_execution_result_csv(
        self,
        execution_id: str,
        *,
        allow_partial_results: bool = False,
    ) -> str:
        """Return CSV output for a completed execution."""
        query_params: dict[str, str] = {}
        if allow_partial_results:
            query_params["allow_partial_results"] = "true"
        query_suffix = f"?{urlencode(query_params)}" if query_params else ""
        return await self._request_text(
            "GET",
            f"/execution/{execution_id}/results/csv{query_suffix}",
        )

    async def wait_for_execution(
        self,
        execution_id: str,
    ) -> DuneExecutionStatusResponse:
        """Poll until the target execution reaches a terminal state."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + float(self._cfg.max_poll_seconds)

        while True:
            status = await self.get_execution_status(execution_id)
            state = str(status.get("state", "")).strip()
            is_finished = bool(status.get("is_execution_finished")) or (
                state in _TERMINAL_STATES
            )
            if is_finished:
                if state not in _SUCCESS_STATES:
                    error = status.get("error", {})
                    error_message = str(error.get("message", "")).strip()
                    detail = error_message or "Execution finished in a failure state"
                    raise DuneExecutionFailedError(
                        f"Dune execution {execution_id} ended in {state}: {detail}"
                    )
                return status

            if loop.time() >= deadline:
                raise DuneExecutionTimeoutError(
                    "Timed out waiting for Dune execution "
                    f"{execution_id} after {self._cfg.max_poll_seconds} seconds"
                )
            await asyncio.sleep(self._cfg.poll_interval_seconds)

    async def run_sql_to_csv(
        self,
        sql: str,
        *,
        performance: DunePerformance = "medium",
        allow_partial_results: bool = False,
    ) -> DuneCsvExecutionResult:
        """Execute SQL, wait for completion, and return CSV output."""
        submitted = await self.execute_sql(sql, performance=performance)
        execution_id = str(submitted["execution_id"])
        status = await self.wait_for_execution(execution_id)
        csv_text = await self.get_execution_result_csv(
            execution_id,
            allow_partial_results=allow_partial_results,
        )
        return DuneCsvExecutionResult(
            execution_id=execution_id,
            state=str(status.get("state", "")),
            csv_text=csv_text,
            execution_cost_credits=status.get("execution_cost_credits"),
        )

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, object] | None = None,
    ) -> dict[str, Any]:
        """Issue a JSON request and return the decoded body."""
        session = await self._require_session()
        url = f"{self._cfg.base_url.rstrip('/')}{path}"
        for attempt in range(max(1, self._cfg.max_retries)):
            try:
                async with session.request(
                    method,
                    url,
                    headers=self._headers(),
                    json=json,
                ) as response:
                    if response.status >= 400:
                        if (
                            response.status in _RETRYABLE_HTTP_STATUSES
                            and attempt + 1 < self._cfg.max_retries
                        ):
                            await asyncio.sleep(_retry_delay_seconds(attempt))
                            continue
                        raise DuneAPIError(
                            status=response.status,
                            method=method,
                            url=url,
                            message=await self._error_message(response),
                        )
                    payload = await response.json()
                    if not isinstance(payload, dict):
                        raise RuntimeError(
                            f"Dune API returned non-object JSON for {method} {url}"
                        )
                    return payload
            except (
                aiohttp.ClientConnectionError,
                aiohttp.ClientPayloadError,
                asyncio.TimeoutError,
            ):
                if attempt + 1 < self._cfg.max_retries:
                    await asyncio.sleep(_retry_delay_seconds(attempt))
                    continue
                raise
        raise RuntimeError(
            f"Dune JSON request exhausted without returning: {method} {url}"
        )

    async def _request_text(
        self,
        method: str,
        path: str,
    ) -> str:
        """Issue a text request and return the response body."""
        session = await self._require_session()
        url = f"{self._cfg.base_url.rstrip('/')}{path}"
        for attempt in range(max(1, self._cfg.max_retries)):
            try:
                async with session.request(
                    method,
                    url,
                    headers=self._headers(),
                ) as response:
                    if response.status >= 400:
                        if (
                            response.status in _RETRYABLE_HTTP_STATUSES
                            and attempt + 1 < self._cfg.max_retries
                        ):
                            await asyncio.sleep(_retry_delay_seconds(attempt))
                            continue
                        raise DuneAPIError(
                            status=response.status,
                            method=method,
                            url=url,
                            message=await self._error_message(response),
                        )
                    return await response.text()
            except (
                aiohttp.ClientConnectionError,
                aiohttp.ClientPayloadError,
                asyncio.TimeoutError,
            ):
                if attempt + 1 < self._cfg.max_retries:
                    await asyncio.sleep(_retry_delay_seconds(attempt))
                    continue
                raise
        raise RuntimeError(
            f"Dune text request exhausted without returning: {method} {url}"
        )

    async def _require_session(self) -> aiohttp.ClientSession:
        """Return the initialized session or raise when misused."""
        if self._session is None:
            raise RuntimeError("DuneClient session is not initialized; use async with")
        return self._session

    def _headers(self) -> dict[str, str]:
        """Return request headers for Dune API calls."""
        return {
            "Content-Type": "application/json",
            "X-Dune-API-Key": self._cfg.api_key,
        }

    async def _error_message(self, response: aiohttp.ClientResponse) -> str:
        """Return a readable error string from a failed response."""
        try:
            payload = await response.json()
        except Exception:
            text = await response.text()
            return text.strip() or response.reason or "Dune API request failed"
        if isinstance(payload, dict):
            error = payload.get("error")
            if isinstance(error, dict):
                message = error.get("message")
                if isinstance(message, str) and message.strip():
                    return message.strip()
            if isinstance(error, str) and error.strip():
                return error.strip()
            message = payload.get("message")
            if isinstance(message, str) and message.strip():
                return message.strip()
        return response.reason or "Dune API request failed"
