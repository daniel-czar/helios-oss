# tests/database/test_database_trading.py

"""
Unit tests for helios/database/trading.py - Trading Service data access layer.
Tests all database operations for trade execution and position management.
"""

import pytest
from unittest.mock import MagicMock, AsyncMock
from decimal import Decimal
from datetime import datetime, timedelta, timezone
import psycopg2
from psycopg2 import errors as psycopg2_errors
from psycopg2.extras import Json

from helios.database.trading import TradingDataAccess
from helios.database.core import DbCore
from helios.database.exceptions import QueryError
from helios.constants import ORACLE_COMMITTEE_POOLS, USDC_MINT_ADDRESS
from helios.constants import USD1_MINT_ADDRESS, WSOL_MINT_ADDRESS
from helios.pricing.sol_usd_committee import SolUsdCommitteeSnapshot
from helios.trading.result_types import (
    PositionCreateFailed,
    PositionCreated,
    PositionExists,
)

try:
    UNIQUE_VIOLATION_ERROR = psycopg2_errors.UniqueViolation
except AttributeError:
    # Defensive: under some environments (notably when running with coverage plugins),
    # psycopg2 may not inject SQLSTATE exception classes into psycopg2.errors.
    # Fall back to a compatible IntegrityError subclass so DAL exception handling
    # and tests remain deterministic.
    class UNIQUE_VIOLATION_ERROR(psycopg2.IntegrityError):
        pass

    setattr(psycopg2_errors, "UniqueViolation", UNIQUE_VIOLATION_ERROR)
    if hasattr(psycopg2, "errors"):
        setattr(psycopg2.errors, "UniqueViolation", UNIQUE_VIOLATION_ERROR)


@pytest.fixture
def mock_core():
    """Mock DbCore instance with proper spec."""
    core = MagicMock(spec=DbCore)
    core._execute_query_async = AsyncMock()
    return core


@pytest.fixture
def trading_db(mock_core):
    """Create TradingDataAccess instance with mocked core."""
    return TradingDataAccess(core=mock_core)


class TestJsonSanitize:
    """Test JSON sanitization helper."""

    def test_sanitize_dict(self):
        """Test sanitizing a regular dict."""
        # GIVEN: A regular dict
        data = {"key": "value", "number": 123}

        # WHEN: Sanitizing
        result = TradingDataAccess._json_sanitize(data)

        # THEN: Returns the same dict
        assert result == data

    def test_sanitize_pydantic_model(self):
        """Test sanitizing a Pydantic-like model."""
        # GIVEN: A mock Pydantic model
        mock_model = MagicMock()
        mock_model.model_dump.return_value = {"field": "value"}

        # WHEN: Sanitizing
        result = TradingDataAccess._json_sanitize(mock_model)

        # THEN: Returns the model_dump result
        assert result == {"field": "value"}
        mock_model.model_dump.assert_called_once()

    def test_sanitize_object_with_dict(self):
        """Test sanitizing an object with dict() method."""
        # GIVEN: An object with dict() method
        mock_obj = MagicMock()
        mock_obj.dict.return_value = {"attr": "data"}
        del mock_obj.model_dump  # Ensure model_dump doesn't exist

        # WHEN: Sanitizing
        result = TradingDataAccess._json_sanitize(mock_obj)

        # THEN: Returns the dict() result
        assert result == {"attr": "data"}

    def test_sanitize_none_on_error(self):
        """Test sanitization returns None on error."""

        # GIVEN: An object that causes JSON error
        class BadObject:
            def __init__(self):
                self.circular_ref = self

        # WHEN: Sanitizing a problematic object
        result = TradingDataAccess._json_sanitize(BadObject())

        # THEN: Returns None
        assert result is None


class TestLiquidityOperations:
    """Test liquidity-related database operations."""

    @pytest.mark.asyncio
    async def test_get_pool_liquidity_age_seconds_exists(self, trading_db, mock_core):
        """Test getting liquidity age when data exists."""
        # GIVEN: A pool with liquidity data
        pool_address = "test_pool_123"
        mock_core._execute_query_async.return_value = {"age_seconds": "300.5"}

        # WHEN: Getting liquidity age
        result = await trading_db.get_pool_liquidity_age_seconds(pool_address)

        # THEN: Returns age as Decimal
        assert result == Decimal("300.5")
        mock_core._execute_query_async.assert_called_once()
        call_args = mock_core._execute_query_async.call_args
        assert pool_address in call_args[0][1]

    @pytest.mark.asyncio
    async def test_get_pool_liquidity_age_seconds_no_data(self, trading_db, mock_core):
        """Test getting liquidity age when no data exists."""
        # GIVEN: A pool with no liquidity data
        mock_core._execute_query_async.return_value = {"age_seconds": None}

        # WHEN: Getting liquidity age
        result = await trading_db.get_pool_liquidity_age_seconds("unknown_pool")

        # THEN: Returns None
        assert result is None

    @pytest.mark.asyncio
    async def test_get_latest_liquidity_success(self, trading_db, mock_core):
        """Test successful liquidity retrieval."""
        # GIVEN: Pool with liquidity data
        mock_core._execute_query_async.return_value = {"liquidity_usd": "15000.75"}

        # WHEN: Getting latest liquidity
        result = await trading_db.get_latest_liquidity("pool_456")

        # THEN: Returns Decimal value
        assert result == Decimal("15000.75")

    @pytest.mark.asyncio
    async def test_get_latest_liquidity_with_timestamp(self, trading_db, mock_core):
        """Test getting liquidity with timestamp."""
        # GIVEN: A pool with liquidity data
        test_time = datetime.now()
        mock_core._execute_query_async.return_value = {
            "liquidity_usd": "10000.50",
            "timestamp": test_time,
        }

        # WHEN: Getting liquidity with timestamp
        result = await trading_db.get_latest_liquidity_with_timestamp("pool_123")

        # THEN: Returns dict with Decimal liquidity and timestamp
        assert result == {"liquidity_usd": Decimal("10000.50"), "timestamp": test_time}

    @pytest.mark.asyncio
    async def test_get_latest_liquidity_with_timestamp_none(
        self, trading_db, mock_core
    ):
        """Test getting liquidity when pool doesn't exist."""
        # GIVEN: No liquidity data
        mock_core._execute_query_async.return_value = None

        # WHEN: Getting liquidity
        result = await trading_db.get_latest_liquidity_with_timestamp("unknown")

        # THEN: Returns None
        assert result is None

    @pytest.mark.asyncio
    async def test_get_latest_liquidity_error_handling(self, trading_db, mock_core):
        """Test error handling in liquidity queries."""
        # GIVEN: Database error
        mock_core._execute_query_async.side_effect = Exception("DB Error")

        # WHEN/THEN: Should raise QueryError
        with pytest.raises(QueryError) as exc_info:
            await trading_db.get_latest_liquidity("pool_123")

        assert "Failed to get latest liquidity" in str(exc_info.value)


class TestPositionManagement:
    """Test position management operations."""

    @pytest.mark.asyncio
    async def test_insert_open_position_success(self, trading_db, mock_core):
        """Test successful position insertion."""
        # GIVEN: Position data
        position_data = {
            "pool_address": "pool_123",
            "token_mint_address": "token_456",
            "tx_sig_entry": "tx_789",
            "entry_price_usd": Decimal("1.5"),
            "entry_qty": Decimal("100"),
            "settlement_mint": USDC_MINT_ADDRESS,
        }
        mock_core._execute_query_async.return_value = {"id": 42}

        # WHEN: Inserting position
        result = await trading_db.insert_open_position(**position_data)

        # THEN: Returns position ID
        assert result == PositionCreated(position_id=42)
        call_args = mock_core._execute_query_async.call_args
        assert "INSERT INTO open_positions" in call_args[0][0]
        # Check the params kwarg instead of positional args
        assert call_args[1]["params"] == (
            "pool_123",
            "token_456",
            "tx_789",
            Decimal("1.5"),
            Decimal("100"),
            USDC_MINT_ADDRESS,
            None,
            Decimal("4.0"),
            6,
        )

    @pytest.mark.asyncio
    async def test_insert_open_position_duplicate(self, trading_db, mock_core):
        """Test handling duplicate position insertion."""
        # GIVEN: Duplicate tx_sig
        mock_core._execute_query_async.side_effect = UNIQUE_VIOLATION_ERROR("duplicate")

        # WHEN: Inserting duplicate position
        result = await trading_db.insert_open_position(
            "pool",
            "token",
            "tx_duplicate",
            Decimal("1"),
            Decimal("1"),
            USDC_MINT_ADDRESS,
        )

        # THEN: Returns explicit active-position conflict result
        assert result == PositionExists(
            code="active_position_conflict",
            message=(
                "Could not insert open position for pool pool due to active "
                "position conflict"
            ),
        )

    @pytest.mark.asyncio
    async def test_update_position_enrichment(self, trading_db, mock_core):
        """Test updating position with enrichment data."""
        # GIVEN: Enrichment data
        mock_core._execute_query_async.return_value = 1  # rowcount

        # WHEN: Updating position
        result = await trading_db.update_position_enrichment(
            position_id=10, exit_bucket=3, target_multiple=Decimal("2.5")
        )

        # THEN: Returns True
        assert result is True
        call_args = mock_core._execute_query_async.call_args
        assert call_args[0][1] == (3, Decimal("2.5"), 10)

    @pytest.mark.asyncio
    async def test_update_position_status(self, trading_db, mock_core):
        """Test updating position status."""
        # GIVEN: Status update
        mock_core._execute_query_async.return_value = 1

        # WHEN: Updating status
        result = await trading_db.update_position_status(5, "SOLD")

        # THEN: Updates status and closed_ts
        assert result is True
        call_args = mock_core._execute_query_async.call_args
        assert "closed_ts = CASE WHEN" in call_args[0][0]
        assert call_args[0][1] == ("SOLD", "SOLD", 5)

    @pytest.mark.asyncio
    async def test_get_positions_by_status(self, trading_db, mock_core):
        """Test getting positions by status."""
        # GIVEN: Multiple positions
        mock_positions = [{"id": 1, "status": "OPEN"}, {"id": 2, "status": "OPEN"}]
        mock_core._execute_query_async.return_value = mock_positions

        # WHEN: Getting open positions
        result = await trading_db.get_positions_by_status(["OPEN"], limit=50)

        # THEN: Returns positions
        assert result == mock_positions
        call_args = mock_core._execute_query_async.call_args
        assert call_args[0][1] == (["OPEN"], 50)

    @pytest.mark.asyncio
    async def test_get_and_lock_monitor_candidates(self, trading_db):
        """Test getting and locking positions for monitoring."""
        # GIVEN: Mock session with monitor candidates
        mock_session = AsyncMock()
        mock_results = [
            {"id": 1, "status": "OPEN", "target_multiple": "2.5"},
            {"id": 2, "status": "OPEN", "target_multiple": "3.0"},
        ]
        mock_session.fetchall = AsyncMock(return_value=mock_results)

        # WHEN: Getting monitor candidates
        result = await trading_db.get_and_lock_monitor_candidates(
            mock_session, limit=10
        )

        # THEN: Returns locked positions
        assert len(result) == 2
        assert result[0]["target_multiple"] == "2.5"
        # Verify FOR UPDATE SKIP LOCKED was used
        mock_session.execute.assert_called_once()
        call_args = mock_session.execute.call_args
        assert "FOR UPDATE SKIP LOCKED" in call_args[0][0]

    @pytest.mark.asyncio
    async def test_get_and_lock_monitor_candidates_includes_timeout_only_positions(
        self, trading_db
    ):
        """Positions with NULL target_multiple but a max_hold_hours timeout
        must remain reachable for the time-based exit rule (regression
        guard against the prior ``AND target_multiple IS NOT NULL`` filter
        that made timeout-only positions invisible to the monitor).
        """
        mock_session = AsyncMock()
        mock_session.fetchall = AsyncMock(return_value=[])

        await trading_db.get_and_lock_monitor_candidates(mock_session, limit=10)

        sql = mock_session.execute.call_args[0][0]
        assert (
            "target_multiple IS NOT NULL OR max_hold_hours IS NOT NULL" in sql
        ), f"monitor query must include timeout-only positions: {sql!r}"
        assert "FOR UPDATE SKIP LOCKED" in sql


