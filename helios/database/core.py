# helios/database/core.py

"""
Core database functionality - owns the connection pool and provides base query operations.
This is the single source of truth for database connections in Project Helios.
"""

import asyncio
import psycopg2
import psycopg2.pool
import psycopg2.extras
from contextlib import contextmanager, asynccontextmanager
from collections.abc import Mapping
import threading
from typing import Any, Optional, List, Dict, Tuple, AsyncGenerator, TypeAlias
import logging
import time

from helios.database.exceptions import DBConnectionError, QueryError
from helios.config import AppConfig
from helios.constants import (
    BATCH_SIZE_TOKEN_TIMESERIES,
    BATCH_SIZE_POOL_TIMESERIES,
    BATCH_SIZE_AUTHORITY_EVENTS,
)

logger = logging.getLogger(__name__)


DbQueryParamMapping: TypeAlias = Mapping[str, Any]
DbQueryParams: TypeAlias = tuple[Any, ...] | DbQueryParamMapping


class DbCore:
    """
    Core database connection and query execution manager.

    This class is the single source of truth for database connections in the
    application. It owns and manages a `ThreadedConnectionPool` and provides
    low-level, thread-safe methods for executing queries and managing
    transactions.
    """

    def __init__(self, db_url: str, config: AppConfig):
        """Initialize the DbCore and its connection pool.

        Args:
            db_url: The PostgreSQL connection string.
            config: The application configuration object.
        """
        self.db_url = db_url
        self.min_conn = config.DB_POOL_MIN_CONNECTIONS
        self.max_conn = config.DB_POOL_MAX_CONNECTIONS
        self.pool = None
        self.logger = logging.getLogger(self.__class__.__name__)

        # Service label for metrics (set by repos)
        self._service_label = "core"

        # Batch size configurations
        self.batch_size_token_timeseries = BATCH_SIZE_TOKEN_TIMESERIES
        self.batch_size_pool_timeseries = BATCH_SIZE_POOL_TIMESERIES
        self.batch_size_authority_events = BATCH_SIZE_AUTHORITY_EVENTS

        # Connection timeout configuration (default 5 seconds)
        self.connection_timeout = getattr(config, "DB_CONNECTION_TIMEOUT", 5.0)

        # Metrics object (optional)
        self._metrics = None

        self._initialize_pool()

    def set_metrics(self, metrics) -> None:
        """Attach a metrics object for tracking database operations.

        Args:
            metrics: A metrics manager instance.
        """
        self._metrics = metrics

    def _initialize_pool(self):
        """Initialize the PostgreSQL connection pool with threading support.

        Raises:
            DBConnectionError: If the pool cannot be initialized.
        """
        try:
            self.pool = psycopg2.pool.ThreadedConnectionPool(
                self.min_conn, self.max_conn, dsn=self.db_url
            )
            try:
                self.logger.info(
                    f"Database connection pool initialized - min: {self.min_conn}, max: {self.max_conn}"
                )
            except Exception:
                pass
        except psycopg2.Error as e:
            try:
                self.logger.error(
                    f"Failed to initialize database connection pool: {e}", exc_info=True
                )
            except Exception:
                pass
            raise DBConnectionError(
                f"Failed to initialize database connection pool: {e}"
            ) from e

    def _get_connection(
        self, timeout: Optional[float] = None
    ) -> psycopg2.extensions.connection:
        """Get a connection from the pool with timeout and error handling.

        Args:
            timeout: Max seconds to wait for connection. Defaults to self.connection_timeout.

        Returns:
            A psycopg2 connection object.

        Raises:
            DBConnectionError: If the pool is not initialized, connection cannot be
                retrieved, or timeout is exceeded.
        """
        if not self.pool:
            try:
                self.logger.error(
                    "Connection pool is not initialized. Cannot get connection."
                )
            except Exception:
                pass
            raise DBConnectionError("Connection pool is not initialized.")

        timeout = timeout or self.connection_timeout
        conn = None

        # Thread-safe timeout implementation using threading.Event
        result = {"conn": None, "error": None}
        event = threading.Event()

        def get_conn_thread():
            try:
                result["conn"] = self.pool.getconn()
            except Exception as e:
                result["error"] = e
            finally:
                event.set()

        thread = threading.Thread(target=get_conn_thread)
        thread.daemon = True
        thread.start()

        # Wait for thread with timeout
        if not event.wait(timeout):
            # Timeout occurred - log pool stats for debugging
            try:
                self.logger.error(
                    f"Connection pool timeout after {timeout}s. "
                    f"Pool stats: {self.pool._used}/{self.pool.maxconn} connections in use"
                )
            except Exception:
                pass
            raise DBConnectionError(
                f"Timeout waiting for database connection after {timeout} seconds"
            )

        if result["error"]:
            raise DBConnectionError(
                f"Failed to get connection from pool: {result['error']}"
            ) from result["error"]

        try:
            conn = result["conn"]
            if conn is None:
                try:
                    self.logger.error("pool.getconn() returned None")
                except Exception:
                    pass
                raise DBConnectionError(
                    "Failed to get connection from pool: getconn() returned None."
                )
            return conn
        except psycopg2.Error as e:
            try:
                self.logger.error(
                    f"Failed to get connection from pool: {e}", exc_info=True
                )
            except Exception:
                pass
            raise DBConnectionError(f"Failed to get connection from pool: {e}") from e

    def get_pool_stats(self) -> Dict[str, int]:
        """Get current pool usage statistics for monitoring.

        Returns:
            Dict with 'used', 'available', and 'total' connection counts.
        """
        if not self.pool:
            return {"used": 0, "available": 0, "total": 0}

        try:
            used = len(self.pool._used)
            total = self.pool.maxconn
            available = total - used
            return {"used": used, "available": available, "total": total}
        except Exception as e:
            self.logger.warning(f"Could not get pool stats: {e}")
            return {"used": -1, "available": -1, "total": -1}

    def _release_connection(self, conn: psycopg2.extensions.connection) -> None:
        """Release a connection back to the pool safely.

        Args:
            conn: The connection object to release.
        """
        if not self.pool:
            try:
                self.logger.warning(
                    "Attempted to release connection but pool is not initialized."
                )
            except Exception:
                pass
            return
        if conn:
            try:
                self.pool.putconn(conn)
            except psycopg2.Error as e:
                try:
                    self.logger.error(
                        f"Error releasing connection back to pool: {e}", exc_info=True
                    )
                except Exception:
                    pass

    def close_pool(self) -> None:
        """Close all connections in the pool and clean up resources."""
        if self.pool:
            try:
                self.pool.closeall()
                try:
                    self.logger.info("Database connection pool closed.")
                except Exception:
                    pass
            except Exception as e:
                try:
                    self.logger.error(
                        f"Error during pool.closeall(): {e}", exc_info=True
                    )
                except Exception:
                    pass
            finally:
                self.pool = None
        else:
            try:
                self.logger.info("Attempted to close pool, but it was already None.")
            except Exception:
                pass

    @contextmanager
    def transaction(self):
        """Context manager for synchronous database transactions.

        Yields a standard psycopg2 cursor. Commits on successful exit,
        rolls back on exception.

        Yields:
            A psycopg2 cursor object.
        """
        conn = None
        try:
            conn = self._get_connection()
            conn.autocommit = False
            cur = conn.cursor()
            yield cur
            conn.commit()
        except Exception:
            if conn:
                conn.rollback()
            raise
        finally:
            if conn:
                self._release_connection(conn)

    @asynccontextmanager
    async def transaction_session(self) -> AsyncGenerator[Any, None]:
        """Async context manager for transactional operations with thread safety.

        Since `psycopg2` is not natively async, this method provides a safe way
        to perform a series of operations within a single transaction from an
        async context. It works by running all operations for the transaction
        on a dedicated worker thread, ensuring thread-safety.

        Yields:
            An `AsyncCursor` proxy object that allows awaiting cursor methods
            like `execute`, `fetchone`, and `fetchall`.
        Raises:
            QueryError: If any operation within the transaction fails.
        """
        import concurrent.futures

        # Create a single-thread executor for this transaction
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        conn = None

        try:
            # Get connection and setup on the dedicated thread
            def setup_transaction():
                # Use connection timeout for transaction setup
                conn = self._get_connection(timeout=self.connection_timeout)
                # Log warning if pool is getting full
                stats = self.get_pool_stats()
                if stats["available"] <= 1:
                    self.logger.warning(f"Connection pool near exhaustion: {stats}")
                conn.autocommit = False  # Explicitly set autocommit
                cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
                return conn, cursor

            conn, cursor = await asyncio.get_event_loop().run_in_executor(
                executor, setup_transaction
            )

            # Create async proxy for cursor operations
            class AsyncCursor:
                async def execute(
                    self, query: str, params: DbQueryParams | None = None
                ) -> Any:
                    return await asyncio.get_event_loop().run_in_executor(
                        executor, cursor.execute, query, params
                    )

                async def fetchone(self):
                    return await asyncio.get_event_loop().run_in_executor(
                        executor, cursor.fetchone
                    )

                async def fetchall(self):
                    return await asyncio.get_event_loop().run_in_executor(
                        executor, cursor.fetchall
                    )

                async def fetchmany(self, size=None):
                    return await asyncio.get_event_loop().run_in_executor(
                        executor, cursor.fetchmany, size
                    )

                async def rowcount(self):
                    # rowcount is an attribute; wrap in a callable for run_in_executor
                    def _get_rowcount():
                        return cursor.rowcount

                    return await asyncio.get_event_loop().run_in_executor(
                        executor, _get_rowcount
                    )

            async_cursor = AsyncCursor()
            self.logger.debug(f"[{self._service_label}] Beginning transaction")

            yield async_cursor

            # Commit on the same thread
            self.logger.debug(f"[{self._service_label}] Committing transaction")
            await asyncio.get_event_loop().run_in_executor(executor, conn.commit)

        except Exception as e:
            if conn:
                self.logger.error(
                    f"[{self._service_label}] Transaction failed: {e}", exc_info=True
                )
                await asyncio.get_event_loop().run_in_executor(executor, conn.rollback)
            raise QueryError(f"Transaction failed: {e}") from e
        finally:
            # Clean up on the same thread
            if conn:

                def cleanup():
                    cursor.close()
                    self._release_connection(conn)

                await asyncio.get_event_loop().run_in_executor(executor, cleanup)

            # Shutdown the executor
            executor.shutdown(wait=True)

    def _execute_query(
        self,
        query: str,
        params: Optional[Tuple[Any, ...]] = None,
        fetch: Optional[str] = None,
        executemany_params: Optional[List[Tuple[Any, ...]]] = None,
    ) -> Any:
        """
        Internal helper to execute a query with connection and cursor management.

        This method handles obtaining a connection, creating a cursor,
        executing the query (either `execute` or `executemany`),
        committing changes for DML, fetching results for SELECT,
        and ensuring connections are released. It also handles rollbacks
        on error.

        Args:
            query (str): The SQL query string to execute.
            params (Optional[Tuple[Any, ...]]): A tuple of parameters for
                the query (for `cur.execute`). Defaults to None.
            fetch (Optional[str]): Specifies if and how to fetch results.
                Can be "one", "all", or None (for DML). Defaults to None.
            executemany_params (Optional[List[Tuple[Any, ...]]]): A list of
                tuples containing parameters for batch execution
                (for `cur.executemany`). Defaults to None.

        Returns:
            Any: For "one", returns a single row (dict) or None.
                 For "all", returns a list of rows (dicts) or an empty list.
                 For DML (fetch=None), returns the rowcount.

        Raises:
            QueryError: If any psycopg2.Error occurs during query execution
                        or if connection cannot be established.
            DBConnectionError: If a connection cannot be retrieved from the pool.
        """
        conn = None
        try:
            conn = self._get_connection()
            # Use DictCursor for SELECT queries, regular cursor for DML for better performance
            # Use RealDictCursor so SELECT rows are plain dicts. This ensures
            # downstream consumers like pandas build DataFrames with named columns
            # instead of positional indexes.
            cursor_factory = psycopg2.extras.RealDictCursor if fetch else None
            with conn.cursor(cursor_factory=cursor_factory) as cur:
                if executemany_params:
                    cur.executemany(query, executemany_params)
                else:
                    cur.execute(query, params)

                # Determine if the statement modifies data (needs commit), even when using RETURNING
                status = (cur.statusmessage or "").upper()
                is_dml = (
                    status.startswith("INSERT")
                    or status.startswith("UPDATE")
                    or status.startswith("DELETE")
                    or status.startswith("MERGE")
                )

                if fetch == "one":
                    result = cur.fetchone()
                    if is_dml:
                        conn.commit()
                    return result
                elif fetch == "all":
                    result = cur.fetchall()
                    if is_dml:
                        conn.commit()
                    return result
                else:  # DML (INSERT, UPDATE, DELETE) without fetch
                    if is_dml:
                        conn.commit()
                    return cur.rowcount
        except psycopg2.Error as e:
            if conn:
                try:
                    conn.rollback()
                except psycopg2.Error as rb_err:  # e.g. connection already closed
                    try:
                        self.logger.error(
                            f"[{self._service_label}] Error during rollback: {rb_err}",
                            exc_info=True,
                        )
                    except Exception:
                        pass
            try:
                self.logger.error(
                    f"[{self._service_label}] Database query error. Query: {query[:200]}... Error: {e}",
                    exc_info=True,
                )
            except Exception:
                pass
            raise QueryError(f"Database query error: {e}") from e
        finally:
            if conn:
                self._release_connection(conn)

    async def _execute_query_async(
        self,
        query: str,
        params: DbQueryParams = (),
        fetch: Optional[str] = None,
        session: Optional[Any] = None,
    ) -> Any:
        """
        Async wrapper for executing queries with optional session support.

        If a `session` (an `AsyncCursor` from `transaction_session`) is provided,
        the query is executed within that existing transaction. Otherwise, a new
        connection is acquired from the pool for a single, non-transactional
        (autocommit) query.

        Args:
            query: The SQL query to execute.
            params: Positional tuple parameters or a named-parameter mapping
                for the query.
            fetch: The fetch mode ("one", "all", "rowcount", or None for DML).
            session: An optional `AsyncCursor` from an active transaction.

        Returns:
            The result of the query based on the `fetch` mode.
        """
        # --- Transactional (AsyncCursor) fast path ---
        if session is not None:
            await session.execute(query, params)
            if fetch == "one":
                return await session.fetchone()
            if fetch == "all":
                return await session.fetchall()
            if fetch == "rowcount":
                return await session.rowcount()
            return None

        # --- Non-transactional path (run on worker thread) ---
        def _run_sync_query():
            # This is a synchronous function that will run in a separate thread.
            conn = None
            cursor = None
            try:
                # Get a new connection from the pool for this single operation
                conn = self._get_connection()
                cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

                cursor.execute(query, params)

                # Determine if statement modifies data (needs commit), even with RETURNING
                status = (cursor.statusmessage or "").upper()
                is_dml = (
                    status.startswith("INSERT")
                    or status.startswith("UPDATE")
                    or status.startswith("DELETE")
                    or status.startswith("MERGE")
                )

                if fetch == "one":
                    result = cursor.fetchone()
                    if is_dml and conn:
                        conn.commit()
                    return result
                if fetch == "all":
                    result = cursor.fetchall()
                    if is_dml and conn:
                        conn.commit()
                    return result
                if fetch == "rowcount":
                    # Commit if DML
                    if is_dml and conn:
                        conn.commit()
                    return cursor.rowcount

                # No fetch specified (DML without RETURNING): commit if needed
                if is_dml and conn:
                    conn.commit()
                return None
            except psycopg2.Error as e:
                if conn:
                    conn.rollback()
                # The exception will be re-raised by asyncio.to_thread in the main thread
                raise QueryError(f"Query failed: {e}") from e
            finally:
                # Release the connection
                if conn:
                    self._release_connection(conn)

        return await asyncio.to_thread(_run_sync_query)

    def _execute_bulk_insert_optimized(
        self,
        query_template: str,
        data_list: List[Tuple[Any, ...]],
        operation_name: str,
        batch_size: int = 100,
    ) -> bool:
        """
        Phase 5: Optimized bulk insert using execute_values() with batching and performance logging.

        This method provides significant performance improvements over executemany() by:
        - Using execute_values() for true bulk operations
        - Processing data in optimal batch sizes
        - Using regular cursor (no DictCursor overhead)
        - Detailed performance logging
        - Connection reuse for batch operations

        Args:
            query_template (str): SQL INSERT template with VALUES %s placeholder
            data_list (List[Tuple[Any, ...]]): List of tuples containing the data to insert
            operation_name (str): Name of the operation for logging (e.g., "token_timeseries")
            batch_size (int): Number of records to process per batch. Defaults to 100.

        Returns:
            bool: True if the operation was successful.

        Raises:
            QueryError: If the database operation fails.
        """
        if not data_list:
            self.logger.debug(
                f"[{self._service_label}] No {operation_name} data to store."
            )
            return True

        start_time = time.time()
        total_records = len(data_list)
        processed_records = 0

        self.logger.info(
            f"[{self._service_label}] Starting optimized bulk insert for {operation_name}: {total_records} records in batches of {batch_size}"
        )

        conn = None
        try:
            conn = self._get_connection()

            for i in range(0, total_records, batch_size):
                batch_start_time = time.time()
                batch_data = data_list[i : i + batch_size]
                batch_size_actual = len(batch_data)

                with conn.cursor() as cur:
                    psycopg2.extras.execute_values(
                        cur,
                        query_template,
                        batch_data,
                        template=None,
                        page_size=batch_size_actual,
                    )
                    conn.commit()

                processed_records += batch_size_actual
                batch_time = time.time() - batch_start_time

                self.logger.debug(
                    f"[{self._service_label}] {operation_name} batch {i//batch_size + 1}: {batch_size_actual} records in {batch_time:.3f}s "
                    f"({batch_size_actual/batch_time:.0f} records/sec)"
                )

            total_time = time.time() - start_time
            records_per_second = total_records / total_time if total_time > 0 else 0

            self.logger.info(
                f"[{self._service_label}] ✅ {operation_name} bulk insert completed: {total_records} records in {total_time:.3f}s "
                f"({records_per_second:.0f} records/sec)"
            )

            return True

        except psycopg2.Error as e:
            if conn:
                try:
                    conn.rollback()
                except psycopg2.Error as rb_err:
                    try:
                        self.logger.error(
                            f"[{self._service_label}] Error during rollback in bulk insert: {rb_err}",
                            exc_info=True,
                        )
                    except Exception:
                        pass

            try:
                total_time = time.time() - start_time
                self.logger.error(
                    f"[{self._service_label}] ❌ {operation_name} bulk insert failed after {total_time:.3f}s "
                    f"(processed {processed_records}/{total_records} records): {e}",
                    exc_info=True,
                )
            except Exception:
                pass
            raise QueryError(f"{operation_name} bulk insert failed: {e}") from e
        finally:
            if conn:
                self._release_connection(conn)

    def _execute_bulk_upsert_with_results(
        self, query: str, values_list: List[tuple], use_dict_cursor: bool = True
    ) -> List[Any]:
        """
        Execute bulk UPSERT (INSERT ... ON CONFLICT DO UPDATE) and return all results from RETURNING.
        HELIOS-038: Modified from _execute_bulk_insert_with_count to return full results.
        """
        conn = self._get_connection()
        try:
            # HELIOS-038: Use DictCursor to get results as dictionaries
            cursor_factory = psycopg2.extras.RealDictCursor if use_dict_cursor else None
            with conn.cursor(cursor_factory=cursor_factory) as cur:
                psycopg2.extras.execute_values(cur, query, values_list)
                results = cur.fetchall()  # Fetch all rows returned by RETURNING
                conn.commit()
                return results  # Return list of DictRow or regular tuples
        except Exception as e:
            if conn:  # Ensure conn is not None before rollback
                conn.rollback()
            try:
                self.logger.error(
                    f"[{self._service_label}] Bulk upsert with results failed: {e}",
                    exc_info=True,
                )
            except Exception:
                pass
            raise QueryError(f"Bulk upsert with results failed: {e}") from e
        finally:
            if conn:  # Ensure conn is not None before release
                self._release_connection(conn)
