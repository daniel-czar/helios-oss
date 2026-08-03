"""Tests for helios.schemas.volume module.

This module tests the core data structures used for swap transactions,
volume windows, and pool volume state tracking.
"""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
from decimal import Decimal

import pytest

from helios.schemas.volume import (
    SwapDirection,
    InstructionType,
    SwapInstruction,
    SwapLogEntry,
    SwapTransaction,
    VolumeWindow,
    PoolVolumeState,
)


# --- Fixtures ---


@pytest.fixture
def sample_timestamp():
    """Standard timestamp for testing."""
    return datetime(2024, 1, 15, 12, 30, 45, tzinfo=timezone.utc)


@pytest.fixture
def sample_swap_transaction(sample_timestamp):
    """A complete SwapTransaction for testing."""
    return SwapTransaction(
        signature="5xyz123abc",
        slot=200000000,
        timestamp=sample_timestamp,
        pool_id="POOL_ABC123",
        instruction_type=InstructionType.SWAP_BASE_IN,
        base_mint="BASE_MINT",
        quote_mint="QUOTE_MINT",
        base_decimals=9,
        quote_decimals=6,
        input_amount_raw=1_000_000_000,
        output_amount_raw=100_000_000,
        input_amount_ui=Decimal("1.0"),
        output_amount_ui=Decimal("100.0"),
        direction=SwapDirection.BASE_TO_QUOTE,
        input_token="base",
        output_token="quote",
        price_per_token=Decimal("100.0"),
        volume_usd=Decimal("100.0"),
    )


@pytest.fixture
def sample_volume_window(sample_timestamp):
    """A VolumeWindow for testing."""
    return VolumeWindow(
        pool_id="POOL_ABC123",
        window_start=sample_timestamp,
        window_end=sample_timestamp + timedelta(seconds=15),
        window_type="15s",
    )


# --- Test SwapDirection Enum ---


class TestSwapDirection:
    """Tests for SwapDirection enum."""

    def test_base_to_quote_value(self):
        """BASE_TO_QUOTE should have value 1."""
        assert SwapDirection.BASE_TO_QUOTE == 1
        assert SwapDirection.BASE_TO_QUOTE.value == 1

    def test_quote_to_base_value(self):
        """QUOTE_TO_BASE should have value 2."""
        assert SwapDirection.QUOTE_TO_BASE == 2
        assert SwapDirection.QUOTE_TO_BASE.value == 2

    def test_enum_members(self):
        """Should have exactly two members."""
        assert len(SwapDirection) == 2
        assert set(SwapDirection.__members__.keys()) == {
            "BASE_TO_QUOTE",
            "QUOTE_TO_BASE",
        }

    def test_is_int_enum(self):
        """Should be IntEnum compatible with integers."""
        assert SwapDirection.BASE_TO_QUOTE == 1
        assert SwapDirection.QUOTE_TO_BASE == 2
        assert isinstance(SwapDirection.BASE_TO_QUOTE, int)

    def test_can_compare_with_int(self):
        """Should be comparable with plain integers."""
        assert SwapDirection.BASE_TO_QUOTE == 1
        assert SwapDirection.QUOTE_TO_BASE == 2
        assert not (SwapDirection.BASE_TO_QUOTE == 2)

    def test_can_use_in_arithmetic(self):
        """IntEnum should work in arithmetic expressions."""
        result = SwapDirection.BASE_TO_QUOTE + SwapDirection.QUOTE_TO_BASE
        assert result == 3

    def test_hashable(self):
        """Should be hashable for use in sets and dicts."""
        directions = {SwapDirection.BASE_TO_QUOTE, SwapDirection.QUOTE_TO_BASE}
        assert len(directions) == 2

    def test_from_value(self):
        """Should be constructible from integer value."""
        assert SwapDirection(1) == SwapDirection.BASE_TO_QUOTE
        assert SwapDirection(2) == SwapDirection.QUOTE_TO_BASE

    def test_invalid_value_raises(self):
        """Invalid value should raise ValueError."""
        with pytest.raises(ValueError):
            SwapDirection(0)
        with pytest.raises(ValueError):
            SwapDirection(3)


# --- Test InstructionType Enum ---