class TestPredictionQueueOperations:
    """Test prediction queue management."""

    @pytest.mark.asyncio
    async def test_get_and_lock_unprocessed_predictions(self, trading_db, mock_core):
        """Test getting and locking predictions with worker claim."""
        # GIVEN: Mock session with predictions
        mock_session = AsyncMock()
        mock_session.fetchall.return_value = [
            {"pool_address": "pool1", "buy_probability": "0.8"},
            {"pool_address": "pool2", "buy_probability": "0.9"},
        ]
        mock_core._execute_query_async.return_value = [{"column_name": "quote_mint"}]
        worker_id = "worker_001"

        # WHEN: Getting predictions
        result = await trading_db.get_and_lock_unprocessed_predictions(
            mock_session, limit=10, worker_id=worker_id
        )

        # THEN: Locks and marks as in-flight
        assert len(result) == 2
        assert mock_session.execute.call_count == 2  # SELECT + UPDATE
        select_call = mock_session.execute.call_args_list[0]
        assert "p.quote_mint AS quote_mint" in select_call[0][0]
        assert "token2_address AS quote_mint" not in select_call[0][0]
        assert "po.queue_disposition = 'trading_claimable'" in select_call[0][0]
        assert "po.*" not in select_call[0][0]
        assert "po.exit_policy_id" in select_call[0][0]
        assert "po.exit_target_multiple" in select_call[0][0]
        assert "po.exit_max_hold_seconds" in select_call[0][0]
        assert "decision_trace" not in select_call[0][0]
        assert "sidecar_provenance" not in select_call[0][0]

        # Verify claim update
        update_call = mock_session.execute.call_args_list[1]
        assert "UPDATE predictions_outbox" in update_call[0][0]
        assert "in_flight = TRUE" in update_call[0][0]
        assert worker_id in update_call[0][1]

    @pytest.mark.asyncio
    async def test_get_and_lock_unprocessed_predictions_falls_back_to_token2_quote(
        self, trading_db, mock_core
    ):
        """Current-schema pools should still claim predictions after quote_mint drift."""
        mock_session = AsyncMock()
        mock_session.fetchall.return_value = [
            {"pool_address": "pool1", "buy_probability": "0.8"}
        ]
        mock_core._execute_query_async.return_value = [
            {"column_name": "token2_address"}
        ]

        result = await trading_db.get_and_lock_unprocessed_predictions(
            mock_session, limit=10, worker_id="worker_001"
        )

        assert len(result) == 1
        assert mock_session.execute.call_count == 2
        select_call = mock_session.execute.call_args_list[0]
        assert "p.token2_address AS quote_mint" in select_call[0][0]
        assert "po.queue_disposition = 'trading_claimable'" in select_call[0][0]

    @pytest.mark.asyncio
    async def test_get_and_lock_unprocessed_predictions_excludes_audit_only_rows(
        self, trading_db, mock_core
    ) -> None:
        """Trading claims are explicitly narrowed to claimable queue rows."""
        mock_session = AsyncMock()
        mock_session.fetchall.return_value = []
        mock_core._execute_query_async.return_value = [
            {"column_name": "token2_address"}
        ]

        result = await trading_db.get_and_lock_unprocessed_predictions(
            mock_session, limit=10, worker_id="worker_001"
        )

        assert result == []
        select_call = mock_session.execute.call_args_list[0]
        assert "po.queue_disposition = 'trading_claimable'" in select_call[0][0]
        assert select_call[0][1] == (10,)

    @pytest.mark.asyncio
    async def test_get_and_lock_unprocessed_predictions_prefers_settlement_mint(
        self, trading_db, mock_core
    ) -> None:
        """Reversed-orientation pools should claim the settlement side as quote_mint."""
        mock_session = AsyncMock()
        mock_session.fetchall.return_value = [
            {"pool_address": "pool1", "buy_probability": "0.8"}
        ]
        mock_core._execute_query_async.return_value = [
            {"column_name": "token1_address"},
            {"column_name": "token2_address"},
            {"column_name": "settlement_mint"},
            {"column_name": "quote_mint"},
        ]

        result = await trading_db.get_and_lock_unprocessed_predictions(
            mock_session, limit=10, worker_id="worker_001"
        )

        assert len(result) == 1
        assert mock_session.execute.call_count == 2
        select_call = mock_session.execute.call_args_list[0]
        assert "COALESCE(p.settlement_mint, p.quote_mint" in select_call[0][0]
        assert (
            "WHEN po.main_token_address = p.token2_address THEN p.token1_address"
            in select_call[0][0]
        )

    @pytest.mark.asyncio
    async def test_persist_capital_reservation(self, trading_db):
        """Test persisting capital reservation."""
        # GIVEN: Reservation data
        mock_session = AsyncMock()

        # WHEN: Persisting reservation
        await trading_db.persist_capital_reservation(
            mock_session, "pool_123", Decimal("500.00")
        )

        # THEN: Updates reserved amount
        mock_session.execute.assert_called_once()
        call_args = mock_session.execute.call_args
        assert "reserved_amount_usd" in call_args[0][0]
        assert call_args[0][1] == (Decimal("500.00"), "pool_123")

    @pytest.mark.asyncio
    async def test_clear_claims_and_mark_processed(self, trading_db):
        """Test clearing claims and marking as processed."""
        # GIVEN: Pool addresses to clear
        mock_session = AsyncMock()
        pools = ["pool1", "pool2"]

        # WHEN: Clearing claims
        await trading_db.clear_claims_and_mark_processed(mock_session, pools)

        # THEN: Updates all flags correctly
        call_args = mock_session.execute.call_args
        assert "processed = TRUE" in call_args[0][0]
        assert "in_flight = FALSE" in call_args[0][0]
        assert "claimed_by = NULL" in call_args[0][0]
        assert call_args[0][1] == (pools,)

    @pytest.mark.asyncio
    async def test_clear_claims_empty_list(self, trading_db):
        """Test clearing claims with empty list."""
        # GIVEN: Empty pool list
        mock_session = AsyncMock()

        # WHEN: Clearing empty list
        await trading_db.clear_claims_and_mark_processed(mock_session, [])

        # THEN: No database call made
        mock_session.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_get_stale_claims(self, trading_db, mock_core):
        """Test finding stale claims."""
        # GIVEN: Stale claims exist
        stale_claims = [
            {"pool_address": "pool1", "reserved_amount_usd": "100.00"},
            {"pool_address": "pool2", "reserved_amount_usd": "200.00"},
        ]
        mock_core._execute_query_async.return_value = stale_claims

        # WHEN: Getting stale claims
        result = await trading_db.get_stale_claims(timeout_minutes=5)

        # THEN: Returns stale claims
        assert result == stale_claims
        call_args = mock_core._execute_query_async.call_args
        assert "claimed_at < NOW() - INTERVAL" in call_args[0][0]
        assert "exit_policy_id" in call_args[0][0]
        assert "exit_target_multiple" in call_args[0][0]
        assert "exit_max_hold_seconds" in call_args[0][0]
        assert call_args[0][1] == (5,)

    @pytest.mark.asyncio
    async def test_clear_stale_claim_with_refund(self, trading_db):
        """Test clearing stale claim with reserved amount."""
        # GIVEN: Stale claim with reserved capital
        mock_session = AsyncMock()
        mock_session.fetchone.return_value = {"reserved_amount_usd": "150.75"}

        # WHEN: Clearing stale claim
        result = await trading_db.clear_stale_claim(mock_session, "pool_stale")

        # THEN: Returns reserved amount for refund
        assert result == Decimal("150.75")
        call_args = mock_session.execute.call_args
        assert "WITH existing_claim AS" in call_args[0][0]
        assert "FOR UPDATE" in call_args[0][0]
        assert "skipped = TRUE" in call_args[0][0]
        assert (
            "SELECT existing_claim.reserved_amount_usd AS reserved_amount_usd"
            in call_args[0][0]
        )
        assert call_args[0][1] == ("pool_stale", "pool_stale")

    @pytest.mark.asyncio
    async def test_mark_predictions_processed_with_data(self, trading_db):
        """Test marking multiple predictions as processed."""
        # GIVEN: List of prediction IDs
        mock_session = AsyncMock()
        prediction_ids = [1, 2, 3, 4, 5]

        # WHEN: Marking as processed
        await trading_db.mark_predictions_processed(mock_session, prediction_ids)

        # THEN: Updates all IDs
        mock_session.execute.assert_called_once()
        call_args = mock_session.execute.call_args
        assert "processed = TRUE" in call_args[0][0]
        assert call_args[0][1] == (prediction_ids,)

    @pytest.mark.asyncio
    async def test_mark_predictions_skipped_with_data(self, trading_db):
        """Test marking multiple predictions as skipped and disarming claims."""
        # GIVEN: List of pool addresses
        mock_session = AsyncMock()
        pool_addresses = ["pool1", "pool2", "pool3"]

        # WHEN: Marking as skipped
        await trading_db.mark_predictions_skipped(mock_session, pool_addresses)

        # THEN: Updates all addresses
        mock_session.execute.assert_called_once()
        call_args = mock_session.execute.call_args
        assert "skipped = TRUE" in call_args[0][0]
        assert "in_flight = FALSE" in call_args[0][0]
        assert "claimed_by = NULL" in call_args[0][0]
        assert "claimed_at = NULL" in call_args[0][0]
        assert "reserved_amount_usd = NULL" in call_args[0][0]
        assert call_args[0][1] == (pool_addresses,)

    @pytest.mark.asyncio
    async def test_get_and_lock_handles_no_results(self, trading_db):
        """Test get_and_lock when no predictions available."""
        # GIVEN: Empty result set
        mock_session = AsyncMock()
        mock_session.fetchall.return_value = None

        # WHEN: Getting predictions
        result = await trading_db.get_and_lock_unprocessed_predictions(
            mock_session, limit=10, worker_id="worker_001"
        )

        # THEN: Returns empty list
        assert result == []
        # Should not attempt to update claims on empty result
        mock_session.execute.assert_called_once()  # Only SELECT, no UPDATE


class TestBankrollOperations:
    """Test bankroll management operations."""

    @pytest.mark.asyncio
    async def test_get_bankroll_balance(self, trading_db, mock_core):
        """Test getting bankroll balance."""
        # GIVEN: Bankroll exists
        mock_core._execute_query_async.return_value = {"balance_usd": "10000.00"}

        # WHEN: Getting balance
        result = await trading_db.get_bankroll_balance()

        # THEN: Returns Decimal balance
        assert result == Decimal("10000.00")

    @pytest.mark.asyncio
    async def test_reserve_capital_atomic_success(self, trading_db, mock_core):
        """Test successful atomic capital reservation with minimum reserve."""
        # GIVEN: Sufficient balance
        mock_core._execute_query_async.return_value = {"balance_usd": "9450.00"}

        # WHEN: Reserving capital
        result = await trading_db.reserve_capital_atomic(
            amount_usd=Decimal("50.00"), min_reserve_usd=Decimal("1000.00")
        )

        # THEN: Returns new balance
        assert result == Decimal("9450.00")

        # Verify the SQL enforces both conditions
        call_args = mock_core._execute_query_async.call_args
        sql = call_args[0][0]
        assert "balance_usd >= %s" in sql  # Must have enough
        assert "(balance_usd - %s) >= %s" in sql  # Must maintain reserve
        assert call_args[0][1] == (
            Decimal("50.00"),
            Decimal("50.00"),
            Decimal("50.00"),
            Decimal("1000.00"),
        )

    @pytest.mark.asyncio
    async def test_reserve_capital_atomic_insufficient_funds(
        self, trading_db, mock_core
    ):
        """Test reservation fails when insufficient funds."""
        # GIVEN: Insufficient balance
        mock_core._execute_query_async.return_value = None

        # WHEN: Attempting to reserve
        result = await trading_db.reserve_capital_atomic(
            amount_usd=Decimal("5000.00"), min_reserve_usd=Decimal("1000.00")
        )

        # THEN: Returns None
        assert result is None

    @pytest.mark.asyncio
    async def test_reserve_capital_violates_minimum(self, trading_db, mock_core):
        """Test reservation fails when it would violate minimum reserve."""
        # GIVEN: Would violate minimum reserve
        mock_core._execute_query_async.return_value = None

        # WHEN: Attempting to reserve
        result = await trading_db.reserve_capital_atomic(
            amount_usd=Decimal("9500.00"),  # Would leave only 500
            min_reserve_usd=Decimal("1000.00"),  # Need 1000 minimum
        )

        # THEN: Returns None (rejected at DB level)
        assert result is None

    @pytest.mark.asyncio
    async def test_commit_settlement_atomic(self, trading_db, mock_core):
        """Test committing trade settlement."""
        # GIVEN: Settlement amount (profit)
        mock_core._execute_query_async.return_value = {"balance_usd": "10150.50"}

        # WHEN: Committing profit
        result = await trading_db.commit_settlement_atomic(Decimal("150.50"))

        # THEN: Returns new balance
        assert result == Decimal("10150.50")
        call_args = mock_core._execute_query_async.call_args
        assert "balance_usd = balance_usd + %s" in call_args[0][0]

    @pytest.mark.asyncio
    async def test_commit_settlement_with_session(self, trading_db):
        """Test committing settlement within transaction."""
        # GIVEN: Mock session
        mock_session = AsyncMock()
        mock_session.fetchone.return_value = {"balance_usd": "9800.00"}

        # WHEN: Committing loss within transaction
        result = await trading_db.commit_settlement_atomic(
            Decimal("-200.00"), session=mock_session
        )

        # THEN: Uses session
        assert result == Decimal("9800.00")
        mock_session.execute.assert_called_once()


