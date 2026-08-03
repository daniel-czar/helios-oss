"""Additional unit tests for `helios.database.pipeline.PipelineDataAccess`.

Focus: provenance side-meta writes, metrics emission, and best-effort behaviors.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import psycopg2.extras
import pytest

from helios.database.core import DbCore
from helios.database.exceptions import QueryError
from helios.database.pipeline import PipelineDataAccess
from helios.database.sources import DataSource, WriteContext


@pytest.fixture
def mock_core() -> DbCore:
    """Create a mock DbCore instance with all methods used by these tests."""
    core = create_autospec(DbCore, instance=True)
    core._execute_query.return_value = None
    core._execute_bulk_insert_optimized.return_value = True
    core._execute_query_async = AsyncMock()
    core._get_connection = MagicMock()
    core._release_connection = MagicMock()
    core.batch_size_pool_timeseries = 2
    return core  # type: ignore[return-value]


class _Counter:
    def __init__(self) -> None:
        self.inc_calls: list[int] = []
        self.labels_calls: list[dict[str, str]] = []

    def labels(self, **labels: str) -> "_Counter":
        self.labels_calls.append(labels)
        return self

    def inc(self, amount: int = 1) -> None:
        self.inc_calls.append(int(amount))


class _MetricsMkCounter:
    def __init__(self) -> None:
        self.counters: dict[str, _Counter] = {}
        self.mk_counter_calls: list[tuple[str, str, tuple[str, ...]]] = []

    def mk_counter(
        self, name: str, help_text: str, *, labelnames: tuple[str, ...]
    ) -> _Counter:
        self.mk_counter_calls.append((name, help_text, labelnames))
        ctr = self.counters.get(name)
        if ctr is None:
            ctr = _Counter()
            self.counters[name] = ctr
        return ctr


class _MetricsCompatCounter:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int, dict[str, str]]] = []

    def counter(self, name: str, value: int, *, labels: dict[str, str]) -> None:
        self.calls.append((name, int(value), labels))


class _IsoFail:
    def __init__(self, s: str) -> None:
        self._s = s

    def isoformat(self) -> str:
        raise RuntimeError("isoformat broke")

    def __str__(self) -> str:
        return self._s


class TestExceptionsModule:
    def test_pipeline_query_error_is_reused_from_database_exceptions(self) -> None:
        """Pipeline methods raise `QueryError` for DB boundary issues."""
        assert issubclass(QueryError, Exception)


class TestWriteMetaBulk:
    def test_upsert_write_meta_bulk_success_emits_mk_counter_metrics(
        self, mock_core: DbCore
    ) -> None:
        """Successful meta writes emit `pipeline_write_meta_total{status=success}`."""
        dao = PipelineDataAccess(mock_core)
        metrics = _MetricsMkCounter()
        dao.metrics = metrics

        entries = [
            ("t", "h1", psycopg2.extras.Json({"k": 1}), "rpc", None, None, None),
            ("t", "h2", psycopg2.extras.Json({"k": 2}), "rpc", None, None, None),
        ]
        out = dao._upsert_write_meta_bulk(entries)

        assert out == 2
        mock_core._execute_bulk_insert_optimized.assert_called_once()
        ctr = metrics.counters["pipeline_write_meta_total"]
        assert ctr.labels_calls == [{"status": "success"}]
        assert ctr.inc_calls == [2]

    def test_upsert_write_meta_bulk_success_emits_compat_counter_metrics(
        self, mock_core: DbCore
    ) -> None:
        """Legacy metrics objects with `.counter` are supported."""
        dao = PipelineDataAccess(mock_core)
        metrics = _MetricsCompatCounter()
        dao.metrics = metrics

        entries = [("t", "h1", psycopg2.extras.Json({"k": 1}), "rpc", None, None, None)]
        out = dao._upsert_write_meta_bulk(entries)

        assert out == 1
        assert metrics.calls == [
            ("pipeline_write_meta_total", 1, {"status": "success"}),
        ]

    def test_upsert_write_meta_bulk_failure_is_swallowed_and_emits_skipped_metric(
        self, mock_core: DbCore
    ) -> None:
        """Meta write failures return 0 and emit `status=skipped` best-effort."""
        mock_core._execute_bulk_insert_optimized.side_effect = RuntimeError(
            "table missing"
        )
        dao = PipelineDataAccess(mock_core)
        metrics = _MetricsMkCounter()
        dao.metrics = metrics

        entries = [("t", "h1", psycopg2.extras.Json({"k": 1}), "rpc", None, None, None)]
        with patch("helios.database.pipeline.logger") as mock_logger:
            out = dao._upsert_write_meta_bulk(entries)

        assert out == 0
        ctr = metrics.counters["pipeline_write_meta_total"]
        assert ctr.labels_calls == [{"status": "skipped"}]
        assert ctr.inc_calls == [1]
        mock_logger.debug.assert_called()


class TestSwapAndVolumeMetaWrites:
    def test_store_swap_transactions_uses_event_level_conflict_target(
        self, mock_core: DbCore
    ) -> None:
        """swap_transactions upserts on (signature, pool_id, instruction_index, inner_instruction_index)."""
        dao = PipelineDataAccess(mock_core, enable_write_meta=False)
        ok = dao.store_swap_transactions(
            [{"signature": "sig1", "pool_id": "P"}],
            ctx=WriteContext(source=DataSource.RPC_LIVE),
        )

        assert ok is True
        sql = str(mock_core._execute_bulk_insert_optimized.call_args.args[0])
        assert (
            "ON CONFLICT (signature, pool_id, instruction_index, inner_instruction_index)"
            in sql
        )

    def test_store_swap_transactions_calls_write_meta_when_enabled(
        self, mock_core: DbCore
    ) -> None:
        """swap_transactions writes call `_upsert_write_meta_bulk` when enabled and ctx provided."""
        dao = PipelineDataAccess(mock_core, enable_write_meta=True)
        dao._upsert_write_meta_bulk = MagicMock(return_value=0)  # type: ignore[method-assign]

        swaps = [
            {
                "signature": "sig1",
                "pool_id": "P",
                "slot": 1,
                "timestamp": 123,
                "instruction_index": 7,
                "inner_instruction_index": 0,
                "index_source": "outer",
                "instruction_type": 0,
                "direction": 1,
                "input_amount_raw": 10,
                "output_amount_raw": 20,
                "input_token": "A",
                "output_token": "B",
                "volume_usd": Decimal("1.23"),
                "price_per_token": Decimal("0.01"),
                "trader_wallet": "W",
                "fee_amount": 5,
            },
            {"signature": None, "pool_id": "P"},  # skipped from meta
        ]
        ctx = WriteContext(
            source=DataSource.RPC_LIVE,
            backfill_run_id="run",
            price_provenance="PX",
            lp_parsing_status="DECODED",
        )

        with patch(
            "helios.database.pipeline.psycopg2.extras.Json", return_value="JSON"
        ) as mock_json:
            ok = dao.store_swap_transactions(swaps, ctx=ctx)

        assert ok is True
        dao._upsert_write_meta_bulk.assert_called_once()
        (meta_rows,) = dao._upsert_write_meta_bulk.call_args[0]
        assert len(meta_rows) == 1
        row = meta_rows[0]
        assert row[0] == "swap_transactions"
        assert row[1] == hashlib.sha256("sig1|P|7|0".encode()).hexdigest()
        assert row[2] == "JSON"
        assert row[3] == "rpc"
        assert row[4] == "run"
        assert row[5] == "PX"
        assert row[6] == "DECODED"
        mock_json.assert_called_with(
            {
                "signature": "sig1",
                "pool_id": "P",
                "instruction_index": 7,
                "inner_instruction_index": 0,
                "index_source": "outer",
            }
        )

    def test_store_swap_transactions_meta_failures_do_not_break_main_path(
        self, mock_core: DbCore
    ) -> None:
        """Meta write errors are swallowed and still return bulk insert result."""
        dao = PipelineDataAccess(mock_core, enable_write_meta=True)
        dao._upsert_write_meta_bulk = MagicMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]
        swaps = [{"signature": "sig1", "pool_id": "P"}]
        ctx = WriteContext(source=DataSource.RPC_LIVE)

        ok = dao.store_swap_transactions(swaps, ctx=ctx)
        assert ok is True

    def test_store_swap_transactions_dedups_duplicate_conflict_keys_before_bulk_insert(
        self, mock_core: DbCore
    ) -> None:
        """Duplicate conflict keys in a single call are deduped to avoid cardinality violations."""
        dao = PipelineDataAccess(mock_core, enable_write_meta=False)
        ctx = WriteContext(source=DataSource.BACKFILL, backfill_run_id="run")
        swaps = [
            {
                "signature": "sig1",
                "pool_id": "P",
                "instruction_index": 7,
                "inner_instruction_index": 0,
                "volume_usd": "1.23",
                "price_per_token": "0.01",
            },
            {
                "signature": "sig1",
                "pool_id": "P",
                "instruction_index": 7,
                "inner_instruction_index": 0,
                "volume_usd": "9.99",
                "price_per_token": "0.02",
            },
        ]

        with patch("helios.database.pipeline.logger") as mock_logger:
            ok = dao.store_swap_transactions(swaps, ctx=ctx)

        assert ok is True
        # Only one row should be attempted against DbCore (deduped by conflict key).
        _sql, values = mock_core._execute_bulk_insert_optimized.call_args.args
        assert len(values) == 1
        # Deterministic last-wins replacement: keep the second row's derived fields.
        assert values[0][12] == "9.99"
        assert values[0][13] == "0.02"
        # Observability: a dedup warning is emitted.
        assert any(
            "SWAP_TRANSACTIONS_DEDUP" in str(c.args[0])
            for c in mock_logger.warning.call_args_list
        )

    def test_store_swap_transactions_wraps_unexpected_errors_as_query_error(
        self, mock_core: DbCore
    ) -> None:
        """Bulk insert errors are wrapped into `QueryError` (unless already QueryError)."""
        mock_core._execute_bulk_insert_optimized.side_effect = RuntimeError("db down")
        dao = PipelineDataAccess(mock_core, enable_write_meta=True)
        with pytest.raises(QueryError) as exc_info:
            dao.store_swap_transactions(
                [{"signature": "sig1"}], ctx=WriteContext(source=DataSource.RPC_LIVE)
            )
        assert "swap_transactions bulk insert failed" in str(exc_info.value)
        assert isinstance(exc_info.value.__cause__, RuntimeError)

    def test_store_volume_windows_calls_write_meta_with_isoformat_fallback(
        self, mock_core: DbCore
    ) -> None:
        """volume_windows meta uses `window_start.isoformat()` but falls back to `str()` on errors."""
        dao = PipelineDataAccess(mock_core, enable_write_meta=True)
        dao._upsert_write_meta_bulk = MagicMock(return_value=0)  # type: ignore[method-assign]

        wstart = _IsoFail("WS_FALLBACK")
        windows = [
            {
                "pool_id": "P",
                "window_start": wstart,
                "window_end": datetime(2024, 1, 1, tzinfo=timezone.utc),
                "swap_count": 1,
                "unique_traders": 1,
                "volume_base_raw": 1,
                "volume_quote_raw": 1,
                "volume_usd": Decimal("1.0"),
                "buy_volume_usd": Decimal("1.0"),
                "sell_volume_usd": Decimal("0.0"),
                "closing_price": Decimal("1.0"),
            }
        ]
        ctx = WriteContext(source=DataSource.RPC_LIVE)

        with patch(
            "helios.database.pipeline.psycopg2.extras.Json", return_value="JSON"
        ):
            ok = dao.store_volume_windows(windows, ctx=ctx)

        assert ok is True
        (meta_rows,) = dao._upsert_write_meta_bulk.call_args[0]
        assert len(meta_rows) == 1
        row = meta_rows[0]
        assert row[0] == "volume_windows_15s"
        expected_hash = hashlib.sha256("P|WS_FALLBACK".encode()).hexdigest()
        assert row[1] == expected_hash
        assert row[2] == "JSON"


class TestPoolTimeseriesMetrics:
    def test_store_pool_timeseries_batch_emits_metrics_for_writes_and_conflicts(
        self, mock_core: DbCore
    ) -> None:
        """`store_pool_timeseries_batch` emits DAL write + conflict counters when metrics available."""
        dao = PipelineDataAccess(mock_core)
        metrics = _MetricsMkCounter()
        dao.metrics = metrics

        now = datetime.now(timezone.utc)
        rows = [
            {"pool_address": f"P{i}", "timestamp": now, "collection_method": "rpc"}
            for i in range(5)
        ]

        class _Cur:
            def __init__(self) -> None:
                self.rowcount = 0

            def __enter__(self) -> "_Cur":
                return self

            def __exit__(self, *args: Any) -> bool:
                return False

        class _Conn:
            def __init__(self) -> None:
                self.cur = _Cur()
                self.commits = 0

            def cursor(self) -> _Cur:
                return self.cur

            def commit(self) -> None:
                self.commits += 1

        conn = _Conn()
        mock_core._get_connection.return_value = conn

        def _fake_execute_values(
            cur: Any, query: str, data: list[tuple], page_size: int | None = None
        ) -> None:
            # Simulate 1 conflict per chunk: rowcount = len(chunk) - 1 (min 0)
            cur.rowcount = max(0, len(data) - 1)

        with patch.object(
            psycopg2.extras, "execute_values", side_effect=_fake_execute_values
        ):
            assert dao.store_pool_timeseries_batch(rows) is True

        # Writes counter increments by inserted_total; conflicts counter increments by attempted-inserted
        writes_ctr = metrics.counters["dal_writes_total"]
        conflicts_ctr = metrics.counters["dal_conflicts_total"]
        assert writes_ctr.inc_calls == [
            2
        ]  # chunks: 2->1, 2->1, 1->0 => inserted_total=2
        assert conflicts_ctr.inc_calls == [3]

    def test_store_pool_timeseries_batch_metrics_failures_are_swallowed(
        self, mock_core: DbCore
    ) -> None:
        """Metrics adapter errors should never break persistence."""
        dao = PipelineDataAccess(mock_core)

        class _BadMetrics:
            def mk_counter(self, *args: Any, **kwargs: Any) -> Any:
                raise RuntimeError("metrics down")

        dao.metrics = _BadMetrics()

        now = datetime.now(timezone.utc)
        rows = [{"pool_address": "P", "timestamp": now, "collection_method": "rpc"}]

        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_cursor.rowcount = 1
        mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
        mock_core._get_connection.return_value = mock_conn

        with patch(
            "helios.database.pipeline.psycopg2.extras.execute_values", return_value=None
        ):
            assert dao.store_pool_timeseries_batch(rows) is True


class TestBestEffortMethods:
    def test_store_trader_windows_wraps_unexpected_error(
        self, mock_core: DbCore
    ) -> None:
        """Unexpected insert errors are wrapped as QueryError."""
        dao = PipelineDataAccess(mock_core)
        mock_core._execute_bulk_insert_optimized.side_effect = RuntimeError("boom")
        with pytest.raises(QueryError) as exc_info:
            dao.store_trader_windows(
                [{"pool_id": "P", "window_start": 1, "window_type": "15s"}]
            )
        assert "unique_traders_windows bulk insert failed" in str(exc_info.value)

    def test_store_pool_traders_exception_returns_zero(self, mock_core: DbCore) -> None:
        """pool_traders is best-effort: exceptions return 0."""
        dao = PipelineDataAccess(mock_core)
        mock_core._execute_bulk_insert_optimized.side_effect = RuntimeError("boom")
        with patch("helios.database.pipeline.logger") as mock_logger:
            out = dao.store_pool_traders([{"pool_id": "P", "trader_address": "T"}])
        assert out == 0
        mock_logger.error.assert_called()

    def test_store_discovered_pools_exception_returns_zero(
        self, mock_core: DbCore
    ) -> None:
        """Discovered pools store is best-effort and returns 0 on exception."""
        dao = PipelineDataAccess(mock_core)
        mock_core._execute_bulk_insert_optimized.side_effect = RuntimeError("boom")
        with patch("helios.database.pipeline.logger") as mock_logger:
            out = dao.store_discovered_pools([{"pool_id": "P1"}])
        assert out == 0
        mock_logger.error.assert_called()

    def test_get_labeller_candidates_exception_returns_empty(
        self, mock_core: DbCore
    ) -> None:
        """Labeller candidates errors are swallowed, returning empty list."""
        dao = PipelineDataAccess(mock_core)
        mock_core._execute_query.side_effect = RuntimeError("boom")
        with patch("helios.database.pipeline.logger") as mock_logger:
            out = dao.get_labeller_candidates()
        assert out == []
        mock_logger.error.assert_called()

    def test_update_pool_labels_exception_returns_false(
        self, mock_core: DbCore
    ) -> None:
        """Pool label updates are best-effort and return False on exception."""
        dao = PipelineDataAccess(mock_core)
        mock_core._execute_query.side_effect = RuntimeError("boom")
        with patch("helios.database.pipeline.logger") as mock_logger:
            ok = dao.update_pool_labels("P", labels={}, evidence={})
        assert ok is False
        mock_logger.error.assert_called()
