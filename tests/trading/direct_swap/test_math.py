"""Unit tests for constant-product AMM math."""

import pytest

from helios.trading.direct_swap.math import (
    calculate_swap_output,
    calculate_min_output,
    calculate_price_impact_bps,
)
from helios.trading.direct_swap.errors import ZeroReservesError, InvalidSwapParamsError


class TestCalculateSwapOutput:
    """Test constant-product swap calculation."""

    def test_1to1_ratio_25bps_fee(self):
        """Test swap with 1:1 reserve ratio and 25 bps fee."""
        # 1:1 ratio, 25 bps fee, 100k in
        result = calculate_swap_output(1_000_000, 1_000_000, 100_000, 25)
        # Expected: (1M * 99750) / (1M + 99750) = 90702
        assert result == 90_702

    def test_10to1_ratio_100bps_fee(self):
        """Test swap with 10:1 reserve ratio and 100 bps fee."""
        # 10:1 ratio, 100 bps fee, 500k in
        result = calculate_swap_output(10_000_000, 1_000_000, 500_000, 100)
        # Expected: (1M * 495000) / (10M + 495000) = 47165
        assert result == 47_165

    def test_small_amounts(self):
        """Test with small amounts (dust)."""
        result = calculate_swap_output(1000, 1000, 10, 25)
        # Expected: (1000 * 9) / (1000 + 9) = 8 (after rounding)
        assert result == 8

    def test_large_amounts(self):
        """Test with large amounts (whale trade)."""
        result = calculate_swap_output(
            1_000_000_000,  # 1B reserve in
            500_000_000,  # 500M reserve out
            10_000_000,  # 10M swap
            50,  # 50 bps fee
        )
        assert result > 0
        assert result < 10_000_000  # Should get less than input

    def test_zero_reserves_raises(self):
        """Test that zero reserves raise error."""
        with pytest.raises(ZeroReservesError):
            calculate_swap_output(0, 1_000_000, 100_000, 25)

        with pytest.raises(ZeroReservesError):
            calculate_swap_output(1_000_000, 0, 100_000, 25)

    def test_negative_reserves_raises(self):
        """Test that negative reserves raise error."""
        with pytest.raises(ZeroReservesError):
            calculate_swap_output(-1_000_000, 1_000_000, 100_000, 25)

    def test_zero_amount_raises(self):
        """Test that zero amount raises error."""
        with pytest.raises(InvalidSwapParamsError):
            calculate_swap_output(1_000_000, 1_000_000, 0, 25)

    def test_negative_amount_raises(self):
        """Test that negative amount raises error."""
        with pytest.raises(InvalidSwapParamsError):
            calculate_swap_output(1_000_000, 1_000_000, -100_000, 25)

    def test_zero_fee(self):
        """Test swap with zero fee."""
        result = calculate_swap_output(1_000_000, 1_000_000, 100_000, 0)
        # With zero fee, should get closer to ideal
        assert result == 90_909  # 100k / 1.1M * 1M

    def test_high_fee(self):
        """Test swap with very high fee (10%)."""
        result = calculate_swap_output(1_000_000, 1_000_000, 100_000, 1000)
        # With 10% fee, output should be significantly less
        # Expected: (1M * 90000) / (1M + 90000) = 82568
        assert result == 82_568


class TestCalculateMinOutput:
    """Test slippage calculation."""

    def test_10pct_slippage(self):
        """Test 10% slippage calculation."""
        result = calculate_min_output(100_000, 1000)  # 10%
        assert result == 90_000

    def test_15pct_slippage(self):
        """Test 15% slippage calculation."""
        result = calculate_min_output(100_000, 1500)  # 15%
        assert result == 85_000

    def test_zero_slippage(self):
        """Test zero slippage (no tolerance)."""
        result = calculate_min_output(100_000, 0)
        assert result == 100_000

    def test_zero_expected(self):
        """Test with zero expected output."""
        result = calculate_min_output(0, 1000)
        assert result == 0

    def test_negative_expected(self):
        """Test with negative expected output."""
        result = calculate_min_output(-100_000, 1000)
        assert result == 0

    def test_100pct_slippage(self):
        """Test 100% slippage (accept any output)."""
        result = calculate_min_output(100_000, 10000)  # 100%
        assert result == 0


class TestCalculatePriceImpact:
    """Test price impact calculation."""

    def test_small_trade_low_impact(self):
        """Test that small trades have low price impact."""
        # 1k swap in 1M pool
        impact = calculate_price_impact_bps(
            1_000_000,  # reserve in
            1_000_000,  # reserve out
            1_000,  # amount in
            999,  # amount out (almost spot)
        )
        assert impact <= 10  # Less than or equal to 0.1%

    def test_large_trade_high_impact(self):
        """Test that large trades have high price impact."""
        # 100k swap in 1M pool
        impact = calculate_price_impact_bps(
            1_000_000,
            1_000_000,
            100_000,
            90_000,  # 10% less than spot
        )
        assert impact > 900  # More than 9%
        assert impact < 1100  # Less than 11%

    def test_zero_reserves_returns_zero(self):
        """Test that zero reserves return 0 impact."""
        impact = calculate_price_impact_bps(0, 1_000_000, 100_000, 90_000)
        assert impact == 0

    def test_zero_amount_returns_zero(self):
        """Test that zero amount returns 0 impact."""
        impact = calculate_price_impact_bps(1_000_000, 1_000_000, 0, 0)
        assert impact == 0

    def test_spot_out_rounds_to_zero_returns_zero(self):
        """If spot_out rounds to 0, impact is reported as 0 (dust trade)."""
        impact = calculate_price_impact_bps(
            reserve_in=1_000_000,
            reserve_out=1,
            amount_in=1,
            amount_out=0,
        )
        assert impact == 0