class TestTradeLogging:
    """Test trade logging operations."""

    @pytest.mark.asyncio
    async def test_insert_executed_trade_success(self, trading_db):
        """Test inserting executed trade."""
        # GIVEN: Trade data
        mock_session = AsyncMock()
        mock_session.fetchone.return_value = {"id": 123}
        trade_data = {
            "position_id": 10,
            "pool_address": "pool_123",
            "side": "BUY",
            "tx_sig": "unique_tx_123",
            "qty": Decimal("100"),
            "price_usd": Decimal("1.5"),
            "input_mint": USDC_MINT_ADDRESS,
            "output_mint": "token_123",
            "fee_lamports": 5000,
            "pnl_usd": None,
            "quote_slippage_bps": 50,
            "slot": 12345678,
            "block_time": 1234567890,
        }

        # WHEN: Inserting trade
        result = await trading_db.insert_executed_trade(mock_session, trade_data)

        # THEN: Returns trade ID
        assert result == 123
        call_args = mock_session.execute.call_args
        query_text = call_args[0][0]
        assert "INSERT INTO executed_trades" in query_text
        assert "input_mint" in query_text
        assert "output_mint" in query_text
        assert "qty_in" in query_text
        assert "qty_out" in query_text
        params = call_args[0][1]
        # qty_in + qty_out columns shift positional indices.
        # Current ordering: position_id, pool_address, side, tx_sig, qty,
        # qty_in, qty_out, price_usd, input_mint, output_mint, ...
        assert params[8] == USDC_MINT_ADDRESS
        assert params[9] == "token_123"

    @pytest.mark.asyncio
    async def test_insert_executed_trade_duplicate(self, trading_db):
        """Test handling duplicate trade insertion."""
        # GIVEN: Duplicate tx_sig
        mock_session = AsyncMock()
        mock_session.fetchone.return_value = None  # ON CONFLICT DO NOTHING

        # WHEN: Inserting duplicate
        result = await trading_db.insert_executed_trade(
            mock_session, {"tx_sig": "duplicate", "side": "SELL"}
        )

        # THEN: Returns None
        assert result is None

    @pytest.mark.asyncio
    async def test_insert_executed_trade_with_nulls(self, trading_db):
        """Test inserting trade with nullable fields."""
        # GIVEN: Trade data with some None values
        mock_session = AsyncMock()
        mock_session.fetchone.return_value = {"id": 456}
        trade_data = {
            "position_id": None,  # Can be null for failed trades
            "pool_address": "pool_123",
            "side": "BUY",
            "tx_sig": "unique_tx_456",
            "qty": Decimal("100"),
            "price_usd": Decimal("1.5"),
            "pnl_usd": None,  # Null for buys
        }

        # WHEN: Inserting trade
        result = await trading_db.insert_executed_trade(mock_session, trade_data)

        # THEN: Returns trade ID
        assert result == 456


class TestSecurityOperations:
    """Test security check operations."""

    @pytest.mark.asyncio
    async def test_mark_prediction_blocked(self, trading_db, mock_core):
        """Test marking prediction as blocked."""
        # GIVEN: Mock session
        mock_session = AsyncMock()

        # WHEN: Marking as blocked
        await trading_db.mark_prediction_blocked(
            mock_session, "pool_123", "honeypot_detected"
        )

        # THEN: Uses core._execute_query_async
        mock_core._execute_query_async.assert_called_once()
        call_args = mock_core._execute_query_async.call_args
        assert "blocked_reason = %s" in call_args[0][0]
        assert "skipped = false" in call_args[0][0]
        assert call_args[0][1] == ("honeypot_detected", "pool_123")

    @pytest.mark.asyncio
    async def test_update_security_result(self, trading_db, mock_core):
        """Test updating security check results."""
        # GIVEN: Security check data
        security_result = {
            "score": 85,
            "warnings": ["low_liquidity"],
            "timestamp": "2024-01-01T00:00:00Z",
        }

        # WHEN: Updating security result
        await trading_db.update_security_result("pool_123", security_result, "passed")

        # THEN: Stores as JSONB
        call_args = mock_core._execute_query_async.call_args
        assert isinstance(call_args[0][1][0], Json)
        assert call_args[0][1][1] == "passed"
        assert call_args[0][1][2] == "pool_123"

    @pytest.mark.asyncio
    async def test_update_security_result_with_pydantic(self, trading_db, mock_core):
        """Test updating security result with Pydantic model."""
        # GIVEN: Pydantic-like model
        mock_model = MagicMock()
        mock_model.model_dump.return_value = {"field": "value"}

        # WHEN: Updating with model
        await trading_db.update_security_result("pool_456", mock_model, "failed")

        # THEN: Sanitizes and stores
        mock_model.model_dump.assert_called_once()


class TestPipelineBoostFlags:
    """Test pipeline boost flag operations (FEAT-103)."""

    @pytest.mark.asyncio
    async def test_set_pipeline_boost_flag(self, trading_db, mock_core):
        """Test setting boost flag for pool."""
        # GIVEN: Boost expiry time
        boost_until = datetime.now() + timedelta(hours=1)

        # WHEN: Setting boost flag
        await trading_db.set_pipeline_boost_flag("pool_123", boost_until)

        # THEN: Inserts/updates pipeline_state
        call_args = mock_core._execute_query_async.call_args
        assert "INSERT INTO pipeline_state" in call_args[0][0]
        assert "ON CONFLICT (key) DO UPDATE" in call_args[0][0]
        assert call_args[0][1][0] == "boost:pool_123"
        assert call_args[0][1][1] == boost_until.isoformat()

    @pytest.mark.asyncio
    async def test_clear_pipeline_boost_flag(self, trading_db, mock_core):
        """Test clearing boost flag."""
        # WHEN: Clearing boost flag
        await trading_db.clear_pipeline_boost_flag("pool_456")

        # THEN: Deletes from pipeline_state
        call_args = mock_core._execute_query_async.call_args
        assert "DELETE FROM pipeline_state" in call_args[0][0]
        assert call_args[0][1] == ("boost:pool_456",)

    @pytest.mark.asyncio
    async def test_extend_pipeline_boost_flag(self, trading_db, mock_core):
        """Test extending boost flag with grace period."""
        # GIVEN: Extended time
        extend_until = datetime.now() + timedelta(minutes=30)

        # WHEN: Extending boost
        await trading_db.extend_pipeline_boost_flag("pool_789", extend_until)

        # THEN: Updates existing flag
        call_args = mock_core._execute_query_async.call_args
        assert "UPDATE pipeline_state" in call_args[0][0]
        assert call_args[0][1] == (extend_until.isoformat(), "boost:pool_789")


class TestErrorHandling:
    """Test error handling across all operations."""

    @pytest.mark.asyncio
    async def test_database_error_wrapping(self, trading_db, mock_core):
        """Test that database errors are wrapped in QueryError."""
        # GIVEN: Database connection error
        mock_core._execute_query_async.side_effect = psycopg2.OperationalError(
            "Connection lost"
        )

        # WHEN/THEN: Should wrap in QueryError
        with pytest.raises(QueryError) as exc_info:
            await trading_db.get_bankroll_balance()

        assert "Failed to get bankroll balance" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_none_handling_in_decimal_conversion(self, trading_db, mock_core):
        """Test proper None handling in Decimal conversions."""
        # GIVEN: Query returns None values
        mock_core._execute_query_async.return_value = None

        # WHEN: Getting bankroll balance
        result = await trading_db.get_bankroll_balance()

        # THEN: Returns None (not exception)
        assert result is None


