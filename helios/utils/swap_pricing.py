# helios/utils/swap_pricing.py
"""Shared swap price computation with dust-guarded ratio fallback.

This module exists to minimize training/serving skew by ensuring that both
backfill and live collection use the same pricing decision logic.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Optional, TypedDict

from helios.schemas.volume import SwapDirection
from helios.utils.pricing_leg import select_base_currency_leg
from helios.utils.token_decimals import coalesce_decimals


PricingSource = Literal["reserves", "ratio", "none"]
PricingStatus = Literal[
    "ok",
    "dust_filtered",
    "missing_reserves",
    "invalid_decimals",
    "sanity_check_failed",
]
VaultSource = Literal["postTokenBalances", "ray_log", "none"]
RatioDustLeg = Literal["stable", "sol", "none"]


class PricingMetadata(TypedDict, total=False):
    vault_source: VaultSource
    ratio_dust_leg: RatioDustLeg


@dataclass(frozen=True, slots=True)
class PricingResult:
    price: Optional[Decimal]
    source: PricingSource
    status: PricingStatus
    metadata: PricingMetadata


def calculate_swap_price(
    *,
    base_mint: str,
    quote_mint: str,
    base_decimals: int | None,
    quote_decimals: int | None,
    direction: SwapDirection,
    input_amount_raw: int,
    output_amount_raw: int,
    pool_coin_after: int | None,
    pool_pc_after: int | None,
    prefer_reserves: bool,
    ratio_min_usd: Decimal,
    ratio_min_sol: Decimal,
    vault_source: VaultSource = "none",
) -> PricingResult:
    """Compute a best-effort swap price (quote per base) with dust guardrails.

    Args:
        base_mint: Pool base token mint.
        quote_mint: Pool quote token mint.
        base_decimals: Decimals for base mint (0/None means unknown).
        quote_decimals: Decimals for quote mint (0/None means unknown).
        direction: Swap direction from :class:`SwapDirection`.
        input_amount_raw: Raw input amount (user-side) in base units.
        output_amount_raw: Raw output amount (user-side) in base units.
        pool_coin_after: Post-swap base reserve (raw), when available.
        pool_pc_after: Post-swap quote reserve (raw), when available.
        prefer_reserves: When True, choose reserves price when available.
        ratio_min_usd: Minimum stable leg amount required to allow ratio fallback.
        ratio_min_sol: Minimum SOL leg amount required to allow ratio fallback.
        vault_source: Provenance for pool reserves fields.

    Returns:
        PricingResult: Structured result with provenance and status.
    """
    metadata: PricingMetadata = {"vault_source": vault_source}

    base_dec = coalesce_decimals(base_mint, base_decimals)
    quote_dec = coalesce_decimals(quote_mint, quote_decimals)
    if base_dec is None or quote_dec is None:
        return PricingResult(
            price=None,
            source="none",
            status="invalid_decimals",
            metadata=metadata,
        )

    reserves_price: Optional[Decimal] = None
    try:
        b = int(pool_coin_after or 0)
        q = int(pool_pc_after or 0)
        if b > 0 and q > 0:
            scale = Decimal(10) ** Decimal(base_dec - quote_dec)
            candidate = (Decimal(q) * scale) / Decimal(b)
            reserves_price = candidate if candidate > 0 else None
    except Exception:
        reserves_price = None

    if prefer_reserves and reserves_price is not None:
        return PricingResult(
            price=reserves_price,
            source="reserves",
            status="ok",
            metadata=metadata,
        )

    ratio_price: Optional[Decimal] = None
    try:
        in_raw = int(input_amount_raw or 0)
        out_raw = int(output_amount_raw or 0)
        if in_raw > 0 and out_raw > 0:
            scale = Decimal(10) ** Decimal(base_dec - quote_dec)
            if direction == SwapDirection.BASE_TO_QUOTE:
                ratio = Decimal(out_raw) / Decimal(in_raw)
            elif direction == SwapDirection.QUOTE_TO_BASE:
                ratio = Decimal(in_raw) / Decimal(out_raw)
            else:
                ratio = None
            if ratio is not None:
                candidate = ratio * scale
                ratio_price = candidate if candidate > 0 else None
    except Exception:
        ratio_price = None

    if ratio_price is None:
        if reserves_price is not None:
            return PricingResult(
                price=reserves_price,
                source="reserves",
                status="ok",
                metadata=metadata,
            )
        return PricingResult(
            price=None,
            source="none",
            status="missing_reserves",
            metadata=metadata,
        )

    try:
        leg = select_base_currency_leg(
            base_mint=base_mint,
            quote_mint=quote_mint,
            direction=direction,
            input_amount_raw=int(input_amount_raw or 0),
            output_amount_raw=int(output_amount_raw or 0),
        )
        if leg is not None:
            amount_ui = Decimal(leg.amount_raw) / (Decimal(10) ** leg.decimals)
            if leg.decimals == 6:
                if ratio_min_usd > 0 and amount_ui < ratio_min_usd:
                    metadata["ratio_dust_leg"] = "stable"
                    if reserves_price is not None:
                        return PricingResult(
                            price=reserves_price,
                            source="reserves",
                            status="dust_filtered",
                            metadata=metadata,
                        )
                    return PricingResult(
                        price=None,
                        source="none",
                        status="dust_filtered",
                        metadata=metadata,
                    )
            elif leg.decimals == 9:
                if ratio_min_sol > 0 and amount_ui < ratio_min_sol:
                    metadata["ratio_dust_leg"] = "sol"
                    if reserves_price is not None:
                        return PricingResult(
                            price=reserves_price,
                            source="reserves",
                            status="dust_filtered",
                            metadata=metadata,
                        )
                    return PricingResult(
                        price=None,
                        source="none",
                        status="dust_filtered",
                        metadata=metadata,
                    )
    except Exception:
        return PricingResult(
            price=None,
            source="none",
            status="sanity_check_failed",
            metadata=metadata,
        )

    return PricingResult(
        price=ratio_price,
        source="ratio",
        status="ok",
        metadata=metadata,
    )


__all__ = [
    "PricingMetadata",
    "PricingResult",
    "PricingSource",
    "PricingStatus",
    "RatioDustLeg",
    "VaultSource",
    "calculate_swap_price",
]