class TestInstructionType:
    """Tests for InstructionType enum."""

    def test_deposit_value(self):
        """DEPOSIT should have value 3."""
        assert InstructionType.DEPOSIT == 3

    def test_withdraw_value(self):
        """WITHDRAW should have value 4."""
        assert InstructionType.WITHDRAW == 4

    def test_swap_base_in_value(self):
        """SWAP_BASE_IN should have value 9."""
        assert InstructionType.SWAP_BASE_IN == 9

    def test_swap_base_out_value(self):
        """SWAP_BASE_OUT should have value 11."""
        assert InstructionType.SWAP_BASE_OUT == 11

    def test_enum_members(self):
        """Should have exactly four members."""
        assert len(InstructionType) == 4
        expected = {"DEPOSIT", "WITHDRAW", "SWAP_BASE_IN", "SWAP_BASE_OUT"}
        assert set(InstructionType.__members__.keys()) == expected

    def test_is_int_enum(self):
        """Should be IntEnum compatible with integers."""
        assert isinstance(InstructionType.SWAP_BASE_IN, int)

    def test_from_value(self):
        """Should be constructible from integer value."""
        assert InstructionType(3) == InstructionType.DEPOSIT
        assert InstructionType(4) == InstructionType.WITHDRAW
        assert InstructionType(9) == InstructionType.SWAP_BASE_IN
        assert InstructionType(11) == InstructionType.SWAP_BASE_OUT

    def test_invalid_value_raises(self):
        """Invalid value should raise ValueError."""
        with pytest.raises(ValueError):
            InstructionType(0)
        with pytest.raises(ValueError):
            InstructionType(10)


# --- Test SwapInstruction Dataclass ---


class TestSwapInstruction:
    """Tests for SwapInstruction dataclass."""

    def test_swap_base_in_instruction(self):
        """Should create SwapBaseIn instruction correctly."""
        instr = SwapInstruction(
            discriminator=9,
            instruction_type=InstructionType.SWAP_BASE_IN,
            amount_in=1000000,
            minimum_amount_out=900000,
        )
        assert instr.discriminator == 9
        assert instr.instruction_type == InstructionType.SWAP_BASE_IN
        assert instr.amount_in == 1000000
        assert instr.minimum_amount_out == 900000
        assert instr.max_amount_in is None
        assert instr.amount_out is None

    def test_swap_base_out_instruction(self):
        """Should create SwapBaseOut instruction correctly."""
        instr = SwapInstruction(
            discriminator=11,
            instruction_type=InstructionType.SWAP_BASE_OUT,
            max_amount_in=1100000,
            amount_out=1000000,
        )
        assert instr.discriminator == 11
        assert instr.instruction_type == InstructionType.SWAP_BASE_OUT
        assert instr.max_amount_in == 1100000
        assert instr.amount_out == 1000000
        assert instr.amount_in is None

    def test_frozen_dataclass(self):
        """SwapInstruction should be immutable (frozen)."""
        instr = SwapInstruction(
            discriminator=9,
            instruction_type=InstructionType.SWAP_BASE_IN,
        )
        with pytest.raises(AttributeError):
            instr.discriminator = 10

    def test_hashable(self):
        """Frozen dataclass should be hashable."""
        instr = SwapInstruction(
            discriminator=9,
            instruction_type=InstructionType.SWAP_BASE_IN,
        )
        hash(instr)  # Should not raise

    def test_equality(self):
        """Should support equality comparison."""
        instr1 = SwapInstruction(
            discriminator=9,
            instruction_type=InstructionType.SWAP_BASE_IN,
            amount_in=1000,
        )
        instr2 = SwapInstruction(
            discriminator=9,
            instruction_type=InstructionType.SWAP_BASE_IN,
            amount_in=1000,
        )
        instr3 = SwapInstruction(
            discriminator=9,
            instruction_type=InstructionType.SWAP_BASE_IN,
            amount_in=2000,
        )
        assert instr1 == instr2
        assert instr1 != instr3


# --- Test SwapLogEntry Dataclass ---


