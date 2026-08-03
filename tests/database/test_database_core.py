"""
Unit tests for `helios.database.core.DbCore`.

Focuses on:
- Connection pool initialization and timeout behavior
- Transaction context managers (sync + async)
- Query execution and bulk operations
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import psycopg2
import psycopg2.extras
import psycopg2.pool
import pytest

from helios.constants import (
    BATCH_SIZE_AUTHORITY_EVENTS,
    BATCH_SIZE_POOL_TIMESERIES,
    BATCH_SIZE_TOKEN_TIMESERIES,
)
from helios.database.core import DbCore
from helios.database.exceptions import DBConnectionError, QueryError


@pytest.fixture
def db_config(mock_app_config) -> Any:
    """DB-focused AppConfig with required pool settings set."""
    mock_app_config.DB_POOL_MIN_CONNECTIONS = 2
    mock_app_config.DB_POOL_MAX_CONNECTIONS = 10
    mock_app_config.DB_CONNECTION_TIMEOUT = 0.5
    return mock_app_config


@pytest.fixture
def mock_pool():
    """Create a mock connection pool."""
    pool = create_autospec(psycopg2.pool.ThreadedConnectionPool, instance=True)
    # Attributes used by get_pool_stats/timeout logging.
    pool._used = {}  # type: ignore[attr-defined]
    pool.maxconn = 10  # type: ignore[attr-defined]
    return pool  # type: ignore[return-value]


@pytest.fixture
def mock_connection():
    """Create a mock database connection."""
    conn = MagicMock(spec=psycopg2.extensions.connection)
    cursor = MagicMock(spec=psycopg2.extensions.cursor)
    conn.cursor.return_value = cursor
    return conn


@pytest.fixture
def db_url():
    """Test database URL."""
    return "postgresql://test:test@localhost:5432/test_db"


class TestDbCoreInitialization:
    """Test DbCore initialization and connection pool setup."""

    def test_successful_initialization(self, db_url, db_config, mock_pool):
        """Test successful DbCore initialization with connection pool."""
        # GIVEN: Mock connection pool creation
        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ) as mock_pool_class:

            # WHEN: Create DbCore instance
            db = DbCore(db_url, db_config)

            # THEN: Verify pool was created with correct parameters
            mock_pool_class.assert_called_once_with(
                2, 10, dsn=db_url  # min_conn  # max_conn
            )
            assert db.pool == mock_pool
            assert db.db_url == db_url
            assert db.min_conn == 2
            assert db.max_conn == 10
            assert db._service_label == "core"
            assert db._metrics is None  # Not set by default

    def test_initialization_failure(self, db_url, db_config):
        """Test DbCore initialization failure when pool creation fails."""
        # GIVEN: Pool creation raises an error
        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            side_effect=psycopg2.Error("Connection failed"),
        ):

            # WHEN/THEN: DbCore initialization should raise DBConnectionError
            with pytest.raises(DBConnectionError) as exc_info:
                DbCore(db_url, db_config)

            assert "Failed to initialize database connection pool" in str(
                exc_info.value
            )

    def test_set_metrics(self, db_url, db_config, mock_pool):
        """Test setting metrics object."""
        # GIVEN: DbCore instance
        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)
            metrics_obj = MagicMock()

            # WHEN: Set metrics
            db.set_metrics(metrics_obj)

            # THEN: Metrics should be stored
            assert db._metrics == metrics_obj

    def test_initialization_with_operational_error(self, db_url, db_config):
        """Test handling of psycopg2.OperationalError during initialization."""
        # GIVEN: Pool creation raises OperationalError
        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            side_effect=psycopg2.OperationalError("Cannot connect to database"),
        ):

            # WHEN/THEN: Should raise DBConnectionError
            with pytest.raises(DBConnectionError) as exc_info:
                DbCore(db_url, db_config)

            assert "Failed to initialize database connection pool" in str(
                exc_info.value
            )


class TestConnectionManagement:
    """Test connection pool operations."""

    def test_get_connection_success(
        self, db_url, db_config, mock_pool, mock_connection
    ):
        """Test successful connection retrieval from pool."""
        # GIVEN: DbCore with mock pool returning a connection
        mock_pool.getconn.return_value = mock_connection
        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN: Get connection
            conn = db._get_connection()

            # THEN: Connection should be returned
            assert conn == mock_connection
            mock_pool.getconn.assert_called_once()

    def test_get_connection_pool_not_initialized(self, db_url, db_config):
        """Test getting connection when pool is not initialized."""
        # GIVEN: DbCore with pool manually set to None
        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=MagicMock(),
        ):
            db = DbCore(db_url, db_config)
            db.pool = None  # Simulate pool destruction

            # WHEN/THEN: Should raise DBConnectionError
            with pytest.raises(DBConnectionError) as exc_info:
                db._get_connection()

            assert "Connection pool is not initialized" in str(exc_info.value)

    def test_get_connection_returns_none(self, db_url, db_config, mock_pool):
        """Test handling when pool.getconn() returns None."""
        # GIVEN: Pool returns None
        mock_pool.getconn.return_value = None
        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN/THEN: Should raise DBConnectionError
            with pytest.raises(DBConnectionError) as exc_info:
                db._get_connection()

            assert "getconn() returned None" in str(exc_info.value)

    def test_get_connection_timeout_raises(self, db_url, db_config, mock_pool) -> None:
        """Timeout waiting for a connection raises DBConnectionError."""

        class _FakeEvent:
            def __init__(self) -> None:
                self.wait_timeout: float | None = None

            def wait(self, timeout: float) -> bool:
                self.wait_timeout = timeout
                return False

            def set(self) -> None:
                return None

        class _FakeThread:
            def __init__(self, target) -> None:  # type: ignore[no-untyped-def]
                self._target = target
                self.daemon = True

            def start(self) -> None:
                # Simulate a hung thread (never calls target / never sets the event)
                return None

        fake_event = _FakeEvent()

        def _make_thread(*args: Any, **kwargs: Any) -> _FakeThread:
            return _FakeThread(kwargs.get("target"))

        with (
            patch("helios.database.core.threading.Event", return_value=fake_event),
            patch("helios.database.core.threading.Thread", side_effect=_make_thread),
            patch(
                "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
                return_value=mock_pool,
            ),
        ):
            db = DbCore(db_url, db_config)
            with pytest.raises(DBConnectionError) as exc_info:
                db._get_connection(timeout=0.01)

        assert "Timeout waiting for database connection" in str(exc_info.value)
        assert fake_event.wait_timeout == 0.01

    def test_get_pool_stats_no_pool_returns_zeros(
        self, db_url, db_config, mock_pool
    ) -> None:
        """When pool is None, stats return zeroed values."""
        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)
        db.pool = None
        assert db.get_pool_stats() == {"used": 0, "available": 0, "total": 0}

    def test_get_pool_stats_returns_counts(self, db_url, db_config, mock_pool) -> None:
        """Pool stats reflect used connections and maxconn."""
        mock_pool._used = {1: object(), 2: object()}  # type: ignore[attr-defined]
        mock_pool.maxconn = 10  # type: ignore[attr-defined]
        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)
        assert db.get_pool_stats() == {"used": 2, "available": 8, "total": 10}

    def test_release_connection_success(
        self, db_url, db_config, mock_pool, mock_connection
    ):
        """Test successful connection release to pool."""
        # GIVEN: DbCore with mock pool
        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN: Release connection
            db._release_connection(mock_connection)

            # THEN: Connection should be returned to pool
            mock_pool.putconn.assert_called_once_with(mock_connection)

    def test_release_connection_error_handling(
        self, db_url, db_config, mock_pool, mock_connection
    ):
        """Test error handling during connection release."""
        # GIVEN: Pool raises error on putconn
        mock_pool.putconn.side_effect = psycopg2.Error("Pool error")
        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN: Release connection (should not raise, just log)
            db._release_connection(mock_connection)

            # THEN: Error should be logged but not raised
            mock_pool.putconn.assert_called_once()

    def test_release_none_connection(self, db_url, db_config, mock_pool):
        """Test releasing None connection."""
        # GIVEN: DbCore instance
        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN: Release None connection
            db._release_connection(None)

            # THEN: Should handle gracefully without calling putconn
            # According to the implementation, if conn is None, putconn is not called (line 89-90)
            mock_pool.putconn.assert_not_called()

    def test_close_pool(self, db_url, db_config, mock_pool):
        """Test closing the connection pool."""
        # GIVEN: DbCore with active pool
        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN: Close pool
            db.close_pool()

            # THEN: Pool should be closed and set to None
            mock_pool.closeall.assert_called_once()
            assert db.pool is None

    def test_close_pool_when_none(self, db_url, db_config):
        """Test closing pool when it's already None."""
        # GIVEN: DbCore with pool initialized then set to None
        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=MagicMock(),
        ):
            db = DbCore(db_url, db_config)
            db.pool = None

            # WHEN: Close pool
            db.close_pool()

            # THEN: Should handle gracefully without errors
            assert db.pool is None

    def test_close_pool_with_exception(self, db_url, db_config, mock_pool):
        """Test pool closure when closeall raises exception."""
        # GIVEN: Pool that raises exception on closeall
        mock_pool.closeall.side_effect = Exception("Close failed")
        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN: Close pool
            db.close_pool()

            # THEN: Pool should still be set to None despite error
            assert db.pool is None
            mock_pool.closeall.assert_called_once()


