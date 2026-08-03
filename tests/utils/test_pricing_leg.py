# tests/utils/test_pricing_leg.py
"""
Comprehensive test suite for pricing_leg utilities.

Tests the base currency leg detection and selection logic for USD volume calculations,
including stable coins (USDC/USDT/USD1) and SOL handling.
"""

import pytest

from helios.utils.pricing_leg import (
    BaseCurrencyLeg,
    select_base_currency_leg,
    _detect_base_currency_side,
)
from helios.schemas.volume import SwapDirection
from helios.constants import (
    USDC_MINT_ADDRESS,
    USDT_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)


# ====================== FIXTURES ======================


@pytest.fixture
def random_token_mint():
    """A non-base-currency token mint address for testing."""
    return "RandomTokenMint11111111111111111111111111"


@pytest.fixture
def another_random_token_mint():
    """Another non-base-currency token mint address for testing."""
    return "AnotherTokenMint22222222222222222222222222"


# ====================== HELPER FUNCTION TESTS ======================


class TestDetectBaseCurrencySide:
    """Test the _detect_base_currency_side helper function."""

    def test_usdc_as_base(self):
        """Should detect USDC on base side."""
        mint, side = _detect_base_currency_side(USDC_MINT_ADDRESS, "RandomToken")
        assert mint == USDC_MINT_ADDRESS
        assert side == "base"

    def test_usdc_as_quote(self, random_token_mint):
        """Should detect USDC on quote side."""
        mint, side = _detect_base_currency_side(random_token_mint, USDC_MINT_ADDRESS)
        assert mint == USDC_MINT_ADDRESS
        assert side == "quote"

    def test_usdt_as_base(self, random_token_mint):
        """Should detect USDT on base side."""
        mint, side = _detect_base_currency_side(USDT_MINT_ADDRESS, random_token_mint)
        assert mint == USDT_MINT_ADDRESS
        assert side == "base"

    def test_usdt_as_quote(self, random_token_mint):
        """Should detect USDT on quote side."""
        mint, side = _detect_base_currency_side(random_token_mint, USDT_MINT_ADDRESS)
        assert mint == USDT_MINT_ADDRESS
        assert side == "quote"

    def test_usd1_as_base(self, random_token_mint):
        """Should detect USD1 on base side."""
        mint, side = _detect_base_currency_side(USD1_MINT_ADDRESS, random_token_mint)
        assert mint == USD1_MINT_ADDRESS
        assert side == "base"

    def test_usd1_as_quote(self, random_token_mint):
        """Should detect USD1 on quote side."""
        mint, side = _detect_base_currency_side(random_token_mint, USD1_MINT_ADDRESS)
        assert mint == USD1_MINT_ADDRESS
        assert side == "quote"

    def test_wsol_as_base(self, random_token_mint):
        """Should detect WSOL on base side."""
        mint, side = _detect_base_currency_side(WSOL_MINT_ADDRESS, random_token_mint)
        assert mint == WSOL_MINT_ADDRESS
        assert side == "base"

    def test_wsol_as_quote(self, random_token_mint):
        """Should detect WSOL on quote side."""
        mint, side = _detect_base_currency_side(random_token_mint, WSOL_MINT_ADDRESS)
        assert mint == WSOL_MINT_ADDRESS
        assert side == "quote"

    def test_no_base_currency(self, random_token_mint, another_random_token_mint):
        """Should return None when neither side is a base currency."""
        mint, side = _detect_base_currency_side(
            random_token_mint, another_random_token_mint
        )
        assert mint is None
        assert side is None

    def test_dual_base_usdc_wsol_prefers_stable(self):
        """Should prefer the stable leg for USDC/WSOL pools."""
        mint, side = _detect_base_currency_side(USDC_MINT_ADDRESS, WSOL_MINT_ADDRESS)
        assert mint == USDC_MINT_ADDRESS
        assert side == "base"

    def test_dual_base_wsol_usdc_prefers_stable(self):
        """Should prefer the stable leg for WSOL/USDC pools."""
        mint, side = _detect_base_currency_side(WSOL_MINT_ADDRESS, USDC_MINT_ADDRESS)
        assert mint == USDC_MINT_ADDRESS
        assert side == "quote"

    def test_ambiguous_dual_stable_usdc_usdt(self):
        """Should return None for ambiguous USDC/USDT pool."""
        mint, side = _detect_base_currency_side(USDC_MINT_ADDRESS, USDT_MINT_ADDRESS)
        assert mint is None
        assert side is None

    def test_ambiguous_dual_stable_usdt_usd1(self):
        """Should return None for ambiguous USDT/USD1 pool."""
        mint, side = _detect_base_currency_side(USDT_MINT_ADDRESS, USD1_MINT_ADDRESS)
        assert mint is None
        assert side is None