class TestSwapLogEntry:
    """Tests for SwapLogEntry dataclass."""

    def test_swap_base_in_log_entry(self):
        """Should create SwapBaseIn log entry correctly."""
        entry = SwapLogEntry(
            log_type=3,
            direction=SwapDirection.BASE_TO_QUOTE,
            user_source=100000000,
            pool_coin_after=500000000000,
            pool_pc_after=50000000000,
            amount_in=100000000,
            minimum_out=9000000,
            out_amount=9500000,
        )
        assert entry.log_type == 3
        assert entry.direction == SwapDirection.BASE_TO_QUOTE
        assert entry.pool_coin_after == 500000000000
        assert entry.pool_pc_after == 50000000000
        assert entry.amount_in == 100000000
        assert entry.out_amount == 9500000

    def test_swap_base_out_log_entry(self):
        """Should create SwapBaseOut log entry correctly."""
        entry = SwapLogEntry(
            log_type=4,
            direction=SwapDirection.QUOTE_TO_BASE,
            user_source=100000000,
            pool_coin_after=499000000000,
            pool_pc_after=50100000000,
            max_in=110000000,
            amount_out_requested=100000000,
            deduct_in=105000000,
        )
        assert entry.log_type == 4
        assert entry.direction == SwapDirection.QUOTE_TO_BASE
        assert entry.max_in == 110000000
        assert entry.deduct_in == 105000000

    def test_frozen_dataclass(self):
        """SwapLogEntry should be immutable (frozen)."""
        entry = SwapLogEntry(
            log_type=3,
            direction=SwapDirection.BASE_TO_QUOTE,
            user_source=100,
            pool_coin_after=500,
            pool_pc_after=50,
        )
        with pytest.raises(AttributeError):
            entry.log_type = 4

    def test_default_optional_fields(self):
        """Optional fields should default to None."""
        entry = SwapLogEntry(
            log_type=3,
            direction=SwapDirection.BASE_TO_QUOTE,
            user_source=100,
            pool_coin_after=500,
            pool_pc_after=50,
        )
        assert entry.amount_in is None
        assert entry.minimum_out is None
        assert entry.out_amount is None
        assert entry.max_in is None
        assert entry.amount_out_requested is None
        assert entry.deduct_in is None


# --- Test SwapTransaction Dataclass ---


class TestSwapTransaction:
    """Tests for SwapTransaction dataclass."""

    def test_basic_creation(self, sample_swap_transaction):
        """Should create SwapTransaction with all required fields."""
        tx = sample_swap_transaction
        assert tx.signature == "5xyz123abc"
        assert tx.slot == 200000000
        assert tx.pool_id == "POOL_ABC123"
        assert tx.instruction_type == InstructionType.SWAP_BASE_IN
        assert tx.base_mint == "BASE_MINT"
        assert tx.quote_mint == "QUOTE_MINT"
        assert tx.base_decimals == 9
        assert tx.quote_decimals == 6

    def test_amounts(self, sample_swap_transaction):
        """Should store raw and UI amounts correctly."""
        tx = sample_swap_transaction
        assert tx.input_amount_raw == 1_000_000_000
        assert tx.output_amount_raw == 100_000_000
        assert tx.input_amount_ui == Decimal("1.0")
        assert tx.output_amount_ui == Decimal("100.0")

    def test_direction_fields(self, sample_swap_transaction):
        """Should store direction information correctly."""
        tx = sample_swap_transaction
        assert tx.direction == SwapDirection.BASE_TO_QUOTE
        assert tx.input_token == "base"
        assert tx.output_token == "quote"

    def test_pricing_fields(self, sample_swap_transaction):
        """Should store pricing information correctly."""
        tx = sample_swap_transaction
        assert tx.price_per_token == Decimal("100.0")
        assert tx.volume_usd == Decimal("100.0")

    def test_default_optional_fields(self, sample_timestamp):
        """Optional fields should have correct defaults."""
        tx = SwapTransaction(
            signature="sig",
            slot=1,
            timestamp=sample_timestamp,
            pool_id="pool",
            instruction_type=InstructionType.SWAP_BASE_IN,
            base_mint="base",
            quote_mint="quote",
            base_decimals=9,
            quote_decimals=6,
            input_amount_raw=1000,
            output_amount_raw=100,
            input_amount_ui=Decimal("1.0"),
            output_amount_ui=Decimal("0.1"),
            direction=SwapDirection.BASE_TO_QUOTE,
            input_token="base",
            output_token="quote",
        )
        assert tx.price_per_token is None
        assert tx.volume_usd is None
        assert tx.pool_coin_after is None
        assert tx.pool_pc_after is None
        assert tx.trader_wallet is None
        assert tx.fee_amount is None
        assert tx.slippage is None
        assert tx.is_valid is True
        assert tx.validation_errors == []

    def test_validation_errors_list(self, sample_timestamp):
        """Should store validation errors as mutable list."""
        tx = SwapTransaction(
            signature="sig",
            slot=1,
            timestamp=sample_timestamp,
            pool_id="pool",
            instruction_type=InstructionType.SWAP_BASE_IN,
            base_mint="base",
            quote_mint="quote",
            base_decimals=9,
            quote_decimals=6,
            input_amount_raw=1000,
            output_amount_raw=100,
            input_amount_ui=Decimal("1.0"),
            output_amount_ui=Decimal("0.1"),
            direction=SwapDirection.BASE_TO_QUOTE,
            input_token="base",
            output_token="quote",
            is_valid=False,
            validation_errors=["Error 1", "Error 2"],
        )
        assert tx.is_valid is False
        assert len(tx.validation_errors) == 2
        assert "Error 1" in tx.validation_errors

    def test_mutable_dataclass(self, sample_swap_transaction):
        """SwapTransaction is mutable (not frozen)."""
        tx = sample_swap_transaction
        tx.is_valid = False  # Should not raise
        assert tx.is_valid is False

    def test_with_post_swap_reserves(self, sample_timestamp):
        """Should store post-swap reserves."""
        tx = SwapTransaction(
            signature="sig",
            slot=1,
            timestamp=sample_timestamp,
            pool_id="pool",
            instruction_type=InstructionType.SWAP_BASE_IN,
            base_mint="base",
            quote_mint="quote",
            base_decimals=9,
            quote_decimals=6,
            input_amount_raw=1000,
            output_amount_raw=100,
            input_amount_ui=Decimal("1.0"),
            output_amount_ui=Decimal("0.1"),
            direction=SwapDirection.BASE_TO_QUOTE,
            input_token="base",
            output_token="quote",
            pool_coin_after=500_000_000_000,
            pool_pc_after=50_000_000_000,
        )
        assert tx.pool_coin_after == 500_000_000_000
        assert tx.pool_pc_after == 50_000_000_000


