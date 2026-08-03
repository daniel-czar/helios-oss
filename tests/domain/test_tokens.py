"""Tests for token domain logic."""

from helios.constants import USD1_MINT_ADDRESS
from helios.domain.tokens import determine_main_token


class TestDetermineMainToken:
    """Test the main token determination logic."""

    def test_token1_is_quote_returns_token2(self):
        """When token1 is a quote token, return token2 as main."""
        # GIVEN
        quote_tokens = {"USDC_ADDR", "SOL_ADDR"}

        # WHEN
        result = determine_main_token("USDC_ADDR", "BONK_ADDR", quote_tokens)

        # THEN
        assert result == "BONK_ADDR"

    def test_token2_is_quote_returns_token1(self):
        """When token2 is a quote token, return token1 as main."""
        # GIVEN
        quote_tokens = {"USDC_ADDR", "SOL_ADDR"}

        # WHEN
        result = determine_main_token("BONK_ADDR", "USDC_ADDR", quote_tokens)

        # THEN
        assert result == "BONK_ADDR"

    def test_both_are_quote_tokens_returns_token1(self):
        """When both tokens are quotes, default to token1."""
        # GIVEN
        quote_tokens = {"USDC_ADDR", "SOL_ADDR", "USDT_ADDR"}

        # WHEN
        result = determine_main_token("USDC_ADDR", "SOL_ADDR", quote_tokens)

        # THEN
        assert result == "USDC_ADDR"  # Defaults to token1

    def test_neither_are_quote_tokens_returns_token1(self):
        """When neither token is a quote, default to token1."""
        # GIVEN
        quote_tokens = {"USDC_ADDR", "SOL_ADDR"}

        # WHEN
        result = determine_main_token("BONK_ADDR", "WIF_ADDR", quote_tokens)

        # THEN
        assert result == "BONK_ADDR"  # Defaults to token1

    def test_empty_quote_set_returns_token1(self):
        """With no quote tokens defined, always return token1."""
        # GIVEN
        quote_tokens = set()

        # WHEN
        result = determine_main_token("ANY_ADDR", "OTHER_ADDR", quote_tokens)

        # THEN
        assert result == "ANY_ADDR"

    def test_real_solana_addresses(self):
        """Test with actual Solana token addresses."""
        # GIVEN: Real addresses from config
        quote_tokens = {
            "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",  # USDC
            "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",  # USDT
            "So11111111111111111111111111111111111111112",  # SOL
        }

        # WHEN: BONK/USDC pool
        bonk_address = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
        usdc_address = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"

        result = determine_main_token(bonk_address, usdc_address, quote_tokens)

        # THEN
        assert result == bonk_address

        # AND WHEN: Order is reversed (USDC/BONK)
        result2 = determine_main_token(usdc_address, bonk_address, quote_tokens)

        # THEN: Still returns BONK
        assert result2 == bonk_address

    def test_usd1_is_treated_as_quote_token_in_either_orientation(self):
        """USD1 quote parity returns the non-quote token on either side."""
        quote_tokens = {USD1_MINT_ADDRESS}

        assert determine_main_token(USD1_MINT_ADDRESS, "BONK_ADDR", quote_tokens) == (
            "BONK_ADDR"
        )
        assert determine_main_token("BONK_ADDR", USD1_MINT_ADDRESS, quote_tokens) == (
            "BONK_ADDR"
        )