# ====================== SELECT BASE CURRENCY LEG TESTS ======================


class TestSelectBaseCurrencyLeg:
    """Test the main select_base_currency_leg function."""

    # -------------------- USDC as Quote Tests --------------------

    def test_usdc_quote_base_to_quote(self, random_token_mint):
        """USDC on quote side, BASE_TO_QUOTE swap (user sells base for USDC)."""
        result = select_base_currency_leg(
            base_mint=random_token_mint,
            quote_mint=USDC_MINT_ADDRESS,
            direction=SwapDirection.BASE_TO_QUOTE,
            input_amount_raw=1000000000,  # User pays 1000 base tokens
            output_amount_raw=50000000,  # User receives 50 USDC
        )

        assert result is not None
        assert result.mint == USDC_MINT_ADDRESS
        assert result.side == "quote"
        assert result.amount_raw == 50000000  # Output amount (user receives quote)
        assert result.decimals == 6

    def test_usdc_quote_quote_to_base(self, random_token_mint):
        """USDC on quote side, QUOTE_TO_BASE swap (user buys base with USDC)."""
        result = select_base_currency_leg(
            base_mint=random_token_mint,
            quote_mint=USDC_MINT_ADDRESS,
            direction=SwapDirection.QUOTE_TO_BASE,
            input_amount_raw=50000000,  # User pays 50 USDC
            output_amount_raw=1000000000,  # User receives 1000 base tokens
        )

        assert result is not None
        assert result.mint == USDC_MINT_ADDRESS
        assert result.side == "quote"
        assert result.amount_raw == 50000000  # Input amount (user pays quote)
        assert result.decimals == 6

    # -------------------- USDC as Base Tests --------------------

    def test_usdc_base_base_to_quote(self, random_token_mint):
        """USDC on base side, BASE_TO_QUOTE swap (user sells USDC for quote)."""
        result = select_base_currency_leg(
            base_mint=USDC_MINT_ADDRESS,
            quote_mint=random_token_mint,
            direction=SwapDirection.BASE_TO_QUOTE,
            input_amount_raw=50000000,  # User pays 50 USDC
            output_amount_raw=1000000000,  # User receives 1000 quote tokens
        )

        assert result is not None
        assert result.mint == USDC_MINT_ADDRESS
        assert result.side == "base"
        assert result.amount_raw == 50000000  # Input amount (user pays base)
        assert result.decimals == 6

    def test_usdc_base_quote_to_base(self, random_token_mint):
        """USDC on base side, QUOTE_TO_BASE swap (user buys USDC with quote)."""
        result = select_base_currency_leg(
            base_mint=USDC_MINT_ADDRESS,
            quote_mint=random_token_mint,
            direction=SwapDirection.QUOTE_TO_BASE,
            input_amount_raw=1000000000,  # User pays 1000 quote tokens
            output_amount_raw=50000000,  # User receives 50 USDC
        )

        assert result is not None
        assert result.mint == USDC_MINT_ADDRESS
        assert result.side == "base"
        assert result.amount_raw == 50000000  # Output amount (user receives base)
        assert result.decimals == 6

    # -------------------- WSOL Tests --------------------

    def test_wsol_quote_base_to_quote(self, random_token_mint):
        """WSOL on quote side, BASE_TO_QUOTE swap."""
        result = select_base_currency_leg(
            base_mint=random_token_mint,
            quote_mint=WSOL_MINT_ADDRESS,
            direction=SwapDirection.BASE_TO_QUOTE,
            input_amount_raw=1000000000,  # User pays base tokens
            output_amount_raw=2000000000,  # User receives 2 SOL
        )

        assert result is not None
        assert result.mint == WSOL_MINT_ADDRESS
        assert result.side == "quote"
        assert result.amount_raw == 2000000000  # Output amount
        assert result.decimals == 9

    def test_wsol_base_quote_to_base(self, random_token_mint):
        """WSOL on base side, QUOTE_TO_BASE swap."""
        result = select_base_currency_leg(
            base_mint=WSOL_MINT_ADDRESS,
            quote_mint=random_token_mint,
            direction=SwapDirection.QUOTE_TO_BASE,
            input_amount_raw=1000000000,  # User pays quote tokens
            output_amount_raw=2000000000,  # User receives 2 SOL
        )

        assert result is not None
        assert result.mint == WSOL_MINT_ADDRESS
        assert result.side == "base"
        assert result.amount_raw == 2000000000  # Output amount
        assert result.decimals == 9

    # -------------------- USDT Tests --------------------

    def test_usdt_quote_base_to_quote(self, random_token_mint):
        """USDT on quote side, BASE_TO_QUOTE swap."""
        result = select_base_currency_leg(
            base_mint=random_token_mint,
            quote_mint=USDT_MINT_ADDRESS,
            direction=SwapDirection.BASE_TO_QUOTE,
            input_amount_raw=1000000000,
            output_amount_raw=75000000,  # 75 USDT
        )

        assert result is not None
        assert result.mint == USDT_MINT_ADDRESS
        assert result.side == "quote"
        assert result.amount_raw == 75000000
        assert result.decimals == 6

    # -------------------- USD1 Tests --------------------

    def test_usd1_base_base_to_quote(self, random_token_mint):
        """USD1 on base side, BASE_TO_QUOTE swap."""
        result = select_base_currency_leg(
            base_mint=USD1_MINT_ADDRESS,
            quote_mint=random_token_mint,
            direction=SwapDirection.BASE_TO_QUOTE,
            input_amount_raw=100000000,  # 100 USD1
            output_amount_raw=1000000000,
        )

        assert result is not None
        assert result.mint == USD1_MINT_ADDRESS
        assert result.side == "base"
        assert result.amount_raw == 100000000
        assert result.decimals == 6

    # -------------------- Edge Cases --------------------

    def test_no_base_currency_returns_none(
        self, random_token_mint, another_random_token_mint
    ):
        """Should return None when neither token is a base currency."""
        result = select_base_currency_leg(
            base_mint=random_token_mint,
            quote_mint=another_random_token_mint,
            direction=SwapDirection.BASE_TO_QUOTE,
            input_amount_raw=1000000000,
            output_amount_raw=2000000000,
        )

        assert result is None

    def test_dual_base_stable_sol_prefers_stable_leg(self):
        """WSOL/stable pools should use the stable amount for USD volume."""
        result = select_base_currency_leg(
            base_mint=USDC_MINT_ADDRESS,
            quote_mint=WSOL_MINT_ADDRESS,
            direction=SwapDirection.BASE_TO_QUOTE,
            input_amount_raw=1000000,
            output_amount_raw=1000000000,
        )

        assert result is not None
        assert result.mint == USDC_MINT_ADDRESS
        assert result.side == "base"
        assert result.amount_raw == 1000000
        assert result.decimals == 6

    def test_wsol_stable_quote_prefers_stable_output(self):
        """WSOL/USDC pools should use the USDC quote amount."""
        result = select_base_currency_leg(
            base_mint=WSOL_MINT_ADDRESS,
            quote_mint=USDC_MINT_ADDRESS,
            direction=SwapDirection.BASE_TO_QUOTE,
            input_amount_raw=1000000000,
            output_amount_raw=1000000,
        )

        assert result is not None
        assert result.mint == USDC_MINT_ADDRESS
        assert result.side == "quote"
        assert result.amount_raw == 1000000
        assert result.decimals == 6

    def test_invalid_direction_returns_none(self, random_token_mint):
        """Should return None for invalid swap direction."""
        # Create an invalid direction (not BASE_TO_QUOTE or QUOTE_TO_BASE)
        # Since SwapDirection is an IntEnum, we can pass an invalid value
        invalid_direction = 999

        result = select_base_currency_leg(
            base_mint=random_token_mint,
            quote_mint=USDC_MINT_ADDRESS,
            direction=invalid_direction,
            input_amount_raw=1000000,
            output_amount_raw=2000000,
        )

        assert result is None

    def test_zero_amounts(self, random_token_mint):
        """Should handle zero amounts correctly."""
        result = select_base_currency_leg(
            base_mint=random_token_mint,
            quote_mint=USDC_MINT_ADDRESS,
            direction=SwapDirection.BASE_TO_QUOTE,
            input_amount_raw=0,
            output_amount_raw=0,
        )

        assert result is not None
        assert result.mint == USDC_MINT_ADDRESS
        assert result.side == "quote"
        assert result.amount_raw == 0  # Output amount for BASE_TO_QUOTE
        assert result.decimals == 6

    def test_large_amounts(self, random_token_mint):
        """Should handle large amounts correctly."""
        large_amount = 10**18  # Very large amount

        result = select_base_currency_leg(
            base_mint=random_token_mint,
            quote_mint=USDC_MINT_ADDRESS,
            direction=SwapDirection.QUOTE_TO_BASE,
            input_amount_raw=large_amount,
            output_amount_raw=large_amount * 2,
        )

        assert result is not None
        assert result.mint == USDC_MINT_ADDRESS
        assert result.side == "quote"
        assert result.amount_raw == large_amount  # Input amount for QUOTE_TO_BASE
        assert result.decimals == 6

    def test_amount_raw_is_int(self, random_token_mint):
        """Should ensure amount_raw is always an integer."""
        # Pass float-like values that should be converted to int
        result = select_base_currency_leg(
            base_mint=random_token_mint,
            quote_mint=USDC_MINT_ADDRESS,
            direction=SwapDirection.BASE_TO_QUOTE,
            input_amount_raw=1000000.0,  # Float
            output_amount_raw=2000000.0,  # Float
        )

        assert result is not None
        assert isinstance(result.amount_raw, int)
        assert result.amount_raw == 2000000