# --- Test VolumeWindow Dataclass ---


class TestVolumeWindow:
    """Tests for VolumeWindow dataclass."""

    def test_basic_creation(self, sample_volume_window):
        """Should create VolumeWindow with basic fields."""
        window = sample_volume_window
        assert window.pool_id == "POOL_ABC123"
        assert window.window_type == "15s"
        assert window.window_end == window.window_start + timedelta(seconds=15)

    def test_default_counters(self, sample_volume_window):
        """Counter fields should default to zero."""
        window = sample_volume_window
        assert window.swap_count == 0
        assert window.unique_traders == 0
        assert window.volume_base_raw == 0
        assert window.volume_quote_raw == 0

    def test_default_volumes(self, sample_volume_window):
        """Volume fields should default to Decimal(0)."""
        window = sample_volume_window
        assert window.volume_usd == Decimal(0)
        assert window.buy_volume_usd == Decimal(0)
        assert window.sell_volume_usd == Decimal(0)

    def test_default_collections(self, sample_volume_window):
        """Collection fields should default to empty."""
        window = sample_volume_window
        assert window.swaps == []
        assert window.unique_trader_ids == set()
        assert window.closing_price is None
        assert window.last_swap_in_window is None

    def test_mutable_counters(self, sample_volume_window):
        """VolumeWindow should be mutable."""
        window = sample_volume_window
        window.swap_count = 5
        window.unique_traders = 3
        window.volume_usd = Decimal("1000.50")
        assert window.swap_count == 5
        assert window.unique_traders == 3
        assert window.volume_usd == Decimal("1000.50")

    def test_mutable_collections(self, sample_volume_window, sample_swap_transaction):
        """Collection fields should be mutable."""
        window = sample_volume_window
        window.swaps.append(sample_swap_transaction)
        window.unique_trader_ids.add("TRADER_A")
        window.unique_trader_ids.add("TRADER_B")
        assert len(window.swaps) == 1
        assert len(window.unique_trader_ids) == 2

    def test_window_types(self, sample_timestamp):
        """Should support different window types."""
        window_15s = VolumeWindow(
            pool_id="pool",
            window_start=sample_timestamp,
            window_end=sample_timestamp + timedelta(seconds=15),
            window_type="15s",
        )
        window_24h = VolumeWindow(
            pool_id="pool",
            window_start=sample_timestamp,
            window_end=sample_timestamp + timedelta(hours=24),
            window_type="24h",
        )
        assert window_15s.window_type == "15s"
        assert window_24h.window_type == "24h"


