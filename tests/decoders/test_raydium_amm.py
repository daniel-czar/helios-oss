"""Unit tests for `helios.decoders.raydium_amm`.

Covers: parse_amm_pool_state_b64, parse_vault_amount_b64, V4Fees.as_bps(),
parse_v4_fees_from_b64, and _b58encode edge cases (leading-zero padding).
"""

from __future__ import annotations

import base64
import struct

import pytest

from helios.decoders.raydium_amm import (
    AMMPoolState,
    V4Fees,
    _b58encode,
    parse_amm_pool_state_b64,
    parse_v4_fees_from_b64,
    parse_vault_amount_b64,
)
from helios.decoders.raydium_layouts import (
    RAYDIUM_AMM_V4_FEE_REGION,
    RAYDIUM_AMM_V4_LAYOUT,
)


# ---------------------------------------------------------------------------
# _b58encode
# ---------------------------------------------------------------------------


class TestB58Encode:
    def test_single_zero_byte_encodes_to_one(self) -> None:
        assert _b58encode(b"\x00") == "1"

    def test_leading_zero_bytes_produce_leading_ones(self) -> None:
        # b"\x00\x00\x01" → integer 1 → base58 digit '2', plus 2 leading '1's
        assert _b58encode(b"\x00\x00\x01") == "112"

    def test_all_zero_32_bytes_produces_32_ones(self) -> None:
        assert _b58encode(b"\x00" * 32) == "1" * 32

    def test_nonzero_bytes_encode_deterministically(self) -> None:
        data = bytes(range(1, 33))
        result = _b58encode(data)
        assert isinstance(result, str)
        assert len(result) > 0
        # Re-encoding same input gives same output (determinism)
        assert _b58encode(data) == result


# ---------------------------------------------------------------------------
# parse_amm_pool_state_b64
# ---------------------------------------------------------------------------


def _build_amm_data(*, lp_mint_zeros: bool = False, size: int = 496) -> str:
    """Build minimal valid Raydium V4 account data (base64-encoded)."""
    layout = RAYDIUM_AMM_V4_LAYOUT
    buf = bytearray(size)
    buf[layout.base_vault_off : layout.base_vault_off + 32] = bytes(range(1, 33))
    buf[layout.quote_vault_off : layout.quote_vault_off + 32] = bytes(range(33, 65))
    buf[layout.base_mint_off : layout.base_mint_off + 32] = bytes(range(65, 97))
    buf[layout.quote_mint_off : layout.quote_mint_off + 32] = bytes(range(97, 129))
    if not lp_mint_zeros and size >= layout.lp_mint_off + 32:
        buf[layout.lp_mint_off : layout.lp_mint_off + 32] = bytes(range(129, 161))
    return base64.b64encode(bytes(buf)).decode()


class TestParseAmmPoolStateB64:
    def test_valid_data_returns_populated_state(self) -> None:
        state = parse_amm_pool_state_b64("pool1", _build_amm_data())

        assert isinstance(state, AMMPoolState)
        assert state.pool_id == "pool1"
        assert state.base_vault != ""
        assert state.quote_vault != ""
        assert state.lp_mint is not None
        assert state.base_mint != ""
        assert state.quote_mint != ""

    def test_all_zero_lp_mint_returns_none(self) -> None:
        state = parse_amm_pool_state_b64("pool2", _build_amm_data(lp_mint_zeros=True))
        assert state.lp_mint is None

    def test_too_short_data_raises_value_error(self) -> None:
        short = base64.b64encode(b"\x00" * 100).decode()
        with pytest.raises(ValueError, match="too short"):
            parse_amm_pool_state_b64("pool_short", short)

    def test_buffer_at_exact_required_end_returns_empty_lp_mint(self) -> None:
        """Buffer == required_end (464): lp_mint at 464 exceeds bounds → None."""
        layout = RAYDIUM_AMM_V4_LAYOUT
        required_end = (
            max(
                layout.base_vault_off,
                layout.quote_vault_off,
                layout.base_mint_off,
                layout.quote_mint_off,
            )
            + 32
        )
        state = parse_amm_pool_state_b64(
            "pool_exact", _build_amm_data(size=required_end)
        )
        assert state.lp_mint is None
        assert state.base_vault != ""


