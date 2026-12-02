# helios/utils/pricing_leg.py
"""Base currency leg detection and selection for USD volume calculations."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Optional, Tuple

from helios.constants import (
    USDC_MINT_ADDRESS,
    USDT_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)
from helios.schemas.volume import SwapDirection


BaseCurrencySide = Literal["base", "quote"]


@dataclass(frozen=True)
class BaseCurrencyLeg:
    """Canonical base-currency leg used for USD volume calculations.

    Attributes:
        mint: Mint address of the base-currency token (USDC/USDT/USD1/WSOL).
        side: Pool side for this mint, either "base" or "quote".
        amount_raw: Raw on-chain amount for this leg involved in the swap.
        decimals: Standard decimals for the mint (6 for stables, 9 for WSOL).
    """

    mint: str
    side: BaseCurrencySide
    amount_raw: int
    decimals: int


_STABLE_MINTS: tuple[str, ...] = (
    USDC_MINT_ADDRESS,
    USDT_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
)
_BASE_CURRENCY_MINTS: tuple[str, ...] = _STABLE_MINTS + (WSOL_MINT_ADDRESS,)


def _detect_base_currency_side(
    base_mint: str, quote_mint: str
) -> Tuple[Optional[str], Optional[BaseCurrencySide]]:
    """Detect which side carries a canonical base-currency mint.

    This is a mint-only check (no swap amounts) used as a building block for
    `select_base_currency_leg`. It matches the backfill `_detect_canonical_leg`
    except for stable/WSOL pools: this helper picks the stable leg, while
    backfill `liquidity_usd` finds no leg and stays NULL for them. The rules:

    - Recognised base-currency mints: USDC, USDT, USD1, WSOL.
    - If neither side is a base-currency mint → (None, None).
    - If both sides are base-currency mints and exactly one is a stable mint
      paired with WSOL → choose the stable leg for direct USD volume.
    - If both sides are stable mints (e.g. USDC/USDT) → (None, None) until
      stable-stable volume attribution is explicitly supported.

    Args:
        base_mint: Pool base token mint.
        quote_mint: Pool quote token mint.

    Returns:
        A (mint, side) tuple where side is "base" or "quote", or (None, None)
        if no unambiguous base-currency leg can be identified.
    """
    candidates: list[tuple[str, BaseCurrencySide]] = []

    if base_mint in _BASE_CURRENCY_MINTS:
        candidates.append((base_mint, "base"))
    if quote_mint in _BASE_CURRENCY_MINTS:
        candidates.append((quote_mint, "quote"))

    if not candidates:
        return None, None
    if len(candidates) > 1:
        stable_candidates = [
            (mint, side) for mint, side in candidates if mint in _STABLE_MINTS
        ]
        wsol_candidates = [
            (mint, side) for mint, side in candidates if mint == WSOL_MINT_ADDRESS
        ]
        if len(stable_candidates) == 1 and len(wsol_candidates) == 1:
            return stable_candidates[0]
        # Stable-stable pools remain ambiguous until explicitly supported.
        return None, None
    return candidates[0]


def select_base_currency_leg(
    base_mint: str,
    quote_mint: str,
    direction: SwapDirection,
    input_amount_raw: int,
    output_amount_raw: int,
) -> Optional[BaseCurrencyLeg]:
    """Select the canonical base-currency leg for a swap.

    The goal is to identify the USD/SOL-convertible leg (USDC/USDT/USD1/WSOL)
    and return the correct raw amount for that leg based on swap direction.
    This helper is mint-aware and does not rely on `input_token`/`output_token`
    labelling, which can differ between AMMs.

    Direction semantics follow :class:`SwapDirection` and are assumed to be
    **user-perspective**:

    - BASE_TO_QUOTE → user sells base, receives quote.
    - QUOTE_TO_BASE → user sells quote, receives base.

    Mapping rules:

    - When the base-currency leg is on the quote side:
        - BASE_TO_QUOTE → amount_raw = output_amount_raw (user receives quote).
        - QUOTE_TO_BASE → amount_raw = input_amount_raw (user pays quote).
    - When the base-currency leg is on the base side:
        - BASE_TO_QUOTE → amount_raw = input_amount_raw (user pays base).
        - QUOTE_TO_BASE → amount_raw = output_amount_raw (user receives base).

    Args:
        base_mint: Pool base token mint address.
        quote_mint: Pool quote token mint address.
        direction: Swap direction (BASE_TO_QUOTE or QUOTE_TO_BASE).
        input_amount_raw: Raw input amount for the swap (from user).
        output_amount_raw: Raw output amount for the swap (to user).

    Returns:
        BaseCurrencyLeg describing the canonical base-currency leg, or None
        if no unambiguous base-currency leg can be identified.
    """
    leg_mint, leg_side = _detect_base_currency_side(base_mint, quote_mint)
    if leg_mint is None or leg_side is None:
        return None

    if direction not in (SwapDirection.BASE_TO_QUOTE, SwapDirection.QUOTE_TO_BASE):
        return None

    if leg_side == "quote":
        if direction == SwapDirection.BASE_TO_QUOTE:
            amount_raw = output_amount_raw
        else:
            amount_raw = input_amount_raw
    else:
        if direction == SwapDirection.BASE_TO_QUOTE:
            amount_raw = input_amount_raw
        else:
            amount_raw = output_amount_raw

    if leg_mint in _STABLE_MINTS:
        decimals = 6
    elif leg_mint == WSOL_MINT_ADDRESS:
        decimals = 9
    else:
        # Should not happen given _BASE_CURRENCY_MINTS, but guard defensively.
        return None

    return BaseCurrencyLeg(
        mint=leg_mint,
        side=leg_side,
        amount_raw=int(amount_raw),
        decimals=decimals,
    )


__all__ = ["BaseCurrencyLeg", "BaseCurrencySide", "select_base_currency_leg"]
