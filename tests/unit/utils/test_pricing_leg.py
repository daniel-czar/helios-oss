from __future__ import annotations

from decimal import Decimal  # noqa: F401  - kept for future extensions


from helios.constants import (
    USDC_MINT_ADDRESS,
    USDT_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)
from helios.schemas.volume import SwapDirection
from helios.utils.pricing_leg import BaseCurrencyLeg, select_base_currency_leg


FAKE_MEME = "FakeMeme111111111111111111111111111111111111"
ANOTHER_MEME = "AnotherMeme1111111111111111111111111111111"


class TestSelectBaseCurrencyLeg:
    """Tests for mint-aware base-currency leg selection."""

    # --- WSOL-quote pools (memecoin/WSOL) ---

    def test_wsol_quote_base_to_quote(self) -> None:
        """WSOL-quote pool, user sells memecoin for WSOL."""
        result = select_base_currency_leg(
            base_mint=FAKE_MEME,
            quote_mint=WSOL_MINT_ADDRESS,
            direction=SwapDirection.BASE_TO_QUOTE,
            input_amount_raw=1_000_000_000_000,  # memecoin
            output_amount_raw=500_000_000,  # 0.5 SOL in lamports
        )
        assert isinstance(result, BaseCurrencyLeg)
        assert result.mint == WSOL_MINT_ADDRESS
        assert result.side == "quote"
        assert result.amount_raw == 500_000_000
        assert result.decimals == 9

    def test_wsol_quote_quote_to_base(self) -> None:
        """WSOL-quote pool, user buys memecoin with WSOL."""
        result = select_base_currency_leg(
            base_mint=FAKE_MEME,
            quote_mint=WSOL_MINT_ADDRESS,
            direction=SwapDirection.QUOTE_TO_BASE,
            input_amount_raw=500_000_000,  # 0.5 SOL in lamports
            output_amount_raw=1_000_000_000_000,  # memecoin
        )
        assert isinstance(result, BaseCurrencyLeg)
        assert result.mint == WSOL_MINT_ADDRESS
        assert result.side == "quote"
        assert result.amount_raw == 500_000_000
        assert result.decimals == 9

    # --- USDC-quote pools (memecoin/USDC) ---

    def test_usdc_quote_base_to_quote(self) -> None:
        """USDC-quote pool, user sells memecoin for USDC."""
        result = select_base_currency_leg(
            base_mint=FAKE_MEME,
            quote_mint=USDC_MINT_ADDRESS,
            direction=SwapDirection.BASE_TO_QUOTE,
            input_amount_raw=1_000_000_000_000,  # memecoin
            output_amount_raw=100_000_000,  # 100 USDC (6 decimals)
        )
        assert isinstance(result, BaseCurrencyLeg)
        assert result.mint == USDC_MINT_ADDRESS
        assert result.side == "quote"
        assert result.amount_raw == 100_000_000
        assert result.decimals == 6

    def test_usdc_quote_quote_to_base(self) -> None:
        """USDC-quote pool, user buys memecoin with USDC."""
        result = select_base_currency_leg(
            base_mint=FAKE_MEME,
            quote_mint=USDC_MINT_ADDRESS,
            direction=SwapDirection.QUOTE_TO_BASE,
            input_amount_raw=100_000_000,  # 100 USDC
            output_amount_raw=1_000_000_000_000,  # memecoin
        )
        assert isinstance(result, BaseCurrencyLeg)
        assert result.mint == USDC_MINT_ADDRESS
        assert result.side == "quote"
        assert result.amount_raw == 100_000_000
        assert result.decimals == 6

    # --- USD1 as base token (USD1/memecoin) ---

    def test_usd1_base_to_quote(self) -> None:
        """USD1-base pool, user sells USD1 for memecoin."""
        result = select_base_currency_leg(
            base_mint=USD1_MINT_ADDRESS,
            quote_mint=FAKE_MEME,
            direction=SwapDirection.BASE_TO_QUOTE,
            input_amount_raw=5_000_000_000,  # 5,000 USD1 (6 decimals)
            output_amount_raw=1_000_000_000_000,  # memecoin
        )
        assert isinstance(result, BaseCurrencyLeg)
        assert result.mint == USD1_MINT_ADDRESS
        assert result.side == "base"
        assert result.amount_raw == 5_000_000_000
        assert result.decimals == 6

    def test_usd1_base_quote_to_base(self) -> None:
        """USD1-base pool, user buys USD1 with memecoin."""
        result = select_base_currency_leg(
            base_mint=USD1_MINT_ADDRESS,
            quote_mint=FAKE_MEME,
            direction=SwapDirection.QUOTE_TO_BASE,
            input_amount_raw=1_000_000_000_000,  # memecoin
            output_amount_raw=5_000_000_000,  # 5,000 USD1
        )
        assert isinstance(result, BaseCurrencyLeg)
        assert result.mint == USD1_MINT_ADDRESS
        assert result.side == "base"
        assert result.amount_raw == 5_000_000_000
        assert result.decimals == 6

    # --- WSOL as base token (WSOL/memecoin) ---

    def test_wsol_as_base_token(self) -> None:
        """Pool where WSOL is the base token."""
        result = select_base_currency_leg(
            base_mint=WSOL_MINT_ADDRESS,
            quote_mint=FAKE_MEME,
            direction=SwapDirection.BASE_TO_QUOTE,
            input_amount_raw=500_000_000,  # 0.5 SOL
            output_amount_raw=1_000_000_000_000,  # memecoin
        )
        assert isinstance(result, BaseCurrencyLeg)
        assert result.mint == WSOL_MINT_ADDRESS
        assert result.side == "base"
        assert result.amount_raw == 500_000_000
        assert result.decimals == 9

    # --- Edge cases ---

    def test_no_base_currency_leg_for_memecoin_pair(self) -> None:
        """Memecoin/memecoin pool should return None."""
        result = select_base_currency_leg(
            base_mint=FAKE_MEME,
            quote_mint=ANOTHER_MEME,
            direction=SwapDirection.BASE_TO_QUOTE,
            input_amount_raw=1_000,
            output_amount_raw=2_000,
        )
        assert result is None

    def test_dual_base_stable_sol_prefers_stable(self) -> None:
        """USDC/WSOL pool should use the stable leg for USD volume."""
        result = select_base_currency_leg(
            base_mint=USDC_MINT_ADDRESS,
            quote_mint=WSOL_MINT_ADDRESS,
            direction=SwapDirection.BASE_TO_QUOTE,
            input_amount_raw=1_000_000,  # 1 USDC
            output_amount_raw=100_000_000,  # 0.1 SOL
        )
        assert isinstance(result, BaseCurrencyLeg)
        assert result.mint == USDC_MINT_ADDRESS
        assert result.side == "base"
        assert result.amount_raw == 1_000_000
        assert result.decimals == 6

    def test_usdt_and_usd1_behave_like_usdc(self) -> None:
        """USDT and USD1 should be treated as 6-decimal stables."""
        for stable in (USDT_MINT_ADDRESS, USD1_MINT_ADDRESS):
            result = select_base_currency_leg(
                base_mint=FAKE_MEME,
                quote_mint=stable,
                direction=SwapDirection.BASE_TO_QUOTE,
                input_amount_raw=1_000_000_000_000,
                output_amount_raw=50_000_000,
            )
            assert isinstance(result, BaseCurrencyLeg)
            assert result.mint == stable
            assert result.side == "quote"
            assert result.amount_raw == 50_000_000
            assert result.decimals == 6
