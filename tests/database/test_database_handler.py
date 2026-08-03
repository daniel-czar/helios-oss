"""Unit tests for `helios.database.database_handler.DatabaseHandler`."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from helios.database.database_handler import DatabaseHandler


class TestCompatibilityPassthrough:
    """Tests for backward-compatible query passthrough helpers."""

    @pytest.mark.asyncio
    @pytest.mark.filterwarnings(
        "ignore:DatabaseHandler is deprecated and will be removed in v2.0.*:DeprecationWarning"
    )
    async def test_execute_query_async_passthrough_supports_mapping_params(
        self, mock_app_config
    ) -> None:
        """`_execute_query_async` preserves the named-parameter mapping contract."""
        mock_pool = MagicMock()
        mock_app_config.DB_POOL_MIN_CONNECTIONS = 2
        mock_app_config.DB_POOL_MAX_CONNECTIONS = 10

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            handler = DatabaseHandler(
                "postgresql://test:test@localhost:5432/test", mock_app_config
            )

        handler._core._execute_query_async = AsyncMock(return_value={"ok": True})
        named_params = {"pool_address": "pool_1"}

        result = await handler._execute_query_async(
            "SELECT %(pool_address)s AS pool_address",
            params=named_params,
            fetch="one",
            session="session",
        )

        assert result == {"ok": True}
        handler._core._execute_query_async.assert_awaited_once_with(
            "SELECT %(pool_address)s AS pool_address",
            named_params,
            fetch="one",
            session="session",
        )