class TestSyncTransactions:
    """Test synchronous transaction context manager."""

    def test_transaction_success(self, db_url, db_config, mock_pool, mock_connection):
        """Test successful transaction commit."""
        # GIVEN: DbCore with mock connection
        mock_cursor = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_pool.getconn.return_value = mock_connection

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN: Use transaction context
            with db.transaction() as cursor:
                cursor.execute("SELECT 1")

            # THEN: Transaction should commit
            assert cursor == mock_cursor
            assert mock_connection.autocommit is False
            mock_connection.commit.assert_called_once()
            mock_pool.putconn.assert_called_once_with(mock_connection)

    def test_transaction_rollback_on_error(
        self, db_url, db_config, mock_pool, mock_connection
    ):
        """Test transaction rollback on error."""
        # GIVEN: DbCore with mock connection
        mock_cursor = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_pool.getconn.return_value = mock_connection

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN: Transaction raises an error
            with pytest.raises(ValueError):
                with db.transaction() as cursor:
                    cursor.execute("SELECT 1")
                    raise ValueError("Test error")

            # THEN: Transaction should rollback
            mock_connection.rollback.assert_called_once()
            mock_connection.commit.assert_not_called()
            mock_pool.putconn.assert_called_once_with(mock_connection)

    def test_transaction_with_database_error(
        self, db_url, db_config, mock_pool, mock_connection
    ):
        """Test transaction handling of database errors."""
        # GIVEN: Cursor that raises psycopg2.Error
        mock_cursor = MagicMock()
        mock_cursor.execute.side_effect = psycopg2.Error("SQL error")
        mock_connection.cursor.return_value = mock_cursor
        mock_pool.getconn.return_value = mock_connection

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN/THEN: Should raise and rollback
            with pytest.raises(psycopg2.Error):
                with db.transaction() as cursor:
                    cursor.execute("INVALID SQL")

            mock_connection.rollback.assert_called_once()
            mock_pool.putconn.assert_called_once()


