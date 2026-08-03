from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from helios.scripts.ingest_historical_sol_usd import (
    BITQUERY_QUERY,
    BitqueryClient,
    extract_rows,
    _parse_iso_utc,
    ingest_range,
    main,
    parse_args,
    upsert_rows,
)


def test_parse_iso_utc_handles_z_suffix() -> None:
    ts = _parse_iso_utc("2025-01-01T12:34:00Z")
    assert ts.tzinfo is not None
    assert ts == datetime(2025, 1, 1, 12, 34, 0, tzinfo=timezone.utc)


def test_extract_rows_parses_valid_payload() -> None:
    payload = {
        "Solana": {
            "DEXTradeByTokens": [
                {
                    "Block": {"Timefield": "2025-01-01T00:00:00Z"},
                    "Trade": {"close": "100.5"},
                },
                {
                    "Block": {"Timefield": "2025-01-01T00:01:00Z"},
                    "Trade": {"close": 101.25},
                },
            ]
        }
    }
    rows = extract_rows(payload)
    assert len(rows) == 2
    ts0, price0 = rows[0]
    assert ts0 == datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)
    assert price0 == Decimal("100.5")
    ts1, price1 = rows[1]
    assert ts1 == datetime(2025, 1, 1, 0, 1, tzinfo=timezone.utc)
    assert price1 == Decimal("101.25")


def test_parse_iso_utc_coerces_naive_datetime_to_utc() -> None:
    ts = _parse_iso_utc("2025-01-01T12:34:00")
    assert ts == datetime(2025, 1, 1, 12, 34, 0, tzinfo=timezone.utc)


def test_extract_rows_skips_invalid_rows_and_normalizes_seconds() -> None:
    payload = {
        "Solana": {
            "DEXTradeByTokens": [
                {
                    "Block": {"Timefield": "  "},
                    "Trade": {"close": "100.0"},
                },  # missing timefield
                {
                    "Block": {"Timefield": "2025-01-01T00:00:00Z"},
                    "Trade": {"close": None},
                },  # missing close
                {
                    "Block": {"Timefield": "not-a-time"},
                    "Trade": {"close": "100.0"},
                },  # invalid time
                {
                    "Block": {"Timefield": "2025-01-01T00:00:00Z"},
                    "Trade": {"close": "nope"},
                },  # invalid price
                {  # valid, but has seconds -> normalize to minute boundary
                    "Block": {"Timefield": "2025-01-01T00:00:30Z"},
                    "Trade": {"close": "101.25"},
                },
            ]
        }
    }

    rows = extract_rows(payload)

    assert rows == [
        (datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc), Decimal("101.25"))
    ]


class DummyCore:
    def __init__(self) -> None:
        # Record calls captured by the fake execute_values stub
        self.calls: list[tuple] = []

    # Minimal DbCore-like API for upsert_rows()
    def _get_connection(self):
        return _DummyConnection(self)

    def _release_connection(self, conn) -> None:  # noqa: ARG002
        # Nothing to clean up in the dummy
        pass


class _DummyConnection:
    def __init__(self, core: DummyCore) -> None:
        self._core = core

    def cursor(self):
        return _DummyCursor(self._core)

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass


class _DummyCursor:
    def __init__(self, core: DummyCore) -> None:
        self._core = core
        self.rowcount: int = 0

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):  # noqa: D401, ARG002
        return False


def test_upsert_rows_invokes_db_for_each_row() -> None:
    core = DummyCore()
    ts = datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)
    rows = [(ts, Decimal("100.0")), (ts.replace(minute=1), Decimal("101.0"))]
    # Patch psycopg2.extras.execute_values so upsert_rows uses the stub instead
    import psycopg2.extras as extras  # type: ignore[import]

    original_execute_values = extras.execute_values

    def fake_execute_values(
        cursor, sql, values, template=None, page_size=None
    ):  # noqa: D401, ARG002
        # Record the call on the DummyCore and set rowcount to number of rows
        core.calls.append((sql, list(values)))
        cursor.rowcount = len(list(values))

    extras.execute_values = fake_execute_values
    try:
        inserted = upsert_rows(core, rows, source="TEST_SOURCE")  # type: ignore[arg-type]
    finally:
        extras.execute_values = original_execute_values

    assert inserted == 2
    # Batch insert should be a single DB call with two rows
    assert len(core.calls) == 1
    _, batched_values = core.calls[0]
    assert len(batched_values) == 2