# ====================== DATACLASS TESTS ======================


class TestBaseCurrencyLeg:
    """Test the BaseCurrencyLeg dataclass."""

    def test_dataclass_frozen(self):
        """BaseCurrencyLeg should be immutable (frozen)."""
        leg = BaseCurrencyLeg(
            mint=USDC_MINT_ADDRESS,
            side="quote",
            amount_raw=1000000,
            decimals=6,
        )

        # Attempt to modify should raise an error
        with pytest.raises(AttributeError):
            leg.amount_raw = 2000000

    def test_dataclass_equality(self):
        """Two BaseCurrencyLeg instances with same values should be equal."""
        leg1 = BaseCurrencyLeg(
            mint=USDC_MINT_ADDRESS,
            side="quote",
            amount_raw=1000000,
            decimals=6,
        )

        leg2 = BaseCurrencyLeg(
            mint=USDC_MINT_ADDRESS,
            side="quote",
            amount_raw=1000000,
            decimals=6,
        )

        assert leg1 == leg2
        assert hash(leg1) == hash(leg2)

    def test_dataclass_inequality(self):
        """Two BaseCurrencyLeg instances with different values should not be equal."""
        leg1 = BaseCurrencyLeg(
            mint=USDC_MINT_ADDRESS,
            side="quote",
            amount_raw=1000000,
            decimals=6,
        )

        leg2 = BaseCurrencyLeg(
            mint=USDC_MINT_ADDRESS,
            side="quote",
            amount_raw=2000000,  # Different amount
            decimals=6,
        )

        assert leg1 != leg2
        assert hash(leg1) != hash(leg2)


