from __future__ import annotations

import base64

import pytest

from helios.decoders.raydium_amm import parse_amm_pool_state_b64
from helios.decoders.pumpswap_amm import parse_pumpswap_pool_state_b64
from helios.decoders.raydium_layouts import RAYDIUM_AMM_V4_LAYOUT
from helios.decoders.common import b58encode, parse_spl_amount, is_allowed_vault_owner
from helios.constants import TOKEN_PROGRAM_ID, TOKEN_2022_PROGRAM_ID


def _make_account_data_with_amount(amount: int) -> str:
    """Build base64 SPL/Token-2022 account with u64 amount at 64..72."""
    buf = bytearray(200)
    buf[64:72] = int(amount).to_bytes(8, "little", signed=False)
    return base64.b64encode(bytes(buf)).decode()


def _make_pool_state_with_pubkeys(
    base_vault: bytes,
    quote_vault: bytes,
    base_mint: bytes,
    quote_mint: bytes,
    lp_mint: bytes,
) -> str:
    """Build base64 Raydium AMM pool state using layout offsets."""
    layout = RAYDIUM_AMM_V4_LAYOUT
    size = max(layout.lp_mint_off + 32, 512)
    buf = bytearray(size)
    buf[layout.base_vault_off : layout.base_vault_off + 32] = base_vault
    buf[layout.quote_vault_off : layout.quote_vault_off + 32] = quote_vault
    buf[layout.base_mint_off : layout.base_mint_off + 32] = base_mint
    buf[layout.quote_mint_off : layout.quote_mint_off + 32] = quote_mint
    buf[layout.lp_mint_off : layout.lp_mint_off + 32] = lp_mint
    return base64.b64encode(bytes(buf)).decode()


def test_parse_spl_amount_token_and_token2022():
    b64 = _make_account_data_with_amount(123456789)
    assert parse_spl_amount(b64) == 123456789


def test_is_allowed_vault_owner_accepts_token_and_token2022():
    assert is_allowed_vault_owner(TOKEN_PROGRAM_ID) is True
    assert is_allowed_vault_owner(TOKEN_2022_PROGRAM_ID) is True
    assert (
        is_allowed_vault_owner("SomeOtherProgram11111111111111111111111111111") is False
    )


def test_amm_layout_offsets_apply():
    # Deterministic 32-byte values for pubkeys
    base_vault = bytes(range(1, 33))
    quote_vault = bytes(range(2, 34))
    base_mint = bytes(range(3, 35))
    quote_mint = bytes(range(4, 36))
    lp_mint = bytes(range(5, 37))
    b64 = _make_pool_state_with_pubkeys(
        base_vault, quote_vault, base_mint, quote_mint, lp_mint
    )

    state = parse_amm_pool_state_b64("Pool1111111111111111111111111111111111111", b64)
    assert state.base_vault == b58encode(base_vault)
    assert state.quote_vault == b58encode(quote_vault)
    # lp_mint is optional, but when bytes are non-zero it should appear
    assert state.lp_mint == b58encode(lp_mint)


def test_parse_amm_pool_state_b64_raises_on_short_data() -> None:
    b64 = base64.b64encode(b"\x00" * 100).decode()
    with pytest.raises(ValueError):
        parse_amm_pool_state_b64("P", b64)


def test_parse_pumpswap_pool_state_b64_raises_on_short_data() -> None:
    b64 = base64.b64encode(b"\x00" * 100).decode()
    with pytest.raises(ValueError):
        parse_pumpswap_pool_state_b64("P", b64)
