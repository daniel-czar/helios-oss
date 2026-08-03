"""Comprehensive unit tests for helios.database.pipeline.PipelineDataAccess.

Aims for ≥95% line coverage. Uses a FakeCore to avoid any real database I/O.
"""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import MagicMock

import psycopg2.extras
import pytest

from helios.database.exceptions import QueryError
from helios.database.pipeline import (
    ConflictPolicy,
    PipelineDataAccess,
    PoolStatusUpdateCondition,
)
from helios.database.sources import DataSource, WriteContext
from helios.scam_gate.predicates import ScamGateDetection


# ─── Fake infrastructure ────────────────────────────────────────────────────


class FakeCore:
    """Minimal stub for DbCore — records calls and returns canned data."""

    def __init__(
        self,
        *,
        query_return: Any = None,
        bulk_return: Any = True,
        upsert_return: Optional[list] = None,
    ):
        self.last_query: Optional[str] = None
        self.last_params: Any = None
        self.last_bulk: Any = None

        self._query_return = query_return
        self._bulk_return = bulk_return
        self._upsert_return = upsert_return or []

        # Batch sizes used by DAL
        self.batch_size_pool_timeseries = 100
        self.batch_size_token_timeseries = 100
        self.batch_size_authority_events = 100

    def _execute_query(
        self, sql: str, params: Any = None, fetch: Optional[str] = None
    ) -> Any:
        self.last_query = sql
        self.last_params = params
        return self._query_return

    def _execute_bulk_insert_optimized(
        self, query_template: str, data_list: list, operation_name: str, batch_size: int
    ) -> Any:
        self.last_bulk = SimpleNamespace(
            query=query_template, data=data_list, op=operation_name
        )
        return self._bulk_return

    def _execute_bulk_upsert_with_results(
        self, query: str, values: list, use_dict_cursor: bool = False
    ) -> list:
        self.last_bulk = SimpleNamespace(query=query, data=values, op="upsert")
        return self._upsert_return

    def _get_connection(self) -> Any:
        raise NotImplementedError("override _get_connection in test")

    def _release_connection(self, conn: Any) -> None:
        pass


class FakeCursor:
    """Minimal cursor context manager."""

    def __init__(self, *, fetchone_val: Any = None, fetchall_val: Any = None):
        self.executed: list = []
        self._fetchone_val = fetchone_val
        self._fetchall_val = fetchall_val or []
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def fetchone(self):
        return self._fetchone_val

    def fetchall(self):
        return self._fetchall_val


class FakeConn:
    """Minimal connection stub."""

    def __init__(self, cursor: Optional[FakeCursor] = None):
        self.autocommit = True
        self.committed = False
        self.rolled_back = False
        self._cursor = cursor or FakeCursor()

    def cursor(self, cursor_factory=None):
        return self._cursor

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True


def _make_dal(
    *,
    query_return: Any = None,
    bulk_return: Any = True,
    upsert_return: Optional[list] = None,
    default_source: DataSource = DataSource.RPC_LIVE,
    enable_write_meta: bool = False,
) -> tuple[PipelineDataAccess, FakeCore]:
    core = FakeCore(
        query_return=query_return,
        bulk_return=bulk_return,
        upsert_return=upsert_return,
    )
    dal = PipelineDataAccess(core, default_source, enable_write_meta=enable_write_meta)
    return dal, core


NOW = datetime.now(timezone.utc)


# ─── __init__ ────────────────────────────────────────────────────────────────


class TestInit:
    def test_default_source_and_flags(self):
        dal, core = _make_dal()
        assert dal._default_ctx.source == DataSource.RPC_LIVE
        assert dal._enable_write_meta is False
        assert dal.core is core

    def test_enable_write_meta_truthy(self):
        dal, _ = _make_dal(enable_write_meta=True)
        assert dal._enable_write_meta is True

    def test_metrics_attr_missing(self):
        """metrics gracefully defaults to None when core has no _metrics."""
        dal, _ = _make_dal()
        assert dal.metrics is None

    def test_metrics_attr_present(self):
        core = FakeCore()
        core._metrics = MagicMock()
        dal = PipelineDataAccess(core)
        assert dal.metrics is core._metrics


# ─── _calculate_static_hash ─────────────────────────────────────────────────


class TestCalculateStaticHash:
    def test_consistent_output(self):
        dal, _ = _make_dal()
        data = {"name": "TestToken", "symbol": "TT", "decimals": 6}
        h1 = dal._calculate_static_hash(data)
        h2 = dal._calculate_static_hash(data)
        assert h1 == h2
        assert len(h1) == 64  # SHA-256 hex

    def test_empty_string_metadata_uri_equals_none(self):
        dal, _ = _make_dal()
        h_empty = dal._calculate_static_hash({"metadata_uri": ""})
        h_none = dal._calculate_static_hash({"metadata_uri": None})
        assert h_empty == h_none

    def test_create_time_stringified(self):
        dal, _ = _make_dal()
        h1 = dal._calculate_static_hash({"create_time": 1234})
        h2 = dal._calculate_static_hash({"create_time": "1234"})
        assert h1 == h2

    def test_different_data_different_hash(self):
        dal, _ = _make_dal()
        h1 = dal._calculate_static_hash({"symbol": "A"})
        h2 = dal._calculate_static_hash({"symbol": "B"})
        assert h1 != h2


# ─── store_token ─────────────────────────────────────────────────────────────


class TestStoreToken:
    def test_success(self):
        dal, core = _make_dal()
        result = dal.store_token({"address": "mint1", "decimals": 6})
        assert result is True
        assert "INSERT INTO tokens" in core.last_query

    def test_dict_metadata_serialized(self):
        dal, core = _make_dal()
        dal.store_token({"address": "mint1", "metadata": {"key": "val"}})
        # The metadata param should be a Json wrapper
        params = core.last_params
        assert isinstance(params[10], psycopg2.extras.Json)

    def test_query_error_reraised(self):
        dal, core = _make_dal()

        def _raise(*a, **kw):
            raise QueryError("db error")

        core._execute_query = _raise
        with pytest.raises(QueryError, match="db error"):
            dal.store_token({"address": "mint1"})

    def test_unexpected_error_wrapped(self):
        dal, core = _make_dal()

        def _raise(*a, **kw):
            raise RuntimeError("boom")

        core._execute_query = _raise
        with pytest.raises(QueryError, match="Unexpected error"):
            dal.store_token({"address": "mint1"})


# ─── store_token_stub ────────────────────────────────────────────────────────


class TestStoreTokenStub:
    def test_success(self):
        dal, core = _make_dal()
        assert dal.store_token_stub("addr1") is True
        assert "INSERT INTO tokens" in core.last_query

    def test_query_error_reraised(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(QueryError("err"))
        with pytest.raises(QueryError):
            dal.store_token_stub("addr1")


# ─── store_token_stubs_bulk ──────────────────────────────────────────────────


class TestStoreTokenStubsBulk:
    def test_empty_list_returns_true(self):
        dal, _ = _make_dal()
        assert dal.store_token_stubs_bulk([]) is True

    def test_bulk_happy_path(self, monkeypatch):
        dal, core = _make_dal()
        conn = FakeConn()
        core._get_connection = lambda: conn
        monkeypatch.setattr(
            psycopg2.extras,
            "execute_values",
            lambda cur, sql, data, page_size=None: None,
        )
        assert dal.store_token_stubs_bulk(["a", "b"]) is True
        assert conn.committed

    def test_bulk_failure_falls_back_to_singles(self, monkeypatch):
        dal, core = _make_dal()

        def _raise_bulk(cur, sql, data, page_size=None):
            raise Exception("bulk fail")

        conn = FakeConn()
        core._get_connection = lambda: conn
        monkeypatch.setattr(psycopg2.extras, "execute_values", _raise_bulk)
        # store_token_stub succeeds individually
        assert dal.store_token_stubs_bulk(["a", "b"]) is True

    def test_bulk_failure_with_individual_failures(self, monkeypatch):
        dal, core = _make_dal()

        def _raise_bulk(cur, sql, data, page_size=None):
            raise Exception("bulk fail")

        conn = FakeConn()
        core._get_connection = lambda: conn
        monkeypatch.setattr(psycopg2.extras, "execute_values", _raise_bulk)

        # Make individual inserts fail too
        def _raise_single(*a, **kw):
            raise Exception("single fail")

        core._execute_query = _raise_single
        assert dal.store_token_stubs_bulk(["a"]) is False


# ─── store_tokens_bulk ───────────────────────────────────────────────────────


class TestStoreTokensBulk:
    def test_empty_list(self):
        dal, _ = _make_dal()
        assert dal.store_tokens_bulk([]) == 0

    def test_basic_insert(self):
        dal, core = _make_dal(
            upsert_return=[
                {
                    "address": "mint1",
                    "inserted": True,
                    "current_run_timestamp": NOW,
                    "old_mint_authority": None,
                    "new_mint_authority": None,
                    "old_freeze_authority": None,
                    "new_freeze_authority": None,
                }
            ]
        )
        result = dal.store_tokens_bulk([{"address": "mint1"}])
        assert result == 1

    def test_authority_change_triggers_events(self):
        dal, core = _make_dal(
            upsert_return=[
                {
                    "address": "mint1",
                    "inserted": False,
                    "current_run_timestamp": NOW,
                    "old_mint_authority": "old_auth",
                    "new_mint_authority": "new_auth",
                    "old_freeze_authority": "old_freeze",
                    "new_freeze_authority": "new_freeze",
                }
            ]
        )
        result = dal.store_tokens_bulk([{"address": "mint1"}])
        assert result == 1
        # Authority events should have been stored
        assert core.last_bulk is not None
        assert core.last_bulk.op == "token_authority_events"
        assert len(core.last_bulk.data) == 2  # mint + freeze events

    def test_no_authority_event_when_both_none(self):
        dal, core = _make_dal(
            upsert_return=[
                {
                    "address": "mint1",
                    "inserted": False,
                    "current_run_timestamp": NOW,
                    "old_mint_authority": None,
                    "new_mint_authority": None,
                    "old_freeze_authority": None,
                    "new_freeze_authority": None,
                }
            ]
        )
        dal.store_tokens_bulk([{"address": "mint1"}])
        # last_bulk should be from the upsert, not authority events
        assert core.last_bulk.op == "upsert"

    def test_dict_metadata_serialized(self):
        dal, core = _make_dal(upsert_return=[])
        dal.store_tokens_bulk([{"address": "mint1", "metadata": {"k": "v"}}])
        # Check that the values list contains Json-wrapped metadata
        meta_idx = 12  # metadata position in the tuple
        assert isinstance(core.last_bulk.data[0][meta_idx], psycopg2.extras.Json)


# ─── store_authority_events_bulk ─────────────────────────────────────────────


class TestStoreAuthorityEventsBulk:
    def test_empty_list_noop(self):
        dal, core = _make_dal()
        dal.store_authority_events_bulk([])
        assert core.last_bulk is None

    def test_success(self):
        dal, core = _make_dal()
        events = [("mint1", "MINT_AUTHORITY_UPDATE", "old", "new", None, NOW)]
        dal.store_authority_events_bulk(events)
        assert core.last_bulk.op == "token_authority_events"

    def test_query_error_logged_not_raised(self):
        dal, core = _make_dal()
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            QueryError("err")
        )
        # Should not raise
        dal.store_authority_events_bulk([("m", "t", "o", "n", None, NOW)])

    def test_unexpected_error_logged_not_raised(self):
        dal, core = _make_dal()
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        dal.store_authority_events_bulk([("m", "t", "o", "n", None, NOW)])


# ─── get_token_supply ────────────────────────────────────────────────────────