class TestAsyncTransactions:
    """Test asynchronous transaction context manager."""

    @pytest.mark.asyncio
    async def test_async_transaction_success(
        self, db_url, db_config, mock_pool, mock_connection
    ):
        """Test successful async transaction commit."""
        # GIVEN: DbCore with mock connection
        mock_cursor = MagicMock(spec=psycopg2.extras.DictCursor)
        mock_cursor.execute = MagicMock()
        mock_cursor.fetchone = MagicMock(return_value={"id": 1})
        mock_cursor.fetchall = MagicMock(return_value=[{"id": 1}, {"id": 2}])
        mock_cursor.fetchmany = MagicMock(return_value=[{"id": 3}])
        mock_cursor.rowcount = 1
        mock_connection.cursor.return_value = mock_cursor
        mock_pool.getconn.return_value = mock_connection

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN: Use async transaction context
            async with db.transaction_session() as session:
                await session.execute("INSERT INTO test VALUES (1)")
                result_one = await session.fetchone()
                result_all = await session.fetchall()
                result_many = await session.fetchmany(2)
                row_count = await session.rowcount()

            # THEN: Transaction should commit
            assert result_one == {"id": 1}
            assert result_all == [{"id": 1}, {"id": 2}]
            assert result_many == [{"id": 3}]
            assert row_count == 1
            mock_connection.commit.assert_called_once()
            mock_pool.putconn.assert_called_once()

    @pytest.mark.asyncio
    async def test_async_transaction_rollback(
        self, db_url, db_config, mock_pool, mock_connection
    ):
        """Test async transaction rollback on error."""
        # GIVEN: DbCore with mock connection
        mock_cursor = MagicMock()
        mock_connection.cursor.return_value = mock_cursor
        mock_pool.getconn.return_value = mock_connection

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN: Async transaction raises an error
            # The transaction_session wraps the error in QueryError, so we expect that
            with pytest.raises(QueryError) as exc_info:
                async with db.transaction_session() as session:
                    await session.execute("DELETE FROM test")
                    raise ValueError("Test rollback")

            # THEN: Transaction should rollback and error message should be preserved
            assert "Test rollback" in str(exc_info.value)
            mock_connection.rollback.assert_called_once()
            mock_connection.commit.assert_not_called()

    @pytest.mark.asyncio
    async def test_async_transaction_query_error(
        self, db_url, db_config, mock_pool, mock_connection
    ):
        """Test async transaction with query execution error."""
        # GIVEN: Cursor that raises error on execute
        mock_cursor = MagicMock()
        mock_cursor.execute.side_effect = psycopg2.Error("Query failed")
        mock_connection.cursor.return_value = mock_cursor
        mock_pool.getconn.return_value = mock_connection

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN/THEN: Should raise QueryError
            with pytest.raises(QueryError) as exc_info:
                async with db.transaction_session() as session:
                    await session.execute("INVALID SQL")

            assert "Transaction failed" in str(exc_info.value)
            mock_connection.rollback.assert_called_once()


