# tests/utils/test_price_liquidity.py
"""
Comprehensive test suite for price_liquidity utilities.

Tests price and TVL calculations for AMM, CPMM, and CLMM pool types.
"""
from decimal import Decimal
import pytest

from helios.utils.price_liquidity import (
    PriceImpl,
    PriceLiquidityConfig,
    total_value_in_target_side,
)


# ====================== FIXTURES ======================


@pytest.fixture
def price_impl():
    """Create default PriceImpl instance (assumes UI reserves)."""
    return PriceImpl()


@pytest.fixture
def price_impl_raw():
    """Create PriceImpl instance for raw reserves."""
    cfg = PriceLiquidityConfig(assume_ui_reserves=False)
    return PriceImpl(cfg)


# ====================== CONFIGURATION TESTS ======================


class TestPriceLiquidityConfig:
    """Test PriceLiquidityConfig dataclass."""

    def test_default_assumes_ui_reserves(self):
        """Default config should assume UI reserves."""
        cfg = PriceLiquidityConfig()
        assert cfg.assume_ui_reserves is True

    def test_can_set_assume_ui_reserves_false(self):
        """Should be able to set assume_ui_reserves to False."""
        cfg = PriceLiquidityConfig(assume_ui_reserves=False)
        assert cfg.assume_ui_reserves is False

    def test_config_is_frozen(self):
        """Config should be immutable (frozen dataclass)."""
        cfg = PriceLiquidityConfig()
        with pytest.raises(Exception):  # FrozenInstanceError
            cfg.assume_ui_reserves = False


class TestPriceImplInit:
    """Test PriceImpl initialization."""

    def test_default_config_created(self):
        """Should create default config if none provided."""
        impl = PriceImpl()
        assert impl.cfg is not None
        assert impl.cfg.assume_ui_reserves is True

    def test_accepts_custom_config(self):
        """Should accept custom config."""
        cfg = PriceLiquidityConfig(assume_ui_reserves=False)
        impl = PriceImpl(cfg)
        assert impl.cfg.assume_ui_reserves is False


class TestTotalValueInTargetSide:
    """Test settlement-side reserve denomination helper."""

    def test_token2_target_matches_legacy_tvl_shape(self):
        """Token2 target stays quote-denominated."""
        out = total_value_in_target_side(
            token1_reserve_ui=Decimal("2"),
            token2_reserve_ui=Decimal("100"),
            price_token2_per_token1=Decimal("50"),
            target_side="token2",
        )
        assert out == Decimal("200")

    def test_token1_target_re_denominates_quote_reserve(self):
        """Token1 target converts token2 reserves using raw AMM price."""
        out = total_value_in_target_side(
            token1_reserve_ui=Decimal("2"),
            token2_reserve_ui=Decimal("100"),
            price_token2_per_token1=Decimal("50"),
            target_side="token1",
        )
        assert out == Decimal("4")

    def test_token1_target_rejects_non_positive_price(self):
        """Token1 conversion fail-closes when inversion is impossible."""
        with pytest.raises(ValueError, match="non-positive price"):
            total_value_in_target_side(
                token1_reserve_ui=Decimal("2"),
                token2_reserve_ui=Decimal("100"),
                price_token2_per_token1=Decimal("0"),
                target_side="token1",
            )


# ====================== AMM/CPMM TESTS ======================


