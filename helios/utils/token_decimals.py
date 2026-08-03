# helios/utils/token_decimals.py
"""Known mint decimals helpers for price-critical code paths.

This module centralizes decimals for well-known base-currency mints (stables/WSOL)
using `helios/constants.py` as the single source of truth. It is intentionally
dependency-free and safe to import from hot paths (collectors/backfill).
"""

from __future__ import annotations

from typing import Optional

from helios.constants import (
    SOL_DECIMALS,
    USDC_DECIMALS,
    USDC_MINT_ADDRESS,
    USD1_DECIMALS,
    USD1_MINT_ADDRESS,
    USDT_DECIMALS,
    USDT_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)


KNOWN_MINT_DECIMALS: dict[str, int] = {
    USDC_MINT_ADDRESS: USDC_DECIMALS,
    USDT_MINT_ADDRESS: USDT_DECIMALS,
    USD1_MINT_ADDRESS: USD1_DECIMALS,
    WSOL_MINT_ADDRESS: SOL_DECIMALS,
}


def get_known_decimals(mint: str) -> Optional[int]:
    """Return known decimals for a well-known mint.

    Args:
        mint: SPL token mint address.

    Returns:
        int: Decimals for well-known mints (USDC/USDT/USD1/WSOL), otherwise None.
    """
    if not mint:
        return None
    return KNOWN_MINT_DECIMALS.get(mint)


def coalesce_decimals(mint: str, resolved: int | None) -> Optional[int]:
    """Prefer known decimals for well-known mints; otherwise accept resolved > 0.

    Args:
        mint: SPL token mint address.
        resolved: Decimals resolved from DB/RPC/cache, or None/0 if unknown.

    Returns:
        int: A valid decimals value (>0), or None if unknown/unresolved.
    """
    known = get_known_decimals(mint)
    if known is not None:
        return known
    if resolved is None:
        return None
    if isinstance(resolved, bool):
        return None
    if not isinstance(resolved, int):
        return None
    return resolved if resolved > 0 else None


__all__ = ["KNOWN_MINT_DECIMALS", "coalesce_decimals", "get_known_decimals"]
