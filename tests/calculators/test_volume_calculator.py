# tests/calculators/test_volume_calculator.py
"""
Comprehensive test suite for VolumeCalculator.

Tests 15-second window aggregation, 24-hour rolling windows, and swap processing
for the RPC pipeline's volume calculation component.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional
from unittest.mock import MagicMock
import pytest

from helios.calculators.volume_calculator import VolumeCalculator
from helios.schemas.volume import (
    SwapTransaction,
    SwapDirection,
    InstructionType,
    PoolVolumeState,
)


# ====================== FIXTURES ======================


@pytest.fixture
def mock_config():
    """Mock configuration object."""
    config = MagicMock()
    config.VOLUME_ALIGN_TO_BLOCKTIME = True
    return config


@pytest.fixture
def volume_calculator(mock_config):
    """Create VolumeCalculator instance."""
    return VolumeCalculator(mock_config)


@pytest.fixture
def sample_swap():
    """Create a sample swap transaction."""
    return SwapTransaction(
        signature="test_sig_123",
        slot=12345,
        timestamp=datetime(2024, 1, 1, 12, 0, 5, tzinfo=timezone.utc),
        pool_id="POOL_A",
        instruction_type=InstructionType.SWAP_BASE_IN,
        base_mint="BASE_MINT",
        quote_mint="QUOTE_MINT",
        base_decimals=9,
        quote_decimals=6,
        input_amount_raw=1000000000,  # 1 base token
        output_amount_raw=50000000,  # 50 quote tokens (USDC)
        input_amount_ui=Decimal("1.0"),
        output_amount_ui=Decimal("50.0"),
        direction=SwapDirection.BASE_TO_QUOTE,
        input_token="base",
        output_token="quote",
        price_per_token=Decimal("50.0"),
        volume_usd=Decimal("50.0"),
    )


def make_swap(
    pool_id: str = "POOL_A",
    timestamp: Optional[datetime] = None,
    direction: SwapDirection = SwapDirection.BASE_TO_QUOTE,
    volume_usd: Optional[Decimal] = Decimal("50.0"),
    input_amount_raw: int = 1000000000,
    trader_wallet: Optional[str] = None,
    price_per_token: Optional[Decimal] = None,
    pool_coin_after: Optional[int] = None,
    pool_pc_after: Optional[int] = None,
) -> SwapTransaction:
    """Helper to create swap transactions."""
    if timestamp is None:
        timestamp = datetime(2024, 1, 1, 12, 0, 5, tzinfo=timezone.utc)
    return SwapTransaction(
        signature=f"sig_{timestamp.timestamp()}",
        slot=12345,
        timestamp=timestamp,
        pool_id=pool_id,
        instruction_type=InstructionType.SWAP_BASE_IN,
        base_mint="BASE_MINT",
        quote_mint="QUOTE_MINT",
        base_decimals=9,
        quote_decimals=6,
        input_amount_raw=input_amount_raw,
        output_amount_raw=50000000,
        input_amount_ui=Decimal("1.0"),
        output_amount_ui=Decimal("50.0"),
        direction=direction,
        input_token="base" if direction == SwapDirection.BASE_TO_QUOTE else "quote",
        output_token="quote" if direction == SwapDirection.BASE_TO_QUOTE else "base",
        price_per_token=price_per_token or Decimal("50.0"),
        volume_usd=volume_usd,
        trader_wallet=trader_wallet,
        pool_coin_after=pool_coin_after,
        pool_pc_after=pool_pc_after,
    )


# ====================== INITIALIZATION TESTS ======================


class TestVolumeCalculatorInit:
    """Test VolumeCalculator initialization."""

    def test_init_creates_empty_pool_states(self, volume_calculator):
        """Should initialize with empty pool states dictionary."""
        assert volume_calculator.pool_states == {}

    def test_init_stores_config(self, volume_calculator, mock_config):
        """Should store the provided configuration."""
        assert volume_calculator.config is mock_config

    def test_init_creates_logger(self, volume_calculator):
        """Should create a logger instance."""
        assert volume_calculator._logger is not None


def test_process_swap_skips_unpriced_without_zero_volume_window(volume_calculator):
    """Unpriced swaps should not become real zero-volume windows."""
    swap = make_swap(volume_usd=None)

    volume_calculator.process_swap(
        swap, datetime(2024, 1, 1, 12, 0, 5, tzinfo=timezone.utc)
    )

    assert volume_calculator.pool_states == {}


# ====================== 15-SECOND ALIGNMENT TESTS ======================


class TestAlign15s:
    """Test 15-second window alignment (ADR-079 compliance)."""

    def test_align_at_boundary(self, volume_calculator):
        """Timestamps exactly on 15s boundaries should not change."""
        dt = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        result = volume_calculator._align_to_15s(dt)
        assert result.second == 0
        assert result.microsecond == 0

    def test_align_at_15_seconds(self, volume_calculator):
        """Timestamp at :15 should align to :15."""
        dt = datetime(2024, 1, 1, 12, 0, 15, tzinfo=timezone.utc)
        result = volume_calculator._align_to_15s(dt)
        assert result.second == 15

    def test_align_at_30_seconds(self, volume_calculator):
        """Timestamp at :30 should align to :30."""
        dt = datetime(2024, 1, 1, 12, 0, 30, tzinfo=timezone.utc)
        result = volume_calculator._align_to_15s(dt)
        assert result.second == 30

    def test_align_at_45_seconds(self, volume_calculator):
        """Timestamp at :45 should align to :45."""
        dt = datetime(2024, 1, 1, 12, 0, 45, tzinfo=timezone.utc)
        result = volume_calculator._align_to_15s(dt)
        assert result.second == 45

    def test_align_between_boundaries(self, volume_calculator):
        """Timestamps between boundaries should align down."""
        dt = datetime(2024, 1, 1, 12, 0, 7, 500000, tzinfo=timezone.utc)
        result = volume_calculator._align_to_15s(dt)
        assert result.second == 0
        assert result.microsecond == 0

    def test_align_just_before_boundary(self, volume_calculator):
        """Timestamp at :14.999999 should align to :00."""
        dt = datetime(2024, 1, 1, 12, 0, 14, 999999, tzinfo=timezone.utc)
        result = volume_calculator._align_to_15s(dt)
        assert result.second == 0

    def test_align_just_after_boundary(self, volume_calculator):
        """Timestamp at :15.000001 should align to :15."""
        dt = datetime(2024, 1, 1, 12, 0, 16, tzinfo=timezone.utc)
        result = volume_calculator._align_to_15s(dt)
        assert result.second == 15

    def test_align_at_59_seconds(self, volume_calculator):
        """Timestamp at :59 should align to :45."""
        dt = datetime(2024, 1, 1, 12, 0, 59, tzinfo=timezone.utc)
        result = volume_calculator._align_to_15s(dt)
        assert result.second == 45


# ====================== PROCESS SWAP TESTS ======================


class TestProcessSwap:
    """Test swap processing."""

    def test_process_swap_creates_pool_state(self, volume_calculator, sample_swap):
        """Processing a swap should create pool state if not exists."""
        current_time = sample_swap.timestamp
        volume_calculator.process_swap(sample_swap, current_time)

        assert "POOL_A" in volume_calculator.pool_states
        assert isinstance(volume_calculator.pool_states["POOL_A"], PoolVolumeState)

    def test_process_swap_updates_last_update(self, volume_calculator, sample_swap):
        """Processing a swap should update last_update timestamp."""
        current_time = sample_swap.timestamp
        volume_calculator.process_swap(sample_swap, current_time)

        state = volume_calculator.pool_states["POOL_A"]
        assert state.last_update == current_time

    def test_process_swap_updates_last_swap_ts(self, volume_calculator, sample_swap):
        """Processing a swap should update last_swap_ts from swap timestamp."""
        current_time = sample_swap.timestamp
        volume_calculator.process_swap(sample_swap, current_time)

        state = volume_calculator.pool_states["POOL_A"]
        assert state.last_swap_ts == sample_swap.timestamp

    def test_process_swap_creates_15s_window(self, volume_calculator, sample_swap):
        """Processing a swap should create a 15s window."""
        current_time = sample_swap.timestamp
        volume_calculator.process_swap(sample_swap, current_time)

        state = volume_calculator.pool_states["POOL_A"]
        assert state.current_15s_window is not None
        assert state.current_15s_window.window_type == "15s"

    def test_process_swap_increments_swap_count(self, volume_calculator, sample_swap):
        """Processing a swap should increment swap count."""
        current_time = sample_swap.timestamp
        volume_calculator.process_swap(sample_swap, current_time)

        state = volume_calculator.pool_states["POOL_A"]
        assert state.current_15s_window.swap_count == 1

    def test_process_multiple_swaps_same_window(self, volume_calculator):
        """Multiple swaps in same 15s window should aggregate."""
        base_time = datetime(2024, 1, 1, 12, 0, 5, tzinfo=timezone.utc)

        swap1 = make_swap(timestamp=base_time, volume_usd=Decimal("50.0"))
        swap2 = make_swap(
            timestamp=base_time + timedelta(seconds=3), volume_usd=Decimal("75.0")
        )

        volume_calculator.process_swap(swap1, swap1.timestamp)
        volume_calculator.process_swap(swap2, swap2.timestamp)

        state = volume_calculator.pool_states["POOL_A"]
        assert state.current_15s_window.swap_count == 2
        assert state.current_15s_window.volume_usd == Decimal("125.0")

    def test_process_swap_base_to_quote_direction(self, volume_calculator):
        """BASE_TO_QUOTE swap should increment sell_volume_usd."""
        swap = make_swap(
            direction=SwapDirection.BASE_TO_QUOTE,
            volume_usd=Decimal("100.0"),
        )
        volume_calculator.process_swap(swap, swap.timestamp)

        state = volume_calculator.pool_states["POOL_A"]
        assert state.current_15s_window.sell_volume_usd == Decimal("100.0")
        assert state.current_15s_window.buy_volume_usd == Decimal("0")

    def test_process_swap_quote_to_base_direction(self, volume_calculator):
        """QUOTE_TO_BASE swap should increment buy_volume_usd."""
        swap = make_swap(
            direction=SwapDirection.QUOTE_TO_BASE,
            volume_usd=Decimal("100.0"),
        )
        volume_calculator.process_swap(swap, swap.timestamp)

        state = volume_calculator.pool_states["POOL_A"]
        assert state.current_15s_window.buy_volume_usd == Decimal("100.0")
        assert state.current_15s_window.sell_volume_usd == Decimal("0")

    def test_process_swap_with_none_volume_usd(self, volume_calculator):
        """Swap with None volume_usd should not create a zero-volume window."""
        swap = make_swap(volume_usd=None)
        volume_calculator.process_swap(swap, swap.timestamp)

        assert "POOL_A" not in volume_calculator.pool_states

    def test_process_swap_updates_closing_price(self, volume_calculator):
        """Processing swaps should update closing price to latest."""
        swap1 = make_swap(price_per_token=Decimal("50.0"))
        swap2 = make_swap(
            timestamp=swap1.timestamp + timedelta(seconds=2),
            price_per_token=Decimal("55.0"),
        )

        volume_calculator.process_swap(swap1, swap1.timestamp)
        volume_calculator.process_swap(swap2, swap2.timestamp)

        state = volume_calculator.pool_states["POOL_A"]
        assert state.current_15s_window.closing_price == Decimal("55.0")

    def test_process_swap_does_not_overwrite_closing_price_with_none(
        self, volume_calculator
    ):
        """A None-priced swap should not clobber the last valid closing price in-window."""
        swap1 = make_swap(price_per_token=Decimal("50.0"))
        swap2 = make_swap(
            timestamp=swap1.timestamp + timedelta(seconds=2),
            price_per_token=None,
        )
        swap2.price_per_token = None

        volume_calculator.process_swap(swap1, swap1.timestamp)
        volume_calculator.process_swap(swap2, swap2.timestamp)

        state = volume_calculator.pool_states["POOL_A"]
        assert state.current_15s_window.closing_price == Decimal("50.0")

    def test_process_swap_appends_to_swaps_list(self, volume_calculator, sample_swap):
        """Processing a swap should append it to the window's swaps list."""
        volume_calculator.process_swap(sample_swap, sample_swap.timestamp)

        state = volume_calculator.pool_states["POOL_A"]
        assert len(state.current_15s_window.swaps) == 1
        assert state.current_15s_window.swaps[0] is sample_swap