class TestEdgeCases:
    """Test edge cases and boundary conditions."""

    @pytest.mark.asyncio
    async def test_empty_list_operations(self, trading_db):
        """Test operations with empty lists."""
        # GIVEN: Empty lists
        mock_session = AsyncMock()

        # WHEN: Operating on empty lists
        await trading_db.clear_claims_and_mark_processed(mock_session, [])
        await trading_db.clear_claims_and_mark_failed(mock_session, [])
        await trading_db.mark_predictions_processed(mock_session, [])
        await trading_db.mark_predictions_skipped(mock_session, [])

        # THEN: No database calls made
        mock_session.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_decimal_precision(self, trading_db, mock_core):
        """Test Decimal precision is maintained."""
        # GIVEN: High precision decimal
        precise_value = Decimal("12345.67890123456789")
        mock_core._execute_query_async.return_value = {
            "balance_usd": str(precise_value)
        }

        # WHEN: Getting balance
        result = await trading_db.get_bankroll_balance()

        # THEN: Precision maintained
        assert result == precise_value

    @pytest.mark.asyncio
    async def test_session_vs_no_session(self, trading_db, mock_core):
        """Test operations work with and without session."""
        # Test with session
        mock_session = AsyncMock()
        mock_session.fetchone.return_value = {"balance_usd": "1000.00"}

        result = await trading_db.commit_settlement_atomic(
            Decimal("100"), session=mock_session
        )
        assert result == Decimal("1000.00")
        mock_session.execute.assert_called_once()

        # Test without session (uses core)
        mock_core._execute_query_async.return_value = {"balance_usd": "2000.00"}

        result = await trading_db.commit_settlement_atomic(Decimal("200"))
        assert result == Decimal("2000.00")
        mock_core._execute_query_async.assert_called()

    @pytest.mark.asyncio
    async def test_json_sanitize_with_complex_nested_objects(self, trading_db):
        """Test JSON sanitization with deeply nested structures."""
        # GIVEN: Complex nested data
        data = {
            "level1": {
                "level2": {"level3": ["a", "b", "c"], "decimal": Decimal("123.45")}
            }
        }

        # WHEN: Sanitizing
        result = TradingDataAccess._json_sanitize(data)

        # THEN: Structure preserved, Decimal converted to string
        assert result["level1"]["level2"]["level3"] == ["a", "b", "c"]
        assert isinstance(result["level1"]["level2"]["decimal"], (str, float))

    @pytest.mark.asyncio
    async def test_concurrent_bankroll_operations(self, trading_db, mock_core):
        """Test that bankroll operations handle concurrency correctly."""
        # GIVEN: Multiple concurrent reservation attempts
        # First succeeds, second fails due to insufficient funds
        mock_core._execute_query_async.side_effect = [
            {"balance_usd": "9500.00"},  # First reservation succeeds
            None,  # Second reservation fails
        ]

        # WHEN: Two concurrent reservations
        result1 = await trading_db.reserve_capital_atomic(
            Decimal("500.00"), Decimal("1000.00")
        )
        result2 = await trading_db.reserve_capital_atomic(
            Decimal("9000.00"), Decimal("1000.00")
        )

        # THEN: First succeeds, second fails
        assert result1 == Decimal("9500.00")
        assert result2 is None

    @pytest.mark.asyncio
    async def test_query_error_propagation(self, trading_db, mock_core):
        """Test that QueryError includes original exception context."""
        # GIVEN: Database error with specific message
        original_error = psycopg2.DatabaseError("Connection timeout")
        mock_core._execute_query_async.side_effect = original_error

        # WHEN/THEN: QueryError preserves context
        with pytest.raises(QueryError) as exc_info:
            await trading_db.get_bankroll_balance()

        assert "Failed to get bankroll balance" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_json_sanitize_exception_in_model_dump(self, trading_db):
        """Test _json_sanitize handles exceptions in model_dump gracefully."""
        # GIVEN: Mock object that raises exception in model_dump
        mock_obj = MagicMock()
        mock_obj.model_dump.side_effect = Exception("Model dump failed")
        del mock_obj.dict  # Ensure dict method doesn't exist

        # WHEN: Sanitizing object that fails
        result = TradingDataAccess._json_sanitize(mock_obj)

        # THEN: Falls back to string representation
        assert isinstance(result, str)

    @pytest.mark.asyncio
    async def test_json_sanitize_exception_in_dict_method(self, trading_db):
        """Test _json_sanitize handles exceptions in dict() method gracefully."""
        # GIVEN: Mock object that raises exception in dict()
        mock_obj = MagicMock()
        del mock_obj.model_dump  # Ensure model_dump doesn't exist
        mock_obj.dict.side_effect = Exception("Dict method failed")
        mock_obj.__dict__ = {"attr": "value"}

        # WHEN: Sanitizing object that fails in dict()
        result = TradingDataAccess._json_sanitize(mock_obj)

        # THEN: Falls back to __dict__ or string
        assert result == {"attr": "value"} or isinstance(result, str)

    @pytest.mark.asyncio
    async def test_insert_open_position_general_exception(self, trading_db, mock_core):
        """Test insert_open_position handles non-UniqueViolation exceptions."""
        # GIVEN: General database error
        mock_core._execute_query_async.side_effect = Exception(
            "Database connection lost"
        )

        # WHEN: Inserting position under general DB failure
        result = await trading_db.insert_open_position(
            "pool_123",
            "token_456",
            "tx_789",
            Decimal("1.5"),
            Decimal("100"),
            USDC_MINT_ADDRESS,
        )

        # THEN: Returns explicit db_error result
        assert result == PositionCreateFailed(
            code="db_error",
            message=(
                "Failed to insert open position for pool_123: "
                "Database connection lost"
            ),
        )

    @pytest.mark.asyncio
    async def test_update_position_enrichment_error(self, trading_db, mock_core):
        """Test update_position_enrichment error handling."""
        # GIVEN: Database error during update
        mock_core._execute_query_async.side_effect = Exception("Update failed")

        # WHEN/THEN: Should raise QueryError
        with pytest.raises(QueryError) as exc_info:
            await trading_db.update_position_enrichment(1, 3, Decimal("2.5"))

        assert "Failed to update position enrichment" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_update_position_status_error(self, trading_db, mock_core):
        """Test update_position_status error handling."""
        # GIVEN: Database error during status update
        mock_core._execute_query_async.side_effect = Exception("Status update failed")

        # WHEN/THEN: Should raise QueryError
        with pytest.raises(QueryError) as exc_info:
            await trading_db.update_position_status(1, "SOLD")

        assert "Failed to update position status" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_get_positions_by_status_error(self, trading_db, mock_core):
        """Test get_positions_by_status error handling."""
        # GIVEN: Database error during query
        mock_core._execute_query_async.side_effect = Exception("Query failed")

        # WHEN/THEN: Should raise QueryError
        with pytest.raises(QueryError) as exc_info:
            await trading_db.get_positions_by_status(["OPEN"], limit=10)

        assert "Failed to get positions by status" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_get_and_lock_monitor_candidates_error(self, trading_db):
        """Test get_and_lock_monitor_candidates error handling."""
        # GIVEN: Session that raises exception
        mock_session = AsyncMock()
        mock_session.execute.side_effect = Exception("Lock failed")

        # WHEN/THEN: Should raise QueryError
        with pytest.raises(QueryError) as exc_info:
            await trading_db.get_and_lock_monitor_candidates(mock_session, limit=10)

        assert "Failed to get and lock monitor candidates" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_get_and_lock_unprocessed_predictions_error(self, trading_db):
        """Test get_and_lock_unprocessed_predictions error handling."""
        # GIVEN: Session that raises exception during execute
        mock_session = AsyncMock()
        mock_session.execute.side_effect = Exception("Lock predictions failed")

        # WHEN/THEN: Should raise QueryError
        with pytest.raises(QueryError) as exc_info:
            await trading_db.get_and_lock_unprocessed_predictions(
                mock_session, limit=10, worker_id="worker_001"
            )

        assert "Failed to get and lock predictions" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_mark_predictions_processed_error(self, trading_db):
        """Test mark_predictions_processed error handling."""
        # GIVEN: Session that raises exception
        mock_session = AsyncMock()
        mock_session.execute.side_effect = Exception("Mark processed failed")

        # WHEN/THEN: Should raise QueryError
        with pytest.raises(QueryError) as exc_info:
            await trading_db.mark_predictions_processed(mock_session, [1, 2, 3])

        assert "Failed to mark predictions as processed" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_mark_predictions_skipped_error(self, trading_db):
        """Test mark_predictions_skipped error handling."""
        # GIVEN: Session that raises exception
        mock_session = AsyncMock()
        mock_session.execute.side_effect = Exception("Mark skipped failed")

        # WHEN/THEN: Should raise QueryError
        with pytest.raises(QueryError) as exc_info:
            await trading_db.mark_predictions_skipped(mock_session, ["pool1", "pool2"])

        assert "Failed to mark predictions as skipped" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_get_stale_claims_error(self, trading_db, mock_core):
        """Test get_stale_claims error handling."""
        # GIVEN: Database error during stale claims query
        mock_core._execute_query_async.side_effect = Exception(
            "Stale claims query failed"
        )

        # WHEN/THEN: Should raise QueryError
        with pytest.raises(QueryError) as exc_info:
            await trading_db.get_stale_claims(timeout_minutes=5)

        assert "Failed to get stale claims" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_reserve_capital_atomic_error(self, trading_db, mock_core):
        """Test reserve_capital_atomic error handling."""
        # GIVEN: Database error during atomic reservation
        mock_core._execute_query_async.side_effect = Exception(
            "Atomic reservation failed"
        )

        # WHEN/THEN: Should raise QueryError
        with pytest.raises(QueryError) as exc_info:
            await trading_db.reserve_capital_atomic(
                amount_usd=Decimal("100.00"), min_reserve_usd=Decimal("1000.00")
            )

        assert "Failed to reserve capital" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_commit_settlement_atomic_error(self, trading_db, mock_core):
        """Test commit_settlement_atomic error handling."""
        # GIVEN: Database error during settlement commit
        mock_core._execute_query_async.side_effect = Exception(
            "Settlement commit failed"
        )

        # WHEN/THEN: Should raise QueryError
        with pytest.raises(QueryError) as exc_info:
            await trading_db.commit_settlement_atomic(Decimal("100.00"))

        assert "Failed to commit settlement" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_insert_executed_trade_error(self, trading_db):
        """Test insert_executed_trade error handling."""
        # GIVEN: Session that raises exception
        mock_session = AsyncMock()
        mock_session.execute.side_effect = Exception("Trade insert failed")

        # WHEN/THEN: Should raise QueryError
        with pytest.raises(QueryError) as exc_info:
            await trading_db.insert_executed_trade(
                mock_session, {"tx_sig": "test", "side": "BUY"}
            )

        assert "Failed to insert executed trade" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_get_latest_liquidity_with_timestamp_error(
        self, trading_db, mock_core
    ):
        """Test get_latest_liquidity_with_timestamp error handling."""
        # GIVEN: Database error during liquidity query
        mock_core._execute_query_async.side_effect = Exception("Liquidity query failed")

        # WHEN/THEN: Should raise QueryError
        with pytest.raises(QueryError) as exc_info:
            await trading_db.get_latest_liquidity_with_timestamp("pool_123")

        assert "Failed to get latest liquidity with timestamp for pool pool_123" in str(
            exc_info.value
        )

    @pytest.mark.asyncio
    async def test_update_security_result_error(self, trading_db, mock_core):
        """Test update_security_result error handling."""
        # GIVEN: Database error during security result update
        mock_core._execute_query_async.side_effect = Exception("Security update failed")

        # WHEN/THEN: Should raise QueryError
        with pytest.raises(QueryError) as exc_info:
            await trading_db.update_security_result("pool_123", {"score": 85}, "passed")

        assert "Failed to update security result" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_clear_stale_claim_no_result(self, trading_db):
        """Test clear_stale_claim when no result is returned."""
        # GIVEN: Session that returns None (no stale claim found)
        mock_session = AsyncMock()
        mock_session.fetchone.return_value = None

        # WHEN: Clearing non-existent stale claim
        result = await trading_db.clear_stale_claim(mock_session, "pool_nonexistent")

        # THEN: Returns None
        assert result is None

    @pytest.mark.asyncio
    async def test_clear_stale_claim_null_amount(self, trading_db):
        """Test clear_stale_claim when reserved amount is null."""
        # GIVEN: Session that returns row with null reserved amount
        mock_session = AsyncMock()
        mock_session.fetchone.return_value = {"reserved_amount_usd": None}

        # WHEN: Clearing stale claim with null amount
        result = await trading_db.clear_stale_claim(mock_session, "pool_null_amount")

        # THEN: Returns None
        assert result is None

    @pytest.mark.asyncio
    async def test_reserve_capital_with_session(self, trading_db):
        """Test reserve_capital_atomic with session parameter."""
        # GIVEN: Mock session
        mock_session = AsyncMock()
        mock_session.fetchone.return_value = {"balance_usd": "9900.00"}

        # WHEN: Reserving capital with session
        result = await trading_db.reserve_capital_atomic(
            amount_usd=Decimal("100.00"),
            min_reserve_usd=Decimal("1000.00"),
            session=mock_session,
        )

        # THEN: Uses session instead of core
        assert result == Decimal("9900.00")
        mock_session.execute.assert_called_once()
        mock_session.fetchone.assert_called_once()

    @pytest.mark.asyncio
    async def test_reserve_capital_session_returns_none(self, trading_db):
        """Test reserve_capital_atomic with session when reservation fails."""
        # GIVEN: Mock session that returns None (insufficient funds)
        mock_session = AsyncMock()
        mock_session.fetchone.return_value = None

        # WHEN: Attempting to reserve with insufficient funds
        result = await trading_db.reserve_capital_atomic(
            amount_usd=Decimal("5000.00"),
            min_reserve_usd=Decimal("1000.00"),
            session=mock_session,
        )

        # THEN: Returns None
        assert result is None


class TestCompatibilityPassthrough:
    """Tests for compatibility pass-through helpers."""

    def test_transaction_session_passthrough(self, trading_db, mock_core) -> None:
        """`transaction_session` property forwards to DbCore."""
        marker = object()
        mock_core.transaction_session = marker  # type: ignore[attr-defined]
        assert trading_db.transaction_session is marker

    @pytest.mark.asyncio
    async def test_execute_query_async_passthrough(self, trading_db, mock_core) -> None:
        """`_execute_query_async` forwards to DbCore._execute_query_async."""
        mock_core._execute_query_async.return_value = {"ok": True}

        result = (
            await trading_db._execute_query_async(  # pylint: disable=protected-access
                "SELECT 1",
                params=("a",),
                fetch="one",
                session="session",
            )
        )

        assert result == {"ok": True}
        mock_core._execute_query_async.assert_awaited_once_with(
            "SELECT 1",
            ("a",),
            fetch="one",
            session="session",
        )

    @pytest.mark.asyncio
    async def test_execute_query_async_passthrough_with_mapping_params(
        self, trading_db, mock_core
    ) -> None:
        """`_execute_query_async` preserves named-parameter mappings."""
        mock_core._execute_query_async.return_value = {"ok": True}
        named_params = {"pool_address": "pool_1"}

        result = (
            await trading_db._execute_query_async(  # pylint: disable=protected-access
                "SELECT %(pool_address)s AS pool_address",
                params=named_params,
                fetch="one",
                session="session",
            )
        )

        assert result == {"ok": True}
        mock_core._execute_query_async.assert_awaited_once_with(
            "SELECT %(pool_address)s AS pool_address",
            named_params,
            fetch="one",
            session="session",
        )


class TestRecentPositionsForPool:
    """Tests for pool-specific recent position queries."""

    @pytest.mark.asyncio
    async def test_get_recent_positions_for_pool_returns_rows(
        self, trading_db, mock_core
    ) -> None:
        """Returns a list of positions for pool within lookback window."""
        mock_core._execute_query_async.return_value = [{"id": 1}, {"id": 2}]

        result = await trading_db.get_recent_positions_for_pool(
            pool_address="pool_123",
            statuses=["SOLD", "ERROR"],
            since_minutes=15,
            limit=50,
        )

        assert result == [{"id": 1}, {"id": 2}]
        args, kwargs = mock_core._execute_query_async.call_args
        assert "opened_ts >= NOW()" in args[0]
        assert args[1] == ("pool_123", ["SOLD", "ERROR"], 15, 50)
        assert kwargs["fetch"] == "all"

    @pytest.mark.asyncio
    async def test_get_recent_positions_for_pool_error_raises_query_error(
        self, trading_db, mock_core
    ) -> None:
        """Wraps unexpected errors as QueryError."""
        mock_core._execute_query_async.side_effect = Exception("db down")
        with pytest.raises(QueryError, match="Failed to get recent positions for pool"):
            await trading_db.get_recent_positions_for_pool(
                pool_address="pool_123",
                statuses=["SOLD"],
                since_minutes=5,
            )