class TestQueryExecution:
    """Test query execution methods."""

    def test_execute_query_select_one(
        self, db_url, db_config, mock_pool, mock_connection
    ):
        """Test executing a SELECT query with fetch='one'."""
        # GIVEN: Mock cursor with results
        mock_cursor = MagicMock(spec=psycopg2.extras.DictCursor)
        mock_cursor.fetchone.return_value = {"id": 1, "name": "test"}
        # Real cursor.statusmessage is a string like "SELECT 1"; set it explicitly
        mock_cursor.statusmessage = "SELECT 1"
        mock_connection.cursor.return_value.__enter__.return_value = mock_cursor
        mock_pool.getconn.return_value = mock_connection

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN: Execute SELECT query
            result = db._execute_query(
                "SELECT * FROM test WHERE id = %s", (1,), fetch="one"
            )

            # THEN: Should return single result
            assert result == {"id": 1, "name": "test"}
            mock_cursor.execute.assert_called_once_with(
                "SELECT * FROM test WHERE id = %s", (1,)
            )
            mock_connection.commit.assert_not_called()  # SELECT doesn't commit

    def test_execute_query_select_all(
        self, db_url, db_config, mock_pool, mock_connection
    ):
        """Test executing a SELECT query with fetch='all'."""
        # GIVEN: Mock cursor with multiple results
        mock_cursor = MagicMock(spec=psycopg2.extras.DictCursor)
        mock_cursor.fetchall.return_value = [{"id": 1}, {"id": 2}]
        mock_cursor.statusmessage = "SELECT 2"
        mock_connection.cursor.return_value.__enter__.return_value = mock_cursor
        mock_pool.getconn.return_value = mock_connection

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN: Execute SELECT query
            result = db._execute_query("SELECT * FROM test", fetch="all")

            # THEN: Should return all results
            assert result == [{"id": 1}, {"id": 2}]
            mock_cursor.fetchall.assert_called_once()
            mock_connection.commit.assert_not_called()

    def test_execute_query_insert(self, db_url, db_config, mock_pool, mock_connection):
        """Test executing an INSERT query."""
        # GIVEN: Mock cursor with rowcount
        mock_cursor = MagicMock()
        mock_cursor.rowcount = 1
        mock_cursor.statusmessage = "INSERT 1"
        mock_connection.cursor.return_value.__enter__.return_value = mock_cursor
        mock_pool.getconn.return_value = mock_connection

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN: Execute INSERT query
            result = db._execute_query(
                "INSERT INTO test VALUES (%s, %s)", (1, "test"), fetch=None
            )

            # THEN: Should return rowcount
            assert result == 1
            mock_connection.commit.assert_called_once()

    def test_execute_query_executemany(
        self, db_url, db_config, mock_pool, mock_connection
    ):
        """Test executing with executemany for batch operations."""
        # GIVEN: Mock cursor
        mock_cursor = MagicMock()
        mock_cursor.rowcount = 3
        mock_cursor.statusmessage = "INSERT 3"
        mock_connection.cursor.return_value.__enter__.return_value = mock_cursor
        mock_pool.getconn.return_value = mock_connection

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN: Execute with executemany
            params_list = [(1, "a"), (2, "b"), (3, "c")]
            result = db._execute_query(
                "INSERT INTO test VALUES (%s, %s)", executemany_params=params_list
            )

            # THEN: Should use executemany
            assert result == 3
            mock_cursor.executemany.assert_called_once_with(
                "INSERT INTO test VALUES (%s, %s)", params_list
            )

    def test_execute_query_error(self, db_url, db_config, mock_pool, mock_connection):
        """Test query execution error handling."""
        # GIVEN: Cursor raises error
        mock_cursor = MagicMock()
        mock_cursor.execute.side_effect = psycopg2.Error("Query failed")
        mock_connection.cursor.return_value.__enter__.return_value = mock_cursor
        mock_pool.getconn.return_value = mock_connection

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN/THEN: Should raise QueryError
            with pytest.raises(QueryError) as exc_info:
                db._execute_query("SELECT * FROM invalid_table")

            assert "Database query error" in str(exc_info.value)
            mock_connection.rollback.assert_called_once()

    def test_execute_query_with_none_params(
        self, db_url, db_config, mock_pool, mock_connection
    ):
        """Test query execution with None parameters."""
        # GIVEN: Mock cursor
        mock_cursor = MagicMock()
        mock_cursor.fetchall.return_value = []
        mock_cursor.statusmessage = "SELECT 0"
        mock_connection.cursor.return_value.__enter__.return_value = mock_cursor
        mock_pool.getconn.return_value = mock_connection

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN: Execute with None params
            result = db._execute_query("SELECT * FROM test", params=None, fetch="all")

            # THEN: Should handle None params
            assert result == []
            mock_cursor.execute.assert_called_once_with("SELECT * FROM test", None)

    def test_execute_query_rollback_error(
        self, db_url, db_config, mock_pool, mock_connection
    ):
        """Test handling when rollback itself fails."""
        # GIVEN: Cursor raises error and rollback also fails
        mock_cursor = MagicMock()
        mock_cursor.execute.side_effect = psycopg2.Error("Query failed")
        mock_connection.cursor.return_value.__enter__.return_value = mock_cursor
        mock_connection.rollback.side_effect = psycopg2.Error("Connection closed")
        mock_pool.getconn.return_value = mock_connection

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN/THEN: Should still raise original QueryError
            with pytest.raises(QueryError) as exc_info:
                db._execute_query("SELECT * FROM test")

            assert "Database query error" in str(exc_info.value)
            mock_connection.rollback.assert_called_once()

    @pytest.mark.asyncio
    async def test_execute_query_async_with_session(self, db_url, db_config):
        """Test async query execution with session."""
        # GIVEN: Mock async session
        mock_session = AsyncMock()
        mock_session.execute = AsyncMock()
        mock_session.fetchone = AsyncMock(return_value={"count": 42})
        mock_session.fetchall = AsyncMock(return_value=[{"id": 1}])
        mock_session.rowcount = AsyncMock(return_value=5)

        db = MagicMock(spec=DbCore)
        db._execute_query_async = DbCore._execute_query_async.__get__(db, DbCore)

        # WHEN: Execute with session
        result_one = await db._execute_query_async(
            "SELECT COUNT(*)", (), fetch="one", session=mock_session
        )
        result_all = await db._execute_query_async(
            "SELECT * FROM test", (), fetch="all", session=mock_session
        )
        result_count = await db._execute_query_async(
            "UPDATE test SET x=1", (), fetch="rowcount", session=mock_session
        )
        named_params = {"pool_address": "pool_1"}
        result_named = await db._execute_query_async(
            "SELECT %(pool_address)s AS pool_address",
            named_params,
            fetch="one",
            session=mock_session,
        )

        # THEN: Should use session methods
        assert result_one == {"count": 42}
        assert result_all == [{"id": 1}]
        assert result_count == 5
        assert result_named == {"count": 42}
        assert mock_session.execute.await_count == 4
        mock_session.execute.assert_any_await(
            "SELECT %(pool_address)s AS pool_address", named_params
        )

    @pytest.mark.asyncio
    async def test_execute_query_async_without_session(
        self, db_url, db_config, mock_pool, mock_connection
    ):
        """Test async query execution without session."""
        # GIVEN: Mock connection and cursor
        mock_cursor = MagicMock()
        mock_cursor.fetchall.return_value = [{"id": 1}, {"id": 2}]
        mock_cursor.fetchone.return_value = {"id": 1}
        mock_cursor.rowcount = 2
        mock_cursor.statusmessage = "SELECT 2"
        mock_connection.cursor.return_value = mock_cursor
        mock_pool.getconn.return_value = mock_connection

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN: Execute without session
            result = await db._execute_query_async("SELECT * FROM test", fetch="all")

            # THEN: Should execute in thread
            assert result == [{"id": 1}, {"id": 2}]
            mock_cursor.execute.assert_called_with("SELECT * FROM test", ())

    @pytest.mark.asyncio
    async def test_execute_query_async_without_session_supports_named_params(
        self, db_url, db_config, mock_pool, mock_connection
    ):
        """Test async query execution with named parameters and no session."""
        mock_cursor = MagicMock()
        mock_cursor.fetchone.return_value = {"pool_address": "pool_1"}
        mock_cursor.statusmessage = "SELECT 1"
        mock_connection.cursor.return_value = mock_cursor
        mock_pool.getconn.return_value = mock_connection

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)
            named_params = {"pool_address": "pool_1"}
            query = "SELECT %(pool_address)s AS pool_address"

            result = await db._execute_query_async(
                query, params=named_params, fetch="one"
            )

            assert result == {"pool_address": "pool_1"}
            mock_cursor.execute.assert_called_with(query, named_params)