class TestGetTokenSupply:
    def test_empty_address(self):
        dal, _ = _make_dal()
        assert dal.get_token_supply("") is None
        assert dal.get_token_supply(None) is None

    def test_found(self):
        dal, _ = _make_dal(query_return={"supply": "1000000"})
        assert dal.get_token_supply("mint1") == "1000000"

    def test_not_found(self):
        dal, _ = _make_dal(query_return=None)
        assert dal.get_token_supply("mint1") is None

    def test_supply_is_none(self):
        dal, _ = _make_dal(query_return={"supply": None})
        assert dal.get_token_supply("mint1") is None

    def test_query_error_reraised(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(QueryError("err"))
        with pytest.raises(QueryError):
            dal.get_token_supply("mint1")

    def test_unexpected_error_returns_none(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        assert dal.get_token_supply("mint1") is None


# ─── update_token_decimals_and_supply_bulk ───────────────────────────────────


class TestUpdateTokenDecimalsAndSupplyBulk:
    def test_empty_list(self):
        dal, _ = _make_dal()
        assert dal.update_token_decimals_and_supply_bulk([]) == 0

    def test_valid_updates(self):
        dal, core = _make_dal(upsert_return=[{"address": "a"}, {"address": "b"}])
        updates = [("a", 6, "1000"), ("b", 9, "2000")]
        assert dal.update_token_decimals_and_supply_bulk(updates) == 2

    def test_filters_invalid(self):
        dal, core = _make_dal(upsert_return=[{"address": "a"}])
        updates = [
            ("a", 6, "1000"),  # valid
            ("", 6, "1000"),  # empty address
            ("b", 0, "1000"),  # decimals out of range
            ("c", 25, "1000"),  # decimals out of range (>24)
            ("d", 6, "bad"),  # non-numeric supply
            ("e", "x", "100"),  # non-int decimals
        ]
        result = dal.update_token_decimals_and_supply_bulk(updates)
        assert result == 1  # only 'a'

    def test_supply_zero_stored_as_zero(self):
        dal, core = _make_dal(upsert_return=[{"address": "a"}])
        dal.update_token_decimals_and_supply_bulk([("a", 6, None)])
        assert core.last_bulk.data[0][2] == "0"  # supply defaults to "0"

    def test_all_filtered_returns_zero(self):
        dal, _ = _make_dal()
        assert dal.update_token_decimals_and_supply_bulk([("", 6, "100")]) == 0

    def test_query_error_reraised(self):
        dal, core = _make_dal()
        core._execute_bulk_upsert_with_results = lambda *a, **kw: (_ for _ in ()).throw(
            QueryError("err")
        )
        with pytest.raises(QueryError):
            dal.update_token_decimals_and_supply_bulk([("a", 6, "100")])

    def test_unexpected_error_returns_zero(self):
        dal, core = _make_dal()
        core._execute_bulk_upsert_with_results = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        assert dal.update_token_decimals_and_supply_bulk([("a", 6, "100")]) == 0


# ─── check_missing_tokens ───────────────────────────────────────────────────


class TestCheckMissingTokens:
    def test_empty_input(self):
        dal, _ = _make_dal()
        assert dal.check_missing_tokens([]) == []

    def test_all_exist(self):
        dal, _ = _make_dal(query_return=[{"address": "a"}, {"address": "b"}])
        assert dal.check_missing_tokens(["a", "b"]) == []

    def test_some_missing(self):
        dal, _ = _make_dal(query_return=[{"address": "a"}])
        assert dal.check_missing_tokens(["a", "b"]) == ["b"]


# ─── store_token_timeseries_batch ────────────────────────────────────────────


class TestStoreTokenTimeseriesBatch:
    def test_empty_list(self):
        dal, _ = _make_dal()
        assert dal.store_token_timeseries_batch([]) is True

    def test_success(self):
        dal, core = _make_dal(bulk_return=True)
        rows = [{"token_address": "t1", "timestamp": NOW, "price": 1.5}]
        assert dal.store_token_timeseries_batch(rows) is True
        assert core.last_bulk.op == "token_timeseries"

    def test_query_error_reraised(self):
        dal, core = _make_dal()
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            QueryError("err")
        )
        with pytest.raises(QueryError):
            dal.store_token_timeseries_batch([{"token_address": "t1"}])

    def test_unexpected_error_wrapped(self):
        dal, core = _make_dal()
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        with pytest.raises(QueryError, match="Unexpected error"):
            dal.store_token_timeseries_batch([{"token_address": "t1"}])


# ─── Token age helpers ───────────────────────────────────────────────────────


class TestGetCachedTokenAge:
    def test_found(self):
        dal, _ = _make_dal(query_return={"first_mint_time": 1700000000})
        assert dal.get_cached_token_age("mint1") == 1700000000

    def test_not_found(self):
        dal, _ = _make_dal(query_return=None)
        assert dal.get_cached_token_age("mint1") is None

    def test_none_value(self):
        dal, _ = _make_dal(query_return={"first_mint_time": None})
        assert dal.get_cached_token_age("mint1") is None

    def test_non_int_value(self):
        dal, _ = _make_dal(query_return={"first_mint_time": "not_a_number"})
        assert dal.get_cached_token_age("mint1") is None

    def test_exception_returns_none(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        assert dal.get_cached_token_age("mint1") is None


class TestUpdateTokenFirstMint:
    def test_success(self):
        dal, core = _make_dal()
        assert dal.update_token_first_mint("mint1", 1700000000, "tx123") is True
        assert "UPDATE tokens" in core.last_query

    def test_exception_returns_false(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        assert dal.update_token_first_mint("mint1", 1700000000, None) is False


# ─── store_pool ──────────────────────────────────────────────────────────────


class TestStorePool:
    def test_success(self):
        dal, core = _make_dal()
        pool_data = {"pool_address": "pool1", "program_id": "RAY", "status": "ACTIVE"}
        assert dal.store_pool(pool_data) is True
        assert "INSERT INTO pools" in core.last_query

    def test_includes_phase0_pool_role_columns_when_present(self):
        dal, core = _make_dal()
        pool_data = {
            "pool_address": "pool1",
            "program_id": "RAY",
            "token1_address": "TokenMain111",
            "token2_address": "QuoteMint111",
            "main_token_mint": "TokenMain111",
            "settlement_mint": "QuoteMint111",
            "main_token_side": "token1",
            "settlement_side": "token2",
            "pair_role_version": 1,
            "base_mint": "TokenMain111",
            "quote_mint": "QuoteMint111",
        }

        assert dal.store_pool(pool_data) is True

        assert "main_token_mint" in core.last_query
        assert "pair_role_version" in core.last_query
        assert core.last_params[6:13] == (
            "TokenMain111",
            "QuoteMint111",
            "token1",
            "token2",
            1,
            "TokenMain111",
            "QuoteMint111",
        )

    def test_epoch_created_time_converted(self):
        dal, core = _make_dal()
        pool_data = {"pool_address": "pool1", "created_time": 1700000000}
        dal.store_pool(pool_data)
        # created_time param should be a datetime, not int
        ct_param = core.last_params[6]
        assert isinstance(ct_param, datetime)

    def test_datetime_created_time_passed_through(self):
        dal, core = _make_dal()
        pool_data = {"pool_address": "pool1", "created_time": NOW}
        dal.store_pool(pool_data)
        assert core.last_params[6] is NOW

    def test_query_error_reraised(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(QueryError("err"))
        with pytest.raises(QueryError, match="err"):
            dal.store_pool({"pool_address": "pool1"})

    def test_unexpected_error_wrapped(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        with pytest.raises(QueryError, match="Unexpected error"):
            dal.store_pool({"pool_address": "pool1"})


# ─── store_pool_timeseries_batch ─────────────────────────────────────────────


class TestStorePoolTimeseriesBatch:
    def _make_conn_and_dal(self, monkeypatch, *, cursor_rowcount: int = 1):
        dal, core = _make_dal()
        cur = FakeCursor()
        cur.rowcount = cursor_rowcount
        conn = FakeConn(cursor=cur)
        core._get_connection = lambda: conn  # type: ignore[method-assign]
        monkeypatch.setattr(
            psycopg2.extras,
            "execute_values",
            lambda cur, sql, data, page_size=None: None,
        )
        return dal, core, conn

    def test_empty_list(self):
        dal, _ = _make_dal()
        assert dal.store_pool_timeseries_batch([]) is True

    def test_invalid_source_raises(self):
        dal, core = _make_dal()
        bad_ctx = WriteContext(source="not_a_source")
        with pytest.raises(ValueError, match="Invalid data source"):
            dal.store_pool_timeseries_batch(
                [{"pool_address": "p1", "timestamp": NOW}], ctx=bad_ctx
            )

    def test_first_wins_policy(self, monkeypatch):
        dal, core, conn = self._make_conn_and_dal(monkeypatch)
        rows = [{"pool_address": "p1", "timestamp": NOW, "collection_method": "rpc"}]
        assert (
            dal.store_pool_timeseries_batch(
                rows, conflict_policy=ConflictPolicy.FIRST_WINS
            )
            is True
        )

    def test_latest_wins_policy(self, monkeypatch):
        dal, core, conn = self._make_conn_and_dal(monkeypatch)
        rows = [{"pool_address": "p1", "timestamp": NOW}]
        assert (
            dal.store_pool_timeseries_batch(
                rows, conflict_policy=ConflictPolicy.LATEST_WINS
            )
            is True
        )

    def test_source_precedence_policy(self, monkeypatch):
        dal, core, conn = self._make_conn_and_dal(monkeypatch)
        rows = [{"pool_address": "p1", "timestamp": NOW}]
        assert (
            dal.store_pool_timeseries_batch(
                rows, conflict_policy=ConflictPolicy.SOURCE_PRECEDENCE
            )
            is True
        )

    def test_unknown_conflict_policy_raises(self):
        dal, _ = _make_dal()
        with pytest.raises(ValueError, match="Unknown conflict policy"):
            dal.store_pool_timeseries_batch(
                [{"pool_address": "p1", "timestamp": NOW}],
                conflict_policy="bogus",
            )

    def test_query_error_reraised(self, monkeypatch):
        dal, core = _make_dal()

        def _raise_conn():
            raise QueryError("db err")

        core._get_connection = _raise_conn
        with pytest.raises(QueryError):
            dal.store_pool_timeseries_batch([{"pool_address": "p1", "timestamp": NOW}])

    def test_unexpected_error_wrapped(self, monkeypatch):
        dal, core = _make_dal()

        def _raise_conn():
            raise RuntimeError("boom")

        core._get_connection = _raise_conn
        with pytest.raises(QueryError, match="Unexpected error"):
            dal.store_pool_timeseries_batch([{"pool_address": "p1", "timestamp": NOW}])

    def test_metrics_mk_counter_path(self, monkeypatch):
        dal, core, conn = self._make_conn_and_dal(monkeypatch, cursor_rowcount=1)
        metrics = MagicMock()
        counter_mock = MagicMock()
        metrics.mk_counter = MagicMock(return_value=counter_mock)
        dal.metrics = metrics
        dal.store_pool_timeseries_batch([{"pool_address": "p1", "timestamp": NOW}])
        assert metrics.mk_counter.called

    def test_metrics_legacy_counter_path(self, monkeypatch):
        dal, core, conn = self._make_conn_and_dal(monkeypatch, cursor_rowcount=0)
        metrics = MagicMock(spec=[])  # empty spec so hasattr(m, 'mk_counter') is False
        metrics.counter = MagicMock()
        dal.metrics = metrics
        # 1 attempted, 0 inserted → 1 conflict
        dal.store_pool_timeseries_batch([{"pool_address": "p1", "timestamp": NOW}])
        assert metrics.counter.called

    def test_conn_released_in_finally(self, monkeypatch):
        dal, core = _make_dal()
        released = []
        core._release_connection = lambda c: released.append(c)
        cur = FakeCursor()
        cur.rowcount = 1
        conn = FakeConn(cursor=cur)
        core._get_connection = lambda: conn
        monkeypatch.setattr(
            psycopg2.extras,
            "execute_values",
            lambda cur, sql, data, page_size=None: None,
        )
        dal.store_pool_timeseries_batch([{"pool_address": "p1", "timestamp": NOW}])
        assert conn in released


# ─── store_trader_windows ────────────────────────────────────────────────────


class TestStoreTraderWindows:
    def test_empty_list(self):
        dal, _ = _make_dal()
        assert dal.store_trader_windows([]) == 0

    def test_success(self):
        dal, core = _make_dal(bulk_return=5)
        windows = [
            {
                "pool_id": "p1",
                "window_start": NOW,
                "window_end": NOW,
                "window_type": "15s",
                "unique_traders_count": 3,
                "new_traders_count": 1,
                "processed_transactions": 10,
                "top_traders": [{"addr": "t1", "count": 5}],
            }
        ]
        assert dal.store_trader_windows(windows) == 5
        assert core.last_bulk.op == "unique_traders_windows"

    def test_top_traders_non_list_becomes_none(self):
        dal, core = _make_dal(bulk_return=1)
        windows = [
            {
                "pool_id": "p1",
                "window_start": NOW,
                "window_end": NOW,
                "window_type": "15s",
                "top_traders": "not_a_list",
            }
        ]
        dal.store_trader_windows(windows)
        row = core.last_bulk.data[0]
        assert row[-1] is None  # top_traders should be None

    def test_query_error_reraised(self):
        dal, core = _make_dal()
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            QueryError("err")
        )
        with pytest.raises(QueryError):
            dal.store_trader_windows(
                [
                    {
                        "pool_id": "p1",
                        "window_start": NOW,
                        "window_end": NOW,
                        "window_type": "15s",
                    }
                ]
            )

    def test_unexpected_error_wrapped(self):
        dal, core = _make_dal()
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        with pytest.raises(QueryError, match="unique_traders_windows"):
            dal.store_trader_windows(
                [
                    {
                        "pool_id": "p1",
                        "window_start": NOW,
                        "window_end": NOW,
                        "window_type": "15s",
                    }
                ]
            )


# ─── store_pool_traders ──────────────────────────────────────────────────────


class TestStorePoolTraders:
    def test_empty_list(self):
        dal, _ = _make_dal()
        assert dal.store_pool_traders([]) == 0

    def test_success(self):
        dal, core = _make_dal(bulk_return=2)
        rows = [
            {
                "pool_id": "p1",
                "trader_address": "t1",
                "first_seen": NOW,
                "last_seen": NOW,
            },
            {
                "pool_id": "p1",
                "trader_address": "t2",
                "first_seen": NOW,
                "last_seen": NOW,
            },
        ]
        assert dal.store_pool_traders(rows) == 2

    def test_exception_returns_zero(self):
        dal, core = _make_dal()
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        assert (
            dal.store_pool_traders(
                [
                    {
                        "pool_id": "p1",
                        "trader_address": "t1",
                        "first_seen": NOW,
                        "last_seen": NOW,
                    }
                ]
            )
            == 0
        )


# ─── store_discovered_pools ──────────────────────────────────────────────────


class TestStoreDiscoveredPools:
    def test_empty_list(self):
        dal, _ = _make_dal()
        assert dal.store_discovered_pools([]) == 0

    def test_with_dataclass_like_object(self):
        dal, core = _make_dal()
        pool = SimpleNamespace(
            pool_id="P1",
            discovered_at=NOW,
            open_slot=1,
            program_id="RAY",
            init_tx="sig",
            base_mint="B",
            quote_mint="Q",
            base_vault="BV",
            quote_vault="QV",
            lp_mint="LP",
            market_id="M",
            creator_wallet="W",
            init_base_amount=100,
            init_quote_amount=200,
            creation_fee=0,
            validation_status=SimpleNamespace(value="valid"),
            validation_errors=["err1"],
        )
        assert dal.store_discovered_pools([pool]) == 1

    def test_exception_returns_zero(self):
        dal, core = _make_dal()
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        pool = {
            "pool_id": "P1",
            "discovered_at": NOW,
            "open_slot": 1,
            "program_id": "RAY",
            "init_tx": "sig",
            "base_mint": "B",
            "quote_mint": "Q",
            "base_vault": "BV",
            "quote_vault": "QV",
            "lp_mint": "LP",
            "market_id": "M",
            "creator_wallet": "W",
            "init_base_amount": 100,
            "init_quote_amount": 200,
            "creation_fee": 0,
            "validation_status": SimpleNamespace(value="valid"),
            "validation_errors": None,
        }
        assert dal.store_discovered_pools([pool]) == 0


# ─── store_swap_transactions ─────────────────────────────────────────────────


class TestStoreSwapTransactions:
    def _swap(self, sig: str = "sig1", pool_id: str = "p1", **overrides) -> dict:
        base = {
            "signature": sig,
            "pool_id": pool_id,
            "slot": 100,
            "timestamp": NOW,
            "instruction_index": 0,
            "inner_instruction_index": -1,
            "instruction_type": 1,
            "direction": 1,
            "input_amount_raw": 1000,
            "output_amount_raw": 500,
            "input_token": "tokenA",
            "output_token": "tokenB",
            "volume_usd": 10.5,
            "price_per_token": 0.01,
            "base_reserve_after_raw": 50000,
            "quote_reserve_after_raw": 60000,
            "trader_wallet": "wallet1",
            "fee_amount": 5,
        }
        base.update(overrides)
        return base

    def test_empty_list(self):
        dal, _ = _make_dal()
        assert dal.store_swap_transactions([]) is True

    def test_basic_insert(self):
        dal, core = _make_dal()
        assert dal.store_swap_transactions([self._swap()]) is True
        assert core.last_bulk.op == "swap_transactions"

    def test_dedup_same_key(self):
        dal, core = _make_dal()
        s1 = self._swap(sig="s1", pool_id="p1")
        s2 = self._swap(
            sig="s1", pool_id="p1", volume_usd=99
        )  # same key, different data
        dal.store_swap_transactions([s1, s2])
        # Should deduplicate to 1 row (last wins)
        assert len(core.last_bulk.data) == 1

    def test_dedup_logs_divergent(self):
        dal, core = _make_dal()
        s1 = self._swap(sig="s1", pool_id="p1", volume_usd=10.0)
        s2 = self._swap(sig="s1", pool_id="p1", volume_usd=99.0)
        dal.store_swap_transactions([s1, s2])
        assert len(core.last_bulk.data) == 1

    def test_missing_sig_not_deduped(self):
        dal, core = _make_dal()
        s1 = self._swap(sig=None)
        s2 = self._swap(sig="")
        dal.store_swap_transactions([s1, s2])
        assert len(core.last_bulk.data) == 2  # both kept (can't construct key)

    def test_write_meta_side_effect(self, monkeypatch):
        dal, core = _make_dal(enable_write_meta=True)
        ctx = WriteContext(source=DataSource.BACKFILL, backfill_run_id="run-1")
        meta_called = []
        dal._upsert_write_meta_bulk = lambda rows: meta_called.append(len(rows))
        dal.store_swap_transactions([self._swap()], ctx=ctx)
        assert meta_called == [1]

    def test_query_error_reraised(self):
        dal, core = _make_dal()
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            QueryError("err")
        )
        with pytest.raises(QueryError):
            dal.store_swap_transactions([self._swap()])

    def test_unexpected_error_wrapped(self):
        dal, core = _make_dal()
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        with pytest.raises(QueryError, match="swap_transactions"):
            dal.store_swap_transactions([self._swap()])

    def test_metrics_dedup_mk_counter(self):
        dal, core = _make_dal()
        metrics = MagicMock()
        counter_mock = MagicMock()
        metrics.mk_counter = MagicMock(return_value=counter_mock)
        dal.metrics = metrics
        dal.store_swap_transactions([self._swap(), self._swap()])
        assert metrics.mk_counter.called

    def test_metrics_dedup_legacy_counter(self):
        dal, core = _make_dal()
        metrics = MagicMock(spec=[])
        metrics.counter = MagicMock()
        dal.metrics = metrics
        dal.store_swap_transactions([self._swap(), self._swap()])
        assert metrics.counter.called

    def test_swap_with_index_source_in_meta(self, monkeypatch):
        dal, core = _make_dal(enable_write_meta=True)
        ctx = WriteContext(source=DataSource.RPC_LIVE)
        meta_called = []
        dal._upsert_write_meta_bulk = lambda rows: meta_called.append(rows)
        swap = self._swap()
        swap["index_source"] = "discovery"
        dal.store_swap_transactions([swap], ctx=ctx)
        assert len(meta_called) == 1


# ─── store_volume_windows ────────────────────────────────────────────────────


class TestStoreVolumeWindows:
    def _window(self, **overrides) -> dict:
        base = {
            "pool_id": "p1",
            "window_start": NOW,
            "window_end": NOW + timedelta(seconds=15),
            "swap_count": 5,
            "unique_traders": 3,
            "volume_base_raw": 1000,
            "volume_quote_raw": 2000,
            "volume_usd": 50.0,
            "buy_volume_usd": 30.0,
            "sell_volume_usd": 20.0,
            "closing_price": 0.01,
        }
        base.update(overrides)
        return base

    def test_empty_list(self):
        dal, _ = _make_dal()
        assert dal.store_volume_windows([]) == 0

    def test_success(self):
        dal, core = _make_dal(bulk_return=1)
        assert dal.store_volume_windows([self._window()]) == 1
        assert core.last_bulk.op == "volume_windows_15s"

    def test_write_meta_with_ctx(self):
        dal, core = _make_dal(enable_write_meta=True, bulk_return=True)
        ctx = WriteContext(source=DataSource.BACKFILL, backfill_run_id="run-1")
        meta_called = []
        dal._upsert_write_meta_bulk = lambda rows: meta_called.append(len(rows))
        dal.store_volume_windows([self._window()], ctx=ctx)
        assert meta_called == [1]

    def test_write_meta_skips_missing_pool_id(self):
        dal, core = _make_dal(enable_write_meta=True, bulk_return=True)
        ctx = WriteContext(source=DataSource.BACKFILL)
        meta_called = []
        dal._upsert_write_meta_bulk = lambda rows: meta_called.append(len(rows))
        dal.store_volume_windows([self._window(pool_id=None)], ctx=ctx)
        # Should not call meta because pool_id is None
        assert meta_called == []

    def test_query_error_reraised(self):
        dal, core = _make_dal()
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            QueryError("err")
        )
        with pytest.raises(QueryError):
            dal.store_volume_windows([self._window()])

    def test_unexpected_error_wrapped(self):
        dal, core = _make_dal()
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        with pytest.raises(QueryError, match="volume_windows_15s"):
            dal.store_volume_windows([self._window()])


# ─── ML Grid ─────────────────────────────────────────────────────────────────


class TestGetPoolCreatedTimes:
    def test_empty_input(self):
        dal, _ = _make_dal()
        assert dal.get_pool_created_times([]) == {}

    def test_filters_bad_rows(self):
        dal, _ = _make_dal(
            query_return=[
                {"pool_address": "p1", "created_time": NOW},
                {"pool_address": None, "created_time": NOW},  # bad
                {"pool_address": "p2", "created_time": "not_a_datetime"},  # bad
            ]
        )
        result = dal.get_pool_created_times(["p1", "p2"])
        assert result == {"p1": NOW}


class TestGetLastSwapTimestamps:
    def test_empty_input(self):
        dal, _ = _make_dal()
        assert dal.get_last_swap_timestamps([]) == {}

    def test_filters_bad_rows(self):
        dal, _ = _make_dal(
            query_return=[
                {"pool_id": "p1", "last_swap_ts": NOW},
                {"pool_id": "p2", "last_swap_ts": None},  # bad
            ]
        )
        result = dal.get_last_swap_timestamps(["p1", "p2"])
        assert result == {"p1": NOW}


class TestUpsertGridBatch:
    def test_empty_list(self):
        dal, _ = _make_dal()
        assert dal.upsert_grid_batch([]) is True

    def test_success(self):
        dal, core = _make_dal(bulk_return=True)
        row = {
            "dataset_id": "live",
            "pool_id": "p1",
            "grid_ts": NOW,
            "source_mode": "swap",
            "has_swap": True,
            "is_imputed_no_swap": False,
            "swap_count_15s": 3,
            "quality_flags": {"flag1": True},
        }
        assert dal.upsert_grid_batch([row]) is True
        assert core.last_bulk.op == "pool_grid_15s_ml"
        # quality_flags should be Json-wrapped
        qf = core.last_bulk.data[0][-1]
        assert isinstance(qf, psycopg2.extras.Json)

    def test_quality_flags_non_dict(self):
        dal, core = _make_dal(bulk_return=True)
        row = {
            "dataset_id": "live",
            "pool_id": "p1",
            "grid_ts": NOW,
            "quality_flags": None,
        }
        dal.upsert_grid_batch([row])
        assert core.last_bulk.data[0][-1] is None


class TestDeleteOldLiveGridRows:
    def test_clamps_minimum(self):
        dal, core = _make_dal(query_return=5)
        result = dal.delete_old_live_grid_rows(retention_hours=0)
        assert result == 5
        assert core.last_params == (1,)  # clamped to max(1, 0)

    def test_normal_delete(self):
        dal, core = _make_dal(query_return=10)
        result = dal.delete_old_live_grid_rows(retention_hours=24)
        assert result == 10

    def test_none_return(self):
        dal, _ = _make_dal(query_return=None)
        assert dal.delete_old_live_grid_rows(retention_hours=6) == 0


# ─── _upsert_write_meta_bulk ────────────────────────────────────────────────


class TestUpsertWriteMetaBulk:
    def test_empty_list(self):
        dal, _ = _make_dal()
        assert dal._upsert_write_meta_bulk([]) == 0

    def test_success(self):
        dal, core = _make_dal()
        entries = [("table", "hash", "{}", "rpc", None, None, None)]
        assert dal._upsert_write_meta_bulk(entries) == 1

    def test_success_metrics_mk_counter(self):
        dal, core = _make_dal()
        metrics = MagicMock()
        counter_mock = MagicMock()
        metrics.mk_counter = MagicMock(return_value=counter_mock)
        dal.metrics = metrics
        dal._upsert_write_meta_bulk([("t", "h", "{}", "rpc", None, None, None)])
        assert metrics.mk_counter.called

    def test_success_metrics_legacy_counter(self):
        dal, core = _make_dal()
        metrics = MagicMock(spec=[])
        metrics.counter = MagicMock()
        dal.metrics = metrics
        dal._upsert_write_meta_bulk([("t", "h", "{}", "rpc", None, None, None)])
        assert metrics.counter.called

    def test_failure_returns_zero(self):
        dal, core = _make_dal()
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        assert (
            dal._upsert_write_meta_bulk([("t", "h", "{}", "rpc", None, None, None)])
            == 0
        )

    def test_failure_metrics_mk_counter(self):
        dal, core = _make_dal()
        metrics = MagicMock()
        counter_mock = MagicMock()
        metrics.mk_counter = MagicMock(return_value=counter_mock)
        dal.metrics = metrics
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        dal._upsert_write_meta_bulk([("t", "h", "{}", "rpc", None, None, None)])
        # Should record skipped metric
        assert metrics.mk_counter.called

    def test_failure_metrics_legacy_counter(self):
        dal, core = _make_dal()
        metrics = MagicMock(spec=[])
        metrics.counter = MagicMock()
        dal.metrics = metrics
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        dal._upsert_write_meta_bulk([("t", "h", "{}", "rpc", None, None, None)])
        assert metrics.counter.called


# ─── store_pool_discovery_log ────────────────────────────────────────────────


class TestStorePoolDiscoveryLog:
    def test_empty_list(self):
        dal, _ = _make_dal()
        assert dal.store_pool_discovery_log([]) is True

    def test_success(self):
        dal, core = _make_dal(bulk_return=True)
        vals = [("p1", NOW, 100, "websocket", "RAY", "sig1", False)]
        assert dal.store_pool_discovery_log(vals) is True

    def test_query_error_reraised(self):
        dal, core = _make_dal()
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            QueryError("err")
        )
        with pytest.raises(QueryError):
            dal.store_pool_discovery_log([("p1", NOW, 100, "ws", "RAY", "sig", False)])

    def test_unexpected_error_wrapped(self):
        dal, core = _make_dal()
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        with pytest.raises(QueryError, match="pool_discovery_log"):
            dal.store_pool_discovery_log([("p1", NOW, 100, "ws", "RAY", "sig", False)])


# ─── update_pool_status ──────────────────────────────────────────────────────


class TestUpdatePoolStatus:
    def test_success_rowcount_positive(self):
        dal, _ = _make_dal(query_return=1)
        assert dal.update_pool_status("pool1", "INACTIVE") is True

    def test_no_rows_affected(self):
        dal, _ = _make_dal(query_return=0)
        assert dal.update_pool_status("pool1", "INACTIVE") is False

    def test_none_rowcount(self):
        dal, _ = _make_dal(query_return=None)
        assert dal.update_pool_status("pool1", "INACTIVE") is False

    def test_query_error_reraised(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(QueryError("err"))
        with pytest.raises(QueryError):
            dal.update_pool_status("pool1", "INACTIVE")

    def test_unexpected_error_wrapped(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        with pytest.raises(QueryError, match="Unexpected error"):
            dal.update_pool_status("pool1", "INACTIVE")


# ─── update_pool_status_with_condition ───────────────────────────────────────


class TestUpdatePoolStatusWithCondition:
    def test_no_condition(self):
        dal, core = _make_dal(query_return=1)
        assert dal.update_pool_status_with_condition("p1", "INACTIVE", "ACTIVE") is True
        assert "potentially_established" not in core.last_query

    def test_potentially_established_string(self):
        dal, core = _make_dal(query_return=1)
        assert (
            dal.update_pool_status_with_condition(
                "p1", "INACTIVE", "ACTIVE", "potentially_established = true"
            )
            is True
        )
        assert "potentially_established = TRUE" in core.last_query

    def test_potentially_established_enum(self):
        dal, core = _make_dal(query_return=1)
        assert (
            dal.update_pool_status_with_condition(
                "p1",
                "INACTIVE",
                "ACTIVE",
                condition=PoolStatusUpdateCondition.POTENTIALLY_ESTABLISHED_TRUE,
            )
            is True
        )
        assert "potentially_established = TRUE" in core.last_query

    def test_none_enum(self):
        dal, core = _make_dal(query_return=1)
        assert (
            dal.update_pool_status_with_condition(
                "p1",
                "INACTIVE",
                "ACTIVE",
                condition=PoolStatusUpdateCondition.NONE,
            )
            is True
        )

    def test_unsafe_condition_rejected(self):
        dal, _ = _make_dal()
        with pytest.raises(QueryError, match="Unsafe condition"):
            dal.update_pool_status_with_condition(
                "p1", "INACTIVE", "ACTIVE", "1=1; DROP TABLE pools"
            )

    def test_empty_string_condition_treated_as_none(self):
        dal, core = _make_dal(query_return=1)
        assert (
            dal.update_pool_status_with_condition("p1", "INACTIVE", "ACTIVE", "")
            is True
        )

    def test_no_rows_affected(self):
        dal, _ = _make_dal(query_return=0)
        assert (
            dal.update_pool_status_with_condition("p1", "INACTIVE", "ACTIVE") is False
        )

    def test_query_error_reraised(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(QueryError("err"))
        with pytest.raises(QueryError):
            dal.update_pool_status_with_condition("p1", "INACTIVE", "ACTIVE")

    def test_unexpected_error_wrapped(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        with pytest.raises(QueryError, match="Unexpected error"):
            dal.update_pool_status_with_condition("p1", "INACTIVE", "ACTIVE")


# ─── get_pools_by_status_with_collection_ts ──────────────────────────────────


class TestGetPoolsByStatusWithCollectionTs:
    def test_returns_rows(self):
        dal, _ = _make_dal(query_return=[{"pool_address": "p1", "status": "ACTIVE"}])
        result = dal.get_pools_by_status_with_collection_ts(["ACTIVE"])
        assert len(result) == 1

    def test_returns_empty_on_none(self):
        dal, _ = _make_dal(query_return=None)
        assert dal.get_pools_by_status_with_collection_ts(["ACTIVE"]) == []


# ─── upsert_reference_price ──────────────────────────────────────────────────


class TestUpsertReferencePrice:
    def test_success(self):
        dal, core = _make_dal()
        row = {
            "ts": NOW,
            "external_price": 150.5,
            "canary_price": 150.3,
            "diff_pct": 0.13,
            "external_stale": False,
            "canary_stale": False,
        }
        assert dal.upsert_reference_price(row) is True
        assert "reference_prices" in core.last_query

    def test_query_error_reraised(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(QueryError("err"))
        with pytest.raises(QueryError):
            dal.upsert_reference_price({"ts": NOW})

    def test_unexpected_error_wrapped(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        with pytest.raises(QueryError, match="Unexpected error"):
            dal.upsert_reference_price({"ts": NOW})


# ─── update_pool_potentially_established ─────────────────────────────────────


class TestUpdatePoolPotentiallyEstablished:
    def test_success(self):
        dal, core = _make_dal()
        assert dal.update_pool_potentially_established("pool1", True) is True

    def test_error_returns_false(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(QueryError("err"))
        assert dal.update_pool_potentially_established("pool1", True) is False


# ─── get_pool_by_address ─────────────────────────────────────────────────────


class TestGetPoolByAddress:
    def test_found(self):
        dal, _ = _make_dal(query_return={"pool_address": "p1"})
        assert dal.get_pool_by_address("p1") == {"pool_address": "p1"}

    def test_not_found(self):
        dal, _ = _make_dal(query_return=None)
        assert dal.get_pool_by_address("p1") is None

    def test_query_error_reraised(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(QueryError("err"))
        with pytest.raises(QueryError):
            dal.get_pool_by_address("p1")

    def test_unexpected_error_wrapped(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        with pytest.raises(QueryError, match="Unexpected error"):
            dal.get_pool_by_address("p1")


# ─── get_pools_by_status ─────────────────────────────────────────────────────


class TestGetPoolsByStatus:
    def test_empty_statuses(self):
        dal, _ = _make_dal()
        assert dal.get_pools_by_status([]) == []

    def test_returns_rows(self):
        dal, _ = _make_dal(query_return=[{"pool_address": "p1"}])
        result = dal.get_pools_by_status(["ACTIVE"])
        assert len(result) == 1

    def test_exclude_reference(self):
        dal, core = _make_dal(query_return=[])
        dal.get_pools_by_status(["ACTIVE"], exclude_reference=True)
        assert "is_reference_pool = FALSE" in core.last_query

    def test_returns_empty_on_none(self):
        dal, _ = _make_dal(query_return=None)
        assert dal.get_pools_by_status(["ACTIVE"]) == []

    def test_query_error_reraised(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(QueryError("err"))
        with pytest.raises(QueryError):
            dal.get_pools_by_status(["ACTIVE"])

    def test_unexpected_error_wrapped(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        with pytest.raises(QueryError, match="Unexpected error"):
            dal.get_pools_by_status(["ACTIVE"])


# ─── get_token_addresses_for_monitored_pools ─────────────────────────────────


class TestGetTokenAddressesForMonitoredPools:
    def test_returns_addresses(self):
        dal, _ = _make_dal(
            query_return=[{"token_address": "t1"}, {"token_address": "t2"}]
        )
        result = dal.get_token_addresses_for_monitored_pools()
        assert result == ["t1", "t2"]

    def test_returns_empty_on_none(self):
        dal, _ = _make_dal(query_return=None)
        assert dal.get_token_addresses_for_monitored_pools() == []

    def test_query_error_reraised(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(QueryError("err"))
        with pytest.raises(QueryError):
            dal.get_token_addresses_for_monitored_pools()

    def test_unexpected_error_wrapped(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        with pytest.raises(QueryError, match="Unexpected error"):
            dal.get_token_addresses_for_monitored_pools()


# ─── set_pipeline_state_value ────────────────────────────────────────────────


class TestSetPipelineStateValue:
    def test_without_timestamp(self):
        dal, core = _make_dal()
        assert dal.set_pipeline_state_value("key", "val") is True
        assert "CURRENT_TIMESTAMP" in core.last_query

    def test_with_aware_timestamp(self):
        dal, core = _make_dal()
        assert dal.set_pipeline_state_value("key", "val", NOW) is True
        assert core.last_params == ("key", "val", NOW)

    def test_with_naive_timestamp_gets_utc(self):
        dal, core = _make_dal()
        naive = datetime(2026, 1, 1, 12, 0, 0)
        dal.set_pipeline_state_value("key", "val", naive)
        ts = core.last_params[2]
        assert ts.tzinfo is not None

    def test_none_value_stored_as_none(self):
        dal, core = _make_dal()
        dal.set_pipeline_state_value("key", None)
        assert core.last_params[1] is None

    def test_query_error_reraised(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(QueryError("err"))
        with pytest.raises(QueryError):
            dal.set_pipeline_state_value("key", "val")

    def test_unexpected_error_wrapped(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        with pytest.raises(QueryError, match="Unexpected error"):
            dal.set_pipeline_state_value("key", "val")


# ─── get_pipeline_state_value ────────────────────────────────────────────────


class TestGetPipelineStateValue:
    def test_found(self):
        dal, _ = _make_dal(query_return={"value": "v"})
        assert dal.get_pipeline_state_value("key") == "v"

    def test_not_found(self):
        dal, _ = _make_dal(query_return=None)
        assert dal.get_pipeline_state_value("key") is None

    def test_query_error_reraised(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(QueryError("err"))
        with pytest.raises(QueryError):
            dal.get_pipeline_state_value("key")

    def test_unexpected_error_wrapped(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        with pytest.raises(QueryError, match="Unexpected error"):
            dal.get_pipeline_state_value("key")


# ─── acquire_pipeline_lock ───────────────────────────────────────────────────


class TestAcquirePipelineLock:
    def _make_lock_dal(self, owner_val=None, time_val=None):
        dal, core = _make_dal()
        owner = {"value": owner_val} if owner_val else None
        time_row = {"value": time_val} if time_val else None

        class LockCursor:
            def __init__(self):
                self._results = [owner, time_row]
                self._idx = 0

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, q, p=None):
                pass

            def fetchone(self):
                r = self._results[self._idx] if self._idx < len(self._results) else None
                self._idx += 1
                return r

        conn = FakeConn(cursor=LockCursor())
        core._get_connection = lambda: conn
        return dal, core, conn

    def test_naive_datetime_raises(self):
        dal, core, conn = self._make_lock_dal()
        naive = datetime(2026, 1, 1)
        with pytest.raises(ValueError, match="timezone-aware"):
            dal.acquire_pipeline_lock("w1", naive, 60)

    def test_no_current_owner_acquires(self):
        dal, core, conn = self._make_lock_dal(owner_val=None, time_val=None)
        assert dal.acquire_pipeline_lock("w1", NOW, 60) is True
        assert conn.committed

    def test_same_owner_denied(self):
        dal, core, conn = self._make_lock_dal(owner_val="w1", time_val=NOW.isoformat())
        assert dal.acquire_pipeline_lock("w1", NOW, 300) is False
        assert conn.rolled_back

    def test_other_owner_not_expired_denied(self):
        dal, core, conn = self._make_lock_dal(
            owner_val="other", time_val=NOW.isoformat()
        )
        assert dal.acquire_pipeline_lock("w1", NOW, 300) is False

    def test_other_owner_expired_overrides(self):
        old_time = (NOW - timedelta(seconds=600)).isoformat()
        dal, core, conn = self._make_lock_dal(owner_val="other", time_val=old_time)
        assert dal.acquire_pipeline_lock("w1", NOW, 300) is True
        assert conn.committed

    def test_invalid_time_string_treats_as_orphaned(self):
        dal, core, conn = self._make_lock_dal(owner_val="other", time_val="not-a-date")
        assert dal.acquire_pipeline_lock("w1", NOW, 300) is True

    def test_psycopg2_error_wrapped(self):
        dal, core = _make_dal()

        def _raise():
            raise psycopg2.Error("db err")

        core._get_connection = _raise
        with pytest.raises(QueryError, match="Database error"):
            dal.acquire_pipeline_lock("w1", NOW, 60)

    def test_unexpected_error_wrapped(self):
        dal, core = _make_dal()
        core._get_connection = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
        with pytest.raises(QueryError, match="Unexpected error"):
            dal.acquire_pipeline_lock("w1", NOW, 60)


# ─── release_pipeline_lock ───────────────────────────────────────────────────


class TestReleasePipelineLock:
    def _make_release_dal(self, owner_val=None):
        dal, core = _make_dal()
        owner = {"value": owner_val} if owner_val is not None else None

        class ReleaseCursor:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, q, p=None):
                pass

            def fetchone(self):
                return owner

        conn = FakeConn(cursor=ReleaseCursor())
        core._get_connection = lambda: conn
        return dal, core, conn

    def test_release_own_lock(self):
        dal, core, conn = self._make_release_dal(owner_val="w1")
        assert dal.release_pipeline_lock("w1") is True
        assert conn.committed

    def test_release_no_lock(self):
        dal, core, conn = self._make_release_dal(owner_val=None)
        assert dal.release_pipeline_lock("w1") is True

    def test_release_other_owner(self):
        dal, core, conn = self._make_release_dal(owner_val="other")
        assert dal.release_pipeline_lock("w1") is False
        assert conn.rolled_back

    def test_psycopg2_error_wrapped(self):
        dal, core = _make_dal()

        def _raise():
            raise psycopg2.Error("db err")

        core._get_connection = _raise
        with pytest.raises(QueryError, match="Database error"):
            dal.release_pipeline_lock("w1")

    def test_unexpected_error_wrapped(self):
        dal, core = _make_dal()
        core._get_connection = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
        with pytest.raises(QueryError, match="Unexpected error"):
            dal.release_pipeline_lock("w1")


# ─── Usage monitoring ────────────────────────────────────────────────────────


class TestStoreApiUsageSnapshot:
    def test_success(self):
        dal, core = _make_dal()
        dal.store_api_usage_snapshot(5000, burn_rate_hph=100.5)
        assert "api_usage_snapshots" in core.last_query
        assert core.last_params == (5000, 100.5)


class TestGetRecentUsageSnapshots:
    def test_returns_rows(self):
        dal, _ = _make_dal(query_return=[{"ts": NOW, "remaining_cus": 5000}])
        result = dal.get_recent_usage_snapshots(hours=6)
        assert len(result) == 1

    def test_returns_empty_on_none(self):
        dal, _ = _make_dal(query_return=None)
        assert dal.get_recent_usage_snapshots() == []


# ─── Async boost methods ────────────────────────────────────────────────────


class TestGetPipelineBoostFlag:
    @pytest.mark.asyncio
    async def test_no_result(self):
        dal, core = _make_dal()
        core._execute_query_async = lambda *a, **kw: _async_return(None)
        result = await dal.get_pipeline_boost_flag("pool1")
        assert result is None

    @pytest.mark.asyncio
    async def test_empty_value(self):
        dal, core = _make_dal()
        core._execute_query_async = lambda *a, **kw: _async_return({"value": None})
        assert await dal.get_pipeline_boost_flag("pool1") is None

    @pytest.mark.asyncio
    async def test_valid_future_boost(self):
        future = (NOW + timedelta(hours=1)).isoformat()
        dal, core = _make_dal()
        core._execute_query_async = lambda *a, **kw: _async_return({"value": future})
        result = await dal.get_pipeline_boost_flag("pool1")
        assert result is not None

    @pytest.mark.asyncio
    async def test_expired_boost(self):
        past = (NOW - timedelta(hours=1)).isoformat()
        dal, core = _make_dal()
        core._execute_query_async = lambda *a, **kw: _async_return({"value": past})
        assert await dal.get_pipeline_boost_flag("pool1") is None

    @pytest.mark.asyncio
    async def test_invalid_date_string(self):
        dal, core = _make_dal()
        core._execute_query_async = lambda *a, **kw: _async_return(
            {"value": "not-a-date"}
        )
        assert await dal.get_pipeline_boost_flag("pool1") is None


class TestGetAllActiveBoosts:
    @pytest.mark.asyncio
    async def test_returns_active_boosts(self):
        future = (NOW + timedelta(hours=1)).isoformat()
        past = (NOW - timedelta(hours=1)).isoformat()
        dal, core = _make_dal()
        core._execute_query_async = lambda *a, **kw: _async_return(
            [
                {"key": "boost:pool1", "value": future},
                {"key": "boost:pool2", "value": past},  # expired
                {"key": "boost:pool3", "value": "bad-date"},  # invalid
            ]
        )
        result = await dal.get_all_active_boosts()
        assert "pool1" in result
        assert "pool2" not in result
        assert "pool3" not in result

    @pytest.mark.asyncio
    async def test_empty_result(self):
        dal, core = _make_dal()
        core._execute_query_async = lambda *a, **kw: _async_return([])
        assert await dal.get_all_active_boosts() == {}


async def _async_return(val: Any) -> Any:
    return val


# ─── Labeller ────────────────────────────────────────────────────────────────


class TestGetLabellerCandidates:
    def test_returns_rows(self):
        dal, _ = _make_dal(query_return=[{"pool_id": "p1"}])
        result = dal.get_labeller_candidates()
        assert result == [{"pool_id": "p1"}]

    def test_legacy_mode_preserves_parser_order_semantics_for_dual_written_rows(self):
        dal, core = _make_dal(query_return=[{"pool_id": "p1"}])

        dal.get_labeller_candidates()

        assert "COALESCE(p.pair_role_version, 0) = 0" in core.last_query
        assert "OR p.main_token_mint IS NOT NULL" in core.last_query
        assert "token1_address AS base_mint" in core.last_query
        assert "token2_address AS quote_mint" in core.last_query

    def test_resolved_mode_gates_candidates_to_canonical_rows(self):
        dal, core = _make_dal(query_return=[{"pool_id": "p1"}])

        dal.get_labeller_candidates(use_resolved_risk_mint=True)

        assert "COALESCE(p.pair_role_version, 0) = 1" in core.last_query
        assert "main_token_mint IS NOT NULL" in core.last_query
        assert "settlement_mint" in core.last_query
        assert "main_token_side" in core.last_query
        assert "settlement_side" in core.last_query

    def test_uses_deduped_pool_discovery_log_for_launch_facts(self):
        dal, core = _make_dal(query_return=[{"pool_id": "p1"}])

        dal.get_labeller_candidates()

        assert "WITH earliest_discovery AS (" in core.last_query
        assert "ROW_NUMBER() OVER (" in core.last_query
        assert "PARTITION BY pdl.pool_id" in core.last_query
        assert "ORDER BY pdl.discovered_at ASC" in core.last_query
        assert "discovery.discovery_slot AS open_slot" in core.last_query
        assert "discovery.creator_wallet" in core.last_query
        assert "discovery.init_base_amount AS init_coin_amount" in core.last_query
        assert "discovery.init_quote_amount AS init_pc_amount" in core.last_query

    def test_left_joins_discovery_rows_to_preserve_missing_discovery_coverage(self):
        dal, core = _make_dal(query_return=[{"pool_id": "p1"}])

        dal.get_labeller_candidates()

        assert "FROM pools AS p" in core.last_query
        assert "LEFT JOIN earliest_discovery AS discovery" in core.last_query
        assert "INNER JOIN earliest_discovery" not in core.last_query

    def test_uses_tokens_for_quote_decimals_instead_of_imagined_pools_columns(self):
        dal, core = _make_dal(query_return=[{"pool_id": "p1"}])

        dal.get_labeller_candidates()

        assert "LEFT JOIN tokens AS quote_token" in core.last_query
        assert "quote_token.decimals AS quote_decimals" in core.last_query
        assert "p.open_slot" not in core.last_query
        assert "p.init_coin_amount" not in core.last_query
        assert "p.init_pc_amount" not in core.last_query
        assert "p.quote_decimals" not in core.last_query

    def test_returns_empty_on_none(self):
        dal, _ = _make_dal(query_return=None)
        assert dal.get_labeller_candidates() == []

    def test_returns_empty_on_error(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        assert dal.get_labeller_candidates() == []


class TestUpdatePoolLabels:
    def test_success(self):
        dal, core = _make_dal()
        labels = {
            "same_block_coordination": True,
            "supply_drain": False,
            "supply_outside_pool": None,
            "high_initial_liquidity": True,
            "post_inception_lp_add": False,
        }
        evidence = {"method": "heuristic", "version": "1.0"}
        assert dal.update_pool_labels("p1", labels, evidence) is True
        assert "UPDATE pools" in core.last_query

    def test_empty_evidence(self):
        dal, core = _make_dal()
        assert dal.update_pool_labels("p1", {}, {}) is True

    def test_error_returns_false(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        assert dal.update_pool_labels("p1", {}, {}) is False


class TestScamGateHelpers:
    def test_is_creator_blacklisted_returns_true(self):
        dal, _ = _make_dal(query_return={"is_blacklisted": True})

        assert dal.is_creator_blacklisted("wallet_a", "2026-04-25-v1") is True

    def test_is_creator_blacklisted_returns_false_when_version_missing(self):
        dal, core = _make_dal(query_return={"is_blacklisted": True})

        assert dal.is_creator_blacklisted("wallet_a", "") is False
        assert core.last_query is None

    @pytest.mark.parametrize(
        ("main_token_side", "expected_output_token"),
        [
            ("token1", "base"),
            ("token2", "quote"),
        ],
    )
    def test_get_same_slot_window_buys_returns_rows(
        self,
        main_token_side: str,
        expected_output_token: str,
    ):
        rows = [{"trader_wallet": "wallet_a", "volume_usd": "1200.5"}]
        dal, core = _make_dal(query_return=rows)

        result = dal.get_same_slot_window_buys("pool_a", 123, 2, main_token_side)

        assert result == rows
        assert "FROM swap_transactions" in core.last_query
        assert "output_token = %s" in core.last_query
        assert core.last_params == ("pool_a", expected_output_token, 123, 125)

    def test_get_same_slot_window_buys_returns_empty_for_ambiguous_main_token_side(
        self,
    ):
        dal, core = _make_dal(query_return=[{"trader_wallet": "wallet_a"}])

        result = dal.get_same_slot_window_buys("pool_a", 123, 2, None)

        assert result == []
        assert core.last_query is None

    def test_upsert_pool_label_detections_uses_current_state_upsert(self):
        dal, core = _make_dal()
        detections = [
            ScamGateDetection(
                label_type="scam:supply_outside_pool",
                hard_block=False,
                meta={"predicate_version": "v1", "ratio": "0.12"},
            )
        ]

        assert dal.upsert_pool_label_detections("pool_a", detections) is True
        assert "INSERT INTO pool_labels" in core.last_bulk.query
        assert "ON CONFLICT (pool_id, label_type) DO UPDATE SET" in core.last_bulk.query
        assert core.last_bulk.data[0][0] == "pool_a"
        assert core.last_bulk.data[0][1] == "scam:supply_outside_pool"


# ─── Enum identity ──────────────────────────────────────────────────────────


class TestEnums:
    def test_conflict_policy_values(self):
        assert ConflictPolicy.FIRST_WINS.value == "first"
        assert ConflictPolicy.LATEST_WINS.value == "latest"
        assert ConflictPolicy.SOURCE_PRECEDENCE.value == "precedence"

    def test_pool_status_condition_values(self):
        assert PoolStatusUpdateCondition.NONE.value == "none"
        assert (
            PoolStatusUpdateCondition.POTENTIALLY_ESTABLISHED_TRUE.value
            == "potentially_established_true"
        )


# ─── update_pools_last_collection_ts ─────────────────────────────────────────


# ─── update_token_decimals_bulk (early-return paths) ─────────────────────────


class TestUpdateTokenDecimalsBulkEarlyReturns:
    def test_empty_list_returns_zero(self):
        dal, _ = _make_dal()
        assert dal.update_token_decimals_bulk([]) == 0

    def test_all_filtered_returns_zero(self):
        dal, _ = _make_dal()
        # decimals out of range or non-int — all filtered
        assert dal.update_token_decimals_bulk([("a", 0), ("b", 25), ("c", "x")]) == 0


# ─── _int_default exception path (swap transactions) ────────────────────────


class TestSwapTransactionsIntDefault:
    def test_non_numeric_instruction_index(self):
        """instruction_index/inner_instruction_index as non-numeric triggers _int_default fallback."""
        dal, core = _make_dal()
        swap = {
            "signature": "sig1",
            "pool_id": "p1",
            "slot": 100,
            "timestamp": NOW,
            "instruction_index": "abc",
            "inner_instruction_index": object(),
            "instruction_type": 1,
            "direction": 1,
        }
        assert dal.store_swap_transactions([swap]) is True
        row = core.last_bulk.data[0]
        assert row[4] == 0  # instruction_index default
        assert row[5] == -1  # inner_instruction_index default


# ─── store_pool epoch conversion edge ───────────────────────────────────────


class TestStorePoolEpochEdge:
    def test_bad_epoch_falls_through(self):
        """Non-numeric epoch that passes isinstance check but fails fromtimestamp."""
        dal, core = _make_dal()
        # Very large int overflows datetime.fromtimestamp
        pool_data = {"pool_address": "pool1", "created_time": 99999999999999}
        dal.store_pool(pool_data)
        # Should still store (fallback to raw value)
        assert core.last_params is not None


# ─── acquire_pipeline_lock naive lock time ───────────────────────────────────


class TestAcquireLockNaiveLockTime:
    def test_naive_lock_time_gets_utc(self):
        """Lock time without tzinfo should get UTC assigned."""
        dal, core = _make_dal()
        # Naive ISO timestamp (no timezone), recent relative to NOW so the
        # lock is still considered held (not orphaned) once UTC is assigned.
        naive_time = NOW.replace(tzinfo=None).isoformat()

        class LockCursor:
            def __init__(self):
                self._calls = 0

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, q, p=None):
                pass

            def fetchone(self):
                self._calls += 1
                if self._calls == 1:
                    return {"value": "other_worker"}
                elif self._calls == 2:
                    return {"value": naive_time}
                return None

        conn = FakeConn(cursor=LockCursor())
        core._get_connection = lambda: conn
        # Lock is held by other_worker, with naive time that's recent → deny
        result = dal.acquire_pipeline_lock("w1", NOW, 9999999)
        assert result is False


# ─── Poison logger tests ────────────────────────────────────────────────────
# Cover defensive `try: logger.xxx() except Exception: pass` blocks
# by making the module-level logger raise on every call.


class _RaisingLogger:
    """Logger substitute that raises on every method call."""

    def __getattr__(self, name):
        def _raise(*a, **kw):
            raise RuntimeError(f"logger.{name} poisoned")

        return _raise


class TestDefensiveLoggerCatches:
    """Exercise code paths with a broken logger to cover defensive catches."""

    @pytest.fixture(autouse=True)
    def _poison_logger(self, monkeypatch):
        import helios.database.pipeline as mod

        monkeypatch.setattr(mod, "logger", _RaisingLogger())

    def test_store_token_success_with_broken_logger(self):
        dal, _ = _make_dal()
        assert dal.store_token({"address": "m1", "decimals": 6}) is True

    def test_store_token_query_error_with_broken_logger(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(QueryError("err"))
        with pytest.raises(QueryError):
            dal.store_token({"address": "m1"})

    def test_store_token_unexpected_error_with_broken_logger(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        with pytest.raises(QueryError):
            dal.store_token({"address": "m1"})

    def test_store_token_stub_with_broken_logger(self):
        dal, _ = _make_dal()
        assert dal.store_token_stub("addr1") is True

    def test_store_token_stubs_bulk_with_broken_logger(self, monkeypatch):
        dal, core = _make_dal()
        conn = FakeConn()
        core._get_connection = lambda: conn
        monkeypatch.setattr(
            psycopg2.extras,
            "execute_values",
            lambda cur, sql, data, page_size=None: None,
        )
        assert dal.store_token_stubs_bulk(["a"]) is True

    def test_store_token_stubs_bulk_fallback_with_broken_logger(self, monkeypatch):
        dal, core = _make_dal()
        conn = FakeConn()
        core._get_connection = lambda: conn
        monkeypatch.setattr(
            psycopg2.extras,
            "execute_values",
            lambda cur, sql, data, page_size=None: (_ for _ in ()).throw(
                Exception("bulk fail")
            ),
        )
        # Falls back to single inserts (which succeed via core._execute_query)
        assert dal.store_token_stubs_bulk(["a"]) is True

    def test_store_token_stubs_bulk_total_failure_with_broken_logger(self, monkeypatch):
        dal, core = _make_dal()
        conn = FakeConn()
        core._get_connection = lambda: conn
        monkeypatch.setattr(
            psycopg2.extras,
            "execute_values",
            lambda cur, sql, data, page_size=None: (_ for _ in ()).throw(
                Exception("bulk fail")
            ),
        )
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            Exception("single fail")
        )
        assert dal.store_token_stubs_bulk(["a"]) is False

    def test_authority_events_query_error_with_broken_logger(self):
        dal, core = _make_dal()
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            QueryError("err")
        )
        dal.store_authority_events_bulk([("m", "t", "o", "n", None, NOW)])

    def test_authority_events_unexpected_error_with_broken_logger(self):
        dal, core = _make_dal()
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        dal.store_authority_events_bulk([("m", "t", "o", "n", None, NOW)])

    def test_get_cached_token_age_error_with_broken_logger(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        assert dal.get_cached_token_age("m1") is None

    def test_update_token_first_mint_error_with_broken_logger(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        assert dal.update_token_first_mint("m1", 1, None) is False

    def test_store_pool_success_with_broken_logger(self):
        dal, _ = _make_dal()
        assert dal.store_pool({"pool_address": "p1"}) is True

    def test_store_pool_query_error_with_broken_logger(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(QueryError("err"))
        with pytest.raises(QueryError):
            dal.store_pool({"pool_address": "p1"})

    def test_store_pool_unexpected_error_with_broken_logger(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        with pytest.raises(QueryError):
            dal.store_pool({"pool_address": "p1"})

    def test_store_pool_timeseries_with_broken_logger(self, monkeypatch):
        dal, core = _make_dal()
        cur = FakeCursor()
        cur.rowcount = 1
        conn = FakeConn(cursor=cur)
        core._get_connection = lambda: conn
        monkeypatch.setattr(
            psycopg2.extras,
            "execute_values",
            lambda cur, sql, data, page_size=None: None,
        )
        assert (
            dal.store_pool_timeseries_batch([{"pool_address": "p1", "timestamp": NOW}])
            is True
        )

    def test_store_pool_timeseries_error_with_broken_logger(self):
        dal, core = _make_dal()
        core._get_connection = lambda: (_ for _ in ()).throw(QueryError("err"))
        with pytest.raises(QueryError):
            dal.store_pool_timeseries_batch([{"pool_address": "p1", "timestamp": NOW}])

    def test_store_pool_timeseries_unexpected_with_broken_logger(self):
        dal, core = _make_dal()
        core._get_connection = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
        with pytest.raises(QueryError):
            dal.store_pool_timeseries_batch([{"pool_address": "p1", "timestamp": NOW}])

    def test_store_trader_windows_error_with_broken_logger(self):
        dal, core = _make_dal()
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        with pytest.raises(QueryError):
            dal.store_trader_windows(
                [
                    {
                        "pool_id": "p1",
                        "window_start": NOW,
                        "window_end": NOW,
                        "window_type": "15s",
                    }
                ]
            )

    def test_store_pool_traders_error_with_broken_logger(self):
        dal, core = _make_dal()
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        assert (
            dal.store_pool_traders(
                [
                    {
                        "pool_id": "p1",
                        "trader_address": "t1",
                        "first_seen": NOW,
                        "last_seen": NOW,
                    }
                ]
            )
            == 0
        )

    def test_store_discovered_pools_error_with_broken_logger(self):
        dal, core = _make_dal()
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        pool = {
            "pool_id": "P1",
            "discovered_at": NOW,
            "open_slot": 1,
            "program_id": "RAY",
            "init_tx": "sig",
            "base_mint": "B",
            "quote_mint": "Q",
            "base_vault": "BV",
            "quote_vault": "QV",
            "lp_mint": "LP",
            "market_id": "M",
            "creator_wallet": "W",
            "init_base_amount": 100,
            "init_quote_amount": 200,
            "creation_fee": 0,
            "validation_status": SimpleNamespace(value="valid"),
            "validation_errors": None,
        }
        assert dal.store_discovered_pools([pool]) == 0

    def test_update_pool_status_success_with_broken_logger(self):
        dal, _ = _make_dal(query_return=1)
        assert dal.update_pool_status("p1", "INACTIVE") is True

    def test_update_pool_status_no_rows_with_broken_logger(self):
        dal, _ = _make_dal(query_return=0)
        assert dal.update_pool_status("p1", "INACTIVE") is False

    def test_update_pool_status_query_error_with_broken_logger(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(QueryError("err"))
        with pytest.raises(QueryError):
            dal.update_pool_status("p1", "INACTIVE")

    def test_update_pool_status_unexpected_with_broken_logger(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        with pytest.raises(QueryError):
            dal.update_pool_status("p1", "INACTIVE")

    def test_update_pool_status_with_condition_success_with_broken_logger(self):
        dal, _ = _make_dal(query_return=1)
        assert dal.update_pool_status_with_condition("p1", "INACTIVE", "ACTIVE") is True

    def test_update_pool_status_with_condition_no_rows_with_broken_logger(self):
        dal, _ = _make_dal(query_return=0)
        assert (
            dal.update_pool_status_with_condition("p1", "INACTIVE", "ACTIVE") is False
        )

    def test_update_pool_status_with_condition_error_with_broken_logger(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(QueryError("err"))
        with pytest.raises(QueryError):
            dal.update_pool_status_with_condition("p1", "INACTIVE", "ACTIVE")

    def test_update_pool_status_with_condition_unexpected_with_broken_logger(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        with pytest.raises(QueryError):
            dal.update_pool_status_with_condition("p1", "INACTIVE", "ACTIVE")

    def test_update_pool_potentially_established_error_with_broken_logger(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(QueryError("err"))
        assert dal.update_pool_potentially_established("p1", True) is False

    def test_set_pipeline_state_success_with_broken_logger(self):
        dal, _ = _make_dal()
        assert dal.set_pipeline_state_value("key", "val") is True

    def test_set_pipeline_state_with_naive_dt_broken_logger(self):
        dal, _ = _make_dal()
        naive = datetime(2026, 1, 1, 12, 0, 0)
        assert dal.set_pipeline_state_value("key", "val", naive) is True

    def test_set_pipeline_state_query_error_with_broken_logger(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(QueryError("err"))
        with pytest.raises(QueryError):
            dal.set_pipeline_state_value("key", "val")

    def test_set_pipeline_state_unexpected_with_broken_logger(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        with pytest.raises(QueryError):
            dal.set_pipeline_state_value("key", "val")

    def test_get_labeller_error_with_broken_logger(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        assert dal.get_labeller_candidates() == []

    def test_update_pool_labels_error_with_broken_logger(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        assert dal.update_pool_labels("p1", {}, {}) is False

    def test_swap_dedup_with_broken_logger(self):
        """Swap dedup logging with broken logger."""
        dal, core = _make_dal()
        s = {
            "signature": "s1",
            "pool_id": "p1",
            "slot": 100,
            "timestamp": NOW,
            "instruction_index": 0,
            "inner_instruction_index": -1,
            "instruction_type": 1,
            "direction": 1,
        }
        # Two identical swaps → dedup drops one
        assert dal.store_swap_transactions([s, s]) is True

    def test_swap_error_with_broken_logger(self):
        dal, core = _make_dal()
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        s = {
            "signature": "s1",
            "pool_id": "p1",
            "slot": 100,
            "timestamp": NOW,
            "instruction_index": 0,
            "inner_instruction_index": -1,
            "instruction_type": 1,
            "direction": 1,
        }
        with pytest.raises(QueryError):
            dal.store_swap_transactions([s])

    def test_volume_windows_error_with_broken_logger(self):
        dal, core = _make_dal()
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        with pytest.raises(QueryError):
            dal.store_volume_windows([{"pool_id": "p1", "window_start": NOW}])

    def test_pool_discovery_log_error_with_broken_logger(self):
        dal, core = _make_dal()
        core._execute_bulk_insert_optimized = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        with pytest.raises(QueryError):
            dal.store_pool_discovery_log([("p1", NOW, 100, "ws", "RAY", "sig", False)])

    def test_acquire_lock_with_broken_logger(self):
        """Acquire lock success + all logger calls poisoned."""
        dal, core = _make_dal()

        class LockCursor:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, q, p=None):
                pass

            def fetchone(self):
                return None

        conn = FakeConn(cursor=LockCursor())
        core._get_connection = lambda: conn
        assert dal.acquire_pipeline_lock("w1", NOW, 60) is True

    def test_acquire_lock_denied_with_broken_logger(self):
        dal, core = _make_dal()
        call = [0]

        class LockCursor:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, q, p=None):
                pass

            def fetchone(self):
                call[0] += 1
                if call[0] == 1:
                    return {"value": "w1"}  # same owner
                return {"value": NOW.isoformat()}

        conn = FakeConn(cursor=LockCursor())
        core._get_connection = lambda: conn
        assert dal.acquire_pipeline_lock("w1", NOW, 300) is False

    def test_acquire_lock_other_owner_not_expired_with_broken_logger(self):
        dal, core = _make_dal()
        call = [0]

        class LockCursor:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, q, p=None):
                pass

            def fetchone(self):
                call[0] += 1
                if call[0] == 1:
                    return {"value": "other"}
                return {"value": NOW.isoformat()}

        conn = FakeConn(cursor=LockCursor())
        core._get_connection = lambda: conn
        assert dal.acquire_pipeline_lock("w1", NOW, 300) is False

    def test_acquire_lock_orphaned_override_with_broken_logger(self):
        dal, core = _make_dal()
        old_time = (NOW - timedelta(hours=1)).isoformat()
        call = [0]

        class LockCursor:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, q, p=None):
                pass

            def fetchone(self):
                call[0] += 1
                if call[0] == 1:
                    return {"value": "other"}
                return {"value": old_time}

        conn = FakeConn(cursor=LockCursor())
        core._get_connection = lambda: conn
        assert dal.acquire_pipeline_lock("w1", NOW, 60) is True

    def test_acquire_lock_invalid_time_with_broken_logger(self):
        dal, core = _make_dal()
        call = [0]

        class LockCursor:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, q, p=None):
                pass

            def fetchone(self):
                call[0] += 1
                if call[0] == 1:
                    return {"value": "other"}
                return {"value": "not-a-date"}

        conn = FakeConn(cursor=LockCursor())
        core._get_connection = lambda: conn
        assert dal.acquire_pipeline_lock("w1", NOW, 300) is True

    def test_acquire_lock_psycopg2_error_with_broken_logger(self):
        dal, core = _make_dal()
        conn = FakeConn()
        conn.cursor = lambda **kw: (_ for _ in ()).throw(psycopg2.Error("db err"))
        core._get_connection = lambda: conn
        with pytest.raises(QueryError):
            dal.acquire_pipeline_lock("w1", NOW, 60)

    def test_acquire_lock_unexpected_error_with_broken_logger(self):
        dal, core = _make_dal()
        conn = FakeConn()
        conn.cursor = lambda **kw: (_ for _ in ()).throw(RuntimeError("boom"))
        core._get_connection = lambda: conn
        with pytest.raises(QueryError):
            dal.acquire_pipeline_lock("w1", NOW, 60)

    def test_release_lock_own_with_broken_logger(self):
        dal, core = _make_dal()

        class ReleaseCursor:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, q, p=None):
                pass

            def fetchone(self):
                return {"value": "w1"}

        conn = FakeConn(cursor=ReleaseCursor())
        core._get_connection = lambda: conn
        assert dal.release_pipeline_lock("w1") is True

    def test_release_lock_no_lock_with_broken_logger(self):
        dal, core = _make_dal()

        class ReleaseCursor:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, q, p=None):
                pass

            def fetchone(self):
                return None

        conn = FakeConn(cursor=ReleaseCursor())
        core._get_connection = lambda: conn
        assert dal.release_pipeline_lock("w1") is True

    def test_release_lock_other_owner_with_broken_logger(self):
        dal, core = _make_dal()

        class ReleaseCursor:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, q, p=None):
                pass

            def fetchone(self):
                return {"value": "other"}

        conn = FakeConn(cursor=ReleaseCursor())
        core._get_connection = lambda: conn
        assert dal.release_pipeline_lock("w1") is False

    def test_release_lock_psycopg2_error_with_broken_logger(self):
        dal, core = _make_dal()
        conn = FakeConn()
        conn.cursor = lambda **kw: (_ for _ in ()).throw(psycopg2.Error("db err"))
        core._get_connection = lambda: conn
        with pytest.raises(QueryError):
            dal.release_pipeline_lock("w1")

    def test_release_lock_unexpected_error_with_broken_logger(self):
        dal, core = _make_dal()
        conn = FakeConn()
        conn.cursor = lambda **kw: (_ for _ in ()).throw(RuntimeError("boom"))
        core._get_connection = lambda: conn
        with pytest.raises(QueryError):
            dal.release_pipeline_lock("w1")


class TestUpdatePoolsLastCollectionTs:
    def test_empty_list(self):
        dal, _ = _make_dal()
        assert dal.update_pools_last_collection_ts([], NOW) == 0

    def test_success(self):
        dal, _ = _make_dal(query_return=[(1,), (1,)])
        assert dal.update_pools_last_collection_ts(["p1", "p2"], NOW) == 2

    def test_none_result(self):
        dal, _ = _make_dal(query_return=None)
        assert dal.update_pools_last_collection_ts(["p1"], NOW) == 0


# ─── get_token_decimals_batch (additional edge cases) ────────────────────────


class TestGetTokenDecimalsBatchEdges:
    def test_empty_list(self):
        dal, _ = _make_dal()
        assert dal.get_token_decimals_batch([]) == {}

    def test_query_error_reraised(self):
        dal, core = _make_dal()
        core._execute_query = lambda *a, **kw: (_ for _ in ()).throw(QueryError("err"))
        with pytest.raises(QueryError):
            dal.get_token_decimals_batch(["A"])

    def test_row_with_none_addr_skipped(self):
        dal, _ = _make_dal(
            query_return=[
                {"address": None, "decimals": 6},
                {"address": "A", "decimals": 9},
            ]
        )
        result = dal.get_token_decimals_batch(["A"])
        assert result == {"A": 9}

    def test_non_int_decimals_default_to_zero(self):
        dal, _ = _make_dal(query_return=[{"address": "A", "decimals": "not_a_number"}])
        assert dal.get_token_decimals_batch(["A"]) == {"A": 0}

    def test_none_rows_handled(self):
        dal, _ = _make_dal(query_return=None)
        assert dal.get_token_decimals_batch(["A"]) == {}

    def test_filters_empty_string_addresses(self):
        dal, core = _make_dal(query_return=[])
        dal.get_token_decimals_batch(["A", "", "B"])
        # params should only include non-empty, deduped addresses
        passed_addrs = core.last_params[0]
        assert "" not in passed_addrs


# ─── update_token_decimals_bulk (error paths) ───────────────────────────────


class TestUpdateTokenDecimalsBulkErrorPaths:
    def test_query_error_reraised(self):
        dal, core = _make_dal()
        core._execute_bulk_upsert_with_results = lambda *a, **kw: (_ for _ in ()).throw(
            QueryError("err")
        )
        with pytest.raises(QueryError):
            dal.update_token_decimals_bulk([("addr1", 6)])

    def test_unexpected_error_returns_zero(self):
        dal, core = _make_dal()
        core._execute_bulk_upsert_with_results = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        assert dal.update_token_decimals_bulk([("addr1", 6)]) == 0

    def test_none_results_returns_zero(self):
        dal, core = _make_dal(upsert_return=None)
        # Force the return value through directly
        core._execute_bulk_upsert_with_results = lambda *a, **kw: None
        assert dal.update_token_decimals_bulk([("addr1", 6)]) == 0


# ─── store_pool_timeseries_batch (metrics conflict paths) ────────────────────


class TestStorePoolTimeseriesBatchConflicts:
    """Specifically test the metrics emission when inserted < attempted (conflicts)."""

    def _setup(self, monkeypatch, *, cursor_rowcount: int):
        dal, core = _make_dal()
        cur = FakeCursor()
        cur.rowcount = cursor_rowcount
        conn = FakeConn(cursor=cur)
        core._get_connection = lambda: conn  # type: ignore[method-assign]
        monkeypatch.setattr(
            psycopg2.extras,
            "execute_values",
            lambda cur, sql, data, page_size=None: None,
        )
        return dal, core

    def test_mk_counter_conflict_branch(self, monkeypatch):
        """When inserted=0 < attempted=1, should emit conflict counter via mk_counter."""
        dal, core = self._setup(monkeypatch, cursor_rowcount=0)
        metrics = MagicMock()
        counter_mock = MagicMock()
        metrics.mk_counter = MagicMock(return_value=counter_mock)
        dal.metrics = metrics
        dal.store_pool_timeseries_batch([{"pool_address": "p1", "timestamp": NOW}])
        # mk_counter should be called for both writes and conflicts
        assert metrics.mk_counter.call_count >= 2

    def test_legacy_counter_conflict_branch(self, monkeypatch):
        """When inserted=0 < attempted=1, should emit conflict via legacy counter."""
        dal, core = self._setup(monkeypatch, cursor_rowcount=0)
        metrics = MagicMock(spec=[])
        metrics.counter = MagicMock()
        dal.metrics = metrics
        dal.store_pool_timeseries_batch([{"pool_address": "p1", "timestamp": NOW}])
        # Should be called twice: once for writes, once for conflicts
        assert metrics.counter.call_count == 2


# ─── store_swap_transactions (edge cases) ────────────────────────────────────


class TestStoreSwapTransactionsEdgeCases:
    def _swap(self, **overrides):
        base = {
            "signature": "sig1",
            "pool_id": "p1",
            "slot": 100,
            "timestamp": NOW,
            "instruction_index": 0,
            "inner_instruction_index": -1,
            "instruction_type": 1,
            "direction": 1,
            "input_amount_raw": 1000,
            "output_amount_raw": 500,
            "input_token": "tA",
            "output_token": "tB",
            "volume_usd": 10.5,
            "price_per_token": 0.01,
            "base_reserve_after_raw": 50000,
            "quote_reserve_after_raw": 60000,
            "trader_wallet": "w1",
            "fee_amount": 5,
        }
        base.update(overrides)
        return base

    def test_all_deduped_to_nothing(self):
        """If all swaps are invalid key-wise but we still have values, they should persist."""
        dal, core = _make_dal()
        # Swap with None sig — can't construct key, kept as-is
        assert dal.store_swap_transactions([self._swap(signature=None)]) is True
        assert len(core.last_bulk.data) == 1

    def test_int_default_edge_cases(self):
        """Test _int_default with None and non-numeric values."""
        dal, core = _make_dal()
        swap = self._swap(
            instruction_index=None,
            inner_instruction_index=None,
            instruction_type=None,
            direction=None,
        )
        assert dal.store_swap_transactions([swap]) is True

    def test_non_datasource_ctx_source(self):
        """Context with non-DataSource source should fall back to string representation."""
        dal, core = _make_dal()
        ctx = WriteContext(source="custom_source")
        assert dal.store_swap_transactions([self._swap()], ctx=ctx) is True

    def test_write_meta_skips_swap_without_sig(self):
        dal, core = _make_dal(enable_write_meta=True)
        ctx = WriteContext(source=DataSource.RPC_LIVE)
        meta_called = []
        dal._upsert_write_meta_bulk = lambda rows: meta_called.append(len(rows))
        dal.store_swap_transactions([self._swap(signature=None)], ctx=ctx)
        # Should call meta, but the row with None sig should be skipped
        assert meta_called == []


# ─── store_volume_windows (write-meta edge cases) ────────────────────────────


class TestStoreVolumeWindowsWriteMetaEdges:
    def test_window_start_non_datetime(self):
        """window_start as int (non-datetime) should still generate hash via str()."""
        dal, core = _make_dal(enable_write_meta=True, bulk_return=True)
        ctx = WriteContext(source=DataSource.BACKFILL)
        meta_called = []
        dal._upsert_write_meta_bulk = lambda rows: meta_called.append(rows)
        window = {
            "pool_id": "p1",
            "window_start": 1700000000,  # int, not datetime
            "window_end": 1700000015,
            "swap_count": 1,
        }
        dal.store_volume_windows([window], ctx=ctx)
        assert len(meta_called) == 1
        # key_components should have str representation of the int
        comp = meta_called[0][0][2]  # psycopg2.extras.Json
        assert isinstance(comp, psycopg2.extras.Json)

    def test_write_meta_skips_missing_window_start(self):
        dal, core = _make_dal(enable_write_meta=True, bulk_return=True)
        ctx = WriteContext(source=DataSource.BACKFILL)
        meta_called = []
        dal._upsert_write_meta_bulk = lambda rows: meta_called.append(len(rows))
        window = {"pool_id": "p1", "window_start": None}
        dal.store_volume_windows([window], ctx=ctx)
        assert meta_called == []


# ─── update_pool_status_with_condition (edge cases) ──────────────────────────


class TestUpdatePoolStatusConditionEdges:
    def test_whitespace_only_condition_treated_as_empty(self):
        """Whitespace-only additional_condition should normalize to empty."""
        dal, core = _make_dal(query_return=1)
        assert (
            dal.update_pool_status_with_condition("p1", "INACTIVE", "ACTIVE", "   ")
            is True
        )

    def test_potentially_established_with_extra_whitespace(self):
        """Condition with extra whitespace around = should be normalized."""
        dal, core = _make_dal(query_return=1)
        assert (
            dal.update_pool_status_with_condition(
                "p1", "INACTIVE", "ACTIVE", "  potentially_established   =   true  "
            )
            is True
        )
        assert "potentially_established = TRUE" in core.last_query


# ─── acquire/release pipeline lock (psycopg2 error with conn) ───────────────


class TestPipelineLockPsycopg2Errors:
    def test_acquire_psycopg2_error_rolls_back(self):
        dal, core = _make_dal()
        conn = FakeConn()

        def _raise_on_cursor(*a, **kw):
            raise psycopg2.Error("db err")

        conn.cursor = _raise_on_cursor
        core._get_connection = lambda: conn
        with pytest.raises(QueryError, match="Database error"):
            dal.acquire_pipeline_lock("w1", NOW, 60)
        assert conn.rolled_back

    def test_release_psycopg2_error_rolls_back(self):
        dal, core = _make_dal()
        conn = FakeConn()

        def _raise_on_cursor(*a, **kw):
            raise psycopg2.Error("db err")

        conn.cursor = _raise_on_cursor
        core._get_connection = lambda: conn
        with pytest.raises(QueryError, match="Database error"):
            dal.release_pipeline_lock("w1")
        assert conn.rolled_back

    def test_acquire_unexpected_error_rolls_back(self):
        dal, core = _make_dal()
        conn = FakeConn()

        def _raise_on_cursor(*a, **kw):
            raise RuntimeError("boom")

        conn.cursor = _raise_on_cursor
        core._get_connection = lambda: conn
        with pytest.raises(QueryError, match="Unexpected error"):
            dal.acquire_pipeline_lock("w1", NOW, 60)
        assert conn.rolled_back

    def test_release_unexpected_error_rolls_back(self):
        dal, core = _make_dal()
        conn = FakeConn()

        def _raise_on_cursor(*a, **kw):
            raise RuntimeError("boom")

        conn.cursor = _raise_on_cursor
        core._get_connection = lambda: conn
        with pytest.raises(QueryError, match="Unexpected error"):
            dal.release_pipeline_lock("w1")
        assert conn.rolled_back


class TestUpdatePoolsLastCollectionTsBulk:
    def test_empty_list(self):
        dal, _ = _make_dal()
        assert dal.update_pools_last_collection_ts_bulk([]) == 0

    def test_success(self, monkeypatch):
        dal, core = _make_dal()
        cur = FakeCursor(fetchall_val=[(1,), (1,)])
        conn = FakeConn(cursor=cur)
        core._get_connection = lambda: conn
        monkeypatch.setattr(
            psycopg2.extras,
            "execute_values",
            lambda cur, sql, data, template=None: None,
        )
        result = dal.update_pools_last_collection_ts_bulk([("p1", NOW), ("p2", NOW)])
        assert result == 2
        assert conn.committed

    def test_conn_released_in_finally(self, monkeypatch):
        dal, core = _make_dal()
        released = []
        core._release_connection = lambda c: released.append(c)
        cur = FakeCursor(fetchall_val=[(1,)])
        conn = FakeConn(cursor=cur)
        core._get_connection = lambda: conn
        monkeypatch.setattr(
            psycopg2.extras,
            "execute_values",
            lambda cur, sql, data, template=None: None,
        )
        dal.update_pools_last_collection_ts_bulk([("p1", NOW)])
        assert conn in released