class TestAMMCPMM:
    """Test AMM and CPMM price/TVL calculations."""

    def test_basic_price_calculation(self, price_impl):
        """Price should be quote/base for AMM pools."""
        reserves = {"base": Decimal("100"), "quote": Decimal("500")}
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl.compute("AMM", reserves, decimals)

        assert price == Decimal("5")  # 500/100 = 5

    def test_basic_tvl_calculation(self, price_impl):
        """TVL should be quote + base*price."""
        reserves = {"base": Decimal("100"), "quote": Decimal("500")}
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl.compute("AMM", reserves, decimals)

        # TVL = 500 + 100 * 5 = 1000
        assert tvl == Decimal("1000")

    def test_cpmm_same_as_amm(self, price_impl):
        """CPMM should use same calculation as AMM."""
        reserves = {"base": Decimal("100"), "quote": Decimal("500")}
        decimals = {"base": 9, "quote": 6}

        amm_result = price_impl.compute("AMM", reserves, decimals)
        cpmm_result = price_impl.compute("CPMM", reserves, decimals)

        assert amm_result == cpmm_result

    def test_zero_base_returns_zero_price(self, price_impl):
        """Zero base reserves should give zero price."""
        reserves = {"base": Decimal("0"), "quote": Decimal("500")}
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl.compute("AMM", reserves, decimals)

        assert price == Decimal("0")
        assert tvl == Decimal("500")  # Just quote amount

    def test_handles_missing_reserves(self, price_impl):
        """Missing reserves should default to 0."""
        reserves = {}
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl.compute("AMM", reserves, decimals)

        assert price == Decimal("0")
        assert tvl == Decimal("0")

    def test_raw_reserves_conversion(self, price_impl_raw):
        """Should convert raw reserves to UI amounts."""
        # Raw: 1_000_000_000 (9 decimals) = 1 UI
        # Raw: 5_000_000 (6 decimals) = 5 UI
        reserves = {"base": Decimal("1000000000"), "quote": Decimal("5000000")}
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl_raw.compute("AMM", reserves, decimals)

        # After conversion: base=1, quote=5, price=5
        assert price == Decimal("5")

    def test_high_precision_decimals(self, price_impl):
        """Should handle high precision decimal values."""
        reserves = {
            "base": Decimal("123.456789012345"),
            "quote": Decimal("987.654321098765"),
        }
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl.compute("AMM", reserves, decimals)

        assert price > Decimal("0")
        assert tvl > Decimal("0")

    def test_very_small_reserves(self, price_impl):
        """Should handle very small reserve values."""
        reserves = {
            "base": Decimal("0.000001"),
            "quote": Decimal("0.000005"),
        }
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl.compute("AMM", reserves, decimals)

        assert price == Decimal("5")

    def test_very_large_reserves(self, price_impl):
        """Should handle very large reserve values."""
        reserves = {
            "base": Decimal("1000000000000"),
            "quote": Decimal("5000000000000"),
        }
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl.compute("AMM", reserves, decimals)

        assert price == Decimal("5")


# ====================== CLMM TESTS ======================