# --- Test PoolVolumeState Dataclass ---


class TestPoolVolumeState:
    """Tests for PoolVolumeState dataclass."""

    def test_basic_creation(self):
        """Should create PoolVolumeState with pool_id."""
        state = PoolVolumeState(pool_id="POOL_XYZ")
        assert state.pool_id == "POOL_XYZ"

    def test_default_fields(self):
        """Should have correct default values."""
        state = PoolVolumeState(pool_id="POOL_XYZ")
        assert state.current_15s_window is None
        assert state.rolling_24h_buckets == []
        assert state.volume_24h_usd == Decimal(0)
        assert state.swap_count_24h == 0
        assert state.last_update is None

    def test_mutable_state(self, sample_volume_window):
        """State should be mutable."""
        state = PoolVolumeState(pool_id="POOL_XYZ")
        state.current_15s_window = sample_volume_window
        state.volume_24h_usd = Decimal("50000.0")
        state.swap_count_24h = 100
        state.last_update = datetime.now(timezone.utc)

        assert state.current_15s_window is not None
        assert state.volume_24h_usd == Decimal("50000.0")
        assert state.swap_count_24h == 100
        assert state.last_update is not None

    def test_rolling_buckets(self, sample_timestamp):
        """Should accumulate rolling 24h buckets."""
        state = PoolVolumeState(pool_id="POOL_XYZ")

        # Add some 15s windows
        for i in range(10):
            window = VolumeWindow(
                pool_id="POOL_XYZ",
                window_start=sample_timestamp + timedelta(seconds=15 * i),
                window_end=sample_timestamp + timedelta(seconds=15 * (i + 1)),
                window_type="15s",
                swap_count=i,
            )
            state.rolling_24h_buckets.append(window)

        assert len(state.rolling_24h_buckets) == 10
        assert state.rolling_24h_buckets[0].swap_count == 0
        assert state.rolling_24h_buckets[9].swap_count == 9


# --- Test Edge Cases ---


class TestEdgeCases:
    """Edge case tests for volume schemas."""

    def test_zero_amounts(self, sample_timestamp):
        """Should handle zero amounts."""
        tx = SwapTransaction(
            signature="sig",
            slot=1,
            timestamp=sample_timestamp,
            pool_id="pool",
            instruction_type=InstructionType.SWAP_BASE_IN,
            base_mint="base",
            quote_mint="quote",
            base_decimals=9,
            quote_decimals=6,
            input_amount_raw=0,
            output_amount_raw=0,
            input_amount_ui=Decimal("0"),
            output_amount_ui=Decimal("0"),
            direction=SwapDirection.BASE_TO_QUOTE,
            input_token="base",
            output_token="quote",
        )
        assert tx.input_amount_raw == 0
        assert tx.output_amount_raw == 0

    def test_very_large_amounts(self, sample_timestamp):
        """Should handle very large amounts."""
        large_amount = 10**18  # 1 quintillion
        tx = SwapTransaction(
            signature="sig",
            slot=1,
            timestamp=sample_timestamp,
            pool_id="pool",
            instruction_type=InstructionType.SWAP_BASE_IN,
            base_mint="base",
            quote_mint="quote",
            base_decimals=18,
            quote_decimals=18,
            input_amount_raw=large_amount,
            output_amount_raw=large_amount,
            input_amount_ui=Decimal("1.0"),
            output_amount_ui=Decimal("1.0"),
            direction=SwapDirection.BASE_TO_QUOTE,
            input_token="base",
            output_token="quote",
        )
        assert tx.input_amount_raw == large_amount

    def test_negative_amounts_allowed(self, sample_timestamp):
        """Dataclass doesn't validate - negative amounts allowed (invalid but possible)."""
        tx = SwapTransaction(
            signature="sig",
            slot=1,
            timestamp=sample_timestamp,
            pool_id="pool",
            instruction_type=InstructionType.SWAP_BASE_IN,
            base_mint="base",
            quote_mint="quote",
            base_decimals=9,
            quote_decimals=6,
            input_amount_raw=-1,
            output_amount_raw=-1,
            input_amount_ui=Decimal("-1.0"),
            output_amount_ui=Decimal("-1.0"),
            direction=SwapDirection.BASE_TO_QUOTE,
            input_token="base",
            output_token="quote",
            is_valid=False,
        )
        # Dataclass allows this - validation is business logic's job
        assert tx.input_amount_raw == -1

    def test_decimal_precision(self, sample_timestamp):
        """Should preserve Decimal precision."""
        precise_value = Decimal("123.456789012345678901234567890")
        tx = SwapTransaction(
            signature="sig",
            slot=1,
            timestamp=sample_timestamp,
            pool_id="pool",
            instruction_type=InstructionType.SWAP_BASE_IN,
            base_mint="base",
            quote_mint="quote",
            base_decimals=9,
            quote_decimals=6,
            input_amount_raw=1000,
            output_amount_raw=100,
            input_amount_ui=precise_value,
            output_amount_ui=precise_value,
            direction=SwapDirection.BASE_TO_QUOTE,
            input_token="base",
            output_token="quote",
            price_per_token=precise_value,
        )
        assert tx.input_amount_ui == precise_value
        assert tx.price_per_token == precise_value

    def test_empty_strings_allowed(self, sample_timestamp):
        """Should allow empty strings (validation is business logic's job)."""
        tx = SwapTransaction(
            signature="",
            slot=1,
            timestamp=sample_timestamp,
            pool_id="",
            instruction_type=InstructionType.SWAP_BASE_IN,
            base_mint="",
            quote_mint="",
            base_decimals=0,
            quote_decimals=0,
            input_amount_raw=0,
            output_amount_raw=0,
            input_amount_ui=Decimal("0"),
            output_amount_ui=Decimal("0"),
            direction=SwapDirection.BASE_TO_QUOTE,
            input_token="",
            output_token="",
        )
        assert tx.signature == ""
        assert tx.pool_id == ""

    def test_window_with_same_start_and_end(self, sample_timestamp):
        """Should allow zero-duration window (edge case)."""
        window = VolumeWindow(
            pool_id="pool",
            window_start=sample_timestamp,
            window_end=sample_timestamp,  # Same as start
            window_type="15s",
        )
        assert window.window_start == window.window_end


