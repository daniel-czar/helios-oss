from __future__ import annotations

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
from helios.utils.token_decimals import coalesce_decimals, get_known_decimals


def test_get_known_decimals_returns_expected_constants() -> None:
    assert get_known_decimals(USDC_MINT_ADDRESS) == USDC_DECIMALS
    assert get_known_decimals(USDT_MINT_ADDRESS) == USDT_DECIMALS
    assert get_known_decimals(USD1_MINT_ADDRESS) == USD1_DECIMALS
    assert get_known_decimals(WSOL_MINT_ADDRESS) == SOL_DECIMALS
    assert get_known_decimals("") is None


def test_coalesce_decimals_prefers_known_over_resolved() -> None:
    assert coalesce_decimals(USDC_MINT_ADDRESS, 9) == USDC_DECIMALS
    assert coalesce_decimals(WSOL_MINT_ADDRESS, 6) == SOL_DECIMALS


def test_coalesce_decimals_accepts_resolved_for_unknown_mints() -> None:
    assert coalesce_decimals("SomeUnknownMint", 9) == 9
    assert coalesce_decimals("SomeUnknownMint", 0) is None
    assert coalesce_decimals("SomeUnknownMint", None) is None


def test_coalesce_decimals_rejects_non_int_resolved_values() -> None:
    assert coalesce_decimals("SomeUnknownMint", True) is None
    assert coalesce_decimals("SomeUnknownMint", False) is None
    assert coalesce_decimals("SomeUnknownMint", 6.0) is None  # type: ignore[arg-type]
    assert coalesce_decimals("SomeUnknownMint", "6") is None  # type: ignore[arg-type]