class TestPredictionQueueAdditional:
    """Additional tests for prediction queue operations."""

    @pytest.mark.asyncio
    async def test_clear_claims_and_mark_failed_updates_flags(self, trading_db) -> None:
        """Marks predictions skipped and clears claim metadata."""
        mock_session = AsyncMock()
        pools = ["pool1", "pool2"]

        await trading_db.clear_claims_and_mark_failed(mock_session, pools)

        mock_session.execute.assert_awaited_once()
        sql, params = mock_session.execute.call_args.args
        assert "skipped = TRUE" in sql
        assert "in_flight = FALSE" in sql
        assert "claimed_by = NULL" in sql
        assert params == (pools,)

    @pytest.mark.asyncio
    async def test_clear_claim_after_reservation_rollback_updates_flags(
        self, trading_db
    ) -> None:
        """Disarms stale-claim refund state after rollback already succeeded."""
        mock_session = AsyncMock()

        await trading_db.clear_claim_after_reservation_rollback(mock_session, "pool1")

        mock_session.execute.assert_awaited_once()
        sql, params = mock_session.execute.call_args.args
        assert "skipped = TRUE" in sql
        assert "in_flight = FALSE" in sql
        assert "reserved_amount_usd = NULL" in sql
        assert params == ("pool1",)

    @pytest.mark.asyncio
    async def test_mark_predictions_failed_is_alias(self, trading_db) -> None:
        """mark_predictions_failed forwards to clear_claims_and_mark_failed."""
        mock_session = AsyncMock()
        trading_db.clear_claims_and_mark_failed = AsyncMock(return_value=None)  # type: ignore[method-assign]

        await trading_db.mark_predictions_failed(mock_session, ["pool1"])

        trading_db.clear_claims_and_mark_failed.assert_awaited_once_with(
            mock_session, ["pool1"]
        )  # type: ignore[attr-defined]


class TestTokenAndPoolSnapshotQueries:
    """Tests for latest token price and pool snapshot queries."""

    @pytest.mark.asyncio
    async def test_get_latest_token_price_with_timestamp_returns_decimal(
        self, trading_db, mock_core
    ) -> None:
        """Returns dict with Decimal price and timestamp."""
        ts = datetime.utcnow()
        mock_core._execute_query_async.return_value = {
            "price": "0.1234",
            "timestamp": ts,
        }

        result = await trading_db.get_latest_token_price_with_timestamp("token_123")

        assert result == {"price": Decimal("0.1234"), "timestamp": ts}

    @pytest.mark.asyncio
    async def test_get_latest_token_price_with_timestamp_allows_null_price(
        self, trading_db, mock_core
    ) -> None:
        """If latest row has null price, returns price=None with timestamp."""
        ts = datetime.utcnow()
        mock_core._execute_query_async.return_value = {"price": None, "timestamp": ts}

        result = await trading_db.get_latest_token_price_with_timestamp("token_123")

        assert result == {"price": None, "timestamp": ts}

    @pytest.mark.asyncio
    async def test_get_latest_token_price_with_timestamp_none_when_missing(
        self, trading_db, mock_core
    ) -> None:
        """Returns None if no token_timeseries row exists."""
        mock_core._execute_query_async.return_value = None
        assert (
            await trading_db.get_latest_token_price_with_timestamp("token_123") is None
        )

    @pytest.mark.asyncio
    async def test_get_latest_token_price_with_timestamp_error_raises_query_error(
        self, trading_db, mock_core
    ) -> None:
        """Wraps DB errors as QueryError."""
        mock_core._execute_query_async.side_effect = Exception("db")
        with pytest.raises(
            QueryError,
            match="Failed to get latest token price with timestamp for token token_123",
        ):
            await trading_db.get_latest_token_price_with_timestamp("token_123")

    @pytest.mark.asyncio
    async def test_get_latest_pool_snapshot_with_tokens_returns_row(
        self, trading_db, mock_core
    ) -> None:
        """Returns latest pool snapshot joined with token mints."""
        ts = datetime.utcnow()
        mock_core._execute_query_async.return_value = {
            "token1_address": "t1",
            "token2_address": "t2",
            "token1_price_vs_token2": Decimal("1.23"),
            "token2_price_vs_token1": Decimal("0.81"),
            "timestamp": ts,
        }

        result = await trading_db.get_latest_pool_snapshot_with_tokens("pool_123")

        assert result == {
            "token1_address": "t1",
            "token2_address": "t2",
            "token1_price_vs_token2": Decimal("1.23"),
            "token2_price_vs_token1": Decimal("0.81"),
            "timestamp": ts,
        }

    @pytest.mark.asyncio
    async def test_get_latest_pool_snapshot_with_tokens_none_when_missing(
        self, trading_db, mock_core
    ) -> None:
        """Returns None if no snapshot exists."""
        mock_core._execute_query_async.return_value = None
        assert await trading_db.get_latest_pool_snapshot_with_tokens("pool_123") is None

    @pytest.mark.asyncio
    async def test_get_latest_pool_snapshot_with_tokens_error_raises_query_error(
        self, trading_db, mock_core
    ) -> None:
        """Wraps DB errors as QueryError."""
        mock_core._execute_query_async.side_effect = Exception("db")
        with pytest.raises(
            QueryError, match="Failed to get latest pool snapshot for pool pool_123"
        ):
            await trading_db.get_latest_pool_snapshot_with_tokens("pool_123")

    @pytest.mark.asyncio
    async def test_get_latest_oracle_committee_snapshots_returns_rows(
        self, trading_db, mock_core
    ) -> None:
        """Returns typed committee snapshots from the latest persisted pool rows."""
        ts = datetime.now(timezone.utc)
        mock_core._execute_query_async.return_value = [
            {
                "pool_address": ORACLE_COMMITTEE_POOLS[0],
                "token1_price_vs_token2": Decimal("100.5"),
                "timestamp": ts,
            },
            {
                "pool_address": ORACLE_COMMITTEE_POOLS[4],
                "token1_price_vs_token2": Decimal("0.00995"),
                "timestamp": ts,
            },
        ]

        result = await trading_db.get_latest_oracle_committee_snapshots(
            [ORACLE_COMMITTEE_POOLS[0], ORACLE_COMMITTEE_POOLS[4]]
        )

        assert result == [
            SolUsdCommitteeSnapshot(
                pool_address=ORACLE_COMMITTEE_POOLS[0],
                token1_address=WSOL_MINT_ADDRESS,
                token2_address=USDC_MINT_ADDRESS,
                token1_price_vs_token2=Decimal("100.5"),
                timestamp=ts,
            ),
            SolUsdCommitteeSnapshot(
                pool_address=ORACLE_COMMITTEE_POOLS[4],
                token1_address=WSOL_MINT_ADDRESS,
                token2_address=USD1_MINT_ADDRESS,
                token1_price_vs_token2=Decimal("0.00995"),
                timestamp=ts,
            ),
        ]

    @pytest.mark.asyncio
    async def test_get_latest_oracle_committee_snapshots_returns_empty_list_for_empty_rows(
        self, trading_db, mock_core
    ) -> None:
        """Returns an empty list when the DB layer returns no row list."""
        mock_core._execute_query_async.return_value = None

        result = await trading_db.get_latest_oracle_committee_snapshots(["pool_a"])

        assert result == []

    @pytest.mark.asyncio
    async def test_get_latest_oracle_committee_snapshots_error_raises_query_error(
        self, trading_db, mock_core
    ) -> None:
        """Wraps committee snapshot query failures as QueryError."""
        mock_core._execute_query_async.side_effect = Exception("db")

        with pytest.raises(
            QueryError, match="Failed to get latest oracle committee snapshots"
        ):
            await trading_db.get_latest_oracle_committee_snapshots(["pool_a"])


class TestPendingTxSigOperations:
    """Tests for pending transaction signature tracking."""

    @pytest.mark.asyncio
    async def test_update_pending_tx_sig_uses_session_when_provided(
        self, trading_db, mock_core
    ) -> None:
        """Uses core._execute_query_async with rowcount when session is supplied."""
        mock_session = AsyncMock()
        mock_core._execute_query_async.return_value = 1
        await trading_db.update_pending_tx_sig("pool_123", "sig", session=mock_session)
        mock_core._execute_query_async.assert_awaited_once()
        args, kwargs = mock_core._execute_query_async.call_args
        assert "UPDATE predictions_outbox" in args[0]
        assert args[1] == ("sig", "pool_123")
        assert kwargs["fetch"] == "rowcount"
        assert kwargs["session"] is mock_session

    @pytest.mark.asyncio
    async def test_update_pending_tx_sig_uses_core_when_no_session(
        self, trading_db, mock_core
    ) -> None:
        """Uses core._execute_query_async when session is None."""
        mock_core._execute_query_async.return_value = 1
        await trading_db.update_pending_tx_sig("pool_123", "sig", session=None)
        mock_core._execute_query_async.assert_awaited_once()
        args, kwargs = mock_core._execute_query_async.call_args
        assert "UPDATE predictions_outbox" in args[0]
        assert args[1] == ("sig", "pool_123")
        assert kwargs["fetch"] == "rowcount"

    @pytest.mark.asyncio
    async def test_update_pending_tx_sig_raises_when_no_row_updated(
        self, trading_db, mock_core
    ) -> None:
        """Fails closed when the prediction row is missing."""
        mock_core._execute_query_async.return_value = 0

        with pytest.raises(QueryError, match="no prediction row found"):
            await trading_db.update_pending_tx_sig("pool_123", "sig", session=None)

    @pytest.mark.asyncio
    async def test_update_pending_tx_sig_error_raises_query_error(
        self, trading_db, mock_core
    ) -> None:
        """Wraps DB errors as QueryError."""
        mock_core._execute_query_async.side_effect = Exception("db")
        with pytest.raises(QueryError, match="Failed to update pending_tx_sig"):
            await trading_db.update_pending_tx_sig("pool_123", "sig", session=None)


