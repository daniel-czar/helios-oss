"""Tests proving that logger/metrics failures in DAL modules don't escape to callers.

Each test injects a broken logger and asserts that the primary business logic
path completes with the correct return value or exception type, regardless of
logger health.

Covers: pipeline.py, core.py, trading.py, reaper.py
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional
from unittest.mock import MagicMock, patch, AsyncMock

import psycopg2.errors
import pytest

from helios.constants import USDC_MINT_ADDRESS
from helios.database.exceptions import QueryError


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _broken_logger() -> MagicMock:
    """Logger where every method raises."""
    lg = MagicMock()
    for method in ("debug", "info", "warning", "error", "exception"):
        getattr(lg, method).side_effect = RuntimeError(f"logger.{method} broken")
    return lg


def _mock_core(
    *,
    execute_return: Any = None,
    execute_raise: Optional[Exception] = None,
) -> MagicMock:
    """Minimal DbCore mock for pipeline tests."""
    core = MagicMock()
    core._metrics = None
    core.batch_size_authority_events = 100
    core.batch_size_pool_timeseries = 100
    core.batch_size_token_timeseries = 100
    if execute_raise:
        core._execute_query.side_effect = execute_raise
    else:
        core._execute_query.return_value = execute_return
    return core


# ===========================================================================
# pipeline.py — same-family poison pill tests
# ===========================================================================


class TestPipelineStoreTokenIsolation:
    """store_token: logger failure after successful write must not report failure."""

    def test_logger_failure_after_success_returns_true(self) -> None:
        from helios.database.pipeline import PipelineDataAccess

        core = _mock_core()
        dal = PipelineDataAccess(core)

        with patch("helios.database.pipeline.logger", _broken_logger()):
            result = dal.store_token({"address": "TokenABC", "decimals": 9})

        assert result is True
        core._execute_query.assert_called_once()

    def test_logger_failure_in_except_preserves_query_error(self) -> None:
        from helios.database.pipeline import PipelineDataAccess

        core = _mock_core(execute_raise=QueryError("db down"))
        dal = PipelineDataAccess(core)

        with patch("helios.database.pipeline.logger", _broken_logger()):
            with pytest.raises(QueryError, match="db down"):
                dal.store_token({"address": "TokenABC", "decimals": 9})


class TestPipelineStoreTokenStubIsolation:
    """store_token_stub: logger failure after write must still return True."""

    def test_logger_failure_after_success_returns_true(self) -> None:
        from helios.database.pipeline import PipelineDataAccess

        core = _mock_core()
        dal = PipelineDataAccess(core)

        with patch("helios.database.pipeline.logger", _broken_logger()):
            result = dal.store_token_stub("MintXYZ")

        assert result is True


class TestPipelineStoreTokenStubsBulkIsolation:
    """store_token_stubs_bulk: logger failure after successful bulk insert must not
    trigger the single-insert fallback path (same-family poison pill)."""

    def test_logger_failure_after_bulk_success_does_not_fallback(self) -> None:
        from helios.database.pipeline import PipelineDataAccess

        core = _mock_core()
        # Mock the connection path used by bulk insert
        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_conn.cursor.return_value.__enter__ = MagicMock(return_value=mock_cursor)
        mock_conn.cursor.return_value.__exit__ = MagicMock(return_value=False)
        core._get_connection.return_value = mock_conn

        dal = PipelineDataAccess(core)

        with (
            patch("helios.database.pipeline.logger", _broken_logger()),
            patch("helios.database.pipeline.psycopg2.extras.execute_values"),
        ):
            result = dal.store_token_stubs_bulk(["addr1", "addr2"])

        assert result is True
        # store_token_stub should NOT have been called (no fallback)
        core._execute_query.assert_not_called()


class TestPipelineStorePoolIsolation:
    """store_pool: logger failure after successful write must return True."""

    def test_logger_failure_after_success_returns_true(self) -> None:
        from helios.database.pipeline import PipelineDataAccess

        core = _mock_core()
        dal = PipelineDataAccess(core)

        with patch("helios.database.pipeline.logger", _broken_logger()):
            result = dal.store_pool({"pool_address": "PoolABC", "status": "ACTIVE"})

        assert result is True


class TestPipelineUpdatePoolStatusIsolation:
    """update_pool_status: logger failure after successful write must return True."""

    def test_logger_failure_after_success_returns_true(self) -> None:
        from helios.database.pipeline import PipelineDataAccess

        core = _mock_core(execute_return=1)  # rowcount=1 → success
        dal = PipelineDataAccess(core)

        with patch("helios.database.pipeline.logger", _broken_logger()):
            result = dal.update_pool_status("PoolABC", "INACTIVE")

        assert result is True

    def test_logger_failure_after_no_rows_returns_false(self) -> None:
        from helios.database.pipeline import PipelineDataAccess

        core = _mock_core(execute_return=0)  # rowcount=0 → no match
        dal = PipelineDataAccess(core)

        with patch("helios.database.pipeline.logger", _broken_logger()):
            result = dal.update_pool_status("PoolABC", "INACTIVE")

        assert result is False


class TestPipelineSetPipelineStateIsolation:
    """set_pipeline_state_value: pre-write logger failure must not prevent write."""

    def test_naive_datetime_warning_failure_does_not_block_write(self) -> None:
        from datetime import datetime
        from helios.database.pipeline import PipelineDataAccess

        core = _mock_core()
        dal = PipelineDataAccess(core)

        naive_dt = datetime(2026, 1, 1, 12, 0, 0)  # No tzinfo

        with patch("helios.database.pipeline.logger", _broken_logger()):
            result = dal.set_pipeline_state_value("test_key", "val", naive_dt)

        assert result is True
        core._execute_query.assert_called_once()


# ===========================================================================
# core.py — connection management isolation
# ===========================================================================


class TestCoreInitializePoolIsolation:
    """Logger failure during pool init must not prevent pool creation."""

    def test_logger_failure_after_pool_init_preserves_pool(self) -> None:
        from helios.database.core import DbCore

        broken = _broken_logger()

        with (
            patch("psycopg2.pool.ThreadedConnectionPool") as mock_pool_cls,
            patch.object(DbCore, "__init__", lambda self, *a, **kw: None),
        ):
            core = DbCore.__new__(DbCore)
            core.db_url = "postgresql://fake"
            core.min_conn = 1
            core.max_conn = 2
            core.pool = None
            core.logger = broken
            core._service_label = "test"
            core._metrics = None
            core.batch_size_token_timeseries = 100
            core.batch_size_pool_timeseries = 100
            core.batch_size_authority_events = 100
            core.connection_timeout = 5.0

            core._initialize_pool()

            # Pool was created despite logger failure
            assert core.pool is not None
            mock_pool_cls.assert_called_once()


class TestCoreReleaseConnectionIsolation:
    """Logger failure in _release_connection must not prevent putconn."""

    def test_logger_failure_does_not_prevent_putconn(self) -> None:
        from helios.database.core import DbCore

        broken = _broken_logger()
        core = DbCore.__new__(DbCore)
        core.pool = MagicMock()
        core.logger = broken
        core._service_label = "test"

        mock_conn = MagicMock()
        # Make putconn succeed
        core.pool.putconn.return_value = None

        core._release_connection(mock_conn)
        core.pool.putconn.assert_called_once_with(mock_conn)

    def test_logger_failure_in_putconn_except_does_not_raise(self) -> None:
        from helios.database.core import DbCore

        broken = _broken_logger()
        core = DbCore.__new__(DbCore)
        core.pool = MagicMock()
        core.logger = broken
        core._service_label = "test"

        mock_conn = MagicMock()
        core.pool.putconn.side_effect = psycopg2.OperationalError("putconn failed")

        # Should not raise even though both putconn AND logger fail
        core._release_connection(mock_conn)


class TestCoreExecuteQueryIsolation:
    """Logger failure in _execute_query except block must preserve QueryError."""

    def test_logger_failure_preserves_query_error_type(self) -> None:
        from helios.database.core import DbCore

        broken = _broken_logger()
        core = DbCore.__new__(DbCore)
        core.pool = MagicMock()
        core.logger = broken
        core._service_label = "test"
        core.connection_timeout = 5.0

        mock_conn = MagicMock()
        mock_conn.cursor.return_value.__enter__ = MagicMock()
        mock_conn.cursor.return_value.__exit__ = MagicMock(return_value=False)
        mock_conn.cursor.return_value.__enter__.return_value.execute.side_effect = (
            psycopg2.OperationalError("connection lost")
        )
        core._get_connection = MagicMock(return_value=mock_conn)

        with pytest.raises(QueryError, match="connection lost"):
            core._execute_query("SELECT 1")


# ===========================================================================
# trading.py — insert_open_position isolation
# ===========================================================================


class TestTradingInsertPositionIsolation:
    """Logger failure in UniqueViolation except must still return PositionExists."""

    @pytest.mark.asyncio
    async def test_logger_failure_in_unique_violation_returns_position_exists(
        self,
    ) -> None:
        from helios.database.trading import TradingDataAccess
        from helios.trading.result_types import PositionExists

        core = MagicMock()
        core._execute_query_async = AsyncMock(
            side_effect=psycopg2.errors.UniqueViolation("active position conflict")
        )

        dal = TradingDataAccess(core)
        dal.logger = _broken_logger()

        result = await dal.insert_open_position(
            pool_address="Pool1",
            token_mint_address="Token1",
            tx_sig_entry="sig1",
            entry_price_usd=Decimal("1.0"),
            entry_qty=Decimal("100"),
            settlement_mint=USDC_MINT_ADDRESS,
        )

        assert isinstance(result, PositionExists)
        assert result.code == "active_position_conflict"

    @pytest.mark.asyncio
    async def test_logger_failure_in_general_except_returns_position_create_failed(
        self,
    ) -> None:
        from helios.database.trading import TradingDataAccess
        from helios.trading.result_types import PositionCreateFailed

        core = MagicMock()
        core._execute_query_async = AsyncMock(
            side_effect=RuntimeError("unexpected DB error")
        )

        dal = TradingDataAccess(core)
        dal.logger = _broken_logger()

        result = await dal.insert_open_position(
            pool_address="Pool1",
            token_mint_address="Token1",
            tx_sig_entry="sig1",
            entry_price_usd=Decimal("1.0"),
            entry_qty=Decimal("100"),
            settlement_mint=USDC_MINT_ADDRESS,
        )

        assert isinstance(result, PositionCreateFailed)
        assert result.code == "db_error"


class TestTradingExceptBlockIsolation:
    """Logger failure in except blocks must preserve QueryError type."""

    @pytest.mark.asyncio
    async def test_get_bankroll_logger_failure_preserves_query_error(self) -> None:
        from helios.database.trading import TradingDataAccess

        core = MagicMock()
        core._execute_query_async = AsyncMock(
            side_effect=RuntimeError("DB connection lost")
        )

        dal = TradingDataAccess(core)
        dal.logger = _broken_logger()

        with pytest.raises(QueryError, match="Failed to get bankroll balance"):
            await dal.get_bankroll_balance()

    @pytest.mark.asyncio
    async def test_reserve_capital_logger_failure_preserves_query_error(self) -> None:
        from helios.database.trading import TradingDataAccess

        core = MagicMock()
        core._execute_query_async = AsyncMock(
            side_effect=RuntimeError("DB connection lost")
        )

        dal = TradingDataAccess(core)
        dal.logger = _broken_logger()

        with pytest.raises(QueryError, match="Failed to reserve capital"):
            await dal.reserve_capital_atomic(
                amount_usd=Decimal("10"), min_reserve_usd=Decimal("5")
            )


# ===========================================================================
# reaper.py — except-block isolation
# ===========================================================================


class TestReaperExceptBlockIsolation:
    """Logger failure in reaper except blocks must preserve QueryError type."""

    @pytest.mark.asyncio
    async def test_reap_manual_logger_failure_preserves_query_error(self) -> None:
        from helios.database.reaper import ReaperDataAccess

        core = MagicMock()
        core._execute_query_async = AsyncMock(
            side_effect=RuntimeError("DB connection lost")
        )

        dal = ReaperDataAccess(core)
        dal.logger = _broken_logger()

        with pytest.raises(QueryError, match="Manual reap failed"):
            await dal.reap_manual()

    @pytest.mark.asyncio
    async def test_reap_by_addresses_logger_failure_preserves_query_error(self) -> None:
        from helios.database.reaper import ReaperDataAccess

        core = MagicMock()
        core._execute_query_async = AsyncMock(
            side_effect=RuntimeError("DB connection lost")
        )

        dal = ReaperDataAccess(core)
        dal.logger = _broken_logger()

        with pytest.raises(QueryError, match="reap_by_addresses failed"):
            await dal.reap_by_addresses(["pool1"], reason="manual")