# ---------------------------------------------------------------------------
# parse_vault_amount_b64
# ---------------------------------------------------------------------------


class TestParseVaultAmountB64:
    def test_known_amount(self) -> None:
        buf = bytearray(165)
        struct.pack_into("<Q", buf, 64, 1_000_000_000)
        assert parse_vault_amount_b64(base64.b64encode(buf).decode()) == 1_000_000_000

    def test_zero_amount(self) -> None:
        buf = bytearray(165)
        assert parse_vault_amount_b64(base64.b64encode(buf).decode()) == 0

    def test_max_u64(self) -> None:
        buf = bytearray(165)
        max_u64 = (2**64) - 1
        struct.pack_into("<Q", buf, 64, max_u64)
        assert parse_vault_amount_b64(base64.b64encode(buf).decode()) == max_u64

    def test_too_short_raises_value_error(self) -> None:
        short = base64.b64encode(b"\x00" * 50).decode()
        with pytest.raises(ValueError, match="too short"):
            parse_vault_amount_b64(short)


# ---------------------------------------------------------------------------
# V4Fees.as_bps
# ---------------------------------------------------------------------------


class TestV4FeesAsBps:
    def test_normal_fee_calculation(self) -> None:
        fees = V4Fees(
            num0=25,
            den0=10000,
            num1=0,
            den1=10000,
            num2=5,
            den2=1000,
            num3=1,
            den3=100,
        )
        assert fees.as_bps() == [25, 0, 50, 100]

    def test_zero_denominator_returns_none(self) -> None:
        fees = V4Fees(num0=1, den0=0, num1=2, den1=0, num2=3, den2=0, num3=4, den3=0)
        assert fees.as_bps() == [None, None, None, None]

    def test_negative_denominator_returns_none(self) -> None:
        fees = V4Fees(
            num0=1, den0=-1, num1=10, den1=100, num2=0, den2=0, num3=3, den3=1000
        )
        bps = fees.as_bps()
        assert bps[0] is None  # den < 0
        assert bps[1] == 1000  # 10/100 * 10000
        assert bps[2] is None  # den == 0
        assert bps[3] == 30  # 3/1000 * 10000


# ---------------------------------------------------------------------------
# parse_v4_fees_from_b64
# ---------------------------------------------------------------------------


class TestParseV4FeesFromB64:
    def test_parses_known_fee_values(self) -> None:
        fr = RAYDIUM_AMM_V4_FEE_REGION
        buf = bytearray(192)
        struct.pack_into("<Q", buf, fr.num0_off, 25)
        struct.pack_into("<Q", buf, fr.den0_off, 10000)
        struct.pack_into("<Q", buf, fr.num1_off, 100)
        struct.pack_into("<Q", buf, fr.den1_off, 10000)
        struct.pack_into("<Q", buf, fr.num2_off, 0)
        struct.pack_into("<Q", buf, fr.den2_off, 1)
        struct.pack_into("<Q", buf, fr.num3_off, 5)
        struct.pack_into("<Q", buf, fr.den3_off, 100)

        fees = parse_v4_fees_from_b64(base64.b64encode(buf).decode())

        assert fees.num0 == 25
        assert fees.den0 == 10000
        assert fees.num1 == 100
        assert fees.den1 == 10000
        assert fees.num2 == 0
        assert fees.den2 == 1
        assert fees.num3 == 5
        assert fees.den3 == 100

    def test_too_short_buffer_raises_value_error(self) -> None:
        short = base64.b64encode(b"\x00" * 100).decode()
        with pytest.raises(ValueError, match="too short"):
            parse_v4_fees_from_b64(short)