class TestCLMM:
    """Test CLMM price/TVL calculations."""

    def test_clmm_price_from_sqrt_price_x64(self, price_impl):
        """CLMM price should be computed from sqrt_price_x64."""
        # sqrt_price_x64 = sqrt(price) * 2^64
        # For price=4, sqrt=2, sqrt_price_x64 = 2 * 2^64
        sqrt_price_x64 = 2 * (2**64)
        reserves = {
            "sqrt_price_x64": sqrt_price_x64,
            "base": Decimal("100"),
            "quote": Decimal("400"),
        }
        decimals = {"base": 9, "quote": 9}  # Same decimals for simplicity

        price, tvl = price_impl.compute("CLMM", reserves, decimals)

        # price = (sqrt^2 / 2^128) * 10^(base-quote)
        # = (4 * 2^128 / 2^128) * 10^0 = 4
        assert price == Decimal("4")

    def test_clmm_decimal_adjustment(self, price_impl):
        """CLMM should adjust for decimal difference."""
        sqrt_price_x64 = 2**64  # sqrt(1) * 2^64, so sqrt=1, price=1 before adjustment
        reserves = {
            "sqrt_price_x64": sqrt_price_x64,
            "base": Decimal("100"),
            "quote": Decimal("100"),
        }
        # base_decimals - quote_decimals = 9 - 6 = 3
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl.compute("CLMM", reserves, decimals)

        # price = 1 * 10^3 = 1000
        assert price == Decimal("1000")

    def test_clmm_zero_sqrt_price(self, price_impl):
        """Zero sqrt_price_x64 should give zero price."""
        reserves = {
            "sqrt_price_x64": 0,
            "base": Decimal("100"),
            "quote": Decimal("500"),
        }
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl.compute("CLMM", reserves, decimals)

        assert price == Decimal("0")

    def test_clmm_negative_sqrt_price(self, price_impl):
        """Negative sqrt_price_x64 should give zero price."""
        reserves = {
            "sqrt_price_x64": -1,
            "base": Decimal("100"),
            "quote": Decimal("500"),
        }
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl.compute("CLMM", reserves, decimals)

        assert price == Decimal("0")

    def test_clmm_tvl_uses_reserves(self, price_impl):
        """CLMM TVL should use base/quote reserves."""
        sqrt_price_x64 = 2 * (2**64)  # price = 4
        reserves = {
            "sqrt_price_x64": sqrt_price_x64,
            "base": Decimal("100"),
            "quote": Decimal("200"),
        }
        decimals = {"base": 9, "quote": 9}

        price, tvl = price_impl.compute("CLMM", reserves, decimals)

        # TVL = quote + base * price = 200 + 100 * 4 = 600
        assert tvl == Decimal("600")

    def test_clmm_missing_sqrt_price(self, price_impl):
        """Missing sqrt_price_x64 should give zero price."""
        reserves = {
            "base": Decimal("100"),
            "quote": Decimal("500"),
        }
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl.compute("CLMM", reserves, decimals)

        assert price == Decimal("0")

    def test_clmm_raw_reserves_conversion(self, price_impl_raw):
        """CLMM should convert raw reserves when configured."""
        sqrt_price_x64 = 2**64  # price = 1 before adjustment
        # Raw: 1_000_000_000 (9 decimals) = 1 UI
        reserves = {
            "sqrt_price_x64": sqrt_price_x64,
            "base": Decimal("1000000000"),
            "quote": Decimal("1000000"),  # 6 decimals
        }
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl_raw.compute("CLMM", reserves, decimals)

        # After conversion: base=1 UI, quote=1 UI
        # TVL = quote + base * price
        assert tvl > Decimal("0")

    def test_clmm_very_large_sqrt_price(self, price_impl):
        """Should handle very large sqrt_price_x64 values."""
        # Maximum realistic sqrt_price_x64
        sqrt_price_x64 = 2**96  # Very large
        reserves = {
            "sqrt_price_x64": sqrt_price_x64,
            "base": Decimal("1"),
            "quote": Decimal("1"),
        }
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl.compute("CLMM", reserves, decimals)

        assert price > Decimal("0")
        assert tvl > Decimal("0")


# ====================== ERROR HANDLING TESTS ======================


class TestErrorHandling:
    """Test error handling."""

    def test_unknown_pool_kind_raises(self, price_impl):
        """Unknown pool kind should raise ValueError."""
        reserves = {"base": Decimal("100"), "quote": Decimal("500")}
        decimals = {"base": 9, "quote": 6}

        with pytest.raises(ValueError, match="Unknown pool kind"):
            price_impl.compute("UNKNOWN", reserves, decimals)

    def test_handles_int_reserves(self, price_impl):
        """Should handle int reserves (convert to Decimal)."""
        reserves = {"base": 100, "quote": 500}
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl.compute("AMM", reserves, decimals)

        assert price == Decimal("5")

    def test_missing_decimals_raises_key_error(self, price_impl_raw):
        """Missing decimals should raise KeyError for raw conversion."""
        reserves = {
            "base": Decimal("1000000000"),
            "quote": Decimal("5000000"),
        }
        decimals = {}  # Missing decimals

        # Should raise KeyError when decimals are needed for conversion
        with pytest.raises(KeyError):
            price_impl_raw.compute("AMM", reserves, decimals)


# ====================== TVL FORMULA TESTS ======================


