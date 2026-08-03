"""Unit tests for helios.decoders.orca_whirlpool pool state decoder.

Uses real base64 account data from:
  dev/api_captures/rpc_evidence/orca_whirlpool/sol_usdc_single_snapshot.json
"""

from __future__ import annotations

import base64

import base58
import pytest

from helios.decoders.orca_whirlpool import (
    WhirlpoolPoolState,
    _b58encode,
    parse_whirlpool_pool_state_b64,
)
from helios.decoders.orca_layouts import ORCA_WHIRLPOOL_LAYOUT


# ---------------------------------------------------------------------------
# Real base64 captures from sol_usdc_single_snapshot.json
# ---------------------------------------------------------------------------

# SOL/USDC Whirlpool (Czfq3xZZ...)
SOL_USDC_POOL_ID = "Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE"
SOL_USDC_B64 = (
    "P5XRDOGAYwkT5EH4ORPKaLBjT7Al/eqohzfoQRDRJV41ezN33e4czf8EAAQAkAEU"
    "BXMFNj4WHQIAAAAAAAAAAAAaOPTBDqppXQAAAAAAAAAAPLH//zElAAAAAAAA3zIBAA"
    "AAAAAGm4hX/quBhPtof2NGGMA12sQ53BrrO1WYoPAAAAAAAchN8kM4mDvkqFswl7"
    "r0C8lXEQjSiawAs2jfF11Edc96AO07r/ptf5sAAAAAAAAAAMb6evO+2606PWXzaqv"
    "JdDGxu+TC0vbg5HymAgNFL11hFl+VcsWpaqUC3VEQVKJqbSWO98HW1sGu4SkZFNx"
    "RAjK9S2BH6Wz8FAAAAAAAAAAARXE9aQAAAAAMANCv64YU2n8Zq6AtQPGMaSWF9lAg"
    "387T1eX5qcDE4Q8bkJQIzrVDfhKReyB9qZTQ6FenQB4SLAPfa/fG1/wqvR0xrxfe"
    "/zwmhIFgCsr+SxQJjA/hQbf0oc34STRkRAMAAAAAAAAAAAAAAAAAAAAAIxHh3tFPDk"
    "QAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAL0dMa8X3v88JoSBYArK/ksUCYwP4UG39KHN+Ek0"
    "ZEQDAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAL0dMa8X3v88Jo"
    "SBYArK/ksUCYwP4UG39KHN+Ek0ZEQDAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAA="
)

# Expected fields from the snapshot analysis
SOL_USDC_EXPECTED = {
    "token_mint_a": "So11111111111111111111111111111111111111112",
    "token_vault_a": "EUuUbDcafPrmVTD5M6qoJAoyyNbihBhugADAxRMn5he9",
    "token_mint_b": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
    "token_vault_b": "2WLWEuKDgkDUccTpbwYp1GToYktiSB1cXvreHUwiSUVP",
}

# WBTC/SOL Whirlpool (B5EwJVDu...)
WBTC_SOL_POOL_ID = "B5EwJVDuAauzUEEdwvbuXzbFFgEYnUqqS37TUM1c4PQA"
WBTC_SOL_B64 = (
    "P5XRDOGAYwkT5EH4ORPKaLBjT7Al/eqohzfoQRDRJV41ezN33e4czf4IAAgA9AEU"
    "BWoN7o+TAQAAAAAAAAAAAAD67Du57oUcAwAAAAAAAAAAcaf+/yTUuwAAAAAAsQgAAA"
    "AAAAAGm4hX/quBhPtof2NGGMA12sQ53BrrO1WYoPAAAAAAAUfrYHqd7x3reliqslO"
    "aAxlS5+f4ev9e0mlttMuecDF0Nmfn+S+JERQFAAAAAAAAACM86kdNbLUT2tQhyC5o"
    "H4DtdRJFXfuR/Gg2O5nZFWWCSaic3qiDfzYwT3X1BxdQl6v5WaurfbWEkPAJCDGT"
    "hezc/HnM3TxFAAAAAAAAAAAAsXA9aQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAL0dMa8X3v88JoSBYArK/k"
    "sUCYwP4UG39KHN+Ek0ZEQDAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAL0dMa8X3v88JoSBYArK/ksUCYwP4UG39KHN+Ek0ZEQDAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAL0dMa8X3v88JoSBYArK/ksUCYwP4UG"
    "39KHN+Ek0ZEQDAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
)


# ---------------------------------------------------------------------------
# Happy-path tests with real captures
# ---------------------------------------------------------------------------