class TestExecutionIntentTracking:
    """Tests for execution intent tracking queries (HELIOS-098)."""

    @pytest.mark.asyncio
    async def test_create_execution_intent_writes_pending_row(
        self, trading_db, mock_core
    ) -> None:
        """Creates a pending execution_intents row."""
        await trading_db.create_execution_intent(
            intent_id="intent",
            pool_address="pool",
            token_address="token",
            worker_id="worker",
            trade_type="buy",
            amount_usd=Decimal("10.00"),
            settlement_mint=USDC_MINT_ADDRESS,
        )
        mock_core._execute_query_async.assert_awaited_once()
        args, kwargs = mock_core._execute_query_async.call_args
        assert "INSERT INTO execution_intents" in args[0]
        assert args[1] == (
            "intent",
            "pool",
            "token",
            "worker",
            "buy",
            Decimal("10.00"),
            USDC_MINT_ADDRESS,
            "trade",
        )

    @pytest.mark.asyncio
    async def test_update_intent_executed_sets_signature(
        self, trading_db, mock_core
    ) -> None:
        """Marks intent executed and records tx signature."""
        mock_core._execute_query_async.return_value = 1
        await trading_db.update_intent_executed("intent", "txsig")
        args, kwargs = mock_core._execute_query_async.call_args
        assert "execution_status = 'executed'" in args[0]
        assert args[1] == ("txsig", "intent")
        assert kwargs["fetch"] == "rowcount"

    @pytest.mark.asyncio
    async def test_update_intent_executed_raises_when_no_row_updated(
        self, trading_db, mock_core
    ) -> None:
        """Fails closed when the execution intent is missing."""
        mock_core._execute_query_async.return_value = 0

        with pytest.raises(
            QueryError, match="Failed to update execution intent intent as executed"
        ):
            await trading_db.update_intent_executed("intent", "txsig")

    @pytest.mark.asyncio
    async def test_update_intent_tx_signature_persists_signature_only(
        self, trading_db, mock_core
    ) -> None:
        """Persists a tx signature without mutating execution status."""
        mock_core._execute_query_async.return_value = 1

        await trading_db.update_intent_tx_signature("intent", "txsig")

        args, kwargs = mock_core._execute_query_async.call_args
        assert "SET tx_signature = %s" in args[0]
        assert "execution_status" not in args[0]
        assert args[1] == ("txsig", "intent")
        assert kwargs["fetch"] == "rowcount"

    @pytest.mark.asyncio
    async def test_update_intent_tx_signature_raises_when_no_row_updated(
        self, trading_db, mock_core
    ) -> None:
        """Fails closed when tx-signature persistence cannot find the intent row."""
        mock_core._execute_query_async.return_value = 0

        with pytest.raises(
            QueryError,
            match="Failed to persist tx signature for execution intent intent",
        ):
            await trading_db.update_intent_tx_signature("intent", "txsig")

    @pytest.mark.asyncio
    async def test_update_intent_failed_sets_failed(
        self, trading_db, mock_core
    ) -> None:
        """Marks intent failed."""
        mock_core._execute_query_async.return_value = 1
        await trading_db.update_intent_failed("intent")
        args, kwargs = mock_core._execute_query_async.call_args
        assert "execution_status = 'failed'" in args[0]
        assert args[1] == ("intent",)
        assert kwargs["fetch"] == "rowcount"

    @pytest.mark.asyncio
    async def test_update_intent_failed_raises_when_no_row_updated(
        self, trading_db, mock_core
    ) -> None:
        """Fails closed when the execution intent is missing."""
        mock_core._execute_query_async.return_value = 0

        with pytest.raises(
            QueryError, match="Failed to update execution intent intent as failed"
        ):
            await trading_db.update_intent_failed("intent")

    @pytest.mark.asyncio
    async def test_update_intent_reconciled_uses_session_and_handles_errors(
        self, trading_db
    ) -> None:
        """Updates intent to reconciled via session.execute and wraps errors."""
        ok_session = AsyncMock()
        await trading_db.update_intent_reconciled(ok_session, "intent_ok")
        ok_session.execute.assert_awaited_once()

        bad_session = AsyncMock()
        bad_session.execute.side_effect = Exception("db")
        with pytest.raises(
            QueryError, match="Failed to update intent intent_bad as reconciled"
        ):
            await trading_db.update_intent_reconciled(bad_session, "intent_bad")

    @pytest.mark.asyncio
    async def test_update_intent_manual_reconciliation_formats_notes(
        self, trading_db
    ) -> None:
        """Formats reconciliation notes with optional tx signature."""
        session = AsyncMock()
        await trading_db.update_intent_manual_reconciliation(
            session,
            intent_id="intent",
            reason="needs review",
            tx_signature="txsig",
        )
        sql, params = session.execute.call_args.args
        assert "execution_status = 'manual_required'" in sql
        assert params[1] == "intent"
        assert "needs review" in params[0]
        assert "Tx: txsig" in params[0]

    @pytest.mark.asyncio
    async def test_update_intent_manual_reconciliation_error_raises_query_error(
        self, trading_db
    ) -> None:
        """Wraps session errors as QueryError."""
        session = AsyncMock()
        session.execute.side_effect = Exception("db")
        with pytest.raises(
            QueryError, match="Failed to flag intent intent for manual reconciliation"
        ):
            await trading_db.update_intent_manual_reconciliation(
                session, "intent", reason="x"
            )

    @pytest.mark.asyncio
    async def test_get_unreconciled_intents_for_claim_returns_list(
        self, trading_db, mock_core
    ) -> None:
        """Returns unreconciled intents or empty list."""
        mock_core._execute_query_async.return_value = [{"intent_id": "a"}]
        result = await trading_db.get_unreconciled_intents_for_claim("pool_123")
        assert result == [{"intent_id": "a"}]

        mock_core._execute_query_async.return_value = None
        assert await trading_db.get_unreconciled_intents_for_claim("pool_123") == []

    @pytest.mark.asyncio
    async def test_get_recovery_intents_for_claim_includes_manual_required(
        self, trading_db, mock_core
    ) -> None:
        """Recovery lookups keep manual-review rows visible to the reaper."""
        mock_core._execute_query_async.return_value = [
            {"intent_id": "manual", "execution_status": "manual_required"}
        ]

        result = await trading_db.get_recovery_intents_for_claim("pool_123")

        assert result == [
            {"intent_id": "manual", "execution_status": "manual_required"}
        ]
        sql = mock_core._execute_query_async.call_args.args[0]
        assert "execution_status = 'manual_required'" in sql

    @pytest.mark.asyncio
    async def test_get_unreconciled_rail_locks_returns_zero_filled_map(
        self, trading_db, mock_core
    ) -> None:
        """Returns grouped rail locks with missing rails defaulted to zero."""
        mock_core._execute_query_async.return_value = [
            {"settlement_mint": "usdc", "locked_usd": "15.25"}
        ]

        locks = await trading_db.get_unreconciled_rail_locks(("usdc", "usd1"))

        assert locks == {"usdc": Decimal("15.25"), "usd1": Decimal("0")}

        args, _ = mock_core._execute_query_async.call_args
        assert args[1] == (["usdc", "usd1"],)

    @pytest.mark.asyncio
    async def test_get_unreconciled_rail_locks_empty_request_short_circuits(
        self, trading_db, mock_core
    ) -> None:
        """Avoids querying when no settlement rails were requested."""
        assert await trading_db.get_unreconciled_rail_locks([]) == {}
        mock_core._execute_query_async.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_get_unreconciled_rail_locks_can_filter_by_intent_scope(
        self, trading_db, mock_core
    ) -> None:
        """Supports scope-aware lock reads for future inventory maintenance intents."""
        mock_core._execute_query_async.return_value = []

        await trading_db.get_unreconciled_rail_locks(
            ["usdc"],
            intent_scopes=["trade", "inventory"],
        )

        args, _ = mock_core._execute_query_async.call_args
        assert "intent_scope = ANY(%s)" in args[0]
        assert args[1] == (["usdc"], ["trade", "inventory"])

    @pytest.mark.asyncio
    async def test_has_unreconciled_maintenance_lock_returns_boolean(
        self, trading_db, mock_core
    ) -> None:
        """Returns True only when a matching maintenance lock row exists."""
        mock_core._execute_query_async.return_value = {"maintenance": 1}
        assert await trading_db.has_unreconciled_maintenance_lock("wsol") is True

        mock_core._execute_query_async.return_value = None
        assert await trading_db.has_unreconciled_maintenance_lock("wsol") is False

    @pytest.mark.asyncio
    async def test_has_unreconciled_maintenance_lock_wraps_db_errors(
        self, trading_db, mock_core
    ) -> None:
        """Wraps maintenance-lock lookup failures as QueryError."""
        mock_core._execute_query_async.side_effect = Exception("db")

        with pytest.raises(QueryError, match="Failed to check maintenance lock state"):
            await trading_db.has_unreconciled_maintenance_lock("wsol")

    @pytest.mark.asyncio
    async def test_get_bankroll_row_returns_typed_row(
        self, trading_db, mock_core
    ) -> None:
        """Returns the bankroll singleton row as a typed dataclass."""
        row_ts = datetime(2026, 4, 20, tzinfo=timezone.utc)
        mock_core._execute_query_async.return_value = {
            "id": 1,
            "balance_usd": "35.25",
            "updated_ts": row_ts,
        }

        result = await trading_db.get_bankroll_row()

        assert result is not None
        assert result.bankroll_id == 1
        assert result.balance_usd == Decimal("35.25")
        assert result.updated_ts == row_ts

    @pytest.mark.asyncio
    async def test_get_bankroll_bootstrap_state_returns_counts(
        self, trading_db, mock_core
    ) -> None:
        """Returns typed bootstrap/correction safety counts."""
        mock_core._execute_query_async.return_value = {
            "executed_trade_count": 1,
            "open_position_count": 2,
            "pending_capital_reservation_count": 3,
            "unreconciled_trade_intent_count": 4,
            "unreconciled_maintenance_intent_count": 5,
        }

        state = await trading_db.get_bankroll_bootstrap_state()

        assert state.executed_trade_count == 1
        assert state.open_position_count == 2
        assert state.pending_capital_reservation_count == 3
        assert state.unreconciled_trade_intent_count == 4
        assert state.unreconciled_maintenance_intent_count == 5
        assert state.unreconciled_trade_or_maintenance_intent_count == 9
        assert state.is_fresh_environment is False
        assert state.correction_apply_allowed is False
        args, _ = mock_core._execute_query_async.call_args
        sql = args[0]
        assert "execution_status = 'manual_required'" in sql
        assert "execution_status IN ('pending', 'executed')" in sql

    @pytest.mark.asyncio
    async def test_get_bankroll_drift_runtime_context_returns_lightweight_counts(
        self, trading_db, mock_core
    ) -> None:
        """Returns only the runtime detector counts needed per reconciliation interval."""
        mock_core._execute_query_async.return_value = {
            "pending_capital_reservation_count": 3,
            "unreconciled_trade_intent_count": 4,
            "unreconciled_maintenance_intent_count": 5,
        }

        context = await trading_db.get_bankroll_drift_runtime_context()

        assert context.pending_capital_reservation_count == 3
        assert context.unreconciled_trade_intent_count == 4
        assert context.unreconciled_maintenance_intent_count == 5
        args, _ = mock_core._execute_query_async.call_args
        sql = args[0]
        assert "FROM executed_trades" not in sql
        assert "FROM open_positions" not in sql
        assert "FROM capital_reservations" in sql
        assert "FROM execution_intents" in sql

    @pytest.mark.asyncio
    async def test_upsert_bankroll_balance_returns_new_balance(
        self, trading_db, mock_core
    ) -> None:
        """Upserts the singleton bankroll row and returns the persisted balance."""
        mock_core._execute_query_async.return_value = {"balance_usd": "44.00"}

        result = await trading_db.upsert_bankroll_balance(Decimal("44.00"))

        assert result == Decimal("44.00")
        args, _ = mock_core._execute_query_async.call_args
        assert "ON CONFLICT (id) DO UPDATE" in args[0]
        assert args[1] == (Decimal("44.00"),)