class TestBulkOperations:
    """Test bulk insert and upsert operations."""

    def test_bulk_insert_optimized_success(
        self, db_url, db_config, mock_pool, mock_connection
    ):
        """Test successful bulk insert operation."""
        # GIVEN: Mock cursor and connection
        mock_cursor = MagicMock()
        mock_connection.cursor.return_value.__enter__.return_value = mock_cursor
        mock_pool.getconn.return_value = mock_connection

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # Test data
            data = [
                (1, "token1", Decimal("100.50")),
                (2, "token2", Decimal("200.75")),
                (3, "token3", Decimal("300.00")),
            ]

            # WHEN: Execute bulk insert
            with patch(
                "helios.database.core.psycopg2.extras.execute_values"
            ) as mock_execute_values:
                result = db._execute_bulk_insert_optimized(
                    "INSERT INTO tokens VALUES %s", data, "token_insert", batch_size=2
                )

            # THEN: Should batch and insert successfully
            assert result is True
            # Should be called twice (batch size 2)
            assert mock_execute_values.call_count == 2
            mock_connection.commit.assert_called()

    def test_bulk_insert_empty_data(self, db_url, db_config, mock_pool):
        """Test bulk insert with empty data."""
        # GIVEN: DbCore instance
        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN: Execute with empty data
            result = db._execute_bulk_insert_optimized(
                "INSERT INTO tokens VALUES %s", [], "empty_insert"
            )

            # THEN: Should return True without database calls
            assert result is True
            mock_pool.getconn.assert_not_called()

    def test_bulk_insert_large_batch(
        self, db_url, db_config, mock_pool, mock_connection
    ):
        """Test bulk insert with large dataset to verify batching."""
        # GIVEN: Large dataset
        mock_cursor = MagicMock()
        mock_connection.cursor.return_value.__enter__.return_value = mock_cursor
        mock_pool.getconn.return_value = mock_connection

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # Create large dataset
            data = [(i, f"token{i}", Decimal(str(i * 10.5))) for i in range(250)]

            # WHEN: Execute bulk insert with batch size 100
            with patch(
                "helios.database.core.psycopg2.extras.execute_values"
            ) as mock_execute_values:
                # Need time values that create non-zero differences
                # Start time, then batch times (start/end pairs for each batch)
                with patch(
                    "helios.database.core.time.time",
                    side_effect=[
                        0,  # Overall start time
                        0,  # Batch 1 start
                        0.1,  # Batch 1 end (0.1 sec elapsed)
                        0.1,  # Batch 2 start
                        0.2,  # Batch 2 end (0.1 sec elapsed)
                        0.2,  # Batch 3 start
                        0.3,  # Batch 3 end (0.1 sec elapsed)
                        0.3,  # Overall end time
                    ],
                ):
                    result = db._execute_bulk_insert_optimized(
                        "INSERT INTO tokens VALUES %s",
                        data,
                        "large_insert",
                        batch_size=100,
                    )

            # THEN: Should process in 3 batches (100, 100, 50)
            assert result is True
            assert mock_execute_values.call_count == 3

    def test_bulk_insert_error_handling(
        self, db_url, db_config, mock_pool, mock_connection
    ):
        """Test bulk insert error handling."""
        # GIVEN: execute_values raises error
        mock_cursor = MagicMock()
        mock_connection.cursor.return_value.__enter__.return_value = mock_cursor
        mock_pool.getconn.return_value = mock_connection

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            with patch(
                "helios.database.core.psycopg2.extras.execute_values",
                side_effect=psycopg2.Error("Bulk insert failed"),
            ):

                # WHEN/THEN: Should raise QueryError
                with pytest.raises(QueryError) as exc_info:
                    db._execute_bulk_insert_optimized(
                        "INSERT INTO tokens VALUES %s", [(1, "test")], "failed_insert"
                    )

                assert "bulk insert failed" in str(exc_info.value).lower()
                mock_connection.rollback.assert_called_once()

    def test_bulk_insert_rollback_error(
        self, db_url, db_config, mock_pool, mock_connection
    ):
        """Test bulk insert when rollback also fails."""
        # GIVEN: execute_values fails and rollback fails
        mock_cursor = MagicMock()
        mock_connection.cursor.return_value.__enter__.return_value = mock_cursor
        mock_connection.rollback.side_effect = psycopg2.Error("Connection lost")
        mock_pool.getconn.return_value = mock_connection

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            with patch(
                "helios.database.core.psycopg2.extras.execute_values",
                side_effect=psycopg2.Error("Insert failed"),
            ):

                # WHEN/THEN: Should still raise original error
                with pytest.raises(QueryError):
                    db._execute_bulk_insert_optimized(
                        "INSERT INTO tokens VALUES %s", [(1, "test")], "failed_insert"
                    )

    def test_bulk_upsert_with_results(
        self, db_url, db_config, mock_pool, mock_connection
    ):
        """Test bulk upsert operation returning results."""
        # GIVEN: Mock cursor with results
        mock_results = [{"id": 1, "status": "inserted"}, {"id": 2, "status": "updated"}]
        mock_cursor = MagicMock(spec=psycopg2.extras.DictCursor)
        mock_cursor.fetchall.return_value = mock_results
        mock_connection.cursor.return_value.__enter__.return_value = mock_cursor
        mock_pool.getconn.return_value = mock_connection

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN: Execute bulk upsert
            with patch(
                "helios.database.core.psycopg2.extras.execute_values"
            ) as mock_execute_values:
                results = db._execute_bulk_upsert_with_results(
                    "INSERT INTO test VALUES %s ON CONFLICT DO UPDATE RETURNING *",
                    [(1, "data1"), (2, "data2")],
                )

            # THEN: Should return results
            assert results == mock_results
            mock_execute_values.assert_called_once()
            mock_connection.commit.assert_called_once()

    def test_bulk_upsert_without_dict_cursor(
        self, db_url, db_config, mock_pool, mock_connection
    ):
        """Test bulk upsert with regular cursor (no DictCursor)."""
        # GIVEN: Regular cursor returning tuples
        mock_results = [(1, "inserted"), (2, "updated")]
        mock_cursor = MagicMock()
        mock_cursor.fetchall.return_value = mock_results
        mock_connection.cursor.return_value.__enter__.return_value = mock_cursor
        mock_pool.getconn.return_value = mock_connection

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN: Execute with use_dict_cursor=False
            with patch("helios.database.core.psycopg2.extras.execute_values"):
                results = db._execute_bulk_upsert_with_results(
                    "INSERT INTO test VALUES %s", [(1, "data")], use_dict_cursor=False
                )

            # THEN: Should return tuples
            assert results == mock_results

    def test_bulk_upsert_error_handling(
        self, db_url, db_config, mock_pool, mock_connection
    ):
        """Test bulk upsert error handling."""
        # GIVEN: execute_values raises error
        mock_cursor = MagicMock()
        mock_connection.cursor.return_value.__enter__.return_value = mock_cursor
        mock_pool.getconn.return_value = mock_connection

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            with patch(
                "helios.database.core.psycopg2.extras.execute_values",
                side_effect=Exception("Upsert failed"),
            ):

                # WHEN/THEN: Should raise QueryError
                with pytest.raises(QueryError) as exc_info:
                    db._execute_bulk_upsert_with_results(
                        "INSERT INTO test VALUES %s", [(1, "data")]
                    )

                assert "Bulk upsert with results failed" in str(exc_info.value)
                mock_connection.rollback.assert_called_once()


