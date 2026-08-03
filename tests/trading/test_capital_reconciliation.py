"""Unit tests for wallet-derived bankroll reconciliation helpers."""

from __future__ import annotations

from decimal import Decimal

from helios.constants import USDC_MINT_ADDRESS, USD1_MINT_ADDRESS, WSOL_MINT_ADDRESS
from helios.trading.capital_reconciliation import (
    build_bankroll_reconciliation_snapshot,
    build_wallet_spendable_capital_breakdown,
)
from helios.trading.wallet import WalletBalanceSnapshot


def test_build_wallet_spendable_capital_breakdown_stable_only() -> None:
    snapshot = WalletBalanceSnapshot(
        sol_lamports=0,
        stable_balances_lamports={
            USDC_MINT_ADDRESS: 40_000_000,
            USD1_MINT_ADDRESS: 15_000_000,
        },
    )

    breakdown = build_wallet_spendable_capital_breakdown(
        snapshot=snapshot,
        enabled_stable_mints=(USDC_MINT_ADDRESS, USD1_MINT_ADDRESS),
        rail_locked_usd={
            USDC_MINT_ADDRESS: Decimal("5"),
            USD1_MINT_ADDRESS: Decimal("2"),
        },
        stable_operational_floor_usd=Decimal("10"),
        enable_sol_input=False,
        sol_min_fee_buffer_lamports=50_000_000,
        sol_price_usd=None,
    )

    assert breakdown.raw_stable_capital_usd == Decimal("55")
    assert breakdown.locked_stable_capital_usd == Decimal("7")
    assert breakdown.configured_stable_operational_floor_usd_total == Decimal("20")
    assert breakdown.spendable_stable_capital_usd == Decimal("28")
    assert breakdown.wallet_spendable_capital_usd == Decimal("28")
    assert breakdown.spendable_sol_lamports == 0
    assert breakdown.spendable_sol_usd == Decimal("0")
    assert breakdown.degraded_reason is None


def test_build_wallet_spendable_capital_breakdown_includes_sol_when_priced() -> None:
    snapshot = WalletBalanceSnapshot(
        sol_lamports=2_000_000_000,
        stable_balances_lamports={USDC_MINT_ADDRESS: 50_000_000},
    )

    breakdown = build_wallet_spendable_capital_breakdown(
        snapshot=snapshot,
        enabled_stable_mints=(USDC_MINT_ADDRESS,),
        rail_locked_usd={
            USDC_MINT_ADDRESS: Decimal("5"),
            WSOL_MINT_ADDRESS: Decimal("20"),
        },
        stable_operational_floor_usd=Decimal("10"),
        enable_sol_input=True,
        sol_min_fee_buffer_lamports=50_000_000,
        sol_price_usd=Decimal("100"),
    )

    assert breakdown.spendable_stable_capital_usd == Decimal("35")
    assert breakdown.locked_sol_lamports == 200_000_000
    assert breakdown.spendable_sol_lamports == 1_750_000_000
    assert breakdown.spendable_sol_usd == Decimal("175")
    assert breakdown.wallet_spendable_capital_usd == Decimal("210")
    assert breakdown.degraded_reason is None


def test_build_wallet_spendable_capital_breakdown_degrades_without_sol_price() -> None:
    snapshot = WalletBalanceSnapshot(
        sol_lamports=2_000_000_000,
        stable_balances_lamports={USDC_MINT_ADDRESS: 50_000_000},
    )

    breakdown = build_wallet_spendable_capital_breakdown(
        snapshot=snapshot,
        enabled_stable_mints=(USDC_MINT_ADDRESS,),
        rail_locked_usd={USDC_MINT_ADDRESS: Decimal("5")},
        stable_operational_floor_usd=Decimal("10"),
        enable_sol_input=True,
        sol_min_fee_buffer_lamports=50_000_000,
        sol_price_usd=None,
        allow_partial_sol_valuation=False,
    )

    assert breakdown.spendable_stable_capital_usd == Decimal("35")
    assert breakdown.spendable_sol_lamports == 1_950_000_000
    assert breakdown.spendable_sol_usd is None
    assert breakdown.wallet_spendable_capital_usd is None
    assert breakdown.degraded_reason == "sol_price_unavailable"
    assert breakdown.is_partial is False


def test_build_wallet_spendable_capital_breakdown_allows_partial_stable_only() -> None:
    snapshot = WalletBalanceSnapshot(
        sol_lamports=2_000_000_000,
        stable_balances_lamports={USDC_MINT_ADDRESS: 50_000_000},
    )

    breakdown = build_wallet_spendable_capital_breakdown(
        snapshot=snapshot,
        enabled_stable_mints=(USDC_MINT_ADDRESS,),
        rail_locked_usd={USDC_MINT_ADDRESS: Decimal("5")},
        stable_operational_floor_usd=Decimal("10"),
        enable_sol_input=True,
        sol_min_fee_buffer_lamports=50_000_000,
        sol_price_usd=None,
        allow_partial_sol_valuation=True,
    )

    assert breakdown.wallet_spendable_capital_usd == Decimal("35")
    assert breakdown.degraded_reason == "sol_price_unavailable"
    assert breakdown.is_partial is True


def test_build_bankroll_reconciliation_snapshot_computes_drift() -> None:
    snapshot = WalletBalanceSnapshot(
        sol_lamports=1_000_000_000,
        stable_balances_lamports={USDC_MINT_ADDRESS: 50_000_000},
    )
    breakdown = build_wallet_spendable_capital_breakdown(
        snapshot=snapshot,
        enabled_stable_mints=(USDC_MINT_ADDRESS,),
        rail_locked_usd={USDC_MINT_ADDRESS: Decimal("0")},
        stable_operational_floor_usd=Decimal("0"),
        enable_sol_input=True,
        sol_min_fee_buffer_lamports=0,
        sol_price_usd=Decimal("100"),
    )

    reconciliation = build_bankroll_reconciliation_snapshot(
        ledger_bankroll_usd=Decimal("120"),
        wallet_breakdown=breakdown,
    )

    assert breakdown.wallet_spendable_capital_usd == Decimal("150")
    assert reconciliation.drift_usd == Decimal("30")
    assert reconciliation.drift_ratio == Decimal("0.25")
    assert reconciliation.is_degraded is False


def test_build_bankroll_reconciliation_snapshot_is_degraded_without_ledger() -> None:
    snapshot = WalletBalanceSnapshot(
        sol_lamports=1_000_000_000,
        stable_balances_lamports={USDC_MINT_ADDRESS: 50_000_000},
    )
    breakdown = build_wallet_spendable_capital_breakdown(
        snapshot=snapshot,
        enabled_stable_mints=(USDC_MINT_ADDRESS,),
        rail_locked_usd={USDC_MINT_ADDRESS: Decimal("0")},
        stable_operational_floor_usd=Decimal("0"),
        enable_sol_input=True,
        sol_min_fee_buffer_lamports=0,
        sol_price_usd=Decimal("100"),
    )

    reconciliation = build_bankroll_reconciliation_snapshot(
        ledger_bankroll_usd=None,
        wallet_breakdown=breakdown,
    )

    assert reconciliation.drift_usd is None
    assert reconciliation.drift_ratio is None
    assert reconciliation.is_degraded is True
    assert reconciliation.degraded_reason == "ledger_bankroll_unavailable"