# ====================== WINDOW ROTATION TESTS ======================


class TestWindowRotation:
    """Test 15-second window rotation."""

    def test_new_window_on_boundary_crossing(self, volume_calculator):
        """Crossing a 15s boundary should create a new window."""
        swap1 = make_swap(timestamp=datetime(2024, 1, 1, 12, 0, 5, tzinfo=timezone.utc))
        swap2 = make_swap(
            timestamp=datetime(2024, 1, 1, 12, 0, 20, tzinfo=timezone.utc)
        )

        volume_calculator.process_swap(swap1, swap1.timestamp)
        first_window_start = volume_calculator.pool_states[
            "POOL_A"
        ].current_15s_window.window_start

        volume_calculator.process_swap(swap2, swap2.timestamp)
        second_window_start = volume_calculator.pool_states[
            "POOL_A"
        ].current_15s_window.window_start

        assert first_window_start != second_window_start
        assert first_window_start.second == 0
        assert second_window_start.second == 15

    def test_old_window_moved_to_rolling_24h(self, volume_calculator):
        """Old window should be moved to rolling_24h_buckets on rotation."""
        swap1 = make_swap(timestamp=datetime(2024, 1, 1, 12, 0, 5, tzinfo=timezone.utc))
        swap2 = make_swap(
            timestamp=datetime(2024, 1, 1, 12, 0, 20, tzinfo=timezone.utc)
        )

        volume_calculator.process_swap(swap1, swap1.timestamp)
        volume_calculator.process_swap(swap2, swap2.timestamp)

        state = volume_calculator.pool_states["POOL_A"]
        assert len(state.rolling_24h_buckets) == 1
        assert state.rolling_24h_buckets[0].window_start.second == 0

    def test_window_end_is_15s_after_start(self, volume_calculator, sample_swap):
        """Window end should be exactly 15 seconds after start."""
        volume_calculator.process_swap(sample_swap, sample_swap.timestamp)

        state = volume_calculator.pool_states["POOL_A"]
        window = state.current_15s_window
        assert window.window_end == window.window_start + timedelta(seconds=15)

    def test_24h_bucket_cleanup(self, volume_calculator):
        """Buckets older than 24 hours should be removed."""
        # Create initial swap 25 hours ago
        old_time = datetime(2024, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
        old_swap = make_swap(timestamp=old_time)
        volume_calculator.process_swap(old_swap, old_time)

        # Force rotation by processing in new window
        old_time_plus = old_time + timedelta(seconds=20)
        swap2 = make_swap(timestamp=old_time_plus)
        volume_calculator.process_swap(swap2, old_time_plus)

        # Now process a swap 25 hours later
        new_time = old_time + timedelta(hours=25)
        new_swap = make_swap(timestamp=new_time)
        volume_calculator.process_swap(new_swap, new_time)

        state = volume_calculator.pool_states["POOL_A"]
        # Old buckets should be pruned
        for bucket in state.rolling_24h_buckets:
            assert bucket.window_start >= new_time - timedelta(hours=24)


# ====================== 24-HOUR AGGREGATION TESTS ======================


class TestUpdate24hWindow:
    """Test 24-hour rolling window aggregation."""

    def test_24h_volume_includes_current_window(self, volume_calculator):
        """24h volume should include current window's volume."""
        swap = make_swap(volume_usd=Decimal("100.0"))
        volume_calculator.process_swap(swap, swap.timestamp)

        state = volume_calculator.pool_states["POOL_A"]
        assert state.volume_24h_usd == Decimal("100.0")

    def test_24h_volume_includes_historical_buckets(self, volume_calculator):
        """24h volume should include historical bucket volumes."""
        base_time = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

        # Process swaps in multiple windows
        for i in range(3):
            swap = make_swap(
                timestamp=base_time + timedelta(seconds=i * 20),
                volume_usd=Decimal("50.0"),
            )
            volume_calculator.process_swap(swap, swap.timestamp)

        state = volume_calculator.pool_states["POOL_A"]
        assert state.volume_24h_usd == Decimal("150.0")

    def test_24h_swap_count_aggregation(self, volume_calculator):
        """24h swap count should aggregate across all windows."""
        base_time = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

        # Process multiple swaps in multiple windows
        for i in range(5):
            swap = make_swap(timestamp=base_time + timedelta(seconds=i * 20))
            volume_calculator.process_swap(swap, swap.timestamp)

        state = volume_calculator.pool_states["POOL_A"]
        assert state.swap_count_24h == 5


# ====================== GET CURRENT VOLUMES TESTS ======================


class TestGetCurrentVolumes:
    """Test get_current_volumes method."""

    def test_returns_zero_for_unknown_pool(self, volume_calculator):
        """Should return zeros for pool with no data."""
        result = volume_calculator.get_current_volumes("UNKNOWN_POOL")

        assert result["volume_15s_usd"] == Decimal("0")
        assert result["volume_24h_usd"] == Decimal("0")
        assert result["swap_count_15s"] == 0
        assert result["swap_count_24h"] == 0

    def test_returns_current_window_values(self, volume_calculator):
        """Should return values from current 15s window."""
        swap = make_swap(volume_usd=Decimal("75.0"))
        volume_calculator.process_swap(swap, swap.timestamp)

        result = volume_calculator.get_current_volumes("POOL_A")

        assert result["volume_15s_usd"] == Decimal("75.0")
        assert result["swap_count_15s"] == 1
        assert result["last_swap_ts"] == swap.timestamp

    def test_returns_24h_aggregates(self, volume_calculator):
        """Should return 24h aggregate values."""
        base_time = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

        for i in range(3):
            swap = make_swap(
                timestamp=base_time + timedelta(seconds=i * 20),
                volume_usd=Decimal("25.0"),
            )
            volume_calculator.process_swap(swap, swap.timestamp)

        result = volume_calculator.get_current_volumes("POOL_A")

        assert result["volume_24h_usd"] == Decimal("75.0")
        assert result["swap_count_24h"] == 3

    def test_returns_buy_sell_breakdown(self, volume_calculator):
        """Should return buy/sell volume breakdown."""
        base_time = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

        buy_swap = make_swap(
            timestamp=base_time,
            direction=SwapDirection.QUOTE_TO_BASE,
            volume_usd=Decimal("100.0"),
        )
        sell_swap = make_swap(
            timestamp=base_time + timedelta(seconds=5),
            direction=SwapDirection.BASE_TO_QUOTE,
            volume_usd=Decimal("75.0"),
        )

        volume_calculator.process_swap(buy_swap, buy_swap.timestamp)
        volume_calculator.process_swap(sell_swap, sell_swap.timestamp)

        result = volume_calculator.get_current_volumes("POOL_A")

        assert result["buy_volume_usd"] == Decimal("100.0")
        assert result["sell_volume_usd"] == Decimal("75.0")


# ====================== UNIQUE TRADER TRACKING TESTS ======================


class TestUniqueTraderTracking:
    """Test unique trader tracking within windows."""

    def test_tracks_unique_traders(self, volume_calculator):
        """Should track unique trader wallets."""
        base_time = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

        swap1 = make_swap(timestamp=base_time, trader_wallet="trader_1")
        swap2 = make_swap(
            timestamp=base_time + timedelta(seconds=2),
            trader_wallet="trader_2",
        )

        volume_calculator.process_swap(swap1, swap1.timestamp)
        volume_calculator.process_swap(swap2, swap2.timestamp)

        state = volume_calculator.pool_states["POOL_A"]
        assert state.current_15s_window.unique_traders == 2

    def test_deduplicates_same_trader(self, volume_calculator):
        """Same trader in multiple swaps should count once."""
        base_time = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

        swap1 = make_swap(timestamp=base_time, trader_wallet="trader_1")
        swap2 = make_swap(
            timestamp=base_time + timedelta(seconds=2),
            trader_wallet="trader_1",
        )

        volume_calculator.process_swap(swap1, swap1.timestamp)
        volume_calculator.process_swap(swap2, swap2.timestamp)

        state = volume_calculator.pool_states["POOL_A"]
        assert state.current_15s_window.unique_traders == 1

    def test_handles_none_trader_wallet(self, volume_calculator):
        """Should handle swaps without trader_wallet gracefully."""
        swap = make_swap(trader_wallet=None)
        volume_calculator.process_swap(swap, swap.timestamp)

        state = volume_calculator.pool_states["POOL_A"]
        # Should not crash and unique_traders should be 0
        assert state.current_15s_window.unique_traders == 0


# ====================== RESERVE TRACKING TESTS ======================


class TestReserveTracking:
    """Test post-swap reserve tracking for TVL calculations."""

    def test_tracks_last_swap_reserves(self, volume_calculator):
        """Should track reserves from last swap in window."""
        swap = make_swap(
            pool_coin_after=1000000000,
            pool_pc_after=50000000,
        )
        volume_calculator.process_swap(swap, swap.timestamp)

        state = volume_calculator.pool_states["POOL_A"]
        last_swap = state.current_15s_window.last_swap_in_window

        assert last_swap is not None
        assert last_swap["pool_coin_after"] == 1000000000
        assert last_swap["pool_pc_after"] == 50000000

    def test_updates_to_latest_swap_reserves(self, volume_calculator):
        """Should update reserves to latest swap's values."""
        base_time = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

        swap1 = make_swap(
            timestamp=base_time,
            pool_coin_after=1000000000,
            pool_pc_after=50000000,
        )
        swap2 = make_swap(
            timestamp=base_time + timedelta(seconds=5),
            pool_coin_after=900000000,
            pool_pc_after=55000000,
        )

        volume_calculator.process_swap(swap1, swap1.timestamp)
        volume_calculator.process_swap(swap2, swap2.timestamp)

        state = volume_calculator.pool_states["POOL_A"]
        last_swap = state.current_15s_window.last_swap_in_window

        assert last_swap["pool_coin_after"] == 900000000
        assert last_swap["pool_pc_after"] == 55000000

    def test_handles_none_reserves(self, volume_calculator):
        """Should not set last_swap_in_window if reserves are None."""
        swap = make_swap(
            pool_coin_after=None,
            pool_pc_after=None,
        )
        volume_calculator.process_swap(swap, swap.timestamp)

        state = volume_calculator.pool_states["POOL_A"]
        assert state.current_15s_window.last_swap_in_window is None


# ====================== DEFENSIVE BRANCHES ======================


class TestDefensiveBranches:
    """Test best-effort exception swallowing for observability-only code paths."""

    def test_logger_debug_failure_does_not_break_window_rotation(
        self, volume_calculator
    ):
        """Logger errors in the debug-only rotate log should not break aggregation."""
        volume_calculator._logger.debug = MagicMock(
            side_effect=RuntimeError("log fail")
        )  # type: ignore[method-assign]
        swap = make_swap(timestamp=datetime(2024, 1, 1, 12, 0, 5, tzinfo=timezone.utc))
        volume_calculator.process_swap(swap, swap.timestamp)
        assert volume_calculator.pool_states["POOL_A"].current_15s_window is not None

    def test_unique_trader_tracking_exceptions_are_swallowed(self, volume_calculator):
        """If unique-trader tracking fails, aggregation still succeeds."""
        base_time = datetime(2024, 1, 1, 12, 0, 5, tzinfo=timezone.utc)
        swap1 = make_swap(timestamp=base_time, trader_wallet="trader_1")
        volume_calculator.process_swap(swap1, swap1.timestamp)

        state = volume_calculator.pool_states["POOL_A"]
        window = state.current_15s_window
        assert window is not None

        class _BadSet:
            def add(self, _item: str) -> None:  # noqa: D401
                raise RuntimeError("boom")

        window.unique_trader_ids = _BadSet()  # type: ignore[assignment]
        swap2 = make_swap(
            timestamp=base_time + timedelta(seconds=2), trader_wallet="trader_2"
        )
        volume_calculator.process_swap(swap2, swap2.timestamp)
        assert state.current_15s_window.swap_count == 2

    def test_reserve_tracking_exceptions_are_swallowed(self, volume_calculator):
        """Reserve tracking is best-effort and must not break aggregation if swap access fails."""

        class _BadSwap:
            pool_id = "POOL_A"
            direction = SwapDirection.BASE_TO_QUOTE
            input_amount_raw = 123
            volume_usd = Decimal("1.0")
            price_per_token = Decimal("1.0")
            trader_wallet = None

            @property
            def pool_coin_after(self) -> int:  # noqa: D401
                raise RuntimeError("bad reserve")

            @property
            def pool_pc_after(self) -> int:  # noqa: D401
                raise RuntimeError("bad reserve")

        t = datetime(2024, 1, 1, 12, 0, 5, tzinfo=timezone.utc)
        volume_calculator.process_swap(_BadSwap(), t)  # type: ignore[arg-type]
        state = volume_calculator.pool_states["POOL_A"]
        assert state.current_15s_window is not None
        assert state.current_15s_window.last_swap_in_window is None


# ====================== MULTIPLE POOL TESTS ======================


class TestMultiplePools:
    """Test handling of multiple pools."""

    def test_isolates_pool_states(self, volume_calculator):
        """Each pool should have isolated state."""
        swap_a = make_swap(pool_id="POOL_A", volume_usd=Decimal("100.0"))
        swap_b = make_swap(pool_id="POOL_B", volume_usd=Decimal("200.0"))

        volume_calculator.process_swap(swap_a, swap_a.timestamp)
        volume_calculator.process_swap(swap_b, swap_b.timestamp)

        assert len(volume_calculator.pool_states) == 2
        assert volume_calculator.pool_states["POOL_A"].volume_24h_usd == Decimal(
            "100.0"
        )
        assert volume_calculator.pool_states["POOL_B"].volume_24h_usd == Decimal(
            "200.0"
        )

    def test_concurrent_pool_processing(self, volume_calculator):
        """Multiple pools should be processed independently."""
        base_time = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

        # Interleaved swaps for different pools
        swaps = [
            make_swap(pool_id="POOL_A", timestamp=base_time),
            make_swap(pool_id="POOL_B", timestamp=base_time + timedelta(seconds=1)),
            make_swap(pool_id="POOL_A", timestamp=base_time + timedelta(seconds=2)),
            make_swap(pool_id="POOL_B", timestamp=base_time + timedelta(seconds=3)),
        ]

        for swap in swaps:
            volume_calculator.process_swap(swap, swap.timestamp)

        assert (
            volume_calculator.pool_states["POOL_A"].current_15s_window.swap_count == 2
        )
        assert (
            volume_calculator.pool_states["POOL_B"].current_15s_window.swap_count == 2
        )


# ====================== EDGE CASES ======================


class TestEdgeCases:
    """Test edge cases and boundary conditions."""

    def test_handles_zero_volume_swap(self, volume_calculator):
        """Should handle swap with zero volume."""
        swap = make_swap(volume_usd=Decimal("0"))
        volume_calculator.process_swap(swap, swap.timestamp)

        state = volume_calculator.pool_states["POOL_A"]
        assert state.current_15s_window.volume_usd == Decimal("0")
        assert state.current_15s_window.swap_count == 1

    def test_handles_very_large_volume(self, volume_calculator):
        """Should handle very large volume values."""
        large_volume = Decimal("999999999999999.99")
        swap = make_swap(volume_usd=large_volume)
        volume_calculator.process_swap(swap, swap.timestamp)

        state = volume_calculator.pool_states["POOL_A"]
        assert state.current_15s_window.volume_usd == large_volume

    def test_handles_midnight_boundary(self, volume_calculator):
        """Should handle swaps crossing midnight."""
        before_midnight = datetime(2024, 1, 1, 23, 59, 55, tzinfo=timezone.utc)
        after_midnight = datetime(2024, 1, 2, 0, 0, 5, tzinfo=timezone.utc)

        swap1 = make_swap(timestamp=before_midnight)
        swap2 = make_swap(timestamp=after_midnight)

        volume_calculator.process_swap(swap1, swap1.timestamp)
        volume_calculator.process_swap(swap2, swap2.timestamp)

        state = volume_calculator.pool_states["POOL_A"]
        # Should have rotated to new window
        assert len(state.rolling_24h_buckets) == 1

    def test_handles_raw_volume_accumulation(self, volume_calculator):
        """Should accumulate raw base/quote volumes correctly."""
        base_time = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

        swap1 = make_swap(
            timestamp=base_time,
            direction=SwapDirection.BASE_TO_QUOTE,
            input_amount_raw=1000,
        )
        swap2 = make_swap(
            timestamp=base_time + timedelta(seconds=2),
            direction=SwapDirection.QUOTE_TO_BASE,
            input_amount_raw=2000,
        )

        volume_calculator.process_swap(swap1, swap1.timestamp)
        volume_calculator.process_swap(swap2, swap2.timestamp)

        state = volume_calculator.pool_states["POOL_A"]
        assert state.current_15s_window.volume_base_raw == 1000
        assert state.current_15s_window.volume_quote_raw == 2000
