"""
Unit tests for `helios.database.pipeline.PipelineDataAccess`.

These tests validate the DAL behavior at the `DbCore` boundary (no real DB).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import psycopg2
import psycopg2.extras
import pytest

from helios.database.core import DbCore
from helios.database.exceptions import QueryError
from helios.database.pipeline import PipelineDataAccess


@pytest.fixture
def mock_core() -> DbCore:
    """Create a mock DbCore instance with all necessary methods."""
    core = create_autospec(DbCore, instance=True)
    core._execute_query.return_value = None
    core._execute_bulk_insert_optimized.return_value = True
    core._execute_bulk_upsert_with_results.return_value = []
    core._execute_query_async = AsyncMock()
    core._get_connection = MagicMock()
    core._release_connection = MagicMock()

    core.batch_size_token_timeseries = 100
    core.batch_size_pool_timeseries = 50
    core.batch_size_authority_events = 100

    return core  # type: ignore[return-value]


@pytest.fixture
def pipeline_dao(mock_core: DbCore) -> PipelineDataAccess:
    """Create PipelineDataAccess instance with mocked core."""
    return PipelineDataAccess(mock_core)


@pytest.fixture
def pipeline_token_data() -> dict[str, Any]:
    """Token payload in `tokens` table shape (PipelineDataAccess.store_token)."""
    return {
        "address": "TokenAddr123",
        "name": "Test Token",
        "symbol": "TEST",
        "decimals": 9,
        "icon": "https://example.com/icon.png",
        "creator": "CreatorAddr456",
        "create_tx": "TxHash789",
        "create_time": datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc),
        "metadata_uri": "https://example.com/metadata.json",
        "mint_authority": "MintAuth123",
        "freeze_authority": "FreezeAuth456",
        "supply": 1000000,
        "metadata": {"description": "Test token metadata"},
        "name_is_truncated": False,
        "symbol_is_truncated": False,
        "first_mint_tx": "FirstMintTx",
        "first_mint_time": datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc),
    }


@pytest.fixture
def pipeline_pool_data() -> dict[str, Any]:
    """Pool payload in `pools` table shape (PipelineDataAccess.store_pool)."""
    return {
        "pool_address": "PoolAddr123",
        "program_id": "ProgramId456",
        "token1_address": "Token1Addr",
        "token1_account": "Token1Account",
        "token2_address": "Token2Addr",
        "token2_account": "Token2Account",
        "created_time": datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc),
        "status": "ACTIVE",
        "potentially_established": False,
        "creator": "PoolCreator",
        "lp_token_address": "LpTokenAddr",
        "initial_create_tx_hash": "InitTxHash",
        "initial_create_block_time": datetime(
            2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc
        ),
    }


class TestTokenOperations:
    """Test token-related database operations."""

    def test_calculate_static_hash(self, pipeline_dao, pipeline_token_data):
        """Test static hash calculation for change detection."""
        # GIVEN: Token data with various fields
        # WHEN: Calculate hash
        hash1 = pipeline_dao._calculate_static_hash(pipeline_token_data)

        # THEN: Hash should be consistent for same data
        hash2 = pipeline_dao._calculate_static_hash(pipeline_token_data)
        assert hash1 == hash2
        assert isinstance(hash1, str)
        assert len(hash1) == 64  # SHA256 hex string length

    def test_calculate_static_hash_empty_metadata_uri(
        self, pipeline_dao, pipeline_token_data
    ):
        """Test hash calculation normalizes empty metadata_uri to None."""
        # GIVEN: Token data with empty metadata_uri
        pipeline_token_data["metadata_uri"] = ""
        hash_empty = pipeline_dao._calculate_static_hash(pipeline_token_data)

        # AND: Token data with None metadata_uri
        pipeline_token_data["metadata_uri"] = None
        hash_none = pipeline_dao._calculate_static_hash(pipeline_token_data)

        # THEN: Hashes should be identical (normalization works)
        assert hash_empty == hash_none

    def test_calculate_static_hash_excludes_authorities(
        self, pipeline_dao, pipeline_token_data
    ):
        """Test that mint/freeze authorities are excluded from hash (HELIOS-038)."""
        # GIVEN: Calculate hash with authorities
        hash1 = pipeline_dao._calculate_static_hash(pipeline_token_data)

        # WHEN: Change authorities
        pipeline_token_data["mint_authority"] = "DifferentMintAuth"
        pipeline_token_data["freeze_authority"] = "DifferentFreezeAuth"
        hash2 = pipeline_dao._calculate_static_hash(pipeline_token_data)

        # THEN: Hash should remain the same (authorities excluded)
        assert hash1 == hash2

    def test_store_token_success(self, pipeline_dao, mock_core, pipeline_token_data):
        """Test successful single token storage."""
        # GIVEN: Mock successful query execution
        mock_core._execute_query.return_value = None

        # WHEN: Store token
        with patch("helios.database.pipeline.psycopg2.extras.Json") as mock_json:
            mock_json.return_value = pipeline_token_data["metadata"]
            result = pipeline_dao.store_token(pipeline_token_data)

        # THEN: Should return True and execute query
        assert result is True
        mock_core._execute_query.assert_called_once()
        call_args = mock_core._execute_query.call_args
        assert "INSERT INTO tokens" in call_args[0][0]
        assert len(call_args[0][1]) == 16  # Number of parameters

    def test_store_token_error(self, pipeline_dao, mock_core, pipeline_token_data):
        """Test token storage with database error."""
        # GIVEN: Query execution raises error
        mock_core._execute_query.side_effect = QueryError("Database error")

        # WHEN/THEN: Should raise QueryError
        with pytest.raises(QueryError) as exc_info:
            pipeline_dao.store_token(pipeline_token_data)

        assert "Database error" in str(exc_info.value)

    def test_store_token_stub(self, pipeline_dao, mock_core):
        """Test storing token stub (placeholder)."""
        # GIVEN: Token address
        address = "TokenStubAddr"

        # WHEN: Store stub
        result = pipeline_dao.store_token_stub(address)

        # THEN: Should insert minimal data
        assert result is True
        mock_core._execute_query.assert_called_once()
        call_args = mock_core._execute_query.call_args
        assert "INSERT INTO tokens (address, created_at, updated_at)" in call_args[0][0]
        assert call_args[0][1] == (address,)

    def test_store_token_stubs_bulk_success(self, pipeline_dao, mock_core):
        """Test bulk token stub insertion."""
        # GIVEN: List of addresses and mock connection
        addresses = ["Addr1", "Addr2", "Addr3"]
        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
        mock_core._get_connection.return_value = mock_conn

        # WHEN: Store bulk stubs
        with patch(
            "helios.database.pipeline.psycopg2.extras.execute_values"
        ) as mock_exec_values:
            result = pipeline_dao.store_token_stubs_bulk(addresses)

        # THEN: Should use execute_values and return True
        assert result is True
        mock_exec_values.assert_called_once()
        mock_conn.commit.assert_called_once()
        mock_core._release_connection.assert_called_once_with(mock_conn)

    def test_store_token_stubs_bulk_empty(self, pipeline_dao, mock_core):
        """Test bulk token stub insertion with empty list."""
        # GIVEN: Empty address list
        # WHEN: Store empty list
        result = pipeline_dao.store_token_stubs_bulk([])

        # THEN: Should return True without database calls
        assert result is True
        mock_core._get_connection.assert_not_called()

    def test_store_token_stubs_bulk_fallback(self, pipeline_dao, mock_core):
        """Test fallback to individual inserts on bulk failure."""
        # GIVEN: Bulk insert fails
        addresses = ["Addr1", "Addr2"]
        mock_conn = MagicMock()
        mock_core._get_connection.return_value = mock_conn
        mock_conn.cursor.side_effect = psycopg2.Error("Bulk failed")

        # Mock individual inserts - first succeeds, second fails
        mock_core._execute_query.side_effect = [None, QueryError("Insert failed")]

        # WHEN: Bulk insert fails and falls back
        with patch("helios.database.pipeline.psycopg2.extras.execute_values"):
            result = pipeline_dao.store_token_stubs_bulk(addresses)

        # THEN: Should return False (not all succeeded)
        assert result is False
        assert mock_core._execute_query.call_count == 2  # Tried both addresses

    def test_store_token_stubs_bulk_all_fallback_success(self, pipeline_dao, mock_core):
        """Test successful fallback path for all token stubs."""
        # GIVEN: Bulk insert fails but individual inserts succeed
        addresses = ["Addr1", "Addr2"]
        mock_conn = MagicMock()
        mock_core._get_connection.return_value = mock_conn
        mock_conn.cursor.side_effect = psycopg2.Error("Bulk failed")

        # All individual inserts succeed
        mock_core._execute_query.side_effect = [None, None]

        # WHEN: Bulk fails but fallback succeeds
        with patch("helios.database.pipeline.logger") as mock_logger:
            result = pipeline_dao.store_token_stubs_bulk(addresses)

        # THEN: Should return True and log success
        assert result is True
        mock_logger.info.assert_called_with(
            f"Fallback path succeeded for all {len(addresses)} token stubs"
        )

    def test_store_tokens_bulk(self, pipeline_dao, mock_core, pipeline_token_data):
        """Test bulk token storage with change detection."""
        # GIVEN: Multiple tokens
        tokens = [pipeline_token_data, pipeline_token_data.copy()]
        tokens[1]["address"] = "TokenAddr456"

        # Mock upsert results with authority changes
        mock_results = [
            {
                "address": "TokenAddr123",
                "old_mint_authority": "OldMint",
                "new_mint_authority": "NewMint",
                "old_freeze_authority": "OldFreeze",
                "new_freeze_authority": "NewFreeze",
                "inserted": False,
                "current_run_timestamp": datetime.now(timezone.utc),
            },
            {
                "address": "TokenAddr456",
                "old_mint_authority": None,
                "new_mint_authority": "NewMint",
                "old_freeze_authority": None,
                "new_freeze_authority": None,
                "inserted": True,
                "current_run_timestamp": datetime.now(timezone.utc),
            },
        ]
        mock_core._execute_bulk_upsert_with_results.return_value = mock_results

        # WHEN: Store tokens in bulk
        with patch("helios.database.pipeline.psycopg2.extras.Json"):
            result = pipeline_dao.store_tokens_bulk(tokens)

        # THEN: Should return count and track authority changes
        assert result == 2
        mock_core._execute_bulk_upsert_with_results.assert_called_once()

        # Verify authority events were stored (for the update, not insert)
        mock_core._execute_bulk_insert_optimized.assert_called_once()
        authority_events = mock_core._execute_bulk_insert_optimized.call_args[1][
            "data_list"
        ]
        assert len(authority_events) == 2  # Mint and freeze authority changes

    def test_store_tokens_bulk_empty(self, pipeline_dao, mock_core):
        """Test bulk token storage with empty list."""
        # GIVEN: Empty token list
        # WHEN: Store empty list
        result = pipeline_dao.store_tokens_bulk([])

        # THEN: Should return 0 without database calls
        assert result == 0
        mock_core._execute_bulk_upsert_with_results.assert_not_called()

    def test_store_authority_events_bulk(self, pipeline_dao, mock_core):
        """Test bulk storage of authority change events."""
        # GIVEN: Authority change events
        events = [
            (
                "TokenAddr",
                "MINT_AUTHORITY_UPDATE",
                "OldAuth",
                "NewAuth",
                None,
                datetime.now(timezone.utc),
            ),
            (
                "TokenAddr",
                "FREEZE_AUTHORITY_UPDATE",
                None,
                "NewFreeze",
                None,
                datetime.now(timezone.utc),
            ),
        ]

        # WHEN: Store events
        pipeline_dao.store_authority_events_bulk(events)

        # THEN: Should call bulk insert
        mock_core._execute_bulk_insert_optimized.assert_called_once()
        call_kwargs = mock_core._execute_bulk_insert_optimized.call_args[1]
        assert call_kwargs["data_list"] == events
        assert call_kwargs["operation_name"] == "token_authority_events"

    def test_store_authority_events_bulk_with_duplicates(self, pipeline_dao, mock_core):
        """Test authority events deduplication via ON CONFLICT DO NOTHING."""
        # GIVEN: Events including duplicates
        timestamp = datetime.now(timezone.utc)
        events = [
            ("Token1", "MINT_AUTHORITY_UPDATE", "Old1", "New1", None, timestamp),
            (
                "Token1",
                "MINT_AUTHORITY_UPDATE",
                "Old1",
                "New1",
                None,
                timestamp,
            ),  # Duplicate
            ("Token2", "FREEZE_AUTHORITY_UPDATE", None, "New2", None, timestamp),
        ]

        # WHEN: Store events with duplicates
        pipeline_dao.store_authority_events_bulk(events)

        # THEN: Should attempt to insert all (duplicates handled by DB)
        mock_core._execute_bulk_insert_optimized.assert_called_once()
        call_kwargs = mock_core._execute_bulk_insert_optimized.call_args[1]
        assert len(call_kwargs["data_list"]) == 3

    def test_store_authority_events_bulk_error_handling(self, pipeline_dao, mock_core):
        """Test error handling in authority events storage."""
        # GIVEN: Database will fail
        events = [
            (
                "Token1",
                "MINT_AUTHORITY_UPDATE",
                "Old",
                "New",
                None,
                datetime.now(timezone.utc),
            )
        ]
        mock_core._execute_bulk_insert_optimized.side_effect = QueryError(
            "Insert failed"
        )

        # WHEN: Store events (should log but not re-raise)
        with patch("helios.database.pipeline.logger") as mock_logger:
            pipeline_dao.store_authority_events_bulk(events)

        # THEN: Should log error but not propagate
        mock_logger.error.assert_called_once()
        assert (
            "Failed to store token authority events bulk"
            in mock_logger.error.call_args[0][0]
        )

    def test_store_authority_events_bulk_unexpected_error(
        self, pipeline_dao, mock_core
    ):
        """Test unexpected error handling in authority events storage."""
        # GIVEN: Unexpected exception
        events = [
            (
                "Token1",
                "MINT_AUTHORITY_UPDATE",
                "Old",
                "New",
                None,
                datetime.now(timezone.utc),
            )
        ]
        mock_core._execute_bulk_insert_optimized.side_effect = Exception(
            "Network error"
        )

        # WHEN: Store events with unexpected error
        with patch("helios.database.pipeline.logger") as mock_logger:
            pipeline_dao.store_authority_events_bulk(events)

        # THEN: Should log with full traceback
        assert mock_logger.error.call_count == 1
        call_args = mock_logger.error.call_args
        assert "Unexpected error storing token authority events bulk" in call_args[0][0]
        assert call_args[1]["exc_info"] is True

    def test_check_missing_tokens(self, pipeline_dao, mock_core):
        """Test checking for missing tokens."""
        # GIVEN: Some tokens exist in database
        addresses = ["Token1", "Token2", "Token3"]
        mock_core._execute_query.return_value = [
            {"address": "Token1"},
            {"address": "Token3"},
        ]

        # WHEN: Check missing tokens
        missing = pipeline_dao.check_missing_tokens(addresses)

        # THEN: Should return only missing tokens
        assert missing == ["Token2"]
        mock_core._execute_query.assert_called_once_with(
            "SELECT address FROM tokens WHERE address = ANY(%s)",
            (addresses,),
            fetch="all",
        )

    def test_check_missing_tokens_empty(self, pipeline_dao, mock_core):
        """Test checking missing tokens with empty list."""
        # GIVEN: Empty address list
        # WHEN: Check empty list
        missing = pipeline_dao.check_missing_tokens([])

        # THEN: Should return empty list without query
        assert missing == []
        mock_core._execute_query.assert_not_called()

    def test_store_token_timeseries_batch(self, pipeline_dao, mock_core):
        """Test batch storage of token time-series data."""
        # GIVEN: Time-series data
        timeseries_data = [
            {
                "token_address": "Token1",
                "timestamp": datetime.now(timezone.utc),
                "price": Decimal("1.23"),
                "holder_count": 100,
                "volume_24h": Decimal("10000.00"),
                "market_cap": Decimal("1000000.00"),
                "price_change_24h": Decimal("5.5"),
                "supply": 1000000,
            }
        ]

        # WHEN: Store time-series batch
        result = pipeline_dao.store_token_timeseries_batch(timeseries_data)

        # THEN: Should call bulk insert
        assert result is True
        mock_core._execute_bulk_insert_optimized.assert_called_once()
        call_kwargs = mock_core._execute_bulk_insert_optimized.call_args[1]
        assert call_kwargs["operation_name"] == "token_timeseries"
        assert call_kwargs["batch_size"] == 100

    def test_store_token_timeseries_batch_empty(self, pipeline_dao, mock_core):
        """Test token time-series storage with empty data."""
        # GIVEN: Empty data list
        # WHEN: Store empty list
        result = pipeline_dao.store_token_timeseries_batch([])

        # THEN: Should return True without database call
        assert result is True
        mock_core._execute_bulk_insert_optimized.assert_not_called()

    def test_store_token_timeseries_batch_error_handling(self, pipeline_dao, mock_core):
        """Test both QueryError and Exception handling in token timeseries (lines 419-423)."""
        # Test 1: QueryError path (lines 419-420)
        data = [
            {
                "token_address": "Token1",
                "timestamp": datetime.now(timezone.utc),
                "price": Decimal("1.0"),
            }
        ]
        mock_core._execute_bulk_insert_optimized.side_effect = QueryError(
            "Connection lost"
        )

        with patch("helios.database.pipeline.logger") as mock_logger:
            with pytest.raises(QueryError) as exc_info:
                pipeline_dao.store_token_timeseries_batch(data)

        mock_logger.error.assert_called_once_with(
            "Failed to store token timeseries batch: Connection lost"
        )
        assert "Connection lost" in str(exc_info.value)

        # Test 2: Unexpected Exception path (lines 421-423)
        mock_core._execute_bulk_insert_optimized.side_effect = ValueError(
            "Invalid decimal value"
        )

        with patch("helios.database.pipeline.logger") as mock_logger:
            with pytest.raises(QueryError) as exc_info:
                pipeline_dao.store_token_timeseries_batch(data)

        mock_logger.error.assert_called_once()
        assert (
            "Unexpected error storing token timeseries batch"
            in mock_logger.error.call_args[0][0]
        )
        assert mock_logger.error.call_args[1]["exc_info"] is True
        assert "Unexpected error storing token timeseries batch" in str(exc_info.value)
        assert isinstance(exc_info.value.__cause__, ValueError)


class TestTokenReadAndUpdateHelpers:
    """Test token read/update helper methods that sanitize inputs."""

    def test_get_token_decimals_batch_empty_returns_empty(
        self, pipeline_dao, mock_core
    ) -> None:
        """Empty address list returns empty mapping and does not query."""
        out = pipeline_dao.get_token_decimals_batch([])
        assert out == {}
        mock_core._execute_query.assert_not_called()

    def test_get_token_decimals_batch_dedups_and_parses(
        self, pipeline_dao, mock_core
    ) -> None:
        """Deduplicates addresses and parses decimals as ints, defaulting invalids to 0."""
        mock_core._execute_query.return_value = [
            {"address": "A", "decimals": 6},
            {"address": "B", "decimals": "9"},
            {"address": "C", "decimals": None},
            {"address": None, "decimals": 5},
            {"address": "D", "decimals": "not-an-int"},
        ]
        out = pipeline_dao.get_token_decimals_batch(["A", "", "B", "A", None, "C", "D"])  # type: ignore[list-item]
        assert out == {"A": 6, "B": 9, "C": 0, "D": 0}
        mock_core._execute_query.assert_called_once_with(
            "SELECT address, decimals FROM tokens WHERE address = ANY(%s)",
            (["A", "B", "C", "D"],),
            fetch="all",
        )

    def test_get_token_decimals_batch_query_error_passthrough(
        self, pipeline_dao, mock_core
    ) -> None:
        """QueryError is re-raised for the caller to handle."""
        mock_core._execute_query.side_effect = QueryError("db down")
        with pytest.raises(QueryError):
            pipeline_dao.get_token_decimals_batch(["A"])

    def test_get_token_decimals_batch_unexpected_error_returns_empty(
        self, pipeline_dao, mock_core
    ) -> None:
        """Unexpected errors are logged and the method degrades to empty mapping."""
        mock_core._execute_query.side_effect = RuntimeError("boom")
        assert pipeline_dao.get_token_decimals_batch(["A"]) == {}

    def test_get_token_supply_empty_address_returns_none(
        self, pipeline_dao, mock_core
    ) -> None:
        """Empty mint address returns None and does not query."""
        assert pipeline_dao.get_token_supply("") is None
        mock_core._execute_query.assert_not_called()

    def test_get_token_supply_found_returns_string(
        self, pipeline_dao, mock_core
    ) -> None:
        """Supply is returned verbatim from the DB row when present."""
        mock_core._execute_query.return_value = {"supply": "123"}
        assert pipeline_dao.get_token_supply("MINT") == "123"

    def test_get_token_supply_missing_returns_none(
        self, pipeline_dao, mock_core
    ) -> None:
        """Missing rows or falsy supply values return None."""
        mock_core._execute_query.return_value = None
        assert pipeline_dao.get_token_supply("MINT") is None
        mock_core._execute_query.return_value = {"supply": ""}
        assert pipeline_dao.get_token_supply("MINT") is None

    def test_get_token_supply_query_error_passthrough(
        self, pipeline_dao, mock_core
    ) -> None:
        """QueryError is re-raised for the caller to handle."""
        mock_core._execute_query.side_effect = QueryError("db down")
        with pytest.raises(QueryError):
            pipeline_dao.get_token_supply("MINT")

    def test_update_token_decimals_bulk_sanitizes_and_counts(
        self, pipeline_dao, mock_core
    ) -> None:
        """Only valid decimal updates are sent; return value matches rows returned."""
        mock_core._execute_bulk_upsert_with_results.return_value = [
            {"address": "A"},
            {"address": "B"},
        ]
        out = pipeline_dao.update_token_decimals_bulk(
            [
                ("A", 6),
                ("", 6),
                ("B", "9"),
                ("C", 0),
                ("D", 25),
                ("E", "bad"),
            ]
        )
        assert out == 2
        args = mock_core._execute_bulk_upsert_with_results.call_args[0]
        assert "INSERT INTO tokens (address, decimals)" in args[0]
        assert args[1] == [("A", 6), ("B", 9)]

    def test_update_token_decimals_bulk_empty_returns_zero(
        self, pipeline_dao, mock_core
    ) -> None:
        """Empty updates list returns 0 without calling the core."""
        assert pipeline_dao.update_token_decimals_bulk([]) == 0
        mock_core._execute_bulk_upsert_with_results.assert_not_called()

    def test_update_token_decimals_and_supply_bulk_sanitizes_and_counts(
        self, pipeline_dao, mock_core
    ) -> None:
        """Validates decimals range and supply numeric strings, defaulting missing supply to '0'."""
        mock_core._execute_bulk_upsert_with_results.return_value = [{"address": "A"}]
        out = pipeline_dao.update_token_decimals_and_supply_bulk(
            [
                ("A", 6, "100"),
                ("B", 9, None),  # type: ignore[arg-type]
                ("C", 9, "not-numeric"),
                ("", 6, "100"),
                ("D", 0, "100"),
            ]
        )
        assert out == 1
        args = mock_core._execute_bulk_upsert_with_results.call_args[0]
        assert "INSERT INTO tokens (address, decimals, supply)" in args[0]
        assert args[1] == [("A", 6, "100"), ("B", 9, "0")]

    def test_get_cached_token_age_parses_int_or_none(
        self, pipeline_dao, mock_core
    ) -> None:
        """Returns int for parseable values; otherwise None."""
        mock_core._execute_query.return_value = {"first_mint_time": "1700000000"}
        assert pipeline_dao.get_cached_token_age("MINT") == 1_700_000_000
        mock_core._execute_query.return_value = {"first_mint_time": "bad"}
        assert pipeline_dao.get_cached_token_age("MINT") is None

    def test_update_token_first_mint_success_and_failure(
        self, pipeline_dao, mock_core
    ) -> None:
        """Updates first mint fields; unexpected errors return False (best-effort)."""
        assert pipeline_dao.update_token_first_mint("MINT", 123, "SIG") is True
        mock_core._execute_query.side_effect = RuntimeError("boom")
        assert pipeline_dao.update_token_first_mint("MINT", 123, "SIG") is False


class TestPoolOperations:
    """Test pool-related database operations."""

    def test_store_pool_success(self, pipeline_dao, mock_core, pipeline_pool_data):
        """Test successful pool storage."""
        # GIVEN: Mock successful execution
        mock_core._execute_query.return_value = None

        # WHEN: Store pool
        result = pipeline_dao.store_pool(pipeline_pool_data)

        # THEN: Should return True and execute insert
        assert result is True
        mock_core._execute_query.assert_called_once()
        call_args = mock_core._execute_query.call_args
        assert "INSERT INTO pools" in call_args[0][0]
        assert "ON CONFLICT (pool_address) DO NOTHING" in call_args[0][0]

    def test_store_pool_error(self, pipeline_dao, mock_core, pipeline_pool_data):
        """Test pool storage with database error."""
        # GIVEN: Query raises error
        mock_core._execute_query.side_effect = QueryError("Insert failed")

        # WHEN/THEN: Should raise QueryError
        with pytest.raises(QueryError):
            pipeline_dao.store_pool(pipeline_pool_data)

    def test_store_pool_timeseries_batch(self, pipeline_dao, mock_core):
        """Test batch storage of pool time-series data."""
        # GIVEN: Pool time-series data
        timeseries_data = [
            {
                "pool_address": "Pool1",
                "timestamp": datetime.now(timezone.utc),
                "token1_price_vs_token2": Decimal("1.5"),
                "token2_price_vs_token1": Decimal("0.67"),
                "liquidity_usd": Decimal("50000.00"),
                "volume_24h": Decimal("10000.00"),
                "transaction_count_24h": 150,
                "lifecycle_stage": "ACTIVE",
            }
        ]
        # Mock connection and cursor for execute_values-based implementation
        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
        mock_core._get_connection.return_value = mock_conn

        # WHEN: Store batch
        with patch(
            "helios.database.pipeline.psycopg2.extras.execute_values"
        ) as mock_exec_values:
            result = pipeline_dao.store_pool_timeseries_batch(timeseries_data)

        # THEN: Should return True and use execute_values with configured batch size
        assert result is True
        mock_core._get_connection.assert_called_once()
        mock_exec_values.assert_called_once()
        # Batch size is derived from core.batch_size_pool_timeseries
        mock_core._release_connection.assert_called_once_with(mock_conn)

    def test_store_pool_timeseries_batch_invalid_ctx_source_raises(
        self, pipeline_dao, mock_core
    ) -> None:
        """WriteContext.source must be a DataSource enum (guards against untyped inputs)."""
        from helios.database.sources import WriteContext

        timeseries_data = [
            {"pool_address": "Pool1", "timestamp": datetime.now(timezone.utc)}
        ]
        bad_ctx = WriteContext(source="rpc")  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            pipeline_dao.store_pool_timeseries_batch(timeseries_data, ctx=bad_ctx)
        mock_core._get_connection.assert_not_called()

    def test_store_pool_timeseries_batch_invalid_conflict_policy_raises(
        self, pipeline_dao, mock_core
    ) -> None:
        """Unknown conflict policies are rejected early."""
        timeseries_data = [
            {"pool_address": "Pool1", "timestamp": datetime.now(timezone.utc)}
        ]
        with pytest.raises(ValueError):
            pipeline_dao.store_pool_timeseries_batch(  # type: ignore[arg-type]
                timeseries_data, conflict_policy="bogus"
            )
        mock_core._get_connection.assert_not_called()

    def test_store_pool_timeseries_batch_latest_wins_includes_update_clause(
        self, pipeline_dao, mock_core
    ) -> None:
        """LATEST_WINS uses an ON CONFLICT DO UPDATE clause."""
        from helios.database.pipeline import ConflictPolicy

        timeseries_data = [
            {"pool_address": "Pool1", "timestamp": datetime.now(timezone.utc)}
        ]

        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
        mock_core._get_connection.return_value = mock_conn

        with patch(
            "helios.database.pipeline.psycopg2.extras.execute_values"
        ) as mock_exec_values:
            assert (
                pipeline_dao.store_pool_timeseries_batch(
                    timeseries_data, conflict_policy=ConflictPolicy.LATEST_WINS
                )
                is True
            )

        # SQL string is passed as 2nd positional arg to execute_values(cur, sql, argslist, ...)
        sql_arg = mock_exec_values.call_args[0][1]
        assert "ON CONFLICT (pool_address, timestamp) DO UPDATE SET" in sql_arg
        assert "updated_at = NOW()" in sql_arg

    def test_store_pool_timeseries_batch_query_error_with_logging(
        self, pipeline_dao, mock_core
    ):
        """Test QueryError with logging in pool timeseries (lines 498-499)."""
        # GIVEN: Pool timeseries data that will fail with QueryError
        data = [{"pool_address": "Pool1", "timestamp": datetime.now(timezone.utc)}]
        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
        mock_core._get_connection.return_value = mock_conn

        # WHEN/THEN: Should log and re-raise QueryError
        with (
            patch("helios.database.pipeline.logger") as mock_logger,
            patch(
                "helios.database.pipeline.psycopg2.extras.execute_values",
                side_effect=QueryError("Database connection lost"),
            ),
        ):
            with pytest.raises(QueryError) as exc_info:
                pipeline_dao.store_pool_timeseries_batch(data)

        mock_logger.error.assert_called_once_with(
            "Failed to store pool timeseries batch: Database connection lost"
        )
        assert "Database connection lost" in str(exc_info.value)

    def test_store_pool_timeseries_batch_unexpected_error_with_logging(
        self, pipeline_dao, mock_core
    ):
        """Test unexpected error with logging in pool timeseries (lines 500-502)."""
        # GIVEN: Unexpected exception
        data = [{"pool_address": "Pool1", "timestamp": datetime.now(timezone.utc)}]
        mock_core._execute_bulk_insert_optimized.side_effect = RuntimeError(
            "Memory allocation failed"
        )

        # WHEN/THEN: Should log with traceback and wrap in QueryError
        with patch("helios.database.pipeline.logger") as mock_logger:
            with pytest.raises(QueryError) as exc_info:
                pipeline_dao.store_pool_timeseries_batch(data)

        mock_logger.error.assert_called_once()
        assert mock_logger.error.call_args[1]["exc_info"] is True
        assert "Unexpected error storing pool timeseries batch" in str(exc_info.value)

    def test_update_pool_status(self, pipeline_dao, mock_core):
        """Test updating pool status."""
        # GIVEN: Pool address and new status
        pool_address = "Pool123"
        new_status = "COOLDOWN"
        mock_core._execute_query.return_value = 1  # 1 row affected

        # WHEN: Update status
        result = pipeline_dao.update_pool_status(pool_address, new_status)

        # THEN: Should return True
        assert result is True
        mock_core._execute_query.assert_called_once()
        call_args = mock_core._execute_query.call_args
        assert "UPDATE pools SET status = %s" in call_args[0][0]
        assert call_args[0][1] == (new_status, pool_address)

    def test_update_pool_status_not_found(self, pipeline_dao, mock_core):
        """Test updating status of non-existent pool."""
        # GIVEN: No rows affected
        mock_core._execute_query.return_value = 0

        # WHEN: Update non-existent pool
        result = pipeline_dao.update_pool_status("NonExistent", "COOLDOWN")

        # THEN: Should return False
        assert result is False

    def test_update_pool_status_no_rows_affected(self, pipeline_dao, mock_core):
        """Test pool status update when no rows are affected."""
        # GIVEN: Update will affect 0 rows
        mock_core._execute_query.return_value = 0

        # WHEN: Update non-existent pool
        with patch("helios.database.pipeline.logger") as mock_logger:
            result = pipeline_dao.update_pool_status("NonExistent", "INACTIVE")

        # THEN: Should log info and return False
        assert result is False
        mock_logger.info.assert_called_once()
        assert "not found or status already" in mock_logger.info.call_args[0][0]

    def test_update_pool_status_query_error_with_logging(self, pipeline_dao, mock_core):
        """Test QueryError with logging in update_pool_status (lines 518-519)."""
        # GIVEN: Query will fail with QueryError
        mock_core._execute_query.side_effect = QueryError("Deadlock detected")

        # WHEN/THEN: Should log and re-raise
        with patch("helios.database.pipeline.logger") as mock_logger:
            with pytest.raises(QueryError) as exc_info:
                pipeline_dao.update_pool_status("Pool123", "INACTIVE")

        mock_logger.error.assert_called_once_with(
            "Failed to update status for pool Pool123: Deadlock detected"
        )
        assert "Deadlock detected" in str(exc_info.value)

    def test_update_pool_status_unexpected_error_with_logging(
        self, pipeline_dao, mock_core
    ):
        """Test unexpected error with logging in update_pool_status (lines 520-522)."""
        # GIVEN: Unexpected exception
        mock_core._execute_query.side_effect = KeyError("Invalid key")

        # WHEN/THEN: Should log with traceback and wrap
        with patch("helios.database.pipeline.logger") as mock_logger:
            with pytest.raises(QueryError) as exc_info:
                pipeline_dao.update_pool_status("Pool123", "INACTIVE")

        mock_logger.error.assert_called_once()
        assert mock_logger.error.call_args[1]["exc_info"] is True
        assert "Unexpected error updating pool status for Pool123" in str(
            exc_info.value
        )

    def test_update_pool_status_with_condition(self, pipeline_dao, mock_core):
        """Test conditional pool status update."""
        # GIVEN: Update conditions
        pool_address = "Pool123"
        new_status = "COOLDOWN"
        current_status = "ACTIVE"
        additional_condition = "potentially_established = TRUE"
        mock_core._execute_query.return_value = 1

        # WHEN: Update with condition
        result = pipeline_dao.update_pool_status_with_condition(
            pool_address, new_status, current_status, additional_condition
        )

        # THEN: Should succeed
        assert result is True
        call_args = mock_core._execute_query.call_args
        assert "WHERE pool_address = %s AND status = %s" in call_args[0][0]
        assert "AND potentially_established = TRUE" in call_args[0][0]

    def test_update_pool_status_with_condition_invalid_chars(
        self, pipeline_dao, mock_core
    ):
        """Test conditional update with SQL injection attempt."""
        # GIVEN: Condition with SQL injection attempt
        invalid_condition = "DROP TABLE pools; --"

        # WHEN/THEN: Should raise QueryError
        with pytest.raises(QueryError) as exc_info:
            pipeline_dao.update_pool_status_with_condition(
                "Pool123", "COOLDOWN", "ACTIVE", invalid_condition
            )

        assert "Unsafe condition" in str(exc_info.value)

    def test_update_pool_status_with_condition_success_logging(
        self, pipeline_dao, mock_core
    ):
        """Test successful conditional update with logging (lines 552-553)."""
        # GIVEN: Update will succeed
        mock_core._execute_query.return_value = 1

        # WHEN: Update with condition
        with patch("helios.database.pipeline.logger") as mock_logger:
            result = pipeline_dao.update_pool_status_with_condition(
                "Pool123", "INACTIVE", "ACTIVE", "potentially_established = TRUE"
            )

        # THEN: Should log info and return True
        assert result is True
        mock_logger.info.assert_called_once()
        assert "pool Pool123" in mock_logger.info.call_args[0][0]

    def test_update_pool_status_with_condition_query_error(
        self, pipeline_dao, mock_core
    ):
        """Test QueryError in conditional update (lines 557-559)."""
        # GIVEN: Query will fail
        mock_core._execute_query.side_effect = QueryError("Lock timeout")

        # WHEN/THEN: Should log and re-raise
        with patch("helios.database.pipeline.logger") as mock_logger:
            with pytest.raises(QueryError):
                pipeline_dao.update_pool_status_with_condition(
                    "Pool123", "INACTIVE", "ACTIVE"
                )

        mock_logger.error.assert_called_once()
        assert (
            "Failed to conditionally update status for pool Pool123"
            in mock_logger.error.call_args[0][0]
        )

    def test_update_pool_status_with_condition_value_error(
        self, pipeline_dao, mock_core
    ):
        """Test ValueError handling in conditional update (lines 560-562)."""
        # GIVEN: Execute query raises ValueError
        mock_core._execute_query.side_effect = ValueError("Invalid parameter type")

        # WHEN/THEN: Should log and wrap in QueryError
        with patch("helios.database.pipeline.logger") as mock_logger:
            with pytest.raises(QueryError):
                pipeline_dao.update_pool_status_with_condition(
                    "Pool123", "INACTIVE", "ACTIVE"
                )

        mock_logger.error.assert_called_once()
        # The error is caught and logged differently now
        assert "Pool123" in mock_logger.error.call_args[0][0]

    def test_update_pool_status_with_condition_unexpected_error(
        self, pipeline_dao, mock_core
    ):
        """Test unexpected error in conditional update (lines 563-565)."""
        # GIVEN: Unexpected exception
        mock_core._execute_query.side_effect = AttributeError("Missing attribute")

        # WHEN/THEN: Should log with traceback and wrap
        with patch("helios.database.pipeline.logger") as mock_logger:
            with pytest.raises(QueryError):
                pipeline_dao.update_pool_status_with_condition(
                    "Pool123", "INACTIVE", "ACTIVE"
                )

        mock_logger.error.assert_called_once()
        assert mock_logger.error.call_args[1]["exc_info"] is True

    def test_update_pool_status_with_condition_full_path_coverage(
        self, pipeline_dao, mock_core
    ):
        """Test both success and failure paths with logging (lines 550-557)."""
        # Test success path with logging (lines 551-553)
        mock_core._execute_query.return_value = 3  # Multiple rows affected

        with patch("helios.database.pipeline.logger") as mock_logger:
            result = pipeline_dao.update_pool_status_with_condition(
                "Pool123", "COOLDOWN", "ACTIVE", "potentially_established = TRUE"
            )

        assert result is True
        mock_logger.info.assert_called_once()
        assert "pool Pool123" in mock_logger.info.call_args[0][0]

        # Test failure path with debug logging (lines 554-556)
        mock_core._execute_query.return_value = 0  # No rows affected

        with patch("helios.database.pipeline.logger") as mock_logger:
            result = pipeline_dao.update_pool_status_with_condition(
                "Pool456", "INACTIVE", "COOLDOWN"
            )

        assert result is False
        mock_logger.debug.assert_called_once()
        assert "pool Pool456" in mock_logger.debug.call_args[0][0]

    def test_get_pools_by_status_with_collection_ts(self, pipeline_dao, mock_core):
        """Test getting pools by status with collection timestamp."""
        # GIVEN: Mock query results
        mock_pools = [
            {
                "pool_address": "Pool1",
                "status": "ACTIVE",
                "last_collection_ts": datetime.now(timezone.utc),
                "created_time": datetime.now(timezone.utc),
                "is_reference_pool": False,
            }
        ]
        mock_core._execute_query.return_value = mock_pools

        # WHEN: Get pools by status
        pools = pipeline_dao.get_pools_by_status_with_collection_ts(
            ["ACTIVE", "COOLDOWN"]
        )

        # THEN: Should return pools
        assert pools == mock_pools
        mock_core._execute_query.assert_called_once_with(
            "\n            SELECT pool_address, status, last_collection_ts, created_time, is_reference_pool\n            FROM pools \n            WHERE status = ANY(%s)\n        ",
            (["ACTIVE", "COOLDOWN"],),
            fetch="all",
        )

    def test_update_pools_last_collection_ts(self, pipeline_dao, mock_core):
        """Test updating last collection timestamp for multiple pools."""
        # GIVEN: Pool addresses and timestamp
        pool_addresses = ["Pool1", "Pool2", "Pool3"]
        timestamp = datetime.now(timezone.utc)
        mock_core._execute_query.return_value = [{"1": 1}, {"1": 1}, {"1": 1}]

        # WHEN: Update timestamps
        result = pipeline_dao.update_pools_last_collection_ts(pool_addresses, timestamp)

        # THEN: Should return count of updated pools
        assert result == 3
        mock_core._execute_query.assert_called_once()

    def test_update_pools_last_collection_ts_empty(self, pipeline_dao, mock_core):
        """Test updating collection timestamp with empty list."""
        # GIVEN: Empty pool list
        # WHEN: Update empty list
        result = pipeline_dao.update_pools_last_collection_ts(
            [], datetime.now(timezone.utc)
        )

        # THEN: Should return 0 without query
        assert result == 0
        mock_core._execute_query.assert_not_called()

    def test_update_pools_last_collection_ts_bulk(self, pipeline_dao, mock_core):
        """Test bulk update of collection timestamps."""
        # GIVEN: Pool-timestamp pairs and mock connection
        pool_timestamps = [
            ("Pool1", datetime.now(timezone.utc)),
            ("Pool2", datetime.now(timezone.utc) - timedelta(minutes=5)),
        ]
        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_cursor.fetchall.return_value = [(1,), (1,)]
        mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
        mock_core._get_connection.return_value = mock_conn

        # WHEN: Bulk update
        with patch(
            "helios.database.pipeline.psycopg2.extras.execute_values"
        ) as mock_exec_values:
            result = pipeline_dao.update_pools_last_collection_ts_bulk(pool_timestamps)

        # THEN: Should return count
        assert result == 2
        mock_exec_values.assert_called_once()
        mock_conn.commit.assert_called_once()

    def test_update_pool_potentially_established(self, pipeline_dao, mock_core):
        """Test updating potentially_established flag."""
        # GIVEN: Pool address and flag value
        pool_address = "Pool123"

        # WHEN: Update flag
        result = pipeline_dao.update_pool_potentially_established(pool_address, True)

        # THEN: Should return True
        assert result is True
        mock_core._execute_query.assert_called_once()
        call_args = mock_core._execute_query.call_args
        assert (
            "UPDATE pools \n            SET potentially_established = %s"
            in call_args[0][0]
        )

    def test_update_pool_potentially_established_query_error(
        self, pipeline_dao, mock_core
    ):
        """Test QueryError handling in potentially_established update (lines 629-631)."""
        # GIVEN: Database operation will fail with QueryError
        mock_core._execute_query.side_effect = QueryError("Foreign key violation")

        # WHEN: Try to update flag
        with patch("helios.database.pipeline.logger") as mock_logger:
            result = pipeline_dao.update_pool_potentially_established("Pool123", True)

        # THEN: Should log error and return False
        assert result is False
        mock_logger.error.assert_called_once_with(
            "Error updating potentially_established for pool Pool123: Foreign key violation"
        )

    def test_get_pool_by_address(self, pipeline_dao, mock_core):
        """Test getting single pool by address."""
        # GIVEN: Mock pool data
        mock_pool = {"pool_address": "Pool123", "status": "ACTIVE"}
        mock_core._execute_query.return_value = mock_pool

        # WHEN: Get pool
        pool = pipeline_dao.get_pool_by_address("Pool123")

        # THEN: Should return pool data
        assert pool == mock_pool
        mock_core._execute_query.assert_called_once_with(
            "SELECT * FROM pools WHERE pool_address = %s", ("Pool123",), fetch="one"
        )

    def test_get_pools_by_status(self, pipeline_dao, mock_core):
        """Test getting pools by status."""
        # GIVEN: Mock pools
        mock_pools = [
            {"pool_address": "Pool1", "status": "ACTIVE"},
            {"pool_address": "Pool2", "status": "ACTIVE"},
        ]
        mock_core._execute_query.return_value = mock_pools

        # WHEN: Get pools by status
        pools = pipeline_dao.get_pools_by_status(["ACTIVE"])

        # THEN: Should return pools
        assert pools == mock_pools
        assert "WHERE status = ANY(%s)" in mock_core._execute_query.call_args[0][0]

    def test_get_pools_by_status_exclude_reference(self, pipeline_dao, mock_core):
        """Test getting pools excluding reference pools."""
        # GIVEN: Request to exclude reference pools
        mock_core._execute_query.return_value = []

        # WHEN: Get pools excluding reference
        pools = pipeline_dao.get_pools_by_status(["ACTIVE"], exclude_reference=True)

        # THEN: Query should include exclusion
        assert pools == []
        query = mock_core._execute_query.call_args[0][0]
        assert "AND is_reference_pool = FALSE" in query

    def test_get_pools_by_status_unexpected_error(self, pipeline_dao, mock_core):
        """Test unexpected error in get_pools_by_status (lines 665-669)."""
        # GIVEN: Unexpected exception
        mock_core._execute_query.side_effect = TypeError("Invalid type")

        # WHEN/THEN: Should log and wrap in QueryError
        with patch("helios.database.pipeline.logger") as mock_logger:
            with pytest.raises(QueryError) as exc_info:
                pipeline_dao.get_pools_by_status(["ACTIVE"])

        mock_logger.error.assert_called_once()
        assert mock_logger.error.call_args[1]["exc_info"] is True
        assert "Unexpected error getting pools by status ['ACTIVE']" in str(
            exc_info.value
        )

    def test_get_token_addresses_for_monitored_pools(self, pipeline_dao, mock_core):
        """Test getting token addresses from monitored pools."""
        # GIVEN: Mock token addresses
        mock_addresses = [
            {"token_address": "Token1"},
            {"token_address": "Token2"},
            {"token_address": "Token3"},
        ]
        mock_core._execute_query.return_value = mock_addresses

        # WHEN: Get token addresses
        addresses = pipeline_dao.get_token_addresses_for_monitored_pools()

        # THEN: Should return list of addresses
        assert addresses == ["Token1", "Token2", "Token3"]
        query = mock_core._execute_query.call_args[0][0]
        assert "SELECT DISTINCT token_address" in query
        assert "UNION ALL" in query

    def test_get_token_addresses_for_monitored_pools_unexpected_error(
        self, pipeline_dao, mock_core
    ):
        """Test unexpected error handling in get_token_addresses (lines 694-697)."""
        # GIVEN: Unexpected exception occurs
        mock_core._execute_query.side_effect = RuntimeError(
            "Database connection pool exhausted"
        )

        # WHEN/THEN: Should log with traceback and wrap in QueryError
        with patch("helios.database.pipeline.logger") as mock_logger:
            with pytest.raises(QueryError) as exc_info:
                pipeline_dao.get_token_addresses_for_monitored_pools()

        mock_logger.error.assert_called_once()
        assert (
            "Unexpected error getting token addresses for monitored pools"
            in mock_logger.error.call_args[0][0]
        )
        assert mock_logger.error.call_args[1]["exc_info"] is True
        assert "Unexpected error getting token addresses for monitored pools" in str(
            exc_info.value
        )
        assert isinstance(exc_info.value.__cause__, RuntimeError)

    def test_get_token_addresses_for_monitored_pools_query_error_passthrough(
        self, pipeline_dao, mock_core
    ):
        """Test QueryError is re-raised without wrapping (line 693-694)."""
        # GIVEN: QueryError occurs (should be re-raised as-is)
        original_error = QueryError("Database lock timeout")
        mock_core._execute_query.side_effect = original_error

        # WHEN/THEN: Should re-raise the same QueryError without logging
        with patch("helios.database.pipeline.logger") as mock_logger:
            with pytest.raises(QueryError) as exc_info:
                pipeline_dao.get_token_addresses_for_monitored_pools()

        # THEN: Should be the exact same error instance, not wrapped
        assert exc_info.value is original_error
        assert str(exc_info.value) == "Database lock timeout"
        # Should NOT log anything for QueryError (it's just re-raised)
        mock_logger.error.assert_not_called()


class TestPipelineStateLocking:
    """Test pipeline state management and locking mechanisms."""

    def test_get_pipeline_state_value(self, pipeline_dao, mock_core):
        """Test retrieving pipeline state value."""
        # GIVEN: State value exists
        mock_core._execute_query.return_value = {"value": "12345"}

        # WHEN: Get state value
        value = pipeline_dao.get_pipeline_state_value("last_run_timestamp")

        # THEN: Should return value
        assert value == "12345"
        mock_core._execute_query.assert_called_once_with(
            "SELECT value FROM pipeline_state WHERE key = %s",
            ("last_run_timestamp",),
            fetch="one",
        )

    def test_get_pipeline_state_value_not_found(self, pipeline_dao, mock_core):
        """Test retrieving non-existent state value."""
        # GIVEN: No value exists
        mock_core._execute_query.return_value = None

        # WHEN: Get non-existent value
        value = pipeline_dao.get_pipeline_state_value("non_existent")

        # THEN: Should return None
        assert value is None

    def test_get_pipeline_state_value_unexpected_error(self, pipeline_dao, mock_core):
        """Test unexpected error in get_pipeline_state_value (lines 711-714)."""
        # GIVEN: Unexpected exception
        mock_core._execute_query.side_effect = MemoryError("Out of memory")

        # WHEN/THEN: Should log and wrap in QueryError
        with patch("helios.database.pipeline.logger") as mock_logger:
            with pytest.raises(QueryError) as exc_info:
                pipeline_dao.get_pipeline_state_value("test_key")

        mock_logger.error.assert_called_once()
        assert mock_logger.error.call_args[1]["exc_info"] is True
        assert "Unexpected error getting pipeline state for key test_key" in str(
            exc_info.value
        )

    def test_set_pipeline_state_value(self, pipeline_dao, mock_core):
        """Test setting pipeline state value."""
        # GIVEN: Key and value
        key = "last_run_timestamp"
        value = "2024-01-01T12:00:00Z"

        # WHEN: Set value
        result = pipeline_dao.set_pipeline_state_value(key, value)

        # THEN: Should return True
        assert result is True
        mock_core._execute_query.assert_called_once()
        query = mock_core._execute_query.call_args[0][0]
        assert "INSERT INTO pipeline_state" in query
        assert "ON CONFLICT (key) DO UPDATE" in query

    def test_set_pipeline_state_value_with_time(self, pipeline_dao, mock_core):
        """Test setting state value with explicit timestamp."""
        # GIVEN: Key, value, and timestamp
        key = "test_key"
        value = "test_value"
        current_time = datetime.now(timezone.utc)

        # WHEN: Set with timestamp
        result = pipeline_dao.set_pipeline_state_value(key, value, current_time)

        # THEN: Should use provided timestamp
        assert result is True
        call_args = mock_core._execute_query.call_args[0][1]
        assert call_args == (key, value, current_time)

    def test_set_pipeline_state_value_naive_datetime(self, pipeline_dao, mock_core):
        """Test setting state with naive datetime (should add UTC)."""
        # GIVEN: Naive datetime
        naive_time = datetime(2024, 1, 1, 12, 0, 0)

        # WHEN: Set with naive datetime
        with patch("helios.database.pipeline.logger") as mock_logger:
            result = pipeline_dao.set_pipeline_state_value("key", "value", naive_time)

        # THEN: Should warn and add timezone
        assert result is True
        mock_logger.warning.assert_called_once()
        call_args = mock_core._execute_query.call_args[0][1]
        assert call_args[2].tzinfo == timezone.utc

    def test_set_pipeline_state_value_query_error(self, pipeline_dao, mock_core):
        """Test QueryError in set_pipeline_state_value (lines 747-748)."""
        # GIVEN: Query will fail with QueryError
        mock_core._execute_query.side_effect = QueryError("Constraint violation")

        # WHEN/THEN: Should log and re-raise
        with patch("helios.database.pipeline.logger") as mock_logger:
            with pytest.raises(QueryError) as exc_info:
                pipeline_dao.set_pipeline_state_value("key", "value")

        mock_logger.error.assert_called_once_with(
            "Failed to set pipeline state for key key: Constraint violation"
        )
        assert "Constraint violation" in str(exc_info.value)

    def test_set_pipeline_state_value_unexpected_error(self, pipeline_dao, mock_core):
        """Test unexpected error in set_pipeline_state_value (lines 749-751)."""
        # GIVEN: Unexpected exception
        mock_core._execute_query.side_effect = UnicodeDecodeError(
            "utf-8", b"", 0, 1, "invalid"
        )

        # WHEN/THEN: Should log with traceback and wrap
        with patch("helios.database.pipeline.logger") as mock_logger:
            with pytest.raises(QueryError) as exc_info:
                pipeline_dao.set_pipeline_state_value("key", "value")

        mock_logger.error.assert_called_once()
        assert mock_logger.error.call_args[1]["exc_info"] is True
        assert "Unexpected error setting pipeline state for key key" in str(
            exc_info.value
        )

    def test_acquire_pipeline_lock_success(self, pipeline_dao, mock_core):
        """Test successful pipeline lock acquisition."""
        # GIVEN: No existing lock
        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_cursor.fetchone.side_effect = [None, None]  # No owner, no time
        mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
        mock_core._get_connection.return_value = mock_conn

        lock_id = "worker_001"
        current_time = datetime.now(timezone.utc)

        # WHEN: Acquire lock
        result = pipeline_dao.acquire_pipeline_lock(lock_id, current_time, 300)

        # THEN: Should acquire successfully
        assert result is True
        mock_conn.commit.assert_called_once()
        mock_core._release_connection.assert_called_once_with(mock_conn)

    def test_acquire_pipeline_lock_already_held(self, pipeline_dao, mock_core):
        """Test lock acquisition when already held by another."""
        # GIVEN: Lock held by another worker
        mock_conn = MagicMock()
        mock_cursor = MagicMock()

        recent_time = datetime.now(timezone.utc) - timedelta(seconds=30)
        mock_cursor.fetchone.side_effect = [
            {"value": "worker_002"},  # Different owner
            {"value": recent_time.isoformat()},  # Recent lock time
        ]
        mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
        mock_core._get_connection.return_value = mock_conn

        # WHEN: Try to acquire
        result = pipeline_dao.acquire_pipeline_lock(
            "worker_001", datetime.now(timezone.utc), 300
        )

        # THEN: Should fail
        assert result is False
        mock_conn.rollback.assert_called_once()

    def test_acquire_pipeline_lock_orphaned(self, pipeline_dao, mock_core):
        """Test acquiring orphaned lock (timed out)."""
        # GIVEN: Old lock that has timed out
        mock_conn = MagicMock()
        mock_cursor = MagicMock()

        old_time = datetime.now(timezone.utc) - timedelta(seconds=400)
        mock_cursor.fetchone.side_effect = [
            {"value": "worker_002"},  # Different owner
            {"value": old_time.isoformat()},  # Old lock time
        ]
        mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
        mock_core._get_connection.return_value = mock_conn

        # WHEN: Acquire orphaned lock
        result = pipeline_dao.acquire_pipeline_lock(
            "worker_001", datetime.now(timezone.utc), 300
        )

        # THEN: Should override and acquire
        assert result is True
        mock_conn.commit.assert_called_once()

    def test_acquire_pipeline_lock_same_owner(self, pipeline_dao, mock_core):
        """Test lock re-acquisition by same owner (should deny)."""
        # GIVEN: Same owner tries to re-acquire
        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_cursor.fetchone.side_effect = [
            {"value": "worker_001"},  # Same owner
            {"value": datetime.now(timezone.utc).isoformat()},
        ]
        mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
        mock_core._get_connection.return_value = mock_conn

        # WHEN: Same owner tries to acquire
        result = pipeline_dao.acquire_pipeline_lock(
            "worker_001", datetime.now(timezone.utc), 300
        )

        # THEN: Should deny
        assert result is False
        mock_conn.rollback.assert_called_once()

    def test_acquire_pipeline_lock_naive_datetime(self, pipeline_dao, mock_core):
        """Test lock acquisition with naive datetime (should raise)."""
        # GIVEN: Naive datetime
        naive_time = datetime(2024, 1, 1, 12, 0, 0)

        # WHEN/THEN: Should raise ValueError
        with pytest.raises(ValueError) as exc_info:
            pipeline_dao.acquire_pipeline_lock("worker_001", naive_time, 300)

        assert "timezone-aware" in str(exc_info.value)

    def test_release_pipeline_lock_success(self, pipeline_dao, mock_core):
        """Test successful lock release."""
        # GIVEN: Lock held by requester
        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_cursor.fetchone.return_value = {"value": "worker_001"}
        mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
        mock_core._get_connection.return_value = mock_conn

        # WHEN: Release lock
        result = pipeline_dao.release_pipeline_lock("worker_001")

        # THEN: Should release successfully
        assert result is True
        mock_conn.commit.assert_called_once()
        # Verify lock was set to None
        assert mock_cursor.execute.call_count >= 2  # SELECT and UPDATE calls

    def test_release_pipeline_lock_not_owner(self, pipeline_dao, mock_core):
        """Test releasing lock when not the owner."""
        # GIVEN: Lock held by different worker
        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_cursor.fetchone.return_value = {"value": "worker_002"}
        mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
        mock_core._get_connection.return_value = mock_conn

        # WHEN: Try to release
        result = pipeline_dao.release_pipeline_lock("worker_001")

        # THEN: Should fail
        assert result is False
        mock_conn.rollback.assert_called_once()

    def test_release_pipeline_lock_no_lock(self, pipeline_dao, mock_core):
        """Test releasing when no lock exists."""
        # GIVEN: No lock exists
        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_cursor.fetchone.return_value = None
        mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
        mock_core._get_connection.return_value = mock_conn

        # WHEN: Release non-existent lock
        result = pipeline_dao.release_pipeline_lock("worker_001")

        # THEN: Should return True (idempotent)
        assert result is True
        mock_conn.commit.assert_called_once()

    def test_release_pipeline_lock_unexpected_error_with_logging(
        self, pipeline_dao, mock_core
    ):
        """Test unexpected error with logging in release_pipeline_lock (lines 864-866)."""
        # GIVEN: Connection that will raise unexpected error
        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_cursor.fetchone.side_effect = IndexError("List index out of range")
        mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
        mock_core._get_connection.return_value = mock_conn

        # WHEN/THEN: Should log with traceback and wrap
        with patch("helios.database.pipeline.logger") as mock_logger:
            with pytest.raises(QueryError) as exc_info:
                pipeline_dao.release_pipeline_lock("worker_001")

        mock_logger.error.assert_called_once()
        assert mock_logger.error.call_args[1]["exc_info"] is True
        assert "Unexpected error during lock release for 'worker_001'" in str(
            exc_info.value
        )
        mock_conn.rollback.assert_called_once()


class TestUsageMonitoring:
    """Test API usage monitoring operations."""

    def test_store_api_usage_snapshot(self, pipeline_dao, mock_core):
        """Test storing API usage snapshot."""
        # GIVEN: Usage metrics
        remaining_cus = 500000
        burn_rate = 250000.5

        # WHEN: Store snapshot
        pipeline_dao.store_api_usage_snapshot(remaining_cus, burn_rate)

        # THEN: Should execute insert
        mock_core._execute_query.assert_called_once()
        query = mock_core._execute_query.call_args[0][0]
        assert "INSERT INTO api_usage_snapshots" in query
        assert mock_core._execute_query.call_args[0][1] == (remaining_cus, burn_rate)

    def test_store_api_usage_snapshot_no_burn_rate(self, pipeline_dao, mock_core):
        """Test storing snapshot without burn rate."""
        # GIVEN: Only remaining CUs
        # WHEN: Store without burn rate
        pipeline_dao.store_api_usage_snapshot(300000)

        # THEN: Should pass None for burn rate
        assert mock_core._execute_query.call_args[0][1] == (300000, None)

    def test_get_recent_usage_snapshots(self, pipeline_dao, mock_core):
        """Test retrieving recent usage snapshots."""
        # GIVEN: Mock snapshots
        mock_snapshots = [
            {
                "ts": datetime.now(timezone.utc),
                "remaining_cus": 500000,
                "burn_rate_hph": 250000.0,
            },
            {
                "ts": datetime.now(timezone.utc) - timedelta(hours=1),
                "remaining_cus": 750000,
                "burn_rate_hph": 240000.0,
            },
        ]
        mock_core._execute_query.return_value = mock_snapshots

        # WHEN: Get recent snapshots
        snapshots = pipeline_dao.get_recent_usage_snapshots(hours=6)

        # THEN: Should return snapshots
        assert snapshots == mock_snapshots
        query = mock_core._execute_query.call_args[0][0]
        assert "WHERE ts > NOW() - INTERVAL %s" in query
        assert mock_core._execute_query.call_args[0][1] == ("6 hours",)

    def test_acquire_pipeline_lock_concurrent_race_condition(
        self, pipeline_dao, mock_core
    ):
        """Test concurrent lock acquisition attempts to prevent race conditions."""
        # GIVEN: Two workers trying to acquire lock simultaneously
        mock_conn1 = MagicMock()
        mock_conn2 = MagicMock()
        mock_cursor1 = MagicMock()
        mock_cursor2 = MagicMock()

        # Simulate both workers reading no lock initially
        mock_cursor1.fetchone.side_effect = [None, None]
        mock_cursor2.fetchone.side_effect = [None, None]

        mock_conn1.cursor.return_value.__enter__.return_value = mock_cursor1
        mock_conn2.cursor.return_value.__enter__.return_value = mock_cursor2

        # First call gets conn1, second gets conn2
        mock_core._get_connection.side_effect = [mock_conn1, mock_conn2]

        current_time = datetime.now(timezone.utc)

        # WHEN: Both workers try to acquire
        result1 = pipeline_dao.acquire_pipeline_lock("worker_001", current_time, 300)

        # Simulate first worker already acquired when second checks
        mock_cursor2.fetchone.side_effect = [
            {"value": "worker_001"},
            {"value": current_time.isoformat()},
        ]
        result2 = pipeline_dao.acquire_pipeline_lock("worker_002", current_time, 300)

        # THEN: Only one should succeed
        assert result1 is True
        assert result2 is False
        mock_conn1.commit.assert_called_once()
        mock_conn2.rollback.assert_called_once()

    def test_acquire_lock_corrupted_datetime_recovery(self, pipeline_dao, mock_core):
        """Test recovery from corrupted lock time in database."""
        # GIVEN: Lock with multiple types of corrupted datetime
        test_cases = [
            "not-a-date",
            "2024-13-45T99:99:99",  # Invalid date components
            "",  # Empty string
            "null",  # String 'null'
            "2024-01-01",  # Missing time component
        ]

        for corrupted_time in test_cases:
            mock_conn = MagicMock()
            mock_cursor = MagicMock()
            # Reset side_effect for each iteration
            mock_cursor.fetchone = MagicMock(
                side_effect=[{"value": "worker_old"}, {"value": corrupted_time}]
            )
            mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
            mock_core._get_connection.return_value = mock_conn

            # WHEN: Try to acquire with corrupted lock time
            with patch("helios.database.pipeline.logger") as mock_logger:
                result = pipeline_dao.acquire_pipeline_lock(
                    "worker_new", datetime.now(timezone.utc), 300
                )

            # THEN: Should treat as orphaned and override
            assert (
                result is True
            ), f"Failed to override corrupted lock: {corrupted_time}"
            mock_logger.warning.assert_called()
            # Check that warning was logged (either parse error or orphaned lock)
            warning_msg = mock_logger.warning.call_args[0][0]
            assert (
                "Could not parse lock time string" in warning_msg
                or "Orphaned lock found" in warning_msg
            ), f"Unexpected warning for {corrupted_time}: {warning_msg}"
            mock_conn.commit.assert_called_once()

    def test_release_lock_database_error_handling(self, pipeline_dao, mock_core):
        """Test database errors during lock release are handled properly."""
        # GIVEN: Database connection that will fail during release
        mock_conn = MagicMock()
        mock_cursor = MagicMock()

        # Simulate database error during UPDATE
        mock_cursor.execute.side_effect = psycopg2.OperationalError("Connection lost")
        mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
        mock_core._get_connection.return_value = mock_conn

        # WHEN/THEN: Should raise QueryError with proper cleanup
        with pytest.raises(QueryError) as exc_info:
            pipeline_dao.release_pipeline_lock("worker_001")

        assert "Database error during lock release" in str(exc_info.value)
        mock_conn.rollback.assert_called_once()
        mock_core._release_connection.assert_called_once_with(mock_conn)

    def test_get_recent_usage_snapshots_empty(self, pipeline_dao, mock_core):
        """Test getting snapshots when none exist."""
        # GIVEN: No snapshots
        mock_core._execute_query.return_value = None

        # WHEN: Get snapshots
        snapshots = pipeline_dao.get_recent_usage_snapshots()

        # THEN: Should return empty list
        assert snapshots == []


class TestStateFloorOverride:
    """Test state floor override methods (FEAT-103)."""

    @pytest.mark.asyncio
    async def test_get_pipeline_boost_flag_active(self, pipeline_dao, mock_core):
        """Test getting active boost flag."""
        # GIVEN: Active boost flag
        future_time = datetime.now(timezone.utc) + timedelta(hours=1)
        mock_core._execute_query_async.return_value = {"value": future_time.isoformat()}

        # WHEN: Check boost flag
        result = await pipeline_dao.get_pipeline_boost_flag("Pool123")

        # THEN: Should return expiry time
        assert result == future_time
        mock_core._execute_query_async.assert_called_once()
        call_args = mock_core._execute_query_async.call_args
        assert call_args[0][1] == ("boost:Pool123",)

    @pytest.mark.asyncio
    async def test_get_pipeline_boost_flag_expired(self, pipeline_dao, mock_core):
        """Test getting expired boost flag."""
        # GIVEN: Expired boost flag
        past_time = datetime.now(timezone.utc) - timedelta(hours=1)
        mock_core._execute_query_async.return_value = {"value": past_time.isoformat()}

        # WHEN: Check expired boost
        result = await pipeline_dao.get_pipeline_boost_flag("Pool123")

        # THEN: Should return None
        assert result is None

    @pytest.mark.asyncio
    async def test_get_pipeline_boost_flag_not_found(self, pipeline_dao, mock_core):
        """Test getting non-existent boost flag."""
        # GIVEN: No boost flag
        mock_core._execute_query_async.return_value = None

        # WHEN: Check non-existent boost
        result = await pipeline_dao.get_pipeline_boost_flag("Pool123")

        # THEN: Should return None
        assert result is None

    @pytest.mark.asyncio
    async def test_get_all_active_boosts(self, pipeline_dao, mock_core):
        """Test getting all active boost flags."""
        # GIVEN: Multiple boost flags (some expired)
        now = datetime.now(timezone.utc)
        future1 = now + timedelta(hours=1)
        future2 = now + timedelta(hours=2)
        past = now - timedelta(hours=1)

        mock_results = [
            {"key": "boost:Pool1", "value": future1.isoformat()},
            {"key": "boost:Pool2", "value": future2.isoformat()},
            {"key": "boost:Pool3", "value": past.isoformat()},  # Expired
            {"key": "boost:Pool4", "value": "invalid_date"},  # Invalid
        ]
        mock_core._execute_query_async.return_value = mock_results

        # WHEN: Get all active boosts
        with patch("helios.database.pipeline.datetime") as mock_datetime:
            mock_datetime.now.return_value = now
            mock_datetime.fromisoformat = datetime.fromisoformat
            active_boosts = await pipeline_dao.get_all_active_boosts()

        # THEN: Should return only active boosts
        assert len(active_boosts) == 2
        assert "Pool1" in active_boosts
        assert "Pool2" in active_boosts
        assert active_boosts["Pool1"] == future1
        assert active_boosts["Pool2"] == future2

    @pytest.mark.asyncio
    async def test_get_all_active_boosts_empty(self, pipeline_dao, mock_core):
        """Test getting active boosts when none exist."""
        # GIVEN: No boost flags
        mock_core._execute_query_async.return_value = []

        # WHEN: Get all boosts
        active_boosts = await pipeline_dao.get_all_active_boosts()

        # THEN: Should return empty dict
        assert active_boosts == {}


class TestErrorHandling:
    """Test error handling across all methods."""

    def test_store_token_unexpected_error(
        self, pipeline_dao, mock_core, pipeline_token_data
    ):
        """Test handling of unexpected errors in store_token."""
        # GIVEN: Unexpected exception
        mock_core._execute_query.side_effect = Exception("Unexpected!")

        # WHEN/THEN: Should wrap in QueryError
        with pytest.raises(QueryError) as exc_info:
            pipeline_dao.store_token(pipeline_token_data)

        assert "Unexpected error storing token" in str(exc_info.value)

    def test_store_pool_unexpected_error(
        self, pipeline_dao, mock_core, pipeline_pool_data
    ):
        """Test handling of unexpected errors in store_pool."""
        # GIVEN: Unexpected exception
        mock_core._execute_query.side_effect = Exception("Unexpected!")

        # WHEN/THEN: Should wrap in QueryError
        with pytest.raises(QueryError) as exc_info:
            pipeline_dao.store_pool(pipeline_pool_data)

        assert "Unexpected error storing pool" in str(exc_info.value)

    def test_pipeline_lock_database_error(self, pipeline_dao, mock_core):
        """Test database error during lock acquisition."""
        # GIVEN: Database error
        mock_conn = MagicMock()
        mock_conn.cursor.side_effect = psycopg2.Error("Connection lost")
        mock_core._get_connection.return_value = mock_conn

        # WHEN/THEN: Should raise QueryError
        with pytest.raises(QueryError) as exc_info:
            pipeline_dao.acquire_pipeline_lock(
                "worker", datetime.now(timezone.utc), 300
            )

        assert "Database error during lock acquisition" in str(exc_info.value)

    def test_get_pool_by_address_unexpected_error(self, pipeline_dao, mock_core):
        """Test unexpected error in get_pool_by_address."""
        # GIVEN: Unexpected exception
        mock_core._execute_query.side_effect = Exception("Network error")

        # WHEN/THEN: Should wrap in QueryError
        with pytest.raises(QueryError) as exc_info:
            pipeline_dao.get_pool_by_address("Pool123")

        assert "Unexpected error getting pool by address" in str(exc_info.value)


class TestEdgeCases:
    """Test edge cases and boundary conditions."""

    def test_store_tokens_bulk_with_none_metadata(self, pipeline_dao, mock_core):
        """Test bulk token storage with None metadata values."""
        # GIVEN: Tokens with various None fields
        tokens = [
            {
                "address": "Token1",
                "name": None,
                "symbol": "TK1",
                "decimals": 9,
                "metadata": None,
                "metadata_uri": None,
                "mint_authority": None,
                "freeze_authority": None,
            }
        ]
        mock_core._execute_bulk_upsert_with_results.return_value = [
            {
                "address": "Token1",
                "old_mint_authority": None,
                "new_mint_authority": None,
                "old_freeze_authority": None,
                "new_freeze_authority": None,
                "inserted": True,
                "current_run_timestamp": datetime.now(timezone.utc),
            }
        ]

        # WHEN: Store with None values
        result = pipeline_dao.store_tokens_bulk(tokens)

        # THEN: Should handle None values correctly
        assert result == 1
        # No authority events should be created for None->None
        mock_core._execute_bulk_insert_optimized.assert_not_called()

    def test_update_pool_status_with_condition_empty_condition(
        self, pipeline_dao, mock_core
    ):
        """Test conditional update with empty additional condition."""
        # GIVEN: Empty additional condition
        mock_core._execute_query.return_value = 1

        # WHEN: Update with empty condition
        result = pipeline_dao.update_pool_status_with_condition(
            "Pool123", "COOLDOWN", "ACTIVE", ""
        )

        # THEN: Should work without additional condition
        assert result is True
        query = mock_core._execute_query.call_args[0][0]
        assert "WHERE pool_address = %s AND status = %s" in query
        # Should not have the potentially_established condition
        assert "potentially_established" not in query

    def test_store_token_timeseries_large_batch(self, pipeline_dao, mock_core):
        """Test time-series storage with large batch."""
        # GIVEN: Large batch of time-series data
        large_batch = [
            {
                "token_address": f"Token{i}",
                "timestamp": datetime.now(timezone.utc),
                "price": Decimal(str(i * 0.1)),
                "holder_count": i * 10,
                "volume_24h": Decimal(str(i * 1000)),
                "market_cap": Decimal(str(i * 10000)),
                "price_change_24h": Decimal(str(i * 0.5)),
                "supply": i * 100000,
            }
            for i in range(200)
        ]

        # WHEN: Store large batch
        result = pipeline_dao.store_token_timeseries_batch(large_batch)

        # THEN: Should handle large batch
        assert result is True
        mock_core._execute_bulk_insert_optimized.assert_called_once()
        call_kwargs = mock_core._execute_bulk_insert_optimized.call_args[1]
        assert len(call_kwargs["data_list"]) == 200

    def test_acquire_lock_with_invalid_time_string(self, pipeline_dao, mock_core):
        """Test lock acquisition with unparseable time string."""
        # GIVEN: Invalid time string in database
        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_cursor.fetchone.side_effect = [
            {"value": "worker_old"},
            {"value": "not-a-valid-datetime"},  # Invalid format
        ]
        mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
        mock_core._get_connection.return_value = mock_conn

        # WHEN: Try to acquire (should treat as orphaned)
        with patch("helios.database.pipeline.logger") as mock_logger:
            result = pipeline_dao.acquire_pipeline_lock(
                "worker_new", datetime.now(timezone.utc), 300
            )

        # THEN: Should override invalid lock
        assert result is True
        mock_logger.warning.assert_called()
        assert "Could not parse lock time string" in mock_logger.warning.call_args[0][0]