def test_upsert_rows_empty_input_returns_zero_without_db_calls() -> None:
    class _Core:
        def _get_connection(self):  # pragma: no cover
            raise AssertionError("_get_connection should not be called for empty rows")

    inserted = upsert_rows(_Core(), [], source="TEST")  # type: ignore[arg-type]
    assert inserted == 0


def test_upsert_rows_swallows_release_connection_errors(tmp_path) -> None:
    """Does not raise if DbCore._release_connection fails in finally."""

    class _Core(DummyCore):
        def _release_connection(self, conn) -> None:  # noqa: ARG002
            raise RuntimeError("release failed")

    core = _Core()
    ts = datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)
    rows = [(ts, Decimal("100.0"))]

    import psycopg2.extras as extras  # type: ignore[import]

    original_execute_values = extras.execute_values

    def fake_execute_values(
        cursor, sql, values, template=None, page_size=None
    ):  # noqa: ARG002
        core.calls.append((sql, list(values)))
        cursor.rowcount = 1

    extras.execute_values = fake_execute_values
    try:
        inserted = upsert_rows(core, rows, source="TEST_SOURCE")  # type: ignore[arg-type]
    finally:
        extras.execute_values = original_execute_values

    assert inserted == 1


class TestBitqueryClientQuery:
    def test_query_requests_path_normalizes_utc_suffix_and_sets_headers(self):
        """Uses requests Session when available and normalizes '+00:00' to 'Z'."""
        captured: dict[str, Any] = {}

        class _Resp:
            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict[str, Any]:
                return {"data": {"ok": True}}

        class _Session:
            def __init__(self) -> None:
                self.headers: dict[str, str] = {}

            def post(
                self, endpoint: str, json: dict[str, Any], timeout: int
            ):  # noqa: A002
                captured["endpoint"] = endpoint
                captured["json"] = json
                captured["timeout"] = timeout
                return _Resp()

        fake_requests = SimpleNamespace(Session=_Session)

        with (
            patch(
                "helios.scripts.ingest_historical_sol_usd.find_spec",
                return_value=object(),
            ),
            patch.dict(sys.modules, {"requests": fake_requests}),
        ):
            client = BitqueryClient("test-key", endpoint="https://example/graphql")
            data = client.query(
                BITQUERY_QUERY,
                {
                    "after": "2025-01-01T00:00:00+00:00",
                    "before": "2025-01-02T00:00:00+00:00",
                },
            )

        assert data == {"ok": True}
        assert captured["endpoint"] == "https://example/graphql"
        assert captured["timeout"] > 0
        assert captured["json"]["variables"]["after"].endswith("Z")
        assert captured["json"]["variables"]["before"].endswith("Z")

    def test_query_urllib_path_parses_json_and_raises_on_errors(self):
        """Falls back to urllib when requests is unavailable and surfaces GraphQL errors."""

        class _RespOk:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):  # noqa: ARG002
                return False

            def read(self) -> bytes:
                return json.dumps({"data": {"ok": True}}).encode("utf-8")

        def fake_urlopen(req, timeout: int):  # noqa: ARG001
            body = req.data.decode("utf-8")
            payload = json.loads(body)
            assert payload["variables"]["after"].endswith("Z")
            return _RespOk()

        with (
            patch(
                "helios.scripts.ingest_historical_sol_usd.find_spec", return_value=None
            ),
            patch(
                "helios.scripts.ingest_historical_sol_usd.urlopen",
                side_effect=fake_urlopen,
            ),
        ):
            client = BitqueryClient("test-key", endpoint="https://example/graphql")
            data = client.query(
                BITQUERY_QUERY, {"after": "2025-01-01T00:00:00+00:00", "before": "x"}
            )

        assert data == {"ok": True}

        class _RespErr(_RespOk):
            def read(self) -> bytes:
                return json.dumps({"errors": [{"message": "nope"}]}).encode("utf-8")

        with (
            patch(
                "helios.scripts.ingest_historical_sol_usd.find_spec", return_value=None
            ),
            patch(
                "helios.scripts.ingest_historical_sol_usd.urlopen",
                return_value=_RespErr(),
            ),
        ):
            client = BitqueryClient("test-key", endpoint="https://example/graphql")
            try:
                client.query(
                    BITQUERY_QUERY,
                    {"after": "2025-01-01T00:00:00+00:00", "before": "x"},
                )
            except RuntimeError as exc:
                assert "Bitquery errors" in str(exc)
            else:  # pragma: no cover
                raise AssertionError("Expected RuntimeError for Bitquery errors")


