from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from helios.providers import dune_client as dune_module
from helios.providers.dune_client import (
    DuneClient,
    DuneConfig,
    DuneExecutionFailedError,
    DuneExecutionTimeoutError,
)


class _FakeResponse:
    def __init__(
        self,
        *,
        status: int = 200,
        json_data: Any = None,
        text_data: str = "",
        reason: str = "OK",
    ) -> None:
        self.status = status
        self._json_data = json_data
        self._text_data = text_data
        self.reason = reason

    async def __aenter__(self) -> "_FakeResponse":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    async def json(self) -> Any:
        if isinstance(self._json_data, Exception):
            raise self._json_data
        return self._json_data

    async def text(self) -> str:
        return self._text_data


class _FakeSession:
    def __init__(self, responses: list[_FakeResponse]) -> None:
        self._responses = responses
        self.closed = False
        self.requests: list[dict[str, object]] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        json: dict[str, object] | None = None,
    ) -> _FakeResponse:
        self.requests.append(
            {
                "method": method,
                "url": url,
                "headers": headers,
                "json": json,
            }
        )
        return self._responses.pop(0)

    async def close(self) -> None:
        self.closed = True


class _TimeoutResponse:
    async def __aenter__(self) -> "_TimeoutResponse":
        raise asyncio.TimeoutError()

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None


@pytest.mark.asyncio
async def test_run_sql_to_csv_executes_polls_and_fetches_csv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_session = _FakeSession(
        [
            _FakeResponse(
                json_data={
                    "execution_id": "exec-1",
                    "state": "QUERY_STATE_PENDING",
                }
            ),
            _FakeResponse(
                json_data={
                    "execution_id": "exec-1",
                    "state": "QUERY_STATE_EXECUTING",
                    "is_execution_finished": False,
                }
            ),
            _FakeResponse(
                json_data={
                    "execution_id": "exec-1",
                    "state": "QUERY_STATE_COMPLETED",
                    "is_execution_finished": True,
                    "execution_cost_credits": 17,
                }
            ),
            _FakeResponse(text_data="wallet_address\nwallet_a\nwallet_b\n"),
        ]
    )
    monkeypatch.setattr(
        dune_module.aiohttp,
        "ClientSession",
        lambda **kwargs: fake_session,
    )

    async with DuneClient(
        DuneConfig(api_key="dune-key", poll_interval_seconds=0)
    ) as client:
        result = await client.run_sql_to_csv("SELECT 1")

    assert result.execution_id == "exec-1"
    assert result.state == "QUERY_STATE_COMPLETED"
    assert result.execution_cost_credits == 17
    assert result.csv_text == "wallet_address\nwallet_a\nwallet_b\n"
    assert fake_session.closed is True
    assert [request["method"] for request in fake_session.requests] == [
        "POST",
        "GET",
        "GET",
        "GET",
    ]
    assert fake_session.requests[0]["json"] == {
        "sql": "SELECT 1",
        "performance": "medium",
    }
    assert fake_session.requests[-1]["url"].endswith("/execution/exec-1/results/csv")


@pytest.mark.asyncio
async def test_run_sql_to_csv_raises_on_failed_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_session = _FakeSession(
        [
            _FakeResponse(
                json_data={
                    "execution_id": "exec-2",
                    "state": "QUERY_STATE_PENDING",
                }
            ),
            _FakeResponse(
                json_data={
                    "execution_id": "exec-2",
                    "state": "QUERY_STATE_FAILED",
                    "is_execution_finished": True,
                    "error": {"message": "bad SQL"},
                }
            ),
        ]
    )
    monkeypatch.setattr(
        dune_module.aiohttp,
        "ClientSession",
        lambda **kwargs: fake_session,
    )

    async with DuneClient(
        DuneConfig(api_key="dune-key", poll_interval_seconds=0)
    ) as client:
        with pytest.raises(DuneExecutionFailedError, match="bad SQL"):
            await client.run_sql_to_csv("SELECT nope")


@pytest.mark.asyncio
async def test_run_sql_to_csv_times_out_when_execution_never_finishes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_session = _FakeSession(
        [
            _FakeResponse(
                json_data={
                    "execution_id": "exec-3",
                    "state": "QUERY_STATE_PENDING",
                }
            ),
            _FakeResponse(
                json_data={
                    "execution_id": "exec-3",
                    "state": "QUERY_STATE_EXECUTING",
                    "is_execution_finished": False,
                }
            ),
        ]
    )
    monkeypatch.setattr(
        dune_module.aiohttp,
        "ClientSession",
        lambda **kwargs: fake_session,
    )

    async with DuneClient(
        DuneConfig(
            api_key="dune-key",
            poll_interval_seconds=0,
            max_poll_seconds=0,
        )
    ) as client:
        with pytest.raises(DuneExecutionTimeoutError, match="exec-3"):
            await client.run_sql_to_csv("SELECT 1")


@pytest.mark.asyncio
async def test_run_sql_to_csv_retries_transient_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_session = _FakeSession(
        [
            _FakeResponse(
                json_data={
                    "execution_id": "exec-4",
                    "state": "QUERY_STATE_PENDING",
                }
            ),
            _FakeResponse(
                json_data={
                    "execution_id": "exec-4",
                    "state": "QUERY_STATE_COMPLETED",
                    "is_execution_finished": True,
                }
            ),
            _FakeResponse(text_data="wallet_address\nwallet_a\n"),
        ]
    )
    original_request = fake_session.request
    timed_out = False

    def _request_with_timeout(
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        json: dict[str, object] | None = None,
    ) -> object:
        nonlocal timed_out
        if not timed_out:
            timed_out = True
            return _TimeoutResponse()
        return original_request(method, url, headers=headers, json=json)

    fake_session.request = _request_with_timeout  # type: ignore[assignment]
    monkeypatch.setattr(
        dune_module.aiohttp,
        "ClientSession",
        lambda **kwargs: fake_session,
    )

    async with DuneClient(
        DuneConfig(api_key="dune-key", poll_interval_seconds=0)
    ) as client:
        with patch("asyncio.sleep", new=AsyncMock(return_value=None)):
            result = await client.run_sql_to_csv("SELECT 1")

    assert result.execution_id == "exec-4"
    assert result.csv_text == "wallet_address\nwallet_a\n"