class TestWhirlpoolParserHappyPath:
    """Parse real Whirlpool account data captured from mainnet."""

    def test_sol_usdc_core_fields(self) -> None:
        state = parse_whirlpool_pool_state_b64(SOL_USDC_POOL_ID, SOL_USDC_B64)

        assert state is not None
        assert isinstance(state, WhirlpoolPoolState)
        assert state.pool_id == SOL_USDC_POOL_ID
        assert state.token_mint_a == SOL_USDC_EXPECTED["token_mint_a"]
        assert state.token_vault_a == SOL_USDC_EXPECTED["token_vault_a"]
        assert state.token_mint_b == SOL_USDC_EXPECTED["token_mint_b"]
        assert state.token_vault_b == SOL_USDC_EXPECTED["token_vault_b"]

    def test_sol_usdc_sqrt_price_present(self) -> None:
        state = parse_whirlpool_pool_state_b64(SOL_USDC_POOL_ID, SOL_USDC_B64)
        assert state is not None
        assert state.sqrt_price_x64 is not None
        assert state.sqrt_price_x64 > 0

    def test_sol_usdc_accepts_snapshot_stage_offsets_keyword(self) -> None:
        state = parse_whirlpool_pool_state_b64(
            SOL_USDC_POOL_ID,
            SOL_USDC_B64,
            offsets={
                "token_vault_0_off": ORCA_WHIRLPOOL_LAYOUT.token_vault_a_offset,
                "token_vault_1_off": ORCA_WHIRLPOOL_LAYOUT.token_vault_b_offset,
            },
        )
        assert state is not None
        assert state.token_vault_a == SOL_USDC_EXPECTED["token_vault_a"]
        assert state.token_vault_b == SOL_USDC_EXPECTED["token_vault_b"]

    def test_sol_usdc_vault_aliases(self) -> None:
        """base_vault / quote_vault properties should alias token_vault_a / _b."""
        state = parse_whirlpool_pool_state_b64(SOL_USDC_POOL_ID, SOL_USDC_B64)
        assert state is not None
        assert state.base_vault == state.token_vault_a
        assert state.quote_vault == state.token_vault_b

    def test_wbtc_sol_parses(self) -> None:
        state = parse_whirlpool_pool_state_b64(WBTC_SOL_POOL_ID, WBTC_SOL_B64)
        assert state is not None
        assert state.pool_id == WBTC_SOL_POOL_ID
        # WBTC/SOL: token_mint_a should be the same SOL program address
        assert state.token_mint_a == "So11111111111111111111111111111111111111112"

    def test_two_pools_have_different_vaults(self) -> None:
        sol_usdc = parse_whirlpool_pool_state_b64(SOL_USDC_POOL_ID, SOL_USDC_B64)
        wbtc_sol = parse_whirlpool_pool_state_b64(WBTC_SOL_POOL_ID, WBTC_SOL_B64)
        assert sol_usdc is not None
        assert wbtc_sol is not None
        assert sol_usdc.token_vault_a != wbtc_sol.token_vault_a


# ---------------------------------------------------------------------------
# Error / edge-case tests
# ---------------------------------------------------------------------------


class TestWhirlpoolParserEdgeCases:
    """Boundary and malformed-input tests."""

    def test_too_short_returns_none(self) -> None:
        short_buf = base64.b64encode(b"\x00" * 200).decode()
        result = parse_whirlpool_pool_state_b64("short", short_buf)
        assert result is None

    def test_exactly_at_minimum_boundary(self) -> None:
        """245 bytes is the minimum declared in the parser."""
        buf = base64.b64encode(b"\x00" * 245).decode()
        result = parse_whirlpool_pool_state_b64("boundary", buf)
        # Should parse (all-zero pubkeys) rather than return None
        assert result is not None

    def test_invalid_base64_returns_none(self) -> None:
        result = parse_whirlpool_pool_state_b64("bad", "!!!not-base64!!!")
        assert result is None

    def test_empty_data_returns_none(self) -> None:
        empty = base64.b64encode(b"").decode()
        result = parse_whirlpool_pool_state_b64("empty", empty)
        assert result is None

    def test_dataclass_is_frozen(self) -> None:
        state = parse_whirlpool_pool_state_b64(SOL_USDC_POOL_ID, SOL_USDC_B64)
        assert state is not None
        with pytest.raises(AttributeError):
            state.pool_id = "mutated"  # type: ignore[misc]


# ---------------------------------------------------------------------------
# b58encode unit tests
# ---------------------------------------------------------------------------


class TestB58Encode:
    """Unit tests for the local _b58encode helper."""

    def test_known_pubkey_round_trip(self) -> None:
        """Encode raw pubkey bytes and verify the base58 result."""
        raw = base58.b58decode("So11111111111111111111111111111111111111112")
        result = _b58encode(raw)
        assert result == "So11111111111111111111111111111111111111112"

    def test_all_zeros(self) -> None:
        result = _b58encode(bytes(32))
        assert result == "1" * 32  # 32 leading-zero bytes -> 32 '1' chars

    def test_single_byte(self) -> None:
        result = _b58encode(b"\x01")
        assert result == "2"  # 1 in base58 alphabet

    def test_empty_bytes(self) -> None:
        result = _b58encode(b"")
        # Implementation returns "1" for empty input (via `reversed(out or b"1")`)
        assert isinstance(result, str)

    def test_leading_zero_preservation(self) -> None:
        """Leading zero bytes should produce leading '1' characters."""
        raw = b"\x00\x00\x01"
        result = _b58encode(raw)
        assert result.startswith("11")