# ====================== MODULE EXPORTS TEST ======================


class TestModuleExports:
    """Test that the module exports the expected public API."""

    def test_module_all_exports(self):
        """Should export the expected public API via __all__."""
        from helios.utils import pricing_leg

        assert hasattr(pricing_leg, "__all__")
        expected_exports = {
            "BaseCurrencyLeg",
            "BaseCurrencySide",
            "select_base_currency_leg",
        }
        actual_exports = set(pricing_leg.__all__)
        assert actual_exports == expected_exports

    def test_private_function_not_exported(self):
        """_detect_base_currency_side should not be in __all__."""
        from helios.utils import pricing_leg

        assert "_detect_base_currency_side" not in pricing_leg.__all__
        # But it should still be accessible for testing
        assert hasattr(pricing_leg, "_detect_base_currency_side")


# ====================== COMPREHENSIVE SWAP SCENARIOS ======================


class TestSwapScenarios:
    """Test comprehensive real-world swap scenarios."""

    def test_buy_meme_with_usdc(self, random_token_mint):
        """User buys MEME token with USDC (MEME/USDC pool, QUOTE_TO_BASE)."""
        # Pool: MEME (base) / USDC (quote)
        # User sells USDC to buy MEME
        result = select_base_currency_leg(
            base_mint=random_token_mint,  # MEME token
            quote_mint=USDC_MINT_ADDRESS,
            direction=SwapDirection.QUOTE_TO_BASE,
            input_amount_raw=100_000_000,  # User pays 100 USDC
            output_amount_raw=5_000_000_000,  # User receives 5000 MEME
        )

        assert result is not None
        assert result.mint == USDC_MINT_ADDRESS
        assert result.side == "quote"
        assert result.amount_raw == 100_000_000  # USDC amount spent
        assert result.decimals == 6

    def test_sell_meme_for_usdc(self, random_token_mint):
        """User sells MEME token for USDC (MEME/USDC pool, BASE_TO_QUOTE)."""
        # Pool: MEME (base) / USDC (quote)
        # User sells MEME to get USDC
        result = select_base_currency_leg(
            base_mint=random_token_mint,  # MEME token
            quote_mint=USDC_MINT_ADDRESS,
            direction=SwapDirection.BASE_TO_QUOTE,
            input_amount_raw=5_000_000_000,  # User pays 5000 MEME
            output_amount_raw=95_000_000,  # User receives 95 USDC (with slippage)
        )

        assert result is not None
        assert result.mint == USDC_MINT_ADDRESS
        assert result.side == "quote"
        assert result.amount_raw == 95_000_000  # USDC amount received
        assert result.decimals == 6

    def test_buy_token_with_sol(self, random_token_mint):
        """User buys token with SOL (TOKEN/SOL pool, QUOTE_TO_BASE)."""
        # Pool: TOKEN (base) / WSOL (quote)
        # User sells SOL to buy TOKEN
        result = select_base_currency_leg(
            base_mint=random_token_mint,
            quote_mint=WSOL_MINT_ADDRESS,
            direction=SwapDirection.QUOTE_TO_BASE,
            input_amount_raw=1_000_000_000,  # User pays 1 SOL
            output_amount_raw=10_000_000_000,  # User receives tokens
        )

        assert result is not None
        assert result.mint == WSOL_MINT_ADDRESS
        assert result.side == "quote"
        assert result.amount_raw == 1_000_000_000  # SOL amount spent
        assert result.decimals == 9

    def test_sell_sol_for_token(self, random_token_mint):
        """User sells SOL for token (SOL/TOKEN pool, BASE_TO_QUOTE)."""
        # Pool: WSOL (base) / TOKEN (quote)
        # User sells SOL to get TOKEN
        result = select_base_currency_leg(
            base_mint=WSOL_MINT_ADDRESS,
            quote_mint=random_token_mint,
            direction=SwapDirection.BASE_TO_QUOTE,
            input_amount_raw=2_000_000_000,  # User pays 2 SOL
            output_amount_raw=20_000_000_000,  # User receives tokens
        )

        assert result is not None
        assert result.mint == WSOL_MINT_ADDRESS
        assert result.side == "base"
        assert result.amount_raw == 2_000_000_000  # SOL amount spent
        assert result.decimals == 9
