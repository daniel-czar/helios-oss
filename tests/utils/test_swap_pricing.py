from __future__ import annotations

from decimal import Decimal

import pytest

from helios.constants import USDC_MINT_ADDRESS, WSOL_MINT_ADDRESS
from helios.schemas.volume import SwapDirection
from helios.utils.swap_pricing import calculate_swap_price


def test_calculate_swap_price_invalid_decimals_returns_invalid_decimals() -> None:
    res = calculate_swap_price(
        base_mint="ALT",
        quote_mint=USDC_MINT_ADDRESS,
        base_decimals=0,
        quote_decimals=6,
        direction=SwapDirection.BASE_TO_QUOTE,
        input_amount_raw=1,
        output_amount_raw=1,
        pool_coin_after=None,
        pool_pc_after=None,
        prefer_reserves=True,
        ratio_min_usd=Decimal("1"),
        ratio_min_sol=Decimal("0.01"),
        vault_source="none",
    )
    assert res.status == "invalid_decimals"
    assert res.price is None


def test_calculate_swap_price_prefers_reserves_when_enabled() -> None:
    res = calculate_swap_price(
        base_mint="ALT",
        quote_mint=USDC_MINT_ADDRESS,
        base_decimals=9,
        quote_decimals=6,
        direction=SwapDirection.BASE_TO_QUOTE,
        input_amount_raw=1_000_000_000,
        output_amount_raw=2_000_000,
        pool_coin_after=1_000_000_000,
        pool_pc_after=1_000_000,
        prefer_reserves=True,
        ratio_min_usd=Decimal("1"),
        ratio_min_sol=Decimal("0.01"),
        vault_source="postTokenBalances",
    )
    assert res.source == "reserves"
    assert res.status == "ok"
    assert res.price == Decimal("1")


def test_calculate_swap_price_dust_filters_ratio_and_falls_back_to_reserves_when_available() -> (
    None
):
    res = calculate_swap_price(
        base_mint="ALT",
        quote_mint=USDC_MINT_ADDRESS,
        base_decimals=9,
        quote_decimals=6,
        direction=SwapDirection.BASE_TO_QUOTE,
        input_amount_raw=1_000_000_000,
        output_amount_raw=500_000,  # 0.5 USDC (dust vs 1.0 threshold)
        pool_coin_after=1_000_000_000,
        pool_pc_after=1_000_000,
        prefer_reserves=False,
        ratio_min_usd=Decimal("1"),
        ratio_min_sol=Decimal("0.01"),
        vault_source="ray_log",
    )
    assert res.status == "dust_filtered"
    assert res.source == "reserves"
    assert res.price == Decimal("1")
    assert res.metadata.get("ratio_dust_leg") == "stable"


def test_calculate_swap_price_dust_filters_ratio_to_none_when_reserves_missing() -> (
    None
):
    res = calculate_swap_price(
        base_mint="ALT",
        quote_mint=USDC_MINT_ADDRESS,
        base_decimals=9,
        quote_decimals=6,
        direction=SwapDirection.BASE_TO_QUOTE,
        input_amount_raw=1_000_000_000,
        output_amount_raw=500_000,  # 0.5 USDC
        pool_coin_after=None,
        pool_pc_after=None,
        prefer_reserves=False,
        ratio_min_usd=Decimal("1"),
        ratio_min_sol=Decimal("0.01"),
        vault_source="none",
    )
    assert res.status == "dust_filtered"
    assert res.source == "none"
    assert res.price is None


def test_calculate_swap_price_ratio_allowed_when_above_threshold() -> None:
    res = calculate_swap_price(
        base_mint="ALT",
        quote_mint=USDC_MINT_ADDRESS,
        base_decimals=9,
        quote_decimals=6,
        direction=SwapDirection.BASE_TO_QUOTE,
        input_amount_raw=1_000_000_000,
        output_amount_raw=2_000_000,  # 2 USDC
        pool_coin_after=None,
        pool_pc_after=None,
        prefer_reserves=False,
        ratio_min_usd=Decimal("1"),
        ratio_min_sol=Decimal("0.01"),
        vault_source="none",
    )
    assert res.status == "ok"
    assert res.source == "ratio"
    assert res.price == Decimal("2")


@pytest.mark.parametrize(
    "output_lamports,expected_status",
    [
        (1_000_000, "dust_filtered"),  # 0.001 SOL < 0.01 threshold
        (20_000_000, "ok"),  # 0.02 SOL >= threshold
    ],
)
def test_calculate_swap_price_sol_dust_threshold(
    output_lamports: int, expected_status: str
) -> None:
    res = calculate_swap_price(
        base_mint="ALT",
        quote_mint=WSOL_MINT_ADDRESS,
        base_decimals=9,
        quote_decimals=9,
        direction=SwapDirection.BASE_TO_QUOTE,
        input_amount_raw=1_000_000_000,
        output_amount_raw=output_lamports,
        pool_coin_after=None,
        pool_pc_after=None,
        prefer_reserves=False,
        ratio_min_usd=Decimal("1"),
        ratio_min_sol=Decimal("0.01"),
        vault_source="none",
    )
    assert res.status == expected_status