# --- Test Serialization Compatibility ---


class TestSerializationCompatibility:
    """Tests for serialization-related properties."""

    def test_swap_direction_json_serializable(self):
        """SwapDirection should be JSON serializable (via int)."""
        import json

        # IntEnum serializes to int by default
        result = json.dumps(SwapDirection.BASE_TO_QUOTE)
        assert result == "1"

    def test_instruction_type_json_serializable(self):
        """InstructionType should be JSON serializable (via int)."""
        import json

        result = json.dumps(InstructionType.SWAP_BASE_IN)
        assert result == "9"

    def test_decimal_string_conversion(self):
        """Decimal should convert to string cleanly."""
        value = Decimal("123.456")
        assert str(value) == "123.456"

    def test_datetime_isoformat(self, sample_timestamp):
        """Datetime should convert to ISO format."""
        iso = sample_timestamp.isoformat()
        assert "2024-01-15" in iso
        assert "12:30:45" in iso


# --- Test Type Annotations ---


class TestTypeAnnotations:
    """Tests verifying type annotation compliance."""

    def test_swap_transaction_required_fields(self, sample_timestamp):
        """All required fields must be provided."""
        # This should work with all required fields
        tx = SwapTransaction(
            signature="sig",
            slot=1,
            timestamp=sample_timestamp,
            pool_id="pool",
            instruction_type=InstructionType.SWAP_BASE_IN,
            base_mint="base",
            quote_mint="quote",
            base_decimals=9,
            quote_decimals=6,
            input_amount_raw=1000,
            output_amount_raw=100,
            input_amount_ui=Decimal("1.0"),
            output_amount_ui=Decimal("0.1"),
            direction=SwapDirection.BASE_TO_QUOTE,
            input_token="base",
            output_token="quote",
        )
        assert tx is not None

    def test_volume_window_required_fields(self, sample_timestamp):
        """VolumeWindow requires pool_id, window_start, window_end, window_type."""
        window = VolumeWindow(
            pool_id="pool",
            window_start=sample_timestamp,
            window_end=sample_timestamp + timedelta(seconds=15),
            window_type="15s",
        )
        assert window is not None

    def test_pool_volume_state_required_fields(self):
        """PoolVolumeState only requires pool_id."""
        state = PoolVolumeState(pool_id="pool")
        assert state is not None
