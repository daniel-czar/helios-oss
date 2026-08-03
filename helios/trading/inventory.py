"""Rail-aware trading inventory foundations for stable settlement rails."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Mapping

from helios.constants import (
    USDC_DECIMALS,
    USDC_MINT_ADDRESS,
    USD1_DECIMALS,
    USD1_MINT_ADDRESS,
)
from helios.trading.wallet import WalletBalanceSnapshot


STABLE_RAIL_DECIMALS: Mapping[str, int] = {
    USDC_MINT_ADDRESS: USDC_DECIMALS,
    USD1_MINT_ADDRESS: USD1_DECIMALS,
}


@dataclass(frozen=True)
class RailSpendableInventory:
    """Spendability contract for one stable settlement rail."""

    settlement_mint: str
    fresh_rail_balance_usd: Decimal
    rail_locked_usd: Decimal
    operational_floor_usd: Decimal
    spendable_rail_balance_usd: Decimal

    @property
    def is_tradable(self) -> bool:
        """Return whether the rail currently has any spendable capacity."""
        return self.spendable_rail_balance_usd > Decimal("0")

    def can_cover(self, amount_usd: Decimal) -> bool:
        """Return whether the rail can cover a proposed USD-denominated amount."""
        return amount_usd <= self.spendable_rail_balance_usd


def stable_lamports_to_usd(settlement_mint: str, lamports: int) -> Decimal:
    """Convert a stable-rail lamport balance to USD value."""
    decimals = STABLE_RAIL_DECIMALS.get(settlement_mint)
    if decimals is None:
        raise ValueError(f"Unsupported stable settlement mint: {settlement_mint}")
    return Decimal(lamports) / (Decimal(10) ** decimals)


def build_spendable_rail_inventory(
    snapshot: WalletBalanceSnapshot,
    rail_locked_usd: Mapping[str, Decimal],
    operational_floor_usd: Decimal,
) -> dict[str, RailSpendableInventory]:
    """Build spendable inventory state for each stable settlement rail."""
    inventory: dict[str, RailSpendableInventory] = {}
    for settlement_mint, lamports in snapshot.stable_balances_lamports.items():
        fresh_balance_usd = stable_lamports_to_usd(settlement_mint, lamports)
        locked_usd = rail_locked_usd.get(settlement_mint, Decimal("0"))
        spendable_usd = fresh_balance_usd - locked_usd - operational_floor_usd
        inventory[settlement_mint] = RailSpendableInventory(
            settlement_mint=settlement_mint,
            fresh_rail_balance_usd=fresh_balance_usd,
            rail_locked_usd=locked_usd,
            operational_floor_usd=operational_floor_usd,
            spendable_rail_balance_usd=spendable_usd,
        )
    return inventory