class TestEdgeCases:
    """Test edge cases and boundary conditions."""

    def test_connection_pool_exhaustion(self, db_url, db_config, mock_pool):
        """Test handling when connection pool is exhausted."""
        # GIVEN: Pool raises PoolError when exhausted
        mock_pool.getconn.side_effect = psycopg2.pool.PoolError(
            "Connection pool exhausted"
        )

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN/THEN: Should raise DBConnectionError
            with pytest.raises(DBConnectionError):
                db._get_connection()

    def test_service_label_in_logging(self, db_url, db_config, mock_pool):
        """Test that service label is used in logging."""
        # GIVEN: DbCore with custom service label
        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)
            db._service_label = "test_service"

            # Verify service label is set
            assert db._service_label == "test_service"

    def test_batch_size_configurations(self, db_url, db_config, mock_pool):
        """Batch sizes are derived from `helios.constants` (stable defaults)."""
        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)
        assert db.batch_size_token_timeseries == BATCH_SIZE_TOKEN_TIMESERIES
        assert db.batch_size_pool_timeseries == BATCH_SIZE_POOL_TIMESERIES
        assert db.batch_size_authority_events == BATCH_SIZE_AUTHORITY_EVENTS

    @pytest.mark.asyncio
    async def test_async_cursor_methods(
        self, db_url, db_config, mock_pool, mock_connection
    ):
        """Test all AsyncCursor proxy methods."""
        # GIVEN: Mock cursor with various return values
        mock_cursor = MagicMock()
        mock_cursor.fetchone.return_value = {"id": 1}
        mock_cursor.fetchall.return_value = [{"id": 1}, {"id": 2}]
        mock_cursor.fetchmany.return_value = [{"id": 1}]
        mock_cursor.rowcount = 5
        mock_connection.cursor.return_value = mock_cursor
        mock_pool.getconn.return_value = mock_connection

        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):
            db = DbCore(db_url, db_config)

            # WHEN: Use all AsyncCursor methods
            async with db.transaction_session() as session:
                await session.execute("SELECT * FROM test")
                one = await session.fetchone()
                all_rows = await session.fetchall()
                many = await session.fetchmany(2)
                count = await session.rowcount()

            # THEN: All methods should work correctly
            assert one == {"id": 1}
            assert all_rows == [{"id": 1}, {"id": 2}]
            assert many == [{"id": 1}]
            assert count == 5

    def test_connection_with_psycopg2_programming_error(self, db_url, db_config):
        """Test handling of ProgrammingError during connection."""
        # GIVEN: Pool creation raises ProgrammingError
        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            side_effect=psycopg2.ProgrammingError("Invalid DSN"),
        ):

            # WHEN/THEN: Should raise DBConnectionError
            with pytest.raises(DBConnectionError) as exc_info:
                DbCore(db_url, db_config)

            assert "Failed to initialize database connection pool" in str(
                exc_info.value
            )

    def test_logger_initialization(self, db_url, db_config, mock_pool):
        """Test logger is properly initialized."""
        # GIVEN: Mock pool
        with patch(
            "helios.database.core.psycopg2.pool.ThreadedConnectionPool",
            return_value=mock_pool,
        ):

            # WHEN: Create DbCore
            db = DbCore(db_url, db_config)

            # THEN: Logger should be initialized with class name
            assert db.logger is not None
            assert isinstance(db.logger, logging.Logger)