class TestIngestRange:
    def test_ingest_range_batches_and_continues_after_errors(self):
        """Processes multiple batches and continues when one batch raises."""
        start = datetime(2025, 1, 1, tzinfo=timezone.utc)
        end = datetime(2025, 1, 3, tzinfo=timezone.utc)
        db_core = MagicMock()
        client = MagicMock()

        client.query.side_effect = [
            RuntimeError("boom"),
            {"Solana": {"DEXTradeByTokens": []}},
        ]

        with (
            patch(
                "helios.scripts.ingest_historical_sol_usd.extract_rows", return_value=[]
            ),
            patch(
                "helios.scripts.ingest_historical_sol_usd.upsert_rows", return_value=0
            ) as upsert,
        ):
            ingest_range(
                client=client,
                db_core=db_core,
                start=start,
                end=end,
                batch_days=1,
                source="SRC",
            )

        assert client.query.call_count == 2
        upsert.assert_called_once_with(db_core, [], "SRC")


@dataclass(frozen=True)
class _Args:
    start: str
    end: str
    batch_days: int = 1
    source: str = "BITQUERY_DEX"


class TestParseArgsAndMain:
    def test_parse_args_parses_cli_args(self, monkeypatch):
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "prog",
                "--start",
                "2025-01-01",
                "--end",
                "2025-01-02",
                "--batch-days",
                "2",
                "--source",
                "X",
            ],
        )
        args = parse_args()
        assert args.start == "2025-01-01"
        assert args.end == "2025-01-02"
        assert args.batch_days == 2
        assert args.source == "X"

    def test_main_exits_when_api_key_missing(self, monkeypatch):
        monkeypatch.delenv("BITQUERY_API_KEY", raising=False)
        monkeypatch.setenv("DATABASE_URL", "postgresql://test")
        with patch(
            "helios.scripts.ingest_historical_sol_usd.parse_args",
            return_value=_Args("2025-01-01", "2025-01-02"),
        ):
            try:
                main()
            except SystemExit as exc:
                assert exc.code == 1
            else:  # pragma: no cover
                raise AssertionError("Expected SystemExit(1)")

    def test_main_exits_on_invalid_date_args(self, monkeypatch):
        monkeypatch.setenv("BITQUERY_API_KEY", "key")
        monkeypatch.setenv("DATABASE_URL", "postgresql://test")
        with patch(
            "helios.scripts.ingest_historical_sol_usd.parse_args",
            return_value=_Args("nope", "2025-01-02"),
        ):
            with pytest.raises(SystemExit) as exc:
                main()
        assert exc.value.code == 1

    def test_main_exits_when_start_not_before_end(self, monkeypatch):
        monkeypatch.setenv("BITQUERY_API_KEY", "key")
        monkeypatch.setenv("DATABASE_URL", "postgresql://test")
        with patch(
            "helios.scripts.ingest_historical_sol_usd.parse_args",
            return_value=_Args("2025-01-02", "2025-01-02"),
        ):
            with pytest.raises(SystemExit) as exc:
                main()
        assert exc.value.code == 1

    def test_main_wires_dependencies_and_calls_ingest_range(self, monkeypatch):
        monkeypatch.setenv("BITQUERY_API_KEY", "key")
        monkeypatch.setenv("DATABASE_URL", "postgresql://test")

        args = _Args("2025-01-01", "2025-01-02", batch_days=0, source="SRC")
        fake_db_core = MagicMock()

        with (
            patch(
                "helios.scripts.ingest_historical_sol_usd.parse_args", return_value=args
            ),
            patch(
                "helios.scripts.ingest_historical_sol_usd.BitqueryClient", autospec=True
            ) as client_cls,
            patch("helios.scripts.ingest_historical_sol_usd.AppConfig", autospec=True),
            patch(
                "helios.scripts.ingest_historical_sol_usd.DbCore",
                return_value=fake_db_core,
                autospec=True,
            ) as core_cls,
            patch("helios.scripts.ingest_historical_sol_usd.ingest_range") as ingest,
        ):
            main()

        client_cls.assert_called_once_with("key")
        core_cls.assert_called_once()
        ingest.assert_called_once()
        called_kwargs = ingest.call_args.kwargs
        assert called_kwargs["batch_days"] == 1  # max(1, int(args.batch_days))
        assert called_kwargs["source"] == "SRC"
        fake_db_core.close_pool.assert_called_once()
