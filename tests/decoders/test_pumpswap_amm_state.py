"""Unit tests for helios.decoders.pumpswap_amm pool state decoder.

Uses real captures and confirmed anchor offsets from:
  dev/api_captures/rpc_evidence/pumpswap/
"""

from __future__ import annotations

import base64

import base58
import pytest

from helios.decoders.pumpswap_amm import (
    PumpSwapPoolState,
    parse_pumpswap_pool_state_b64,
)


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------


def _pk_bytes(pubkey: str) -> bytes:
    raw = base58.b58decode(pubkey)
    assert len(raw) == 32
    return raw


def _build_pumpswap_b64(
    *,
    mint_a: str,
    mint_b: str = "So11111111111111111111111111111111111111112",
    vault_a: str,
    vault_b: str,
    coin_creator: str = "11111111111111111111111111111111",
    is_mayhem_mode: bool = False,
    is_cashback_coin: bool = False,
    buf_size: int = 244,
) -> str:
    """Build a PumpSwap account buffer with pubkeys at confirmed offsets."""
    buf = bytearray(buf_size)
    buf[43:75] = _pk_bytes(mint_a)
    buf[75:107] = _pk_bytes(mint_b)
    buf[139:171] = _pk_bytes(vault_a)
    buf[171:203] = _pk_bytes(vault_b)
    if buf_size >= 243:
        buf[211:243] = _pk_bytes(coin_creator)
    if buf_size >= 244:
        buf[243] = 1 if is_mayhem_mode else 0
    if buf_size >= 245:
        buf[244] = 1 if is_cashback_coin else 0
    return base64.b64encode(bytes(buf)).decode()


# ---------------------------------------------------------------------------
# Fixture data from dev/api_captures/rpc_evidence/pumpswap/
# ---------------------------------------------------------------------------

# Pool HRpDzPM7 — confirmed anchors from pumpswap_realloc_probe_HRpDzPM7.json
POOL_HRpDzPM7 = {
    "pool_id": "HRpDzPM7BV9gRHaMiqb6CBrpqPus1P9mKYvLQRN5Tiv8",
    "base_mint": "DzL1UpDJCs1Ay5Q1wc4ot9cH2Br4E4kWonnqpzVfPEfE",
    "quote_vault": "GS31RcFBKXMqueE4Grcv3YdMviv6hhekEXEScKPWgREJ",
    "base_vault": "8jPyWrgBUMECrttvEKH2akg43iyjzvhmVLdfF2vwCZm6",
}

# Pool E9ug2A8X — confirmed anchors from pumpswap_realloc_probe_E9ug2A8X.json
POOL_E9ug2A8X = {
    "pool_id": "E9ug2A8XvsuE7VEPre5jxtsgAWRfPvWwbtt5wG5uBXgC",
    "base_mint": "DHKmDfsSZZsF3B1CdPFYsVLyokm3poQ3sLafu12JkCLn",
    "quote_vault": "7VxJwu92oj2JZ1pybrRniTaEJFHd8nrGKUNf1nTUTDD1",
    "base_vault": "D9ihJT9WiumLtWiGuBKtjsk6JMb61HCNcTiGNX97M3nW",
}

WSOL_MINT = "So11111111111111111111111111111111111111112"

# Real base64 capture from pumpswap_HRpDzPM7_snapshot.json (244-byte account)
REAL_B64_HRpDzPM7 = "8ZptBBGxbbz/AADiZI+NGyhX1yv3Je/oI/jDOsbVp3l85yt0ttTrmWOx1gabiFf+q4GE+2h/Y0YYwDXaxDncGus7VZig8AAAAAABwPvXihZ//rjuSfhY6K8zDmiBHE+JL/MxSXu32B5HKI3woNeRSzFIL/QgDs84LOsDXY1Z0PJuTaUzuDbYInGai+VJGANOuqHlC5yPIEVEiJjOLb7WmdC0jD1b+V9s5IwLct4uAG46A8iyMzXR7xm7UsdT2JvySthO0OPut9h6nPV/8GzOJyAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=="


# ---------------------------------------------------------------------------
# Happy-path tests with synthetic buffers
# ---------------------------------------------------------------------------


