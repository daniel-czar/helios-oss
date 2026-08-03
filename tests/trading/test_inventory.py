"""Tests for rail-aware trading inventory foundations."""

from __future__ import annotations

from decimal import Decimal

import pytest

from helios.constants import USDC_MINT_ADDRESS, USD1_MINT_ADDRESS
from helios.trading.inventory import (
    build_spendable_rail_inventory,
    stable_lamports_to_usd,
)
from helios.trading.wallet import WalletBalanceSnapshot


class TestStableLamportsToUsd:
    """Stable-rail USD valuation helpers."""

    def test_supported_stable_mints_convert_at_par(self) -> None:
        assert stable_lamports_to_usd(USDC_MINT_ADDRESS, 1_500_000) == Decimal("1.5")
        assert stable_lamports_to_usd(USD1_MINT_ADDRESS, 2_000_000) == Decimal("2")

    def test_unknown_stable_mint_raises(self) -> None:
        with pytest.raises(ValueError, match=r"Unsupported stable settlement mint"):
            stable_lamports_to_usd("unknown", 1)


class TestSpendableRailInventory:
    """Spendable rail inventory uses fresh balance, locks, and floor."""

    def test_build_spendable_inventory_uses_required_formula(self) -> None:
        snapshot = WalletBalanceSnapshot(
            sol_lamports=1_000_000_000,
            stable_balances_lamports={
                USDC_MINT_ADDRESS: 2_000_000,
                USD1_MINT_ADDRESS: 5_000_000,
            },
        )

        inventory = build_spendable_rail_inventory(
            snapshot,
            rail_locked_usd={
                USDC_MINT_ADDRESS: Decimal("0.5"),
                USD1_MINT_ADDRESS: Decimal("1.0"),
            },
            operational_floor_usd=Decimal("1.25"),
        )

        assert inventory[USDC_MINT_ADDRESS].fresh_rail_balance_usd == Decimal("2")
        assert inventory[USDC_MINT_ADDRESS].spendable_rail_balance_usd == Decimal(
            "0.25"
        )
        assert inventory[USDC_MINT_ADDRESS].can_cover(Decimal("0.25")) is True
        assert inventory[USDC_MINT_ADDRESS].can_cover(Decimal("0.26")) is False

        assert inventory[USD1_MINT_ADDRESS].fresh_rail_balance_usd == Decimal("5")
        assert inventory[USD1_MINT_ADDRESS].spendable_rail_balance_usd == Decimal(
            "2.75"
        )
        assert inventory[USD1_MINT_ADDRESS].is_tradable is True

    def test_floor_and_locks_can_make_rail_non_tradable(self) -> None:
        snapshot = WalletBalanceSnapshot(
            sol_lamports=0,
            stable_balances_lamports={USD1_MINT_ADDRESS: 1_000_000},
        )

        inventory = build_spendable_rail_inventory(
            snapshot,
            rail_locked_usd={USD1_MINT_ADDRESS: Decimal("0.4")},
            operational_floor_usd=Decimal("0.8"),
        )

        assert inventory[USD1_MINT_ADDRESS].spendable_rail_balance_usd == Decimal(
            "-0.2"
        )
        assert inventory[USD1_MINT_ADDRESS].is_tradable is False