class TestCapitalReservations:
    """Tests for Two-Phase Protocol capital reservation helpers."""

    @pytest.mark.asyncio
    async def test_create_capital_reservation_returns_id(
        self, trading_db, mock_core
    ) -> None:
        """Creates reservation and returns new id."""
        mock_core._execute_query_async.return_value = {"id": 10}
        assert (
            await trading_db.create_capital_reservation("pool_123", Decimal("5.00"))
            == 10
        )

    @pytest.mark.asyncio
    async def test_create_capital_reservation_with_session(self, trading_db) -> None:
        """Uses session when provided."""
        session = AsyncMock()
        session.fetchone.return_value = {"id": 11}
        assert (
            await trading_db.create_capital_reservation(
                "pool_123", Decimal("5.00"), session=session
            )
            == 11
        )
        session.execute.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_create_capital_reservation_error_raises_query_error(
        self, trading_db, mock_core
    ) -> None:
        """Wraps DB errors as QueryError."""
        mock_core._execute_query_async.side_effect = Exception("db")
        with pytest.raises(QueryError, match="Failed to create reservation"):
            await trading_db.create_capital_reservation(
                "pool_123", Decimal("5.00"), session=None
            )

    @pytest.mark.asyncio
    async def test_get_pending_reservations_total_returns_decimal(
        self, trading_db, mock_core
    ) -> None:
        """Returns Decimal total and defaults to 0."""
        mock_core._execute_query_async.return_value = {"total": "12.34"}
        assert await trading_db.get_pending_reservations_total() == Decimal("12.34")

        mock_core._execute_query_async.return_value = None
        assert await trading_db.get_pending_reservations_total() == Decimal("0")

    @pytest.mark.asyncio
    async def test_get_pending_reservations_total_with_session(
        self, trading_db
    ) -> None:
        """Uses session.execute/fetchone when session is supplied."""
        session = AsyncMock()
        session.fetchone.return_value = {"total": "7.00"}
        assert await trading_db.get_pending_reservations_total(
            session=session
        ) == Decimal("7.00")
        session.execute.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_get_pending_reservations_total_error_raises_query_error(
        self, trading_db, mock_core
    ) -> None:
        """Wraps DB errors as QueryError."""
        mock_core._execute_query_async.side_effect = Exception("db")
        with pytest.raises(QueryError, match="Failed to get pending total"):
            await trading_db.get_pending_reservations_total(session=None)

    @pytest.mark.asyncio
    async def test_get_unbacked_pending_reservations_total_returns_decimal(
        self, trading_db, mock_core
    ) -> None:
        """Returns Decimal total for reservations not already backed by intent locks."""
        mock_core._execute_query_async.return_value = {"total": "23.45"}

        assert await trading_db.get_unbacked_pending_reservations_total() == Decimal(
            "23.45"
        )

        mock_core._execute_query_async.return_value = None
        assert await trading_db.get_unbacked_pending_reservations_total() == Decimal(
            "0"
        )

    @pytest.mark.asyncio
    async def test_get_unbacked_pending_reservations_total_with_session(
        self, trading_db
    ) -> None:
        """Uses session.execute/fetchone when session is supplied."""
        session = AsyncMock()
        session.fetchone.return_value = {"total": "11.00"}

        assert await trading_db.get_unbacked_pending_reservations_total(
            session=session
        ) == Decimal("11.00")
        session.execute.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_get_unbacked_pending_reservations_total_sql_treats_manual_required_with_real_tx_as_backed(
        self, trading_db, mock_core
    ) -> None:
        """Manual-reconciliation intents with real tx signatures keep reservations backed."""
        mock_core._execute_query_async.return_value = {"total": "0"}

        await trading_db.get_unbacked_pending_reservations_total()

        sql = mock_core._execute_query_async.call_args.args[0]
        assert "execution_status = 'manual_required'" in sql
        assert "intent.tx_signature IS NOT NULL" in sql
        assert "BTRIM(intent.tx_signature) <> ''" in sql
        assert "intent.tx_signature <> 'MISSING_TX'" in sql

    @pytest.mark.asyncio
    async def test_get_unbacked_pending_reservations_total_error_raises_query_error(
        self, trading_db, mock_core
    ) -> None:
        """Wraps DB errors as QueryError."""
        mock_core._execute_query_async.side_effect = Exception("db")
        with pytest.raises(
            QueryError, match="Failed to get unbacked pending reservations total"
        ):
            await trading_db.get_unbacked_pending_reservations_total(session=None)

    @pytest.mark.asyncio
    async def test_rollback_capital_reservation_true_false(
        self, trading_db, mock_core
    ) -> None:
        """Returns True when updated, False when no pending row matched."""
        mock_core._execute_query_async.return_value = {"id": 1}
        assert await trading_db.rollback_capital_reservation(1, notes="n") is True

        mock_core._execute_query_async.return_value = None
        assert await trading_db.rollback_capital_reservation(2) is False

    @pytest.mark.asyncio
    async def test_rollback_capital_reservation_with_session(self, trading_db) -> None:
        """Uses session.execute/fetchone when session is supplied."""
        session = AsyncMock()
        session.fetchone.return_value = {"id": 1}
        assert await trading_db.rollback_capital_reservation(1, session=session) is True
        session.execute.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_rollback_capital_reservation_error_raises_query_error(
        self, trading_db, mock_core
    ) -> None:
        """Wraps DB errors as QueryError."""
        mock_core._execute_query_async.side_effect = Exception("db")
        with pytest.raises(QueryError, match="Failed to rollback reservation"):
            await trading_db.rollback_capital_reservation(1, session=None)

    @pytest.mark.asyncio
    async def test_commit_capital_reservation_returns_balance_or_none(
        self, trading_db, mock_core
    ) -> None:
        """Returns new balance or None on failure."""
        mock_core._execute_query_async.return_value = {"balance_usd": "99.00"}
        assert await trading_db.commit_capital_reservation(
            1, actual_cost_usd=None, min_reserve=Decimal("10.00")
        ) == Decimal("99.00")

        mock_core._execute_query_async.return_value = None
        assert (
            await trading_db.commit_capital_reservation(
                2, actual_cost_usd=Decimal("1.00"), min_reserve=Decimal("10.00")
            )
            is None
        )

    @pytest.mark.asyncio
    async def test_commit_capital_reservation_with_session(self, trading_db) -> None:
        """Uses session.execute/fetchone when session is supplied."""
        session = AsyncMock()
        session.fetchone.return_value = {"balance_usd": "90.00"}
        assert await trading_db.commit_capital_reservation(
            1,
            actual_cost_usd=Decimal("2.00"),
            min_reserve=Decimal("10.00"),
            session=session,
        ) == Decimal("90.00")
        session.execute.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_commit_capital_reservation_error_raises_query_error(
        self, trading_db, mock_core
    ) -> None:
        """Wraps DB errors as QueryError."""
        mock_core._execute_query_async.side_effect = Exception("db")
        with pytest.raises(QueryError, match="Failed to commit reservation"):
            await trading_db.commit_capital_reservation(
                1, actual_cost_usd=None, min_reserve=Decimal("10.00"), session=None
            )

    @pytest.mark.asyncio
    async def test_book_revenue_atomic_returns_new_balance(
        self, trading_db, mock_core
    ) -> None:
        """Books revenue and returns updated balance."""
        mock_core._execute_query_async.return_value = {"balance_usd": "101.00"}
        assert await trading_db.book_revenue_atomic(Decimal("1.00")) == Decimal(
            "101.00"
        )

    @pytest.mark.asyncio
    async def test_book_revenue_atomic_with_session_and_error(
        self, trading_db, mock_core
    ) -> None:
        """Uses session branch and wraps DB errors as QueryError."""
        session = AsyncMock()
        session.fetchone.return_value = {"balance_usd": "102.00"}
        assert await trading_db.book_revenue_atomic(
            Decimal("1.00"), session=session
        ) == Decimal("102.00")

        mock_core._execute_query_async.side_effect = Exception("db")
        with pytest.raises(QueryError, match="Failed to book revenue"):
            await trading_db.book_revenue_atomic(Decimal("1.00"), session=None)

    @pytest.mark.asyncio
    async def test_get_pending_reservations_without_positions_returns_list(
        self, trading_db, mock_core
    ) -> None:
        """Returns list of stuck reservations."""
        mock_core._execute_query_async.return_value = [{"id": 1}]
        assert await trading_db.get_pending_reservations_without_positions() == [
            {"id": 1}
        ]

    @pytest.mark.asyncio
    async def test_get_pending_reservations_without_positions_with_session_and_error(
        self, trading_db, mock_core
    ) -> None:
        """Uses session branch and wraps DB errors as QueryError."""
        session = AsyncMock()
        session.fetchall.return_value = [{"id": 1}]
        assert await trading_db.get_pending_reservations_without_positions(
            session=session
        ) == [{"id": 1}]

        mock_core._execute_query_async.side_effect = Exception("db")
        with pytest.raises(QueryError, match="Failed to get stuck reservations"):
            await trading_db.get_pending_reservations_without_positions(session=None)

    @pytest.mark.asyncio
    async def test_get_pending_reservation_id_for_pool_returns_optional_id(
        self, trading_db, mock_core
    ) -> None:
        """Returns the pending reservation id for a pool when present."""
        mock_core._execute_query_async.return_value = {"id": 17}
        assert await trading_db.get_pending_reservation_id_for_pool("pool_123") == 17

        mock_core._execute_query_async.return_value = None
        assert await trading_db.get_pending_reservation_id_for_pool("pool_123") is None

    @pytest.mark.asyncio
    async def test_get_pending_reservation_id_for_pool_with_session_and_error(
        self, trading_db, mock_core
    ) -> None:
        """Uses session fetching and wraps DB failures as QueryError."""
        session = AsyncMock()
        session.fetchone.return_value = {"id": 18}
        assert (
            await trading_db.get_pending_reservation_id_for_pool(
                "pool_123", session=session
            )
            == 18
        )

        mock_core._execute_query_async.side_effect = Exception("db")
        with pytest.raises(
            QueryError, match="Failed to get pending reservation for pool"
        ):
            await trading_db.get_pending_reservation_id_for_pool("pool_123")


class TestInventorySnapshotLogging:
    """Tests for inventory snapshot logging."""

    @pytest.mark.asyncio
    async def test_record_inventory_snapshot_returns_id(
        self, trading_db, mock_core
    ) -> None:
        """Inserts a snapshot row and returns id."""
        mock_core._execute_query_async.return_value = {"id": 1}
        snapshot_id = await trading_db.record_inventory_snapshot(
            sol_balance_lamports=1,
            usdc_balance_lamports=2,
            sol_usd_rate=Decimal("100.0"),
            idle_inventory_nav_usd=Decimal("200.0"),
            status="VALID",
            usd1_balance_lamports=3,
            aggregate_stable_nav_usd=Decimal("5.0"),
            stablecoin_operational_floor_usd=Decimal("10.0"),
            usdc_floor_ratio=Decimal("0.2"),
            usd1_floor_ratio=Decimal("0.3"),
        )
        assert snapshot_id == 1

    @pytest.mark.asyncio
    async def test_record_inventory_snapshot_with_session_and_error(
        self, trading_db, mock_core
    ) -> None:
        """Uses session branch and wraps DB errors as QueryError."""
        session = AsyncMock()
        session.fetchone.return_value = {"id": 2}
        assert (
            await trading_db.record_inventory_snapshot(
                sol_balance_lamports=1,
                usdc_balance_lamports=2,
                sol_usd_rate=None,
                idle_inventory_nav_usd=None,
                status="PRICE_UNAVAILABLE",
                usd1_balance_lamports=3,
                session=session,
            )
            == 2
        )

        mock_core._execute_query_async.side_effect = Exception("db")
        with pytest.raises(QueryError, match="Failed to record inventory"):
            await trading_db.record_inventory_snapshot(
                sol_balance_lamports=1,
                usdc_balance_lamports=2,
                sol_usd_rate=None,
                idle_inventory_nav_usd=None,
                status="PRICE_UNAVAILABLE",
                session=None,
            )


# =====================================================================
# Coverage: ON CONFLICT DO NOTHING path (line 157)
# =====================================================================


class TestInsertPositionOnConflictPath:
    """ON CONFLICT DO NOTHING produces no RETURNING row."""

    @pytest.mark.asyncio
    async def test_on_conflict_do_nothing_returns_duplicate_tx_sig(
        self, trading_db, mock_core
    ):
        """Insert that silently conflicts returns PositionExists(duplicate_tx_sig)."""
        mock_core._execute_query_async.return_value = None

        result = await trading_db.insert_open_position(
            "pool_123",
            "token_456",
            "tx_dup",
            Decimal("1.5"),
            Decimal("100"),
            USDC_MINT_ADDRESS,
        )

        assert isinstance(result, PositionExists)
        assert result.code == "duplicate_tx_sig"
        assert "tx_dup" in result.message


# =====================================================================
# Edge cases: None / empty / boundary returns
# =====================================================================


class TestNoneAndBoundaryReturns:
    """Verify correct handling of None, empty, and boundary returns."""

    @pytest.mark.asyncio
    async def test_get_pool_liquidity_age_row_none(self, trading_db, mock_core):
        """Returns None when query returns no row at all."""
        mock_core._execute_query_async.return_value = None
        assert await trading_db.get_pool_liquidity_age_seconds("missing") is None

    @pytest.mark.asyncio
    async def test_update_enrichment_no_matching_row(self, trading_db, mock_core):
        """Returns False when no OPEN position matches."""
        mock_core._execute_query_async.return_value = 0
        assert await trading_db.update_position_enrichment(999, None, None) is False

    @pytest.mark.asyncio
    async def test_update_status_no_matching_row(self, trading_db, mock_core):
        """Returns False when position ID doesn't exist."""
        mock_core._execute_query_async.return_value = 0
        assert await trading_db.update_position_status(999, "SOLD") is False

    @pytest.mark.asyncio
    async def test_get_positions_by_status_none_returns_empty_list(
        self, trading_db, mock_core
    ):
        """Core returning None yields empty list via ``or []``."""
        mock_core._execute_query_async.return_value = None
        assert await trading_db.get_positions_by_status(["OPEN"]) == []

    @pytest.mark.asyncio
    async def test_get_recent_positions_none_returns_empty_list(
        self, trading_db, mock_core
    ):
        """Core returning None yields empty list via ``or []``."""
        mock_core._execute_query_async.return_value = None
        assert await trading_db.get_recent_positions_for_pool("p", ["OPEN"], 15) == []

    @pytest.mark.asyncio
    async def test_get_and_lock_monitor_empty_fetchall(self, trading_db):
        """Empty/None fetchall returns empty list."""
        session = AsyncMock()
        session.fetchall.return_value = None
        assert await trading_db.get_and_lock_monitor_candidates(session, 10) == []

    @pytest.mark.asyncio
    async def test_commit_settlement_no_bankroll_row(self, trading_db, mock_core):
        """Returns None when bankroll row doesn't exist (no-session path)."""
        mock_core._execute_query_async.return_value = None
        assert await trading_db.commit_settlement_atomic(Decimal("100")) is None

    @pytest.mark.asyncio
    async def test_commit_settlement_session_no_bankroll_row(self, trading_db):
        """Returns None when bankroll row doesn't exist (session path)."""
        session = AsyncMock()
        session.fetchone.return_value = None
        assert (
            await trading_db.commit_settlement_atomic(Decimal("100"), session=session)
            is None
        )

    @pytest.mark.asyncio
    async def test_book_revenue_no_bankroll_row(self, trading_db, mock_core):
        """Returns None when bankroll row doesn't exist."""
        mock_core._execute_query_async.return_value = None
        assert await trading_db.book_revenue_atomic(Decimal("100")) is None

    @pytest.mark.asyncio
    async def test_book_revenue_session_no_bankroll_row(self, trading_db):
        """Session path returns None when bankroll row doesn't exist."""
        session = AsyncMock()
        session.fetchone.return_value = None
        assert (
            await trading_db.book_revenue_atomic(Decimal("1"), session=session) is None
        )

    @pytest.mark.asyncio
    async def test_record_inventory_no_returning_row(self, trading_db, mock_core):
        """Returns None when INSERT produces no RETURNING row."""
        mock_core._execute_query_async.return_value = None
        assert await trading_db.record_inventory_snapshot(0, 0, None, None, "X") is None

    @pytest.mark.asyncio
    async def test_create_capital_reservation_duplicate(self, trading_db, mock_core):
        """ON CONFLICT DO NOTHING returns None for duplicate PENDING reservation."""
        mock_core._execute_query_async.return_value = None
        assert await trading_db.create_capital_reservation("pool", Decimal("5")) is None

    @pytest.mark.asyncio
    async def test_get_stale_claims_uses_default_timeout(self, trading_db, mock_core):
        """Default timeout is 10 minutes."""
        mock_core._execute_query_async.return_value = []
        await trading_db.get_stale_claims()
        assert mock_core._execute_query_async.call_args[0][1] == (10,)