class TestPumpswapParserHappyPath:
    """Parse valid PumpSwap buffers built from confirmed anchor data."""

    @pytest.mark.parametrize(
        "fixture",
        [POOL_HRpDzPM7, POOL_E9ug2A8X],
        ids=["HRpDzPM7", "E9ug2A8X"],
    )
    def test_round_trip_core_fields(self, fixture: dict[str, str]) -> None:
        b64 = _build_pumpswap_b64(
            mint_a=fixture["base_mint"],
            vault_a=fixture["base_vault"],
            vault_b=fixture["quote_vault"],
        )
        state = parse_pumpswap_pool_state_b64(fixture["pool_id"], b64)

        assert isinstance(state, PumpSwapPoolState)
        assert state.pool_id == fixture["pool_id"]
        assert state.base_vault == fixture["base_vault"]
        assert state.quote_vault == fixture["quote_vault"]
        assert state.base_mint == fixture["base_mint"]
        assert state.quote_mint == WSOL_MINT
        assert state.raw_mint_a == fixture["base_mint"]
        assert state.raw_mint_b == WSOL_MINT
        assert state.raw_vault_a == fixture["base_vault"]
        assert state.raw_vault_b == fixture["quote_vault"]

    def test_orientation_token_is_base_wsol_is_quote(self) -> None:
        """Verify the decoder's orientation: base=token, quote=wSOL."""
        b64 = _build_pumpswap_b64(
            mint_a=POOL_HRpDzPM7["base_mint"],
            vault_a=POOL_HRpDzPM7["base_vault"],
            vault_b=POOL_HRpDzPM7["quote_vault"],
        )
        state = parse_pumpswap_pool_state_b64(POOL_HRpDzPM7["pool_id"], b64)
        # quote_mint should always be wSOL
        assert state.quote_mint == WSOL_MINT
        # base_mint should be the token
        assert state.base_mint != WSOL_MINT
        # raw mint/vault order should still be preserved
        assert state.raw_mint_a == POOL_HRpDzPM7["base_mint"]
        assert state.raw_vault_a == POOL_HRpDzPM7["base_vault"]

    def test_preserves_raw_wsol_first_order_while_normalizing_semantic_orientation(
        self,
    ) -> None:
        """WSOL-first pools keep raw order while semantic base/quote stays token/WSOL."""
        token_mint = POOL_HRpDzPM7["base_mint"]
        wsol_vault = POOL_HRpDzPM7["quote_vault"]
        token_vault = POOL_HRpDzPM7["base_vault"]
        b64 = _build_pumpswap_b64(
            mint_a=WSOL_MINT,
            mint_b=token_mint,
            vault_a=wsol_vault,
            vault_b=token_vault,
        )

        state = parse_pumpswap_pool_state_b64("raw-wsol-first", b64)

        assert state.raw_mint_a == WSOL_MINT
        assert state.raw_mint_b == token_mint
        assert state.raw_vault_a == wsol_vault
        assert state.raw_vault_b == token_vault
        assert state.base_mint == token_mint
        assert state.quote_mint == WSOL_MINT
        assert state.base_vault == token_vault
        assert state.quote_vault == wsol_vault

    def test_301_byte_reallocated_account(self) -> None:
        """PumpSwap accounts can be 244 or 301 bytes; both should parse."""
        b64 = _build_pumpswap_b64(
            mint_a=POOL_E9ug2A8X["base_mint"],
            vault_a=POOL_E9ug2A8X["base_vault"],
            vault_b=POOL_E9ug2A8X["quote_vault"],
            buf_size=301,
        )
        state = parse_pumpswap_pool_state_b64(POOL_E9ug2A8X["pool_id"], b64)
        assert state.base_vault == POOL_E9ug2A8X["base_vault"]

    def test_two_pools_have_different_vaults(self) -> None:
        b64_a = _build_pumpswap_b64(
            mint_a=POOL_HRpDzPM7["base_mint"],
            vault_a=POOL_HRpDzPM7["base_vault"],
            vault_b=POOL_HRpDzPM7["quote_vault"],
        )
        b64_b = _build_pumpswap_b64(
            mint_a=POOL_E9ug2A8X["base_mint"],
            vault_a=POOL_E9ug2A8X["base_vault"],
            vault_b=POOL_E9ug2A8X["quote_vault"],
        )
        state_a = parse_pumpswap_pool_state_b64(POOL_HRpDzPM7["pool_id"], b64_a)
        state_b = parse_pumpswap_pool_state_b64(POOL_E9ug2A8X["pool_id"], b64_b)
        assert state_a.base_vault != state_b.base_vault
        assert state_a.quote_vault != state_b.quote_vault

    def test_coin_creator_and_flags_parse_when_present(self) -> None:
        """Extended pool fields should parse from 245+ byte buffers."""
        coin_creator = "hQmkJVU4iWgxCHZvVACpVPa1KN28oGxXpRmcYzYNwck"
        b64 = _build_pumpswap_b64(
            mint_a=POOL_HRpDzPM7["base_mint"],
            vault_a=POOL_HRpDzPM7["base_vault"],
            vault_b=POOL_HRpDzPM7["quote_vault"],
            coin_creator=coin_creator,
            is_mayhem_mode=True,
            is_cashback_coin=True,
            buf_size=301,
        )
        state = parse_pumpswap_pool_state_b64(POOL_HRpDzPM7["pool_id"], b64)
        assert state.coin_creator == coin_creator
        assert state.is_mayhem_mode is True
        assert state.is_cashback_coin is True


