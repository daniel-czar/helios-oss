# helios/utils/price_liquidity.py
"""Price and liquidity calculations for AMM, CPMM, and CLMM pool types."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, getcontext
from typing import Dict, Literal, Tuple

# Increase precision for Q64.64 square operations (CLMM price)
getcontext().prec = 60


@dataclass(frozen=True)
class PriceLiquidityConfig:
    """Optional configuration for price/TVL computations.

    Fields:
        assume_ui_reserves: If True, reserves['base'|'quote'] are already UI amounts
                            (i.e. divided by 10**decimals). Default True.
    """

    assume_ui_reserves: bool = True


def total_value_in_target_side(
    *,
    token1_reserve_ui: Decimal,
    token2_reserve_ui: Decimal,
    price_token2_per_token1: Decimal,
    target_side: Literal["token1", "token2"],
) -> Decimal:
    """Return total pool value denominated in the requested raw AMM side."""

    if target_side == "token2":
        return token2_reserve_ui + token1_reserve_ui * price_token2_per_token1
    if target_side == "token1":
        if price_token2_per_token1 <= 0:
            raise ValueError(
                "Cannot convert token2 reserve into token1 units with non-positive price."
            )
        return token1_reserve_ui + (token2_reserve_ui / price_token2_per_token1)
    raise ValueError(f"Unknown target_side: {target_side!r}")


class PriceImpl:
    """Reference implementation of the PriceModule protocol.

    Methods:
        compute(kind, reserves, decimals) -> (price, tvl_quote)

    Conventions:
        - 'reserves' must contain at least:
            AMM/CPMM: {'base': Decimal, 'quote': Decimal}
            CLMM:     may include {'base': Decimal, 'quote': Decimal} for TVL;
                      must include 'sqrt_price_x64' (int) for price.
        - 'decimals' should be {'base': int, 'quote': int}
    """

    def __init__(self, cfg: PriceLiquidityConfig | None = None) -> None:
        self.cfg = cfg or PriceLiquidityConfig()

    def compute(
        self,
        kind: Literal["AMM", "CPMM", "CLMM"],
        reserves: Dict[str, Decimal | int],
        decimals: Dict[str, int],
    ) -> Tuple[Decimal, Decimal]:
        if kind in ("AMM", "CPMM"):
            return self._amm_cpmm(reserves, decimals)
        elif kind == "CLMM":
            return self._clmm(reserves, decimals)
        else:
            raise ValueError(f"Unknown pool kind: {kind}")

    # -------------------------
    # Internals
    # -------------------------

    def _amm_cpmm(
        self, reserves: Dict[str, Decimal | int], decimals: Dict[str, int]
    ) -> Tuple[Decimal, Decimal]:
        base = Decimal(reserves.get("base", 0))
        quote = Decimal(reserves.get("quote", 0))
        if not self.cfg.assume_ui_reserves:
            base = base / (Decimal(10) ** decimals["base"])
            quote = quote / (Decimal(10) ** decimals["quote"])
        price = (quote / base) if base > 0 else Decimal(0)
        tvl_quote = quote + base * price
        return price, tvl_quote

    def _clmm(
        self, reserves: Dict[str, Decimal | int], decimals: Dict[str, int]
    ) -> Tuple[Decimal, Decimal]:
        # price = (sqrt^2 / 2^128) * 10^(decBase - decQuote)
        sqrt_price_x64 = int(reserves.get("sqrt_price_x64", 0))
        if sqrt_price_x64 <= 0:
            price = Decimal(0)
        else:
            num = Decimal(sqrt_price_x64) * Decimal(sqrt_price_x64)
            denom = Decimal(2) ** 128
            exp = decimals.get("base", 0) - decimals.get("quote", 0)
            price = (num / denom) * (Decimal(10) ** exp)

        base = Decimal(reserves.get("base", 0))
        quote = Decimal(reserves.get("quote", 0))
        if not self.cfg.assume_ui_reserves:
            base = base / (Decimal(10) ** decimals["base"])
            quote = quote / (Decimal(10) ** decimals["quote"])
        tvl_quote = quote + base * price
        return price, tvl_quote
