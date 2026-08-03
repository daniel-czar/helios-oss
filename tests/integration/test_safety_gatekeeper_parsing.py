"""
Integration tests for SafetyGatekeeper pause-state parsing.

These tests validate the safety-critical FAIL-CLOSED contract:
- Any DB error or parse error => paused=True
- Missing key/null => paused=False (default state)
- force_clear overrides paused
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from helios.trading.common.safety import SafetyGatekeeper

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_pause_check_fail_closed_on_db_error(mock_db_core: Any) -> None:
    gate = SafetyGatekeeper(mock_db_core)
    mock_db_core._execute_query_async = AsyncMock(side_effect=RuntimeError("db down"))
    assert await gate.is_trading_paused() is True


@pytest.mark.asyncio
async def test_pause_check_db_error_logger_failure_is_best_effort(
    mock_db_core: Any,
) -> None:
    gate = SafetyGatekeeper(mock_db_core)
    gate.logger.error = MagicMock(side_effect=RuntimeError("logger down"))
    mock_db_core._execute_query_async = AsyncMock(side_effect=RuntimeError("db down"))
    assert await gate.is_trading_paused() is True


@pytest.mark.asyncio
async def test_pause_check_fail_closed_on_invalid_json(mock_db_core: Any) -> None:
    gate = SafetyGatekeeper(mock_db_core)
    mock_db_core._execute_query_async = AsyncMock(return_value={"value": "{not json"})
    assert await gate.is_trading_paused() is True


@pytest.mark.asyncio
async def test_pause_check_force_clear_overrides_paused(mock_db_core: Any) -> None:
    gate = SafetyGatekeeper(mock_db_core)
    mock_db_core._execute_query_async = AsyncMock(
        return_value={"value": '{"paused": true, "force_clear": true}'}
    )
    assert await gate.is_trading_paused() is False


@pytest.mark.asyncio
async def test_pause_check_force_clear_logger_failure_is_best_effort(
    mock_db_core: Any,
) -> None:
    gate = SafetyGatekeeper(mock_db_core)
    gate.logger.info = MagicMock(side_effect=RuntimeError("logger down"))
    mock_db_core._execute_query_async = AsyncMock(
        return_value={"value": '{"paused": true, "force_clear": true}'}
    )
    assert await gate.is_trading_paused() is False


@pytest.mark.asyncio
async def test_pause_check_defaults_false_when_payload_missing_paused_key(
    mock_db_core: Any,
) -> None:
    gate = SafetyGatekeeper(mock_db_core)
    mock_db_core._execute_query_async = AsyncMock(
        return_value={"value": {"foo": "bar"}}
    )
    assert await gate.is_trading_paused() is False