# ---------------------------------------------------------------------------
# Test with real mainnet base64 capture
# ---------------------------------------------------------------------------


class TestPumpswapRealCapture:
    """Parse actual on-chain data from pumpswap_HRpDzPM7_snapshot.json."""

    def test_real_b64_core_fields(self) -> None:
        state = parse_pumpswap_pool_state_b64(
            POOL_HRpDzPM7["pool_id"], REAL_B64_HRpDzPM7
        )
        assert state.pool_id == POOL_HRpDzPM7["pool_id"]
        assert state.base_mint == POOL_HRpDzPM7["base_mint"]
        assert state.quote_mint == WSOL_MINT
        assert state.base_vault == POOL_HRpDzPM7["base_vault"]
        assert state.quote_vault == POOL_HRpDzPM7["quote_vault"]
        assert state.raw_mint_a == WSOL_MINT
        assert state.raw_mint_b == POOL_HRpDzPM7["base_mint"]
        assert state.raw_vault_a == POOL_HRpDzPM7["quote_vault"]
        assert state.raw_vault_b == POOL_HRpDzPM7["base_vault"]

    def test_real_b64_vaults_are_valid_pubkeys(self) -> None:
        """Decoded vaults should be valid base58 pubkeys (32 bytes)."""
        state = parse_pumpswap_pool_state_b64(
            POOL_HRpDzPM7["pool_id"], REAL_B64_HRpDzPM7
        )
        for field in [state.base_vault, state.quote_vault]:
            raw = base58.b58decode(field)
            assert len(raw) == 32


# ---------------------------------------------------------------------------
# Error / edge-case tests
# ---------------------------------------------------------------------------


class TestPumpswapParserEdgeCases:
    """Boundary and malformed-input tests."""

    def test_too_short_raises_value_error(self) -> None:
        short = base64.b64encode(b"\x00" * 100).decode()
        with pytest.raises(ValueError, match="PumpSwap AMM account too short"):
            parse_pumpswap_pool_state_b64("short", short)

    def test_exactly_203_bytes_succeeds(self) -> None:
        """203 is the minimum (required_end); should parse without error."""
        b64 = _build_pumpswap_b64(
            mint_a=POOL_HRpDzPM7["base_mint"],
            vault_a=POOL_HRpDzPM7["base_vault"],
            vault_b=POOL_HRpDzPM7["quote_vault"],
            buf_size=203,
        )
        state = parse_pumpswap_pool_state_b64("minimal", b64)
        assert state.base_mint == POOL_HRpDzPM7["base_mint"]

    def test_202_bytes_raises(self) -> None:
        """One byte below minimum should raise."""
        short = base64.b64encode(b"\x00" * 202).decode()
        with pytest.raises(ValueError, match="PumpSwap AMM account too short"):
            parse_pumpswap_pool_state_b64("off_by_one", short)

    def test_dataclass_is_frozen(self) -> None:
        b64 = _build_pumpswap_b64(
            mint_a=POOL_HRpDzPM7["base_mint"],
            vault_a=POOL_HRpDzPM7["base_vault"],
            vault_b=POOL_HRpDzPM7["quote_vault"],
        )
        state = parse_pumpswap_pool_state_b64("frozen", b64)
        with pytest.raises(AttributeError):
            state.pool_id = "mutated"  # type: ignore[misc]