class TestTVLFormula:
    """Test TVL calculation formula: TVL = quote + base * price."""

    def test_tvl_symmetry(self, price_impl):
        """TVL should account for both sides of liquidity."""
        reserves = {"base": Decimal("1000"), "quote": Decimal("5000")}
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl.compute("AMM", reserves, decimals)

        # price = 5000/1000 = 5
        # TVL = 5000 + 1000 * 5 = 10000
        assert tvl == Decimal("10000")

    def test_tvl_equals_double_quote_at_equilibrium(self, price_impl):
        """At equilibrium (50/50), TVL = 2 * quote_value."""
        # When base * price = quote, TVL = 2 * quote
        reserves = {"base": Decimal("100"), "quote": Decimal("500")}
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl.compute("AMM", reserves, decimals)

        # base * price = 100 * 5 = 500 = quote
        # TVL = 500 + 500 = 1000 = 2 * quote
        assert tvl == Decimal("2") * reserves["quote"]

    def test_tvl_with_zero_base(self, price_impl):
        """TVL with zero base should equal quote."""
        reserves = {"base": Decimal("0"), "quote": Decimal("1000")}
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl.compute("AMM", reserves, decimals)

        assert tvl == Decimal("1000")

    def test_tvl_with_zero_quote(self, price_impl):
        """TVL with zero quote should be zero (price is undefined)."""
        reserves = {"base": Decimal("1000"), "quote": Decimal("0")}
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl.compute("AMM", reserves, decimals)

        # price = 0/1000 = 0, TVL = 0 + 1000 * 0 = 0
        assert price == Decimal("0")
        assert tvl == Decimal("0")


# ====================== PRECISION TESTS ======================


class TestPrecision:
    """Test decimal precision handling."""

    def test_maintains_decimal_precision(self, price_impl):
        """Should maintain high decimal precision."""
        reserves = {
            "base": Decimal("1.123456789012345678901234567890"),
            "quote": Decimal("5.987654321098765432109876543210"),
        }
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl.compute("AMM", reserves, decimals)

        # Check that result has significant precision
        assert len(str(price).replace(".", "").lstrip("0")) > 10

    def test_clmm_high_precision(self, price_impl):
        """CLMM should use high precision context (60 digits)."""
        # Very precise sqrt_price
        sqrt_price_x64 = 18446744073709551616  # 2^64 exactly
        reserves = {
            "sqrt_price_x64": sqrt_price_x64,
            "base": Decimal("100"),
            "quote": Decimal("100"),
        }
        decimals = {"base": 9, "quote": 9}

        price, tvl = price_impl.compute("CLMM", reserves, decimals)

        # Should compute without overflow
        assert price == Decimal("1")

    def test_no_floating_point_errors(self, price_impl):
        """Should not have floating point precision errors."""
        # Values that cause float issues
        reserves = {
            "base": Decimal("0.1"),
            "quote": Decimal("0.3"),
        }
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl.compute("AMM", reserves, decimals)

        # price = 0.3 / 0.1 = 3 exactly (no floating point error)
        assert price == Decimal("3")


# ====================== INTEGRATION TESTS ======================


class TestIntegration:
    """Integration tests with realistic values."""

    def test_realistic_sol_usdc_amm_pool(self, price_impl):
        """Test with realistic SOL/USDC pool values."""
        # SOL at ~$100, pool with 1000 SOL and 100000 USDC
        reserves = {
            "base": Decimal("1000"),  # 1000 SOL
            "quote": Decimal("100000"),  # 100000 USDC
        }
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl.compute("AMM", reserves, decimals)

        # Price should be ~$100
        assert Decimal("99") < price < Decimal("101")
        # TVL should be ~$200,000
        assert Decimal("199000") < tvl < Decimal("201000")

    def test_realistic_meme_token_pool(self, price_impl):
        """Test with realistic meme token pool values."""
        # Meme token at $0.0001, high supply
        reserves = {
            "base": Decimal("1000000000"),  # 1B tokens
            "quote": Decimal("100000"),  # 100k USDC
        }
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl.compute("AMM", reserves, decimals)

        # Price should be very small
        assert price == Decimal("0.0001")
        # TVL should be ~$200,000
        assert tvl == Decimal("200000")

    def test_raw_to_ui_conversion_realistic(self, price_impl_raw):
        """Test raw to UI conversion with realistic on-chain values."""
        # On-chain: 1_000_000_000 lamports = 1 SOL
        # On-chain: 100_000_000_000 (6 decimals) = 100,000 USDC
        reserves = {
            "base": Decimal("1000000000000"),  # 1000 * 10^9 lamports = 1000 SOL
            "quote": Decimal("100000000000"),  # 100000 * 10^6 = 100k USDC
        }
        decimals = {"base": 9, "quote": 6}

        price, tvl = price_impl_raw.compute("AMM", reserves, decimals)

        # After conversion: 1000 SOL, 100000 USDC
        # Price = 100000 / 1000 = 100
        assert price == Decimal("100")
