from __future__ import annotations

from helios.constants import USDC_MINT_ADDRESS, USD1_MINT_ADDRESS, WSOL_MINT_ADDRESS
from helios.domain.pool_roles import (
    PAIR_ROLE_VERSION_LEGACY,
    PAIR_ROLE_VERSION_V1,
    derive_pool_role_view,
    pool_role_issues_for_row,
)


def test_derive_pool_role_view_resolves_token2_quote_pair() -> None:
    view = derive_pool_role_view(
        "TokenMain111",
        USDC_MINT_ADDRESS,
        quote_mints=(USDC_MINT_ADDRESS, WSOL_MINT_ADDRESS, USD1_MINT_ADDRESS),
        is_reference_pool=False,
    )

    assert view.pair_role_version == PAIR_ROLE_VERSION_V1
    assert view.is_tradable is True
    assert view.main_token_mint == "TokenMain111"
    assert view.settlement_mint == USDC_MINT_ADDRESS
    assert view.main_token_side == "token1"
    assert view.settlement_side == "token2"
    assert view.base_mint == "TokenMain111"
    assert view.quote_mint == USDC_MINT_ADDRESS


def test_derive_pool_role_view_marks_reference_pairs_as_version1_null_shape() -> None:
    view = derive_pool_role_view(
        WSOL_MINT_ADDRESS,
        USDC_MINT_ADDRESS,
        quote_mints=(USDC_MINT_ADDRESS, WSOL_MINT_ADDRESS, USD1_MINT_ADDRESS),
        is_reference_pool=True,
    )

    assert view.pair_role_version == PAIR_ROLE_VERSION_V1
    assert view.is_reference_or_ambiguous is True
    assert view.main_token_mint is None
    assert view.settlement_mint is None
    assert view.main_token_side is None
    assert view.settlement_side is None
    assert view.base_mint is None
    assert view.quote_mint is None


def test_pool_role_issues_accepts_consistent_tradable_version1_row() -> None:
    view = derive_pool_role_view(
        "TokenMain111",
        USDC_MINT_ADDRESS,
        quote_mints=(USDC_MINT_ADDRESS, WSOL_MINT_ADDRESS, USD1_MINT_ADDRESS),
        is_reference_pool=False,
    )

    issues = pool_role_issues_for_row(
        token1_address="TokenMain111",
        token2_address=USDC_MINT_ADDRESS,
        pair_role_version=PAIR_ROLE_VERSION_V1,
        main_token_mint=view.main_token_mint,
        settlement_mint=view.settlement_mint,
        main_token_side=view.main_token_side,
        settlement_side=view.settlement_side,
        base_mint=view.base_mint,
        quote_mint=view.quote_mint,
        expected_view=view,
    )

    assert issues == ()


def test_pool_role_issues_rejects_populated_legacy_row() -> None:
    view = derive_pool_role_view(
        "TokenMain111",
        USDC_MINT_ADDRESS,
        quote_mints=(USDC_MINT_ADDRESS, WSOL_MINT_ADDRESS, USD1_MINT_ADDRESS),
        is_reference_pool=False,
    )

    issues = pool_role_issues_for_row(
        token1_address="TokenMain111",
        token2_address=USDC_MINT_ADDRESS,
        pair_role_version=PAIR_ROLE_VERSION_LEGACY,
        main_token_mint=view.main_token_mint,
        settlement_mint=view.settlement_mint,
        main_token_side=view.main_token_side,
        settlement_side=view.settlement_side,
        base_mint=view.base_mint,
        quote_mint=view.quote_mint,
        expected_view=view,
    )

    assert "main_token_mint must be NULL when pair_role_version = 0." in issues
    assert "quote_mint must be NULL when pair_role_version = 0." in issues


def test_pool_role_issues_accepts_version1_ambiguous_null_shape() -> None:
    view = derive_pool_role_view(
        WSOL_MINT_ADDRESS,
        USDC_MINT_ADDRESS,
        quote_mints=(USDC_MINT_ADDRESS, WSOL_MINT_ADDRESS, USD1_MINT_ADDRESS),
        is_reference_pool=True,
    )

    issues = pool_role_issues_for_row(
        token1_address=WSOL_MINT_ADDRESS,
        token2_address=USDC_MINT_ADDRESS,
        pair_role_version=PAIR_ROLE_VERSION_V1,
        main_token_mint=None,
        settlement_mint=None,
        main_token_side=None,
        settlement_side=None,
        base_mint=None,
        quote_mint=None,
        expected_view=view,
    )

    assert issues == ()