# =====================================================================
# Edge cases: argument variations
# =====================================================================


class TestArgumentVariations:
    """Test non-default argument paths and key fallbacks."""

    @pytest.mark.asyncio
    async def test_insert_position_custom_optional_params(self, trading_db, mock_core):
        """Custom payout_bucket, target_multiple, max_hold_hours pass through."""
        mock_core._execute_query_async.return_value = {"id": 99}
        await trading_db.insert_open_position(
            "pool",
            "token",
            "tx",
            Decimal("1"),
            Decimal("1"),
            USDC_MINT_ADDRESS,
            payout_bucket=5,
            target_multiple=Decimal("3.5"),
            max_hold_hours=12,
        )
        params = mock_core._execute_query_async.call_args[1]["params"]
        assert params == (
            "pool",
            "token",
            "tx",
            Decimal("1"),
            Decimal("1"),
            USDC_MINT_ADDRESS,
            5,
            Decimal("3.5"),
            12,
        )

    @pytest.mark.asyncio
    async def test_manual_reconciliation_without_tx_signature(self, trading_db):
        """Notes omit tx section when tx_signature is None."""
        session = AsyncMock()
        await trading_db.update_intent_manual_reconciliation(
            session, "intent", reason="timeout"
        )
        notes = session.execute.call_args[0][1][0]
        assert "timeout" in notes
        assert "Tx:" not in notes

    @pytest.mark.asyncio
    async def test_insert_trade_fee_sol_lamports_key_fallback(self, trading_db):
        """fee_sol_lamports key takes precedence over fee_lamports."""
        session = AsyncMock()
        session.fetchone.return_value = {"id": 42}
        await trading_db.insert_executed_trade(
            session,
            {
                "position_id": 1,
                "pool_address": "pool",
                "side": "BUY",
                "tx_sig": "sig",
                "qty": Decimal("50"),
                "price_usd": Decimal("2"),
                "fee_sol_lamports": 7000,
            },
        )
        params = session.execute.call_args[0][1]
        # fee_sol_lamports moved from index 8 to index 10
        # after adding qty_in + qty_out columns.
        assert params[10] == 7000

    @pytest.mark.asyncio
    async def test_get_buy_fee_for_position_returns_decimal(self, trading_db):
        """BUY fee lookup returns a Decimal when the executed_trades row exists."""
        trading_db.core._execute_query_async = AsyncMock(
            return_value={"fee_usd": "0.012345"}
        )
        fee = await trading_db.get_buy_fee_for_position(position_id=42)
        assert fee == Decimal("0.012345")

    @pytest.mark.asyncio
    async def test_get_buy_fee_for_position_returns_none_when_no_row(self, trading_db):
        """Missing BUY row (legacy positions) returns None, not an error."""
        trading_db.core._execute_query_async = AsyncMock(return_value=None)
        fee = await trading_db.get_buy_fee_for_position(position_id=42)
        assert fee is None

    @pytest.mark.asyncio
    async def test_get_buy_fee_for_position_returns_none_when_fee_null(
        self, trading_db
    ):
        """Row present but NULL fee_usd resolves to None so PnL degrades gracefully."""
        trading_db.core._execute_query_async = AsyncMock(return_value={"fee_usd": None})
        fee = await trading_db.get_buy_fee_for_position(position_id=42)
        assert fee is None

    @pytest.mark.asyncio
    async def test_get_buy_fee_for_position_swallows_db_errors(self, trading_db):
        """DB errors return None so the SELL path can fall back fee-exclusive."""
        trading_db.core._execute_query_async = AsyncMock(
            side_effect=RuntimeError("db down")
        )
        fee = await trading_db.get_buy_fee_for_position(position_id=42)
        assert fee is None

    @pytest.mark.asyncio
    async def test_get_buy_fee_for_position_none_position_id(self, trading_db):
        """No position_id means nothing to look up."""
        trading_db.core._execute_query_async = AsyncMock()
        fee = await trading_db.get_buy_fee_for_position(position_id=None)
        assert fee is None
        trading_db.core._execute_query_async.assert_not_called()

    @pytest.mark.asyncio
    async def test_mark_predictions_failed_empty_list(self, trading_db):
        """Empty list delegates to clear_claims_and_mark_failed which early-returns."""
        session = AsyncMock()
        await trading_db.mark_predictions_failed(session, [])
        session.execute.assert_not_called()


# =====================================================================
# Logger failure survival — covers all inner except Exception: pass guards
# =====================================================================


class TestLoggerFailureSurvival:
    """Errors propagate correctly even when the logger itself raises.

    Covers the defensive ``try: self.logger.error/warning(...)
    except Exception: pass`` guards found in every error path.
    """

    @pytest.fixture
    def broken_logger_db(self, mock_core):
        """TradingDataAccess whose logger raises on every call."""
        dal = TradingDataAccess(core=mock_core)
        dal.logger = MagicMock()
        dal.logger.error.side_effect = RuntimeError("logger broken")
        dal.logger.warning.side_effect = RuntimeError("logger broken")
        dal.logger.debug.side_effect = RuntimeError("logger broken")
        dal.logger.info.side_effect = RuntimeError("logger broken")
        return dal

    # -- Core-routed methods: _execute_query_async raises → QueryError --

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "method,args",
        [
            ("update_position_enrichment", (1, 3, Decimal("2.5"))),
            ("update_position_status", (5, "SOLD")),
            ("get_positions_by_status", (["OPEN"],)),
            ("get_recent_positions_for_pool", ("pool", ["SOLD"], 15)),
            ("get_stale_claims", ()),
            ("get_bankroll_balance", ()),
            ("reserve_capital_atomic", (Decimal("100"), Decimal("1000"))),
            ("commit_settlement_atomic", (Decimal("100"),)),
            ("get_latest_liquidity", ("pool",)),
            ("get_latest_liquidity_with_timestamp", ("pool",)),
            ("get_latest_token_price_with_timestamp", ("token",)),
            ("get_latest_pool_snapshot_with_tokens", ("pool",)),
            ("get_latest_oracle_committee_snapshots", (["pool"],)),
            ("update_security_result", ("pool", {"score": 85}, "passed")),
            ("update_pending_tx_sig", ("pool", "sig")),
            ("create_capital_reservation", ("pool", Decimal("5"))),
            ("get_pending_reservations_total", ()),
            ("rollback_capital_reservation", (1,)),
            ("commit_capital_reservation", (1, None, Decimal("10"))),
            ("book_revenue_atomic", (Decimal("1"),)),
            ("get_pending_reservations_without_positions", ()),
            ("record_inventory_snapshot", (1, 2, None, None, "VALID")),
        ],
    )
    async def test_core_error_propagates_despite_broken_logger(
        self, method, args, broken_logger_db, mock_core
    ):
        """QueryError still raised when logger.error itself throws."""
        mock_core._execute_query_async.side_effect = Exception("db boom")
        with pytest.raises(QueryError):
            await getattr(broken_logger_db, method)(*args)

    # -- Session-routed methods: session.execute raises → QueryError --

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "method,extra_args",
        [
            ("get_and_lock_monitor_candidates", (10,)),
            ("get_and_lock_unprocessed_predictions", (10, "w")),
            ("mark_predictions_processed", ([1, 2],)),
            ("mark_predictions_skipped", (["pool1"],)),
            ("insert_executed_trade", ({"tx_sig": "tx", "side": "BUY"},)),
            ("update_intent_reconciled", ("intent",)),
            ("update_intent_manual_reconciliation", ("intent", "reason")),
        ],
    )
    async def test_session_error_propagates_despite_broken_logger(
        self, method, extra_args, broken_logger_db
    ):
        """QueryError still raised when logger.error itself throws."""
        mock_session = AsyncMock()
        mock_session.execute.side_effect = Exception("session boom")
        with pytest.raises(QueryError):
            await getattr(broken_logger_db, method)(mock_session, *extra_args)

    # -- insert_open_position: returns error objects rather than raising --

    @pytest.mark.asyncio
    async def test_insert_unique_violation_survives_broken_logger(
        self, broken_logger_db, mock_core
    ):
        """PositionExists returned despite logger.warning failure."""
        mock_core._execute_query_async.side_effect = UNIQUE_VIOLATION_ERROR("dup")
        result = await broken_logger_db.insert_open_position(
            "pool",
            "token",
            "tx",
            Decimal("1"),
            Decimal("1"),
            USDC_MINT_ADDRESS,
        )
        assert isinstance(result, PositionExists)
        assert result.code == "active_position_conflict"

    @pytest.mark.asyncio
    async def test_insert_general_error_survives_broken_logger(
        self, broken_logger_db, mock_core
    ):
        """PositionCreateFailed returned despite logger.error failure."""
        mock_core._execute_query_async.side_effect = Exception("db error")
        result = await broken_logger_db.insert_open_position(
            "pool",
            "token",
            "tx",
            Decimal("1"),
            Decimal("1"),
            USDC_MINT_ADDRESS,
        )
        assert isinstance(result, PositionCreateFailed)
        assert result.code == "db_error"


# =====================================================================
# _json_sanitize boundary / poison-pill inputs
# =====================================================================


class TestJsonSanitizeBoundaries:
    """Boundary and poison-pill inputs for _json_sanitize."""

    def test_none_round_trips(self):
        assert TradingDataAccess._json_sanitize(None) is None

    def test_primitive_string(self):
        assert TradingDataAccess._json_sanitize("hello") == "hello"

    def test_primitive_int(self):
        assert TradingDataAccess._json_sanitize(42) == 42

    def test_primitive_float(self):
        assert TradingDataAccess._json_sanitize(3.14) == 3.14

    def test_primitive_bool(self):
        assert TradingDataAccess._json_sanitize(True) is True

    def test_list_round_trips(self):
        assert TradingDataAccess._json_sanitize([1, "two", 3]) == [1, "two", 3]

    def test_empty_dict(self):
        assert TradingDataAccess._json_sanitize({}) == {}

    def test_decimal_becomes_string(self):
        """Decimal is not JSON-serializable; _default returns str(decimal)."""
        result = TradingDataAccess._json_sanitize({"price": Decimal("1.2345")})
        assert result == {"price": "1.2345"}

    def test_object_with_only_dunder_dict(self):
        """Falls back to __dict__ when model_dump/dict absent."""

        class Plain:
            def __init__(self):
                self.x = 1

        assert TradingDataAccess._json_sanitize(Plain()) == {"x": 1}

    def test_model_dump_returning_non_serializable_value(self):
        """model_dump result containing Decimal gets serialized via _default."""
        mock = MagicMock()
        mock.model_dump.return_value = {"amount": Decimal("9.99")}
        result = TradingDataAccess._json_sanitize(mock)
        assert result == {"amount": "9.99"}
