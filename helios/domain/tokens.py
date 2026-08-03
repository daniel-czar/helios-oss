# helios/domain/tokens.py
"""Token-related domain logic and utilities."""

from typing import Set


def determine_main_token(
    token1: str, token2: str, quote_token_addresses: Set[str]
) -> str:
    """Determine which token is the main trading token (not a quote currency).

    The main token is the asset being traded, as opposed to quote currencies
    like USDC, USDT, SOL which are used as the base currency for pricing.

    Args:
        token1: Address of the first token in the pool
        token2: Address of the second token in the pool
        quote_token_addresses: Set of known quote/stable token addresses

    Returns:
        The address of the main (non-quote) token. If both or neither are
        quote tokens, defaults to token1.

    Examples:
        >>> quote_tokens = {"USDC_ADDRESS", "SOL_ADDRESS"}
        >>> determine_main_token("BONK_ADDRESS", "USDC_ADDRESS", quote_tokens)
        'BONK_ADDRESS'
        >>> determine_main_token("USDC_ADDRESS", "BONK_ADDRESS", quote_tokens)
        'BONK_ADDRESS'
        >>> determine_main_token("USDC_ADDRESS", "SOL_ADDRESS", quote_tokens)
        'USDC_ADDRESS'  # Both are quote tokens, defaults to token1
    """
    # If token1 is not a quote token, it's the main token
    if token1 not in quote_token_addresses:
        return token1

    # If token2 is not a quote token, it's the main token
    if token2 not in quote_token_addresses:
        return token2

    # Both are quote tokens (or both are not, though this should be caught above)
    # Default to token1
    return token1
